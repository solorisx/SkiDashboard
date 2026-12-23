"""The map document of a covered ski area: the same for every user, built once per map version (ADR-0012 §3).

Direct SQL and data migrations don't call ``topology.bump_map()``; such changes show up after ``CACHE_SECONDS``.
"""

import gzip
import hashlib
import json
import logging
from typing import NamedTuple

from django.core.cache import cache
from django.db import OperationalError, connection, transaction
from psycopg.errors import LockNotAvailable

from . import topology
from .models import LiftFilterConfig, SkiArea

logger = logging.getLogger(__name__)

FORMAT = 2  # raise when the document changes
CACHE_SECONDS = 24 * 3600
# First key of the advisory lock that lets one reader build a document; the second is the area id
BUILD_LOCK_NAMESPACE = 0x534D4150  # "SMAP"
LOCK_TIMEOUT = "5s"  # after this a waiting reader builds without the lock
ATTRIBUTION = "Map data © OpenStreetMap contributors, available under the Open Database License (ODbL)"
MAX_BYTES = 1_000_000  # of JSON; a larger document is rebuilt once, more simplified
# In degrees: about 5 m and 10 m
LINE_TOLERANCE = 0.00005
COARSE_LINE_TOLERANCE = 0.0001
BOUNDARY_TOLERANCE = 0.0001
DECIMALS = 5
NO_NAME = "Unnamed aerialway "  # the importer's placeholder
SAME_PISTE_M = 2000  # as in activities.days

# A lift belongs to an area if one of its stations is inside; OSM imports leave Aerialway.geom empty
LIFT_MEMBERS_SQL = """
    SELECT DISTINCT area.id, lift.id, lift.aerialway
    FROM osm_skiarea area
    JOIN osm_node node ON ST_Intersects(area.geom, node.geom)
    JOIN osm_station station ON station.node_id = node.id
    JOIN osm_aerialway_station_nodes link ON link.station_id = station.id
    JOIN osm_aerialway lift ON lift.id = link.aerialway_id
    WHERE area.id = ANY(%s) AND NOT lift.aerialway = ANY(%s)
"""
# The pistes of the maps; "piste" is the alias of osm_piste
MAP_PISTES = """
    piste.piste_type IN ('downhill', 'connection')
    AND piste.piste_difficulty IS DISTINCT FROM 'freeride'
    AND piste.piste_grooming IS DISTINCT FROM 'backcountry'
"""
# "counted" is the rule of completeness.get_available_pistes_in_ski_area
PISTE_MEMBERS_SQL = f"""
    SELECT area.id, piste.id, COALESCE(piste.piste_type = 'downhill' AND piste.length > 100, false)
    FROM osm_skiarea area
    JOIN osm_piste piste ON ST_Intersects(area.geom, piste.geom)
    WHERE area.id = ANY(%s) AND {MAP_PISTES}
"""
# OSM cuts a piste into several ways. The ways of an area with the same name (else ref) and grade are one piste if
# at most SAME_PISTE_M apart, chained (minpoints 1); a way with neither is its own. The members are filtered before
# the window functions. Mercator metres times the cosine of the area's latitude are about true metres.
WHOLE_PISTES_SQL = f"""
    WITH area AS MATERIALIZED (
        SELECT id, geom, cos(radians(ST_Y(ST_Centroid(geom)))) AS k FROM osm_skiarea WHERE id = ANY(%s)
    ), part AS MATERIALIZED (
        SELECT area.id AS area_id, piste.id, COALESCE(NULLIF(piste.name, ''), NULLIF(piste.ref, '')) AS label,
            COALESCE(piste.piste_difficulty, '') AS grade,
            ST_Scale(ST_Transform(piste.geom, 3857), area.k, area.k) AS line
        FROM area JOIN osm_piste piste ON ST_Intersects(area.geom, piste.geom)
        WHERE {MAP_PISTES}
    ), chained AS (
        SELECT area_id, id, label, grade,
            ST_ClusterDBSCAN(line, %s, 1) OVER (PARTITION BY area_id, label, grade) AS chain
        FROM part WHERE label IS NOT NULL
    )
    SELECT area_id, id, min(id) OVER (PARTITION BY area_id, label, grade, chain) FROM chained
    UNION ALL
    SELECT area_id, id, id FROM part WHERE label IS NULL
"""
# A line with fewer than two points has no geometry to draw and is left out
LIFT_LINES_SQL = """
    SELECT id, name, ST_AsGeoJSON(ST_Simplify(line, %s, true), %s)
    FROM (
        SELECT lift.id, lift.name, COALESCE(lift.geom, (
            SELECT ST_MakeLine(node.geom ORDER BY waynode.sequence)
            FROM osm_waynode waynode JOIN osm_node node ON node.id = waynode.node_id
            WHERE waynode.way_id = lift.way_id
        )) AS line
        FROM osm_aerialway lift
        WHERE lift.id = ANY(%s)
    ) lines
    WHERE ST_NPoints(line) >= 2
    ORDER BY id
"""
PISTE_LINES_SQL = """
    SELECT id, name, ref, piste_difficulty, ST_AsGeoJSON(ST_Simplify(geom, %s, true), %s)
    FROM osm_piste
    WHERE id = ANY(%s) AND ST_NPoints(geom) >= 2
    ORDER BY id
"""
BOUNDARY_SQL = "SELECT ST_AsGeoJSON(ST_Multi(ST_Simplify(geom, %s, true)), %s) FROM osm_skiarea WHERE id = %s"


