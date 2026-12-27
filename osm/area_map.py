"""The map document of a covered ski area: the same for every user, built once per map version (ADR-0012 §3).

Direct SQL and data migrations don't call ``topology.bump_map()``; documents show such changes after ``CACHE_SECONDS``.
What is kept of the areas (``members``, ``without_lines``) and the grouping of pistes (``piste_groups``) never
expires: a data migration that changes ski areas, lifts, stations or pistes must call it.
"""

import gzip
import hashlib
import json
import logging
import math
from bisect import bisect_left, bisect_right
from collections import defaultdict
from typing import NamedTuple

from django.core.cache import cache
from django.db import OperationalError, connection, transaction
from psycopg.errors import LockNotAvailable

from . import history, topology
from .models import LiftFilterConfig, SkiArea

logger = logging.getLogger(__name__)

FORMAT = 11  # raise when the document changes
CACHE_SECONDS = 24 * 3600
MEMBERS_FORMAT = 1  # raise when the rule of the members or their kept shape changes
MEMBERS_KEY = "zz-area-members:{}"  # "zz-": culled last, as the other entries of the map version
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
# OSM cuts a piste into several ways. Two ways of the same type group (downhill or connection) and grade are parts of
# one piste if their label (name, else ref) is the same and they are at most SAME_PISTE_M apart, or if one has a name
# and a ref, the other only that ref, and they are at most SAME_REF_M apart. Parts are chained. Here and on the Day page.
SAME_PISTE_M = 2000
SAME_REF_M = 50
# Two ways with one name and different grades that touch (TOUCH_M) are one piste too, unless the name is only a
# number (NUMBER_NAME_PATTERN, on the compared text). The grade shown for a piste is ``shown_grade``.
# Ways with neither name nor ref that touch (at most TOUCH_M apart) and have the same grade form a group, which is part
# of the piste it touches if the labelled ways of that grade it touches are all of one piste (``join_pistes``).
# Such a piste stays as it is if its labelled ways are at least NAMED_SHARE of its length (closed ways count as 0).
# Else, as in a piste without any label, its labelled ways stay one piste and its unlabelled ways are split into those
# that go on straight (``split_unnamed``): one that ends where another of its grade starts, in the direction in which they
# are drawn, is linked with it if no other end of the piste is there; else the pairs with the smallest change of
# direction, up to MAX_TURN_DEGREES, each end once. The direction is that over the first or last DIRECTION_M of a way.
TOUCH_M = 5
NAMED_SHARE = 0.25
MAX_TURN_DEGREES = 60
DIRECTION_M = 30
# Two pistes become one if ways of them touch that have the same number and grade and different names
# (``same_number_sql``) and each whole piste has no other number (``join_pistes``). A number starts with a digit, after
# at most two letters. A fun park or a timed track beside a piste stays its own.
NUMBER_PATTERN = r"^\s*[A-Za-z]{0,2}[0-9]"
OWN_PISTE_PATTERN = "funpark|snowpark|funslope|speedcheck|zeitmess|chrono"
NUMBER_NAME_PATTERN = r"^[a-z]{0,2}[0-9][0-9.,/;+-]*[a-z]?$"
GRADE_ORDER = ("novice", "easy", "intermediate", "advanced", "expert")  # easiest first; any other is easier still

