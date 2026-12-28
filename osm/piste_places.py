"""What a piste without name and number is called after: the lift it starts from, leads to or passes.

It goes by all living ways of the whole piste, so the text is the same on every day and whichever part was ridden:
``from`` the lift whose top is at most END_M from the piste's start, else ``to`` the lift whose bottom is that near to
its end, else ``near`` the lift with a station at most NEAR_M from either. A start of a way is a start of the piste if
no other way of it ends there, and likewise an end. Of several lifts the nearest, of two as near that of the lowest id.
"""

import math
from collections import defaultdict
from types import SimpleNamespace
from typing import NamedTuple

from django.db import connection, transaction

from .area_map import NO_NAME, TOUCH_M
from .models import LiftFilterConfig

END_M = 150
NEAR_M = 500
EXCLUDED_LIFT_TYPES = LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES | {"magic_carpet", "rope_tow", "avalanche"}
_DEGREE_M = 111_200


class Place(NamedTuple):
    kind: str | None  # "from", "to" or "near"; None: no lift is near enough
    lift: str | None
    length: int | None  # metres of all living ways; None: only outlines of areas


_WAYS_SQL = """
    SELECT id, name, ref, verified_on, ST_IsClosed(geom), COALESCE(length, 0),
        ST_X(ST_StartPoint(geom)), ST_Y(ST_StartPoint(geom)), ST_X(ST_EndPoint(geom)), ST_Y(ST_EndPoint(geom))
    FROM osm_piste
    WHERE id = ANY(%(ids)s)
"""
# All stations of the lifts that have one in the box of NEAR_M around one of the points. "position" is how far along the
# way of the lift a station is. LATERAL with OFFSET 0 looks each point up in the index of the nodes
_LIFTS_SQL = """
    WITH near AS MATERIALIZED (
        SELECT DISTINCT lift.id, lift.name, lift.way_id
        FROM unnest(%(lons)s::float8[], %(lats)s::float8[], %(across)s::float8[]) AS point(lon, lat, across)
        CROSS JOIN LATERAL (
            SELECT id FROM osm_node
            WHERE geom && ST_MakeEnvelope(
                point.lon - point.across, point.lat - %(up)s, point.lon + point.across, point.lat + %(up)s, 4326
            )
            OFFSET 0
        ) node
        JOIN osm_station station ON station.node_id = node.id
        JOIN osm_aerialway_station_nodes link ON link.station_id = station.id
        JOIN osm_aerialway lift ON lift.id = link.aerialway_id
        WHERE NOT lift.aerialway = ANY(%(excluded)s) AND (lift.verified_on < %(cutoff)s::timestamptz) IS NOT TRUE
    )
    SELECT near.id, near.name, station.station, station.altitude, ST_X(node.geom), ST_Y(node.geom)
    FROM near
    LEFT JOIN LATERAL (
        SELECT ST_MakeLine(node.geom ORDER BY waynode.sequence, waynode.id) AS line
        FROM osm_waynode waynode JOIN osm_node node ON node.id = waynode.node_id
        WHERE waynode.way_id = near.way_id
    ) way ON TRUE
    JOIN osm_aerialway_station_nodes link ON link.aerialway_id = near.id
    JOIN osm_station station ON station.id = link.station_id
    JOIN osm_node node ON node.id = station.node_id
    ORDER BY near.id,
        CASE WHEN ST_NPoints(way.line) > 1 THEN ST_LineLocatePoint(way.line, node.geom) END, station.altitude, station.id
"""


class _Way(NamedTuple):
    closed: bool
    length: float
    start: tuple  # (longitude, latitude)
    end: tuple


class _Lift(NamedTuple):
    id: int
    name: str
    bottom: tuple | None  # None: not known, the lift has one station that doesn't say
    top: tuple | None
    ends: list


def _rows(sql, params):
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL jit = off")  # as in piste_groups
        cursor.execute(sql, params)
        return cursor.fetchall()


def _metres(a, b):
    """Approximate distance between two (lon, lat) points that are close to each other."""
    across = (a[0] - b[0] + 180) % 360 - 180
    return math.hypot(across * math.cos(math.radians(a[1])), a[1] - b[1]) * _DEGREE_M


def _unnamed_ways(pistes, cutoff):
    """{piste: [_Way]} of the living ways, of the pistes without a name and number on any way."""
    ids = [way for ways in pistes.values() for way in ways]
    if not ids:
        return {}
    rows = {row[0]: row[1:] for row in _rows(_WAYS_SQL, {"ids": ids})}
    found = {}
    for piste, ways in pistes.items():
        read = [rows[way] for way in sorted(ways) if way in rows]
        if any(value and value.strip(" ") for row in read for value in row[:2]):
            continue
        living = [
            _Way(closed, length, (x, y), (u, v))
            for _, _, seen, closed, length, x, y, u, v in read
            if x is not None and not (cutoff and seen and seen < cutoff)
        ]
        if living:
            found[piste] = living
    return found