class Members(NamedTuple):
    lifts: dict  # {area id: {lift id: aerialway type}}
    pistes: dict  # {area id: {piste id: counted for completeness}}


def covered():
    """The ski areas the app covers: named, with a boundary."""
    return SkiArea.objects.filter(geom__isnull=False, name__gt="").exclude(name__icontains="unnamed")


def members(area_ids):
    """The lifts and pistes of the areas, in two queries. Lifts that only a user's settings exclude are included."""
    area_ids = list(area_ids)
    found = Members({area_id: {} for area_id in area_ids}, {area_id: {} for area_id in area_ids})
    with connection.cursor() as cursor:
        cursor.execute(LIFT_MEMBERS_SQL, [area_ids, list(LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES)])
        for area_id, lift_id, kind in cursor.fetchall():
            found.lifts[area_id][lift_id] = kind
        cursor.execute(PISTE_MEMBERS_SQL, [area_ids])
        for area_id, piste_id, counted in cursor.fetchall():
            found.pistes[area_id][piste_id] = counted
    return found


def whole_pistes(area_ids):
    """{area id: {way id: piste id}} of the map pistes of the areas, in one query.

    The piste id is the lowest way id of the piste within that area. The same rule as on the Day page.
    """
    area_ids = list(area_ids)
    found = {area_id: {} for area_id in area_ids}
    with connection.cursor() as cursor:
        cursor.execute(WHOLE_PISTES_SQL, [area_ids, SAME_PISTE_M])
        for area_id, way_id, piste_id in cursor.fetchall():
            found[area_id][way_id] = piste_id
    return found


def lines(lift_ids, piste_ids):
    """([{id, coordinates}] of the lifts, the same of the pistes), simplified as in the documents."""
    with connection.cursor() as cursor:
        cursor.execute(LIFT_LINES_SQL, [LINE_TOLERANCE, DECIMALS, list(lift_ids)])
        lifts = [{"id": pk, "coordinates": json.loads(line)["coordinates"]} for pk, _, line in cursor.fetchall()]
        cursor.execute(PISTE_LINES_SQL, [LINE_TOLERANCE, DECIMALS, list(piste_ids)])
        pistes = [{"id": pk, "coordinates": json.loads(line)["coordinates"]} for pk, *_, line in cursor.fetchall()]
    return lifts, pistes