# Lifts and pistes that are gone from OSM (osm.history) belong to no area. Each "%s::timestamptz" below takes the
# cutoff; without one it is NULL and the condition holds for every row.
_READ = object()  # "read the cutoff here": a request that needs it more than once reads it once and passes it on
# A lift belongs to an area if one of its stations is inside; OSM imports leave Aerialway.geom empty
_LIFT_MEMBERS = """
    SELECT DISTINCT area.id, lift.id, lift.aerialway, lift.verified_on
    FROM osm_skiarea area
    {nodes}
    JOIN osm_station station ON station.node_id = node.id
    JOIN osm_aerialway_station_nodes link ON link.station_id = station.id
    JOIN osm_aerialway lift ON lift.id = link.aerialway_id
    WHERE area.id = ANY(%s) AND NOT lift.aerialway = ANY(%s) AND (lift.verified_on < %s::timestamptz) IS NOT TRUE
"""
# For most areas of the world at once (osm.places, without_lines)
LIFT_MEMBERS_SQL = _LIFT_MEMBERS.format(nodes="JOIN osm_node node ON ST_Intersects(area.geom, node.geom)")
# For a few areas: LATERAL with OFFSET 0 looks the nodes up in their index area by area, whatever the planner guesses.
# Far faster for a few areas, far slower for all of them
FEW_LIFT_MEMBERS_SQL = _LIFT_MEMBERS.format(
    nodes="CROSS JOIN LATERAL (SELECT id FROM osm_node WHERE ST_Intersects(area.geom, geom) OFFSET 0) node"
)
# The pistes of the maps; "piste" is the alias of osm_piste
MAP_PISTES = """
    piste.piste_type IN ('downhill', 'connection')
    AND piste.piste_difficulty IS DISTINCT FROM 'freeride'
    AND piste.piste_grooming IS DISTINCT FROM 'backcountry'
"""


def key_sql(column):
    """Text as pistes are compared: without case and spaces, NULL if nothing is left."""
    return f"NULLIF(lower(replace({column}, ' ', '')), '')"


def grade_sql(alias):
    """The grade of the osm_piste row ``alias`` as pistes are compared; "" for none."""
    return f"COALESCE({key_sql(f'{alias}.piste_difficulty')}, '')"


def piste_keys_sql(alias):
    """The columns ``name_key``, ``ref_key`` and ``grade`` of the osm_piste row ``alias``."""
    return (
        f"{key_sql(f'{alias}.name')} AS name_key, {key_sql(f'{alias}.ref')} AS ref_key, " f"{grade_sql(alias)} AS grade"
    )


def same_name_sql(a, b):
    """Whether the rows ``a`` and ``b``, with ``name_key`` and ``grade``, are one piste of two grades if they touch."""
    return f"{a}.name_key = {b}.name_key AND {a}.name_key !~ '{NUMBER_NAME_PATTERN}' AND {a}.grade <> {b}.grade"


def shown_grade(ways):
    """The difficulty shown for a piste of the (length, difficulty) ``ways``: the longest's, of two the harder."""

    def rank(difficulty):
        key = (difficulty or "").replace(" ", "").lower()
        return GRADE_ORDER.index(key) if key in GRADE_ORDER else -1

    return max(ways, key=lambda way: (way[0] or 0, rank(way[1])))[1] or None


def same_number_sql(a, b):
    """Whether the rows ``a`` and ``b``, with ``name_key``, ``ref_key`` and ``ref``, can join their pistes by number."""
    each = " AND ".join(
        f"{row}.ref ~ '{NUMBER_PATTERN}' AND COALESCE({row}.name_key, '') !~ '{OWN_PISTE_PATTERN}'" for row in (a, b)
    )
    return f"{a}.ref_key = {b}.ref_key AND {a}.name_key IS DISTINCT FROM {b}.name_key AND {each}"


