"""Which ways are one piste, for the whole map: one answer for the day, the area map and the totals.

The rules are those at ``area_map.SAME_PISTE_M``, ``TOUCH_M`` and ``NUMBER_PATTERN``; ``area_map.join_pistes``
and then ``area_map.split_unnamed`` decide. The grouping of all living ways is built once per map version by a task
and kept in the cache. Without an entry for this version and rule, a walk from the asked ways gives the same answer,
only slower, and the task is queued.

The entry also says which ways without a label share ground with one that was on the map at another time
(``redrawn``). Without an entry that is asked for the given ways only.

Ways that are gone from OSM (``history``) are in neither. A user's gone ways are joined afterwards, by label alone, so
their numbers count for nothing.
"""

import logging
import zlib
from array import array

from django.core.cache import cache
from django.db import connection, transaction

from . import area_map, history, topology

logger = logging.getLogger(__name__)

KEY = "zz-piste-groups"  # "zz-": the database cache culls in key order, so this outlives the other entries
LOCK_KEY = "zz-lock:piste-groups"
LOCK_SECONDS = 10 * 60
REDRAWN_M = 15
RULE = 4  # raise when a rule of the grouping changes, so that a kept grouping counts as missing

_held = None  # (map version, rule, {way: piste}, {piste: [ways]}, ``redrawn``) of the entry this process has unpacked

# The SQL that the walk and the build share. The rows "part" and "other" have id, geom, ref, name_key, ref_key and grade
_LIVING = "({0}.verified_on < %(cutoff)s::timestamptz) IS NOT TRUE"
_TYPES = "{0}.piste_type IN ('downhill', 'connection')"
_LABELLED = "COALESCE({0}.name_key, {0}.ref_key) IS NOT NULL"
_SAME_LABEL = "COALESCE(other.name_key, other.ref_key) = COALESCE(part.name_key, part.ref_key)"
# The same label, or the same ref where only one of the two has a name; and how near they then have to be
_LABEL_LINK = f"""(
        {_SAME_LABEL}
        OR (other.ref_key = part.ref_key AND (other.name_key IS NULL) <> (part.name_key IS NULL))
    )
    AND ST_DWithin(
        part.geom::geography,
        other.geom::geography,
        CASE WHEN {_SAME_LABEL} THEN %(metres)s ELSE %(ref_metres)s END
    )"""
# Two with a label are compared only if their number or their name can join them
_TOUCH_LINK = f"""(
        other.grade = part.grade AND (
            COALESCE(other.name_key, other.ref_key) IS NULL
            OR COALESCE(part.name_key, part.ref_key) IS NULL
            OR {area_map.same_number_sql("part", "other")}
        )
        OR {area_map.same_name_sql("part", "other")}
    )
    -- Degrees of longitude shortened to those of latitude: as good over 5 m, and far cheaper than geography
    AND ST_DWithin(
        ST_Scale(part.geom, cos(radians(ST_Y(ST_StartPoint(part.geom)))), 1),
        ST_Scale(other.geom, cos(radians(ST_Y(ST_StartPoint(part.geom)))), 1),
        %(touch)s / 111200.0
    )"""


def _box(row, metres):
    """Whether the way ``row`` is in the box around "part"; a degree box only narrows the search through the index."""
    return f"""{row}.geom && ST_Expand(
        part.geom,
        %({metres})s / (100000 * GREATEST(cos(radians(ST_Y(ST_StartPoint(part.geom)))), 0.1)),
        %({metres})s / 100000.0
    )"""


# The osm_piste rows that can touch "part" at all, before _TOUCH_LINK
_TOUCH_CANDIDATES = f"""{_box("piste", "touch")}
    AND {area_map.MAP_PISTES}
    AND (
        {area_map.grade_sql("piste")} = part.grade
        OR {area_map.key_sql("piste.name")} = part.name_key
    )
    AND {_LIVING.format("piste")}"""


