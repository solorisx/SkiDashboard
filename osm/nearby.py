"""Lifts near a point, and pistes near a run or a point."""

import math

from django.db import connection, transaction

from . import history
from .models import LiftFilterConfig

NEAR_M = 10_000

# A lift is where its stations are, as in osm.area_map: OSM imports leave Aerialway.geom empty. The degree box only
# narrows the search through the spatial index; geography measures.
NEAR_SQL = """
    SELECT lift.id, lift.name, lift.aerialway, min(ST_Distance(node.geom::geography, here.geom::geography)) AS metres
    FROM (SELECT ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326) AS geom) here
    JOIN osm_node node ON node.geom && ST_Expand(
        here.geom,
        %(metres)s / (100000 * GREATEST(cos(radians(ST_Y(here.geom))), 0.1)),
        %(metres)s / 100000.0
    )
    JOIN osm_station station ON station.node_id = node.id
    JOIN osm_aerialway_station_nodes link ON link.station_id = station.id
    JOIN osm_aerialway lift ON lift.id = link.aerialway_id
    WHERE NOT lift.aerialway = ANY(%(excluded)s)
        AND NOT lift.id = ANY(%(absent)s::bigint[])
    GROUP BY lift.id
    HAVING min(ST_Distance(node.geom::geography, here.geom::geography)) <= %(metres)s
    ORDER BY metres, lift.id
"""


def _box(point, metres):
    """(west, south, east, north) of a box that holds every position within ``metres`` of the point."""
    north = metres / 100_000
    east = north / max(math.cos(math.radians(point.y)), 0.1)
    return point.x - east, point.y - north, point.x + east, point.y + north


def lifts_near(point, day, on_day=()):
    """[(id, name, type, metres)] of the lifts with a station within ``NEAR_M`` of the point, nearest first.

    Never the types that are no lifts; those that a user leaves out are included.
    Of the lifts that are gone from OSM or new since (``osm.history``) only those that a ride on ``day``, a local date,
    can have been on, and those in ``on_day``, the ids of the lifts already ridden on it. ``on_day`` is not read if
    none is left out.
    """
    excluded = list(LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES)
    absent = history.absent_lifts(day, _box(point, NEAR_M))
    if absent:
        absent -= set(on_day)
    params = {"lon": point.x, "lat": point.y, "metres": NEAR_M, "excluded": excluded, "absent": list(absent)}
    with connection.cursor() as cursor:
        cursor.execute(NEAR_SQL, params)
        return cursor.fetchall()


PISTE_NEAR_M = 500
# For a run without a line
PISTE_NEAR_START_M = 2000

# Whether the osm_piste row "piste" can be offered for a day: not gone from OSM long before it, and not drawn again,
# as the parser tells it: a share of it lies near newer ones of its type. One ridden on the day stays
_PISTE_ON_DAY_SQL = """(
    piste.id = ANY(%(on_day)s::bigint[])
    OR (piste.verified_on < %(cutoff)s::timestamptz) IS NOT TRUE
    OR piste.verified_on >= %(since)s::timestamptz
    AND (
        SELECT avg(EXISTS(
            SELECT 1 FROM osm_piste newer
            WHERE newer.geom && ST_Expand(piste.geom, 0.002)
                AND newer.piste_type = piste.piste_type
                AND (newer.verified_on < %(cutoff)s::timestamptz) IS NOT TRUE
                AND newer.created_on > piste.verified_on + %(spread)s
                AND ST_DWithin(ST_LineInterpolatePoint(piste.geom, step / 20.0)::geography, newer.geom::geography, %(newer_m)s)
        )::int)
        FROM generate_series(0, 20) step
    ) < %(share)s
)"""

# A way is near if any of it is. ``metres`` is how far its start, middle or end is from the run at the most, so that
# a piste that only crosses the run comes after one that it follows
PISTES_NEAR_SQL = f"""
    SELECT piste.id, GREATEST(
        ST_Distance(ST_StartPoint(piste.geom)::geography, run.geom::geography),
        ST_Distance(ST_LineInterpolatePoint(piste.geom, 0.5)::geography, run.geom::geography),
        ST_Distance(ST_EndPoint(piste.geom)::geography, run.geom::geography)
    )
    FROM (SELECT ST_GeomFromEWKT(%(run)s) AS geom) run
    JOIN osm_piste piste ON piste.geom && ST_Expand(
        run.geom,
        %(metres)s / (100000 * GREATEST(cos(radians(ST_Y(ST_StartPoint(run.geom)))), 0.1)),
        %(metres)s / 100000.0
    )
    WHERE piste.piste_type = 'downhill'
        AND ST_DWithin(piste.geom::geography, run.geom::geography, %(metres)s)
        AND {_PISTE_ON_DAY_SQL}
"""