def _lift(lift_id, name, stations):
    """``_Lift`` of the stations (station, altitude, lon, lat) in the order in which the lift passes them."""
    from activities.activity_parser import _leg_uphill  # it imports much of the app

    points = [(lon, lat) for _, _, lon, lat in stations]
    first, last = (
        SimpleNamespace(station=kind, altitude=altitude) for kind, altitude, *_ in (stations[0], stations[-1])
    )
    if len(stations) == 1:
        bottom = points[0] if first.station == "bottom" else None
        top = points[0] if first.station == "top" else None
    else:
        bottom, top = (points[0], points[-1]) if _leg_uphill(first, last) else (points[-1], points[0])
    return _Lift(lift_id, name, bottom, top, [points[0], points[-1]])


def _lifts(points, cutoff):
    """The lifts with a name and a station near one of the points."""
    up = NEAR_M / 111_000
    params = {
        "lons": [lon for lon, _ in points],
        "lats": [lat for _, lat in points],
        "across": [up / max(math.cos(math.radians(lat)), 0.1) for _, lat in points],
        "up": up,
        "excluded": list(EXCLUDED_LIFT_TYPES),
        "cutoff": cutoff,
    }
    stations, names = defaultdict(list), {}
    for lift_id, name, *station in _rows(_LIFTS_SQL, params):
        names[lift_id] = name
        stations[lift_id].append(station)
    return [
        _lift(lift_id, name, stations[lift_id])
        for lift_id, name in names.items()
        if name and name.strip(" ") and not name.startswith(NO_NAME)
    ]


def _ends(ways):
    """(the points where the piste starts, those where it ends)."""

    def free(point, way, others):
        return not any(other is not way and _metres(point, getattr(other, others)) <= TOUCH_M for other in ways)

    starts = [way.start for way in ways if free(way.start, way, "end")]
    ends = [way.end for way in ways if free(way.end, way, "start")]
    return starts, ends


def _nearest(points, lifts, stations, limit):
    """The name of the lift with a station of ``stations(lift)`` nearest to one of the points, within ``limit``."""
    best = min(
        (
            (metres, lift.id, lift.name)
            for lift in lifts
            for station in stations(lift)
            if station
            for point in points
            # Far cheaper than the distance, and most lifts are far from most pistes
            if abs(point[1] - station[1]) * _DEGREE_M <= limit and (metres := _metres(point, station)) <= limit
        ),
        default=None,
    )
    return best and best[2]


def _place(starts, ends, lifts):
    for kind, points, stations, limit in (
        ("from", starts, lambda lift: (lift.top,), END_M),
        ("to", ends, lambda lift: (lift.bottom,), END_M),
        ("near", [*starts, *ends], lambda lift: lift.ends, NEAR_M),
    ):
        name = _nearest(points, lifts, stations, limit)
        if name:
            return kind, name
    return None, None


def places(pistes, cutoff):
    """{piste: Place} of those of ``pistes``, {piste: its way ids}, that have no name and number.

    Give all ways of each piste. One that is wholly gone from OSM has no entry. ``cutoff`` is ``history.cutoff()``.
    At most two queries, none for empty ``pistes``.
    """
    ends, lengths = {}, {}
    for piste, ways in _unnamed_ways(pistes, cutoff).items():
        ends[piste] = _ends(ways)
        lengths[piste] = round(sum(way.length for way in ways if not way.closed)) or None
    points = list({point for starts, stops in ends.values() for point in (*starts, *stops)})
    lifts = _lifts(points, cutoff) if points else []
    return {piste: Place(*_place(*ends[piste], lifts), lengths[piste]) for piste in ends}


def of_ways(piste_of, keys, cutoff):
    """``places`` of the pistes ``keys`` of ``piste_of``, {way: piste} with all ways of each."""
    pistes = {key: [] for key in keys}
    for way, piste in piste_of.items():
        if piste in pistes:
            pistes[piste].append(way)
    return places(pistes, cutoff)


def fields(place):
    """The ``place`` and ``length`` of a piste as the API has them; ``place`` as ``Place`` or None."""
    if place is None:
        return {"place": None, "length": None}
    return {"place": place.kind and {"kind": place.kind, "lift": place.lift}, "length": place.length}