# The walk over the parts of the given living pistes: (a, b, state, by number) says that b is reached from a, and
# whether only a number joins them, which area_map.join_pistes decides. The state tells whether b has a label and how
# the walk goes on from it:
#   open    labelled: to the parts by label and by number, and to unlabelled ways that touch it ("inner")
#   given   unlabelled and one of the given ways: to its group (given) and the labelled ways that touch it (open)
#   inner   unlabelled: to its group (inner) and the labelled ways that touch it ("closed")
#   closed  labelled: no further. It only decides whether the group is part of one piste
# LATERAL with OFFSET 0 keeps the planner on the indexes: it would otherwise join all pistes by name. The inner one of
# the neighbours does the cheap filters first, so that text is compared for few rows.
PARTS_SQL = f"""
    WITH RECURSIVE link(a, b, state, by_number) AS (
        SELECT id, id, CASE WHEN COALESCE(name_key, ref_key) IS NULL THEN 'given' ELSE 'open' END, false
        FROM (SELECT id, {area_map.piste_keys_sql("osm_piste")} FROM osm_piste WHERE id = ANY(%(ids)s)) given
      UNION
        SELECT part.id, near.id, CASE
                WHEN near.bare THEN CASE link.state WHEN 'open' THEN 'inner' ELSE link.state END
                WHEN link.state = 'inner' THEN 'closed'
                ELSE 'open'
            END, near.by_number
        -- Each way once per step: it is reached from many others
        FROM (SELECT DISTINCT b, state FROM link WHERE state <> 'closed') link
        CROSS JOIN LATERAL (
            SELECT id, geom, ref, {area_map.piste_keys_sql("piste")},
                {area_map.MAP_PISTES} AND {_LIVING.format("piste")} AS touches
            FROM osm_piste piste
            WHERE id = link.b AND {_TYPES.format("piste")} OFFSET 0
        ) part
        CROSS JOIN LATERAL (
            SELECT other.id, false AS bare, false AS by_number FROM (
                SELECT id, geom, {area_map.piste_keys_sql("candidate")} FROM osm_piste candidate
                WHERE {_LABELLED.format("part")}
                    AND {_box("candidate", "metres")}
                    AND {_TYPES.format("candidate")}
                    AND {area_map.grade_sql("candidate")} = part.grade
                    AND {_LIVING.format("candidate")}
                OFFSET 0
            ) other
            WHERE {_LABEL_LINK}
          UNION ALL
            SELECT other.id, COALESCE(other.name_key, other.ref_key) IS NULL,
                COALESCE({area_map.same_number_sql("part", "other")}, false)
            FROM (
                SELECT id, geom, ref, {area_map.piste_keys_sql("piste")}
                FROM osm_piste piste
                WHERE part.touches AND piste.id <> part.id
                    AND {_TOUCH_CANDIDATES}
                OFFSET 0
            ) other
            WHERE {_TOUCH_LINK}
            OFFSET 0
        ) near
    )
    SELECT a, b, state, by_number, {area_map.key_sql("way.ref")} FROM link JOIN osm_piste way ON way.id = link.b
"""

# The gone ones of the given ways, each with the ways it joins by label (NULL: none): living ones and the given gone ones
GONE_SQL = f"""
    WITH part AS MATERIALIZED (
        SELECT id, geom, piste_type, {area_map.piste_keys_sql("piste")}
        FROM osm_piste piste
        WHERE id = ANY(%(ids)s) AND verified_on < %(cutoff)s::timestamptz
    )
    SELECT part.id, near.id
    FROM part
    LEFT JOIN LATERAL (
        SELECT other.id FROM (
            SELECT id, geom, {area_map.piste_keys_sql("candidate")} FROM osm_piste candidate
            WHERE {_TYPES.format("part")} AND {_LABELLED.format("part")}
                AND {_box("candidate", "metres")}
                AND {_TYPES.format("candidate")}
                AND {area_map.grade_sql("candidate")} = part.grade
                AND ({_LIVING.format("candidate")} OR candidate.id = ANY(%(ids)s))
            OFFSET 0
        ) other
        WHERE other.id <> part.id AND {_LABEL_LINK}
    ) near ON TRUE
"""

# For the build: all living ways, and the pairs of them that the walk would follow, each found from its lower id
_PART_SQL = f"""
    SELECT id, geom, ref, {area_map.piste_keys_sql("piste")}
    FROM osm_piste piste
    WHERE {_TYPES.format("piste")} AND {_LIVING.format("piste")}
"""
_ALL_SQL = f"SELECT id, COALESCE(name_key, ref_key) IS NULL, ref_key FROM ({_PART_SQL}) way"
_LABEL_PAIRS_SQL = f"""
    SELECT part.id, near.id
    FROM ({_PART_SQL}) part
    CROSS JOIN LATERAL (
        SELECT other.id FROM (
            SELECT id, geom, {area_map.piste_keys_sql("candidate")} FROM osm_piste candidate
            WHERE {_box("candidate", "metres")}
                AND candidate.id > part.id
                AND {_TYPES.format("candidate")}
                AND {area_map.grade_sql("candidate")} = part.grade
                AND {_LIVING.format("candidate")}
            OFFSET 0
        ) other
        WHERE {_LABEL_LINK}
    ) near
    WHERE {_LABELLED.format("part")}
"""
_TOUCH_PAIRS_SQL = f"""
    SELECT part.id, near.id, near.by_number
    FROM ({_PART_SQL} AND {area_map.MAP_PISTES}) part
    CROSS JOIN LATERAL (
        SELECT other.id, COALESCE({area_map.same_number_sql("part", "other")}, false) AS by_number
        FROM (
            SELECT id, geom, ref, {area_map.piste_keys_sql("piste")}
            FROM osm_piste piste
            WHERE piste.id > part.id AND {_TOUCH_CANDIDATES}
            OFFSET 0
        ) other
        WHERE {_TOUCH_LINK}
        OFFSET 0
    ) near
"""