# As above around a point; ``metres``: how near the way comes to it
PISTES_FROM_SQL = f"""
    SELECT piste.id, ST_Distance(piste.geom::geography, here.geom::geography)
    FROM (SELECT ST_GeomFromEWKT(%(point)s) AS geom) here
    JOIN osm_piste piste ON piste.geom && ST_Expand(
        here.geom,
        %(metres)s / (100000 * GREATEST(cos(radians(ST_Y(here.geom))), 0.1)),
        %(metres)s / 100000.0
    )
    WHERE piste.piste_type = 'downhill'
        AND ST_DWithin(piste.geom::geography, here.geom::geography, %(metres)s)
        AND {_PISTE_ON_DAY_SQL}
"""

# Only around the run: a name or number as "1" is on gone ways everywhere
GONE_PARTS_SQL = f"""
    SELECT piste.id
    FROM (SELECT ST_GeomFromEWKT(%(run)s) AS geom) run
    JOIN osm_piste piste ON piste.geom && ST_Expand(
        run.geom,
        %(metres)s / (100000 * GREATEST(cos(radians(ST_Y(ST_StartPoint(run.geom)))), 0.1)),
        %(metres)s / 100000.0
    )
    WHERE piste.verified_on < %(cutoff)s::timestamptz
        AND (piste.name = ANY(%(names)s) OR piste.ref = ANY(%(refs)s))
        AND {_PISTE_ON_DAY_SQL}
"""

# The order in which ways are met along the run; without a line, by the distance from its start
ALONG_SQL = """
    SELECT piste.id
    FROM (SELECT ST_GeomFromEWKT(%(run)s) AS geom) run
    JOIN osm_piste piste ON piste.id = ANY(%(ids)s::bigint[])
    ORDER BY
        CASE WHEN GeometryType(run.geom) = 'LINESTRING'
            THEN ST_LineLocatePoint(run.geom, ST_LineInterpolatePoint(piste.geom, 0.5))
            ELSE ST_Distance(ST_LineInterpolatePoint(piste.geom, 0.5)::geography, run.geom::geography)
        END,
        piste.id
"""


def _without_jit(sql, params):
    """The rows of a query over the pistes around a place.

    The estimated cost grows with the table, so Postgres would compile the query, which takes many times as long as it.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL jit = off")
        cursor.execute(sql, params)
        return cursor.fetchall()


def _day_params(day, on_day, redrawn):
    cutoff = history.cutoff()
    newer_m, share = redrawn
    return {
        "cutoff": cutoff,
        "since": cutoff and history.expired_before(day),
        "on_day": list(on_day) if cutoff else [],
        "spread": history.SPREAD,
        "newer_m": newer_m,
        "share": share,
    }


def pistes_near(line, start, day, redrawn, on_day=()):
    """{id: metres} of the downhill ways within ``PISTE_NEAR_M`` of the run's ``line``; without one, within
    ``PISTE_NEAR_START_M`` of its ``start``. ``day`` and ``on_day`` as for ``lifts_near``.

    ``redrawn``: (metres, share) by which a gone way counts as drawn again.
    """
    params = _day_params(day, on_day, redrawn)
    params |= {"run": (line or start).ewkt, "metres": PISTE_NEAR_M if line else PISTE_NEAR_START_M}
    return dict(_without_jit(PISTES_NEAR_SQL, params))


def pistes_from(point, day, redrawn, on_day=()):
    """{id: metres} of the downhill ways that come within ``PISTE_NEAR_START_M`` of the point. ``day``, ``redrawn``
    and ``on_day`` as for ``pistes_near``.
    """
    params = _day_params(day, on_day, redrawn)
    params |= {"point": point.ewkt, "metres": PISTE_NEAR_START_M}
    return dict(_without_jit(PISTES_FROM_SQL, params))


def gone_parts(line, start, names, refs, day, redrawn):
    """Ids of the gone ways with one of the names or refs that existed on ``day``, up to ``NEAR_M`` from the run."""
    params = _day_params(day, (), redrawn)
    if not params["cutoff"]:
        return []
    params |= {"run": (line or start).ewkt, "metres": NEAR_M, "names": list(names), "refs": list(refs)}
    return [row[0] for row in _without_jit(GONE_PARTS_SQL, params)]


def along(line, start, piste_ids):
    """The ways in the order of the run."""
    with connection.cursor() as cursor:
        cursor.execute(ALONG_SQL, {"run": (line or start).ewkt, "ids": list(piste_ids)})
        return [row[0] for row in cursor.fetchall()]