# "counted" is the rule of completeness.get_available_pistes_in_ski_area
PISTE_MEMBERS_SQL = f"""
    SELECT area.id, piste.id, COALESCE(piste.piste_type = 'downhill' AND piste.length > 100, false), piste.verified_on
    FROM osm_skiarea area
    JOIN osm_piste piste ON ST_Intersects(area.geom, piste.geom)
    WHERE area.id = ANY(%s) AND {MAP_PISTES} AND (piste.verified_on < %s::timestamptz) IS NOT TRUE
"""
# A line with fewer than two points has no geometry to draw and is left out
# "osm_way" is OSM's id of the way, read with the line: an import may run between two queries
LIFT_LINES_SQL = """
    SELECT id, name, osm_way, ST_AsGeoJSON(ST_Simplify(line, %s, true), %s)
    FROM (
        SELECT lift.id, lift.name, way.osm_id AS osm_way, COALESCE(lift.geom, (
            SELECT ST_MakeLine(node.geom ORDER BY waynode.sequence)
            FROM osm_waynode waynode JOIN osm_node node ON node.id = waynode.node_id
            WHERE waynode.way_id = lift.way_id
        )) AS line
        FROM osm_aerialway lift
        LEFT JOIN osm_way way ON way.id = lift.way_id
        WHERE lift.id = ANY(%s)
    ) lines
    WHERE ST_NPoints(line) >= 2
    ORDER BY id
"""
PISTE_LINES_SQL = """
    SELECT piste.id, piste.name, piste.ref, piste.piste_difficulty, piste.length, way.osm_id,
        ST_AsGeoJSON(ST_Simplify(piste.geom, %s, true), %s)
    FROM osm_piste piste
    JOIN osm_way way ON way.id = piste.way_id
    WHERE piste.id = ANY(%s) AND ST_NPoints(piste.geom) >= 2
    ORDER BY piste.id
"""
# The ways of a piste outside an area that have a say in its grade there
OUTSIDE_GRADES_SQL = f"""
    SELECT piste.id, piste.piste_difficulty, piste.length
    FROM osm_piste piste
    WHERE piste.id = ANY(%s) AND {MAP_PISTES} AND (piste.verified_on < %s::timestamptz) IS NOT TRUE
    ORDER BY piste.id
"""
BOUNDARY_SQL = "SELECT ST_AsGeoJSON(ST_Multi(ST_Simplify(geom, %s, true)), %s) FROM osm_skiarea WHERE id = %s"


# The rule of ``members``, stopping at the first lift or piste of each area: listing them all takes five times as long
_ANY_AREA = "area.id = ANY(%s)"
WITH_LINES_SQL = f"""
    SET LOCAL jit = off;
    SELECT wanted.id FROM unnest(%s::bigint[]) AS wanted(id)
    WHERE EXISTS ({PISTE_MEMBERS_SQL.replace(_ANY_AREA, "area.id = wanted.id")})
        OR EXISTS ({LIFT_MEMBERS_SQL.replace(_ANY_AREA, "area.id = wanted.id")})
"""
WITHOUT_LINES_KEY = "zz-areas-without-lines"  # "zz-": culled last
# The reverse of ``members``: the areas of some lifts and counted piste ways
AREAS_OF_LINES_SQL = f"""
    SELECT area_id FROM ({LIFT_MEMBERS_SQL.replace(_ANY_AREA, "lift.id = ANY(%s)")}) AS lifts(area_id, line, kind, seen)
    UNION
    SELECT area_id FROM ({PISTE_MEMBERS_SQL.replace(_ANY_AREA, "piste.id = ANY(%s)")}) AS ways(area_id, line, counted, seen)
    WHERE counted
"""


class Members(NamedTuple):
    lifts: dict  # {area id: {lift id: aerialway type}}
    pistes: dict  # {area id: {piste id: counted for completeness}}


def covered():
    """The ski areas the app covers: named, with a boundary."""
    return SkiArea.objects.filter(geom__isnull=False, name__gt="").exclude(name__icontains="unnamed")


def without_lines():
    """Ids of the covered areas with neither a lift nor a piste on the map now.

    Kept per map version, as ``members``: working it out takes about a second for the whole world.
    """
    version = topology.map_version()  # before the reads, as in ``_store``
    entry = cache.get(WITHOUT_LINES_KEY)
    if entry and entry[0] == version:
        return entry[1]
    ids = list(covered().values_list("pk", flat=True))
    cutoff = history.cutoff()
    with connection.cursor() as cursor:
        excluded = list(LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES)
        cursor.execute(WITH_LINES_SQL, [ids, cutoff, excluded, cutoff])
        cursor.nextset()  # past the result of SET
        empty = set(ids) - {row[0] for row in cursor.fetchall()}
    cache.set(WITHOUT_LINES_KEY, (version, empty), None)
    return empty


def covered_with_lines():
    """The covered areas as the public list and number name them: with something to ride."""
    return covered().exclude(pk__in=without_lines())