# What area_map.split_unnamed needs of the given ways, as area_map.WayLine. "flat" has degrees of longitude shortened to
# those of latitude, so that directions and the point DIRECTION_M along are those on the ground
_LINES_SQL = f"""
    SELECT id, grade, COALESCE(length, 0), ST_IsClosed(geom),
        ST_X(ST_StartPoint(geom)), ST_Y(ST_StartPoint(geom)), ST_X(ST_EndPoint(geom)), ST_Y(ST_EndPoint(geom)),
        ST_X(ST_LineInterpolatePoint(flat, part)) - ST_X(ST_StartPoint(flat)),
        ST_Y(ST_LineInterpolatePoint(flat, part)) - ST_Y(ST_StartPoint(flat)),
        ST_X(ST_EndPoint(flat)) - ST_X(ST_LineInterpolatePoint(flat, 1 - part)),
        ST_Y(ST_EndPoint(flat)) - ST_Y(ST_LineInterpolatePoint(flat, 1 - part))
    FROM (
        SELECT id, grade, length, geom, flat,
            LEAST(1, %(direction)s / 111200.0 / NULLIF(ST_Length(flat), 0)) AS part
        FROM (
            SELECT id, {area_map.grade_sql("piste")} AS grade, length, geom,
                ST_Scale(geom, cos(radians(ST_Y(ST_StartPoint(geom)))), 1) AS flat
            FROM osm_piste piste
            WHERE id = ANY(%(ids)s)
        ) way
    ) way
"""


# Two ways without a label on the same ground, of which one was gone before the other was drawn: (way, other, how many
# metres of the way lie on the other), in both directions
# ST_CoveredBy first: PostGIS with GEOS 3.9.0 finds no intersection at all of a line that lies wholly in the strip
_REDRAWN_SQL = f"""
    SELECT id, other_id, metres::int FROM (
        SELECT part.id, other.id AS other_id, part.length * CASE WHEN ST_CoveredBy(part.flat, strip.geom) THEN 1
            ELSE ST_Length(ST_Intersection(part.flat, strip.geom)) / NULLIF(ST_Length(part.flat), 0) END AS metres
        FROM (
            SELECT *, ST_Scale(geom, cos(radians(ST_Y(ST_StartPoint(geom)))), 1) AS flat
            FROM osm_piste piste WHERE BARE_PISTE ONLY OFFSET 0
        ) part
        CROSS JOIN LATERAL (
            SELECT id, geom FROM osm_piste candidate
            WHERE {_box("candidate", "near")} AND BARE_CANDIDATE AND (
                part.verified_on < %(cutoff)s::timestamptz AND candidate.created_on > part.verified_on + %(spread)s
                OR candidate.verified_on < %(cutoff)s::timestamptz
                AND part.created_on > candidate.verified_on + %(spread)s
            )
            OFFSET 0
        ) other
        CROSS JOIN LATERAL (
            SELECT ST_Buffer(
                ST_Scale(other.geom, cos(radians(ST_Y(ST_StartPoint(part.geom)))), 1), %(near)s / 111200.0
            ) AS geom OFFSET 0
        ) strip
    ) pair
    WHERE metres > 50
"""


def _bare(row):
    """Whether the way ``row`` has neither name nor number and counts, as ``area_map.PISTE_MEMBERS_SQL`` says."""
    label = f"COALESCE({area_map.key_sql(row + '.name')}, {area_map.key_sql(row + '.ref')}) IS NULL"
    return (
        f"{label} AND {row}.piste_type = 'downhill' AND {row}.length > 100"
        f" AND {row}.piste_difficulty IS DISTINCT FROM 'freeride'"
        f" AND {row}.piste_grooming IS DISTINCT FROM 'backcountry'"
    )