def _feature(feature_id, geometry, **properties):
    return {"type": "Feature", "id": feature_id, "geometry": json.loads(geometry), "properties": properties}


def _collection(features):
    return {"type": "FeatureCollection", "features": features}


def _build(area_id, name, tolerance):
    """The document as JSON bytes."""
    found = members([area_id])
    lift_types, counted = found.lifts[area_id], found.pistes[area_id]
    piste_of = whole_pistes([area_id])[area_id]
    with connection.cursor() as cursor:
        cursor.execute(BOUNDARY_SQL, [BOUNDARY_TOLERANCE, DECIMALS, area_id])
        boundary = json.loads(cursor.fetchone()[0])
        cursor.execute(LIFT_LINES_SQL, [tolerance, DECIMALS, list(lift_types)])
        lifts = [
            _feature(
                lift_id,
                line,
                name=None if not lift_name or lift_name.startswith(NO_NAME) else lift_name,
                type=lift_types[lift_id],
            )
            for lift_id, lift_name, line in cursor.fetchall()
        ]
        cursor.execute(PISTE_LINES_SQL, [tolerance, DECIMALS, list(counted)])
        pistes = [
            _feature(
                piste_id,
                line,
                name=piste_name,
                ref=ref,
                difficulty=difficulty,
                counted=counted[piste_id],
                piste=piste_of.get(piste_id, piste_id),  # .get: an import may run between the two queries
            )
            for piste_id, piste_name, ref, difficulty, line in cursor.fetchall()
        ]
    document = {
        "id": area_id,
        "name": name,
        "attribution": ATTRIBUTION,
        "boundary": boundary,
        "lifts": _collection(lifts),
        "pistes": _collection(pistes),
    }
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode()


def _cached(key):
    """(map version, (gzipped JSON, ETag) of the entry or None if it can't be served)."""
    version = topology.map_version()
    entry = cache.get(key)
    if (
        isinstance(entry, dict)
        and entry.get("format") == FORMAT
        and entry.get("version") == version
        and isinstance(entry.get("etag"), str)
        and isinstance(entry.get("body"), bytes)
    ):
        return version, (entry["body"], entry["etag"])
    return version, None


def _store(key, area_id, version):
    """Build and cache the document; None if the area isn't covered.

    ``version`` must be read before this call: a build that overlaps an edit then stores the old version, so the
    next read rebuilds.
    """
    area = covered().filter(pk=area_id).values("id", "name").first()
    if area is None:
        return None
    body = _build(area["id"], area["name"], LINE_TOLERANCE)
    if len(body) > MAX_BYTES:
        body = _build(area["id"], area["name"], COARSE_LINE_TOLERANCE)
        if len(body) > MAX_BYTES:
            logger.warning("Map document of ski area %s is %s bytes, over the limit", area["id"], len(body))
    # A hash of the content: an import that leaves the area unchanged keeps the ETag
    etag = f'"{hashlib.sha256(body).hexdigest()[:32]}"'
    packed = gzip.compress(body)
    cache.set(key, {"format": FORMAT, "version": version, "etag": etag, "body": packed}, CACHE_SECONDS)
    return packed, etag


def document(area_id):
    """(gzipped JSON, ETag) of a covered area's map document, or None for any other id."""
    key = f"areamap:{area_id}"
    _, found = _cached(key)
    if found:
        return found
    if not covered().filter(pk=area_id).exists():
        return None  # no lock for ids that have no document
    try:
        # One builder: Postgres frees the lock when the transaction or the connection ends
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
                cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [BUILD_LOCK_NAMESPACE, area_id])
            version, found = _cached(key)  # the holder of the lock may have stored it meanwhile
            return found or _store(key, area_id, version)
    except OperationalError as error:
        if not isinstance(error.__cause__, LockNotAvailable):
            raise
    return _store(key, area_id, topology.map_version())