def areas_of(lift_ids, piste_ids, cutoff, excluded):
    """Ids of all ski areas, covered or not, that hold one of the living lifts or counted piste ways.

    Lifts of the ``excluded`` types don't count. One query, none without a line.
    """
    if not lift_ids and not piste_ids:
        return set()
    with connection.cursor() as cursor:
        cursor.execute(AREAS_OF_LINES_SQL, [list(lift_ids), list(excluded), cutoff, list(piste_ids), cutoff])
        return {row[0] for row in cursor.fetchall()}


def members(area_ids, cutoff=_READ):
    """The lifts and pistes of the areas. Lifts that only a user's settings exclude are included.

    Without the gone ones; ``cutoff`` is ``history.cutoff()``, if already read.
    """
    if cutoff is _READ:
        cutoff = history.cutoff()
    area_ids = list(area_ids)
    kept = _kept_members(area_ids)

    def living(lines):
        return {pk: value for pk, (value, seen) in lines.items() if cutoff is None or seen is None or seen >= cutoff}

    return Members(*({area_id: living(kept[area_id][kind]) for area_id in area_ids} for kind in (0, 1)))


def _kept_members(area_ids):
    """{area id: ({lift id: (type, verified_on)}, {piste id: (counted, verified_on)})}, gone ones included.

    Kept per area for this map version; the areas without an entry are read in two queries.
    """
    version = topology.map_version()  # before the reads: a map that changes meanwhile has another one
    keys = {MEMBERS_KEY.format(area_id): area_id for area_id in area_ids}
    found = {
        keys[key]: entry["lines"]
        for key, entry in cache.get_many(keys).items()
        if (entry["format"], entry["version"]) == (MEMBERS_FORMAT, version)
    }
    read = {area_id: ({}, {}) for area_id in area_ids if area_id not in found}
    if not read:
        return found
    excluded = list(LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES)
    with connection.cursor() as cursor:
        cursor.execute(FEW_LIFT_MEMBERS_SQL, [list(read), excluded, None])
        for area_id, lift_id, kind, seen in cursor.fetchall():
            read[area_id][0][lift_id] = (kind, seen)
        cursor.execute(PISTE_MEMBERS_SQL, [list(read), None])
        for area_id, piste_id, counted, seen in cursor.fetchall():
            read[area_id][1][piste_id] = (counted, seen)
    for area_id, lines in read.items():
        # No expiry, and one entry per area: a new version replaces it
        cache.set(MEMBERS_KEY.format(area_id), {"format": MEMBERS_FORMAT, "version": version, "lines": lines}, None)
    return {**found, **read}


def join_parts(links):
    """{part: lowest part of its piste} for every part named in the (part, part) links."""
    parent = {}

    def root(part):
        while parent.setdefault(part, part) != part:
            parent[part] = parent[parent[part]]
            part = parent[part]
        return part

    for a, b in links:
        low, high = sorted((root(a), root(b)))
        parent[high] = low
    return {part: root(part) for part in list(parent)}


def join_pistes(label_links, unlabelled, touching, same_number, numbers):
    """{way: lowest way of its piste}: the links by label, then by number, then the groups of unlabelled ways.

    ``label_links`` name every labelled way, ``numbers`` is {way: its ref as compared} of those that have one, and
    ``same_number`` are the pairs of ``same_number_sql`` that touch. ``touching`` are (unlabelled way, way of the same
    grade it touches). A group joins the piste it touches, but only if that is one: it never connects two pistes.
    """
    piste_of = join_parts(label_links)
    of_piste = defaultdict(set)
    for way, number in numbers.items():
        if number and way in piste_of:
            of_piste[piste_of[way]].add(number)
    # All pairs are judged on the pistes as the labels made them, so their order doesn't matter
    by_number = [
        (piste_of[a], piste_of[b])
        for a, b in same_number
        if len(of_piste[piste_of[a]]) == 1 and len(of_piste[piste_of[b]]) == 1
    ]
    piste_of = join_parts([*piste_of.items(), *by_number])
    groups = [(way, way) for way in unlabelled] + [(a, b) for a, b in touching if b in unlabelled]
    group_of = join_parts(groups)
    around = defaultdict(set)
    for way, other in touching:
        if other in piste_of:
            around[group_of[way]].add(piste_of[other])
    joins = [(group, next(iter(pistes))) for group, pistes in around.items() if len(pistes) == 1]
    return join_parts([*piste_of.items(), *groups, *joins])