def _redrawn(cutoff, ids=None):
    if not cutoff:
        return []
    sql = _REDRAWN_SQL.replace("BARE_PISTE", _bare("piste")).replace("BARE_CANDIDATE", _bare("candidate"))
    sql = sql.replace("ONLY", "" if ids is None else "AND id = ANY(%(ids)s)")
    return _rows(sql, {"cutoff": cutoff, "spread": history.SPREAD, "near": REDRAWN_M, "ids": ids})


def redrawn(ways, cutoff):
    """{way: [(other way, metres of the way on it)]} of those of ``ways`` that share ground with a way without a label
    that was gone before they were drawn, or drawn after they were gone."""
    ways = list(ways)
    if not cutoff or not ways:
        return {}
    found = kept()
    if found is not None:
        return {way: found[4][way] for way in ways if way in found[4]}
    return _by_way(_redrawn(cutoff, ways))


def _by_way(rows):
    found = {}
    for way, other, metres in rows:
        found.setdefault(way, []).append((other, metres))
    return found


def _params(cutoff, ids=None):
    params = {"metres": area_map.SAME_PISTE_M, "ref_metres": area_map.SAME_REF_M, "touch": area_map.TOUCH_M}
    return {**params, "cutoff": cutoff, "ids": ids}


def _rows(sql, params):
    with transaction.atomic(), connection.cursor() as cursor:
        # The estimated cost grows with the table, so Postgres would compile the query, which takes longer than it
        cursor.execute("SET LOCAL jit = off")
        cursor.execute(sql, params)
        return cursor.fetchall()


def _way_lines(rows):
    return [
        area_map.WayLine(way, grade, length, closed, (x, y), (u, v), (a or 0, b or 0), (c or 0, d or 0))
        for way, grade, length, closed, x, y, u, v, a, b, c, d in rows
    ]


def _walk(ids, cutoff):
    """{way: piste} of the given living ways and all other ways of their pistes, in one query.

    It can also hold whole pistes next to these, which it had to look at to decide.
    """
    rows = _rows(PARTS_SQL, _params(cutoff, list(ids)))
    unlabelled = {b for _, b, state, *_ in rows if state in ("given", "inner")}
    label_links = {(b, b) for _, b, *_ in rows if b not in unlabelled}
    numbers = {b: number for _, b, *_, number in rows}
    touching, same_number = set(), set()
    for a, b, _, by_number, _ in rows:
        if by_number:
            same_number.add((a, b))
        elif a == b:
            continue
        elif a in unlabelled:
            touching.add((a, b))
        elif b in unlabelled:
            touching.add((b, a))
        else:
            label_links.add((a, b) if a < b else (b, a))
    pistes = area_map.join_pistes(label_links, unlabelled, touching, same_number, numbers)
    # A way that is only there to decide is no part of the result: its piste's other parts were not looked for
    reached = {b for _, b, state, *_ in rows if state != "closed"}
    pistes = {way: piste for way, piste in pistes.items() if way in reached}

    def lines(ways):
        return _way_lines(_rows(_LINES_SQL, {"ids": ways, "direction": area_map.DIRECTION_M}))

    return area_map.split_unnamed(pistes, unlabelled, lines)  # only now: each piste left holds all its ways


def _group(cutoff, only=None):
    """{way: piste} of all living ways, by the same rules and SQL conditions as the walk.

    With ``only``, as if the map held just these ways: how they were grouped before others came.
    """
    params = _params(cutoff)
    # A query named like the table stands in for it in all that follows
    stand_in = "WITH osm_piste AS (SELECT * FROM osm_piste WHERE id = ANY(%(only)s)) " if only is not None else ""
    params["only"] = list(only or ())

    def rows(sql):
        return _rows(stand_in + sql, params)

    ways = rows(_ALL_SQL)
    unlabelled = {way for way, bare, _ in ways if bare}
    numbers = {way: number for way, _, number in ways}
    label_links = [(way, way) for way, bare, _ in ways if not bare]
    label_links += rows(_LABEL_PAIRS_SQL)
    touching, same_number = [], []
    for a, b, by_number in rows(_TOUCH_PAIRS_SQL):
        if a in unlabelled or b in unlabelled:  # of one grade: only two names are compared across grades
            touching.append((a, b) if a in unlabelled else (b, a))
        elif by_number:
            same_number.append((a, b))
        else:
            label_links.append((a, b))  # one name in two grades
    pistes = area_map.join_pistes(label_links, unlabelled, touching, same_number, numbers)

    def lines(found):
        params.update(ids=found, direction=area_map.DIRECTION_M)
        return _way_lines(rows(_LINES_SQL))

    return area_map.split_unnamed(pistes, unlabelled, lines)