class WayLine(NamedTuple):
    """What ``split_unnamed`` needs to know of a way."""

    id: int
    grade: str  # as compared
    length: float  # in metres, 0 if closed
    closed: bool
    start: tuple  # (longitude, latitude)
    end: tuple
    heading_from: tuple  # (east, north) over the first metres, of any size
    heading_to: tuple  # the same over the last ones


def split_unnamed(piste_of, unlabelled, lines):
    """``piste_of`` with the pistes that are mostly unlabelled split, by the rule above ``TOUCH_M``.

    ``lines(ids)`` gives the ``WayLine`` of each of the ways; it is called once, and only if there is a piste to look at.
    Every piste of ``piste_of`` must hold all its ways.
    """
    members = defaultdict(list)
    for way, piste in piste_of.items():
        members[piste].append(way)
    # A piste of one way can't be split
    members = [ways for ways in members.values() if len(ways) > 1 and not unlabelled.isdisjoint(ways)]
    if not members:
        return piste_of
    found = {line.id: line for line in lines([way for ways in members for way in ways])}
    result = dict(piste_of)
    for ways in members:
        ways = sorted(way for way in ways if way in found)  # an import may run meanwhile
        labelled = [way for way in ways if way not in unlabelled]
        named_length = sum(found[way].length for way in labelled)
        if labelled and named_length >= NAMED_SHARE * sum(found[way].length for way in ways):
            continue
        links = [(way, way) for way in ways] + [(labelled[0], way) for way in labelled[1:]]
        links += _going_on([found[way] for way in ways], unlabelled)
        result.update(join_parts(links))
    return result


def _going_on(lines, unlabelled):
    """The (way, way) links of the unlabelled ones of ``lines``, the ways of one piste, that go on straight."""
    # The ends of closed ways, mostly outlines of areas, lead nowhere
    lines = {line.id: line for line in lines if not line.closed}
    if not lines:
        return []
    ends = sorted(
        (point[1], point[0], line.id, starts)
        for line in lines.values()
        for point, starts in ((line.start, True), (line.end, False))
    )
    latitudes = [end[0] for end in ends]
    reach = TOUCH_M / 111200  # as in the SQL that finds which ways touch
    shortened = math.cos(math.radians(latitudes[0]))  # degrees of longitude to those of latitude

    def at(point):
        """{(way, whether its start)} of the ends at the point."""
        near = ends[bisect_left(latitudes, point[1] - reach) : bisect_right(latitudes, point[1] + reach)]
        return {
            (way, starts)
            for latitude, longitude, way, starts in near
            if math.hypot((longitude - point[0]) * shortened, latitude - point[1]) <= reach
        }

    links, turns = [], []
    for way in sorted(lines.keys() & unlabelled):
        line = lines[way]
        here = at(line.end)
        for other, starts in here:
            next_line = lines[other]
            if not starts or other == way or other not in unlabelled or next_line.grade != line.grade:
                continue
            if here | at(next_line.start) == {(way, False), (other, True)}:
                links.append((way, other))
                continue
            (x, y), (u, v) = line.heading_to, next_line.heading_from
            # Rounded, so that equal angles stay equal and the ids decide
            turn = round(math.degrees(math.atan2(abs(x * v - y * u), x * u + y * v)), 3)
            if turn <= MAX_TURN_DEGREES:
                turns.append((turn, min(way, other), max(way, other), way, other))
    ended, started = set(), set()
    for *_, way, other in sorted(turns):
        if way not in ended and other not in started:
            ended.add(way)
            started.add(other)
            links.append((way, other))
    return links


def ids_inside(ways, piste_of):
    """{way: lowest of ``ways`` that is of the same piste}: the ids of an area's pistes, as in its map document.

    ``piste_of`` is that of ``piste_groups``: it covers the whole map, so an area's edge changes nothing about which
    ways are one piste.
    """
    lowest = {}
    for way in sorted(ways):
        lowest.setdefault(piste_of.get(way, way), way)
    return {way: lowest[piste_of.get(way, way)] for way in ways}


def whole_pistes(area_ids, cutoff=_READ):
    """{area id: {way id: piste id}} of the map pistes of the areas, the piste id being that of ``ids_inside``.

    Gone ways are not on maps; ``cutoff`` as in ``members``.
    """
    from . import piste_groups  # it builds its SQL from this module

    if cutoff is _READ:
        cutoff = history.cutoff()
    found = members(area_ids, cutoff).pistes
    piste_of = piste_groups.whole_pistes(set().union(*found.values()), cutoff)
    return {area_id: ids_inside(ways, piste_of) for area_id, ways in found.items()}


def _grades(rows, piste_of, cutoff):
    """{piste of the whole map: grade shown}, from the ``PISTE_LINES_SQL`` rows of an area and its ways outside."""
    ways = defaultdict(list)
    for piste_id, _, _, difficulty, length, *_ in rows:
        ways[piste_of.get(piste_id, piste_id)].append((length, difficulty))  # .get: an import may run meanwhile
    inside = {row[0] for row in rows}
    outside = [way for way, piste in piste_of.items() if piste in ways and way not in inside]
    if outside:
        with connection.cursor() as cursor:
            cursor.execute(OUTSIDE_GRADES_SQL, [outside, cutoff])
            for piste_id, difficulty, length in cursor.fetchall():
                ways[piste_of[piste_id]].append((length, difficulty))
    return {piste: shown_grade(found) for piste, found in ways.items()}


def lines(lift_ids, piste_ids):
    """([{id, coordinates}] of the lifts, the same with the way's ``difficulty`` of the pistes), simplified."""
    with connection.cursor() as cursor:
        cursor.execute(LIFT_LINES_SQL, [LINE_TOLERANCE, DECIMALS, list(lift_ids)])
        lifts = [{"id": pk, "coordinates": json.loads(line)["coordinates"]} for pk, *_, line in cursor.fetchall()]
        cursor.execute(PISTE_LINES_SQL, [LINE_TOLERANCE, DECIMALS, list(piste_ids)])
        pistes = [
            {"id": pk, "difficulty": difficulty or None, "coordinates": json.loads(line)["coordinates"]}
            for pk, _, _, difficulty, _, _, line in cursor.fetchall()
        ]
    return lifts, pistes


def _feature(feature_id, geometry, **properties):
    return {"type": "Feature", "id": feature_id, "geometry": json.loads(geometry), "properties": properties}


def _collection(features):
    return {"type": "FeatureCollection", "features": features}


def _build(area_id, name, tolerance):
    """The document as JSON bytes."""
    from . import piste_groups, piste_places  # as in whole_pistes; piste_places builds on this module

    cutoff = history.cutoff()
    found = members([area_id], cutoff)
    lift_types, counted = found.lifts[area_id], found.pistes[area_id]
    whole = piste_groups.whole_pistes(counted, cutoff)
    piste_of = ids_inside(counted, whole)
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
                osm_way=osm_way,
            )
            for lift_id, lift_name, osm_way, line in cursor.fetchall()
        ]
        cursor.execute(PISTE_LINES_SQL, [tolerance, DECIMALS, list(counted)])
        rows = cursor.fetchall()
    grades = _grades(rows, whole, cutoff)
    # A name or number outside the area counts too: ``of_ways`` looks at all ways of each
    named = {whole.get(row[0], row[0]) for row in rows if (row[1] or "").strip(" ") or (row[2] or "").strip(" ")}
    unnamed = {whole.get(row[0], row[0]) for row in rows} - named
    places = {key: piste_places.fields(place) for key, place in piste_places.of_ways(whole, unnamed, cutoff).items()}
    pistes = [
        _feature(
            piste_id,
            line,
            name=piste_name,
            ref=ref,
            difficulty=difficulty,
            counted=counted[piste_id],
            piste=piste_of.get(piste_id, piste_id),
            piste_difficulty=grades[whole.get(piste_id, piste_id)],
            osm_way=osm_way,
            **places.get(whole.get(piste_id, piste_id), {}),
        )
        for piste_id, piste_name, ref, difficulty, _, osm_way, line in rows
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