def _members(piste_of):
    members = {}
    for way, piste in piste_of.items():
        members.setdefault(piste, []).append(way)
    return members


def build():
    """Group all living ways and keep the pistes of several ways."""
    # Before the reads: a map that changes meanwhile has another version, so this entry isn't used
    version = topology.map_version()
    rule = RULE
    pairs = array("q")
    for piste, ways in _members(_group(history.cutoff())).items():
        if len(ways) > 1:
            for way in ways:
                pairs.extend((way, piste))
    again = array("q")
    for row in _redrawn(history.cutoff()):
        again.extend(row)
    # No expiry: whatever changes pistes must call topology.bump_map(), also a data migration
    entry = {"version": version, "rule": rule}
    entry.update(ways=zlib.compress(pairs.tobytes()), redrawn=zlib.compress(again.tobytes()))
    cache.set(KEY, entry, None)


def kept():
    """(map version, rule, {way: piste}, {piste: ways}, ``redrawn``), the two in the middle of the pistes of several
    ways, or None without a usable entry."""
    global _held
    version = topology.map_version()
    if _held and _held[:2] == (version, RULE):
        return _held
    try:
        entry = cache.get(KEY)
        if not entry or entry["version"] != version or entry["rule"] != RULE:
            return None
        pairs = array("q", zlib.decompress(entry["ways"]))  # ValueError unless whole integers
        again = array("q", zlib.decompress(entry["redrawn"]))
        redrawn_of = _by_way(zip(again[::3], again[1::3], again[2::3], strict=True))
        piste_of = dict(zip(pairs[::2], pairs[1::2], strict=True))
    except Exception:  # whatever is wrong with a damaged entry, the walk answers instead
        logger.warning("The kept grouping of pistes can't be read", exc_info=True)
        return None
    _held = (version, RULE, piste_of, _members(piste_of), redrawn_of)
    return _held


def _queue():
    """Queue the build once. A build that works frees the lock; else it is free again after ``LOCK_SECONDS``."""
    if cache.get(LOCK_KEY) or not cache.add(LOCK_KEY, 1, LOCK_SECONDS):  # the read is far cheaper than the add
        return
    try:
        from .tasks import build_piste_groups_task

        # One try: by default a broker that is down holds the request up for some seconds
        options = {"max_retries": 0, "socket_connect_timeout": 2, "socket_timeout": 2}
        with build_piste_groups_task.app.connection_for_write(connect_timeout=2, transport_options=options) as broker:
            build_piste_groups_task.apply_async(connection=broker, retry=False)
    except Exception:  # without a broker the request is still answered; the lock keeps the next ones from waiting
        logger.warning("Could not queue the grouping of pistes", exc_info=True)


def _living_pistes(ids, cutoff):
    """{way: piste} of the given living ways and all other ways of their pistes."""
    if not ids:
        return {}
    found = kept()
    if found is None:
        _queue()
        return _walk(ids, cutoff)
    _, _, piste_of, members, _ = found
    pistes = {piste_of.get(way, way) for way in ids}
    return {way: piste for piste in pistes for way in members.get(piste, (piste,))}


def lookup(piste_ids, cutoff):
    """(the pistes as the map has them, the same with the gone ones of ``piste_ids``), both as ``whole_pistes``."""
    ids = set(piste_ids)
    if not ids:
        return {}, {}
    rows = _rows(GONE_SQL, _params(cutoff, list(ids))) if cutoff else []
    gone = {way for way, _ in rows}
    links = [(way, other) for way, other in rows if other is not None]
    living = (ids - gone) | {other for _, other in links if other not in gone}
    found = _living_pistes(living, cutoff)
    if not gone:
        return found, found
    pistes = area_map.join_parts([*found.items(), *((way, way) for way in gone), *links])
    wanted = {pistes[way] for way in ids if way in pistes}
    return found, {way: piste for way, piste in pistes.items() if piste in wanted}


def as_if_only(piste_ids, cutoff):
    """{way: piste} of the given living ways as ``_group`` would have them if the map held no others."""
    return _group(cutoff, only=piste_ids) if piste_ids else {}


def whole_pistes(piste_ids, cutoff=None):
    """{way: piste} for the given ways and all other ways of their pistes. The piste is the lowest way id.

    With ``cutoff`` (``history.cutoff()``), a gone way is a part only if it is one of ``piste_ids``, so give it those
    the user has ridden. They join parts by label, whatever the labels of the other given ways are.
    """
    return lookup(piste_ids, cutoff)[1]
