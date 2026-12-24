"""Which lifts and pistes are gone from OSM.

The import dates them only when it has read all ways of a complete file (``confirm_lifts_and_pistes``), so a row that
kept an older date was not in that file. Rows without a date are not yet confirmed and count as existing.
"""

from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from typing import NamedTuple

from django.core.cache import cache
from django.db import connection
from django.db.models import Count, Max, Q
from pyproj import Geod

from . import topology
from .models import Aerialway, LiftFilterConfig, Node, Station, WayNode

# The former import dated rows batch by batch, so those of one import are not all equal
SPREAD = timedelta(days=1)
# A gone lift or piste still existed on the days up to this long after it was last seen
EXISTS_AFTER_LAST_SEEN = timedelta(days=180)
# A lift replaces a gone one if both its ends are this near to the other's
SAME_END_M = 100

_GEOD = Geod(ellps="WGS84")

# The lifts with a station in the box, with the ends of their lines. The estimated cost grows with the tables, so
# Postgres would compile the query, which takes longer than it. Inside a transaction the setting lasts until it ends
_LIFTS_IN_BOX_SQL = """
SET LOCAL jit = off;
SELECT lift.id, lift.aerialway, lift.created_on, lift.verified_on, first.lon, first.lat, last.lon, last.lat
FROM {lift} AS lift
LEFT JOIN LATERAL (
    SELECT ST_X(node.geom) AS lon, ST_Y(node.geom) AS lat
    FROM {way_node} AS way_node JOIN {node} AS node ON node.id = way_node.node_id
    WHERE way_node.way_id = lift.way_id ORDER BY way_node.sequence, way_node.id LIMIT 1
) AS first ON TRUE
LEFT JOIN LATERAL (
    SELECT ST_X(node.geom) AS lon, ST_Y(node.geom) AS lat
    FROM {way_node} AS way_node JOIN {node} AS node ON node.id = way_node.node_id
    WHERE way_node.way_id = lift.way_id ORDER BY way_node.sequence DESC, way_node.id DESC LIMIT 1
) AS last ON TRUE
WHERE lift.id IN (
    SELECT link.aerialway_id
    FROM {link} AS link
    JOIN {station} AS station ON station.id = link.station_id
    JOIN {node} AS node ON node.id = station.node_id
    WHERE node.geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
)
"""


def compute_cutoff():
    """``cutoff()`` read from the database."""
    # The import never confirms lifts of an excluded type, so their dates say nothing
    lifts = Aerialway.objects.exclude(aerialway__in=LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES)
    newest = lifts.aggregate(newest=Max("verified_on"))["newest"]
    if newest is None:
        return None
    limit = newest - SPREAD
    # The former import could stop half way and leave most rows with an older date
    dated = lifts.aggregate(all=Count("verified_on"), recent=Count("pk", filter=Q(verified_on__gte=limit)))
    return limit if dated["recent"] * 2 >= dated["all"] else None


def cutoff():
    """Lifts and pistes last confirmed before this time are gone; None if none is."""
    key = f"osm_history_cutoff:{topology.version()}"
    return cache.get_or_set(key, lambda: (compute_cutoff(),))[0]


def gone_q(prefix=""):
    """Filter for the lifts or pistes that are gone; ``prefix`` leads to them, as in ``"aerialway__"``."""
    limit = cutoff()
    if limit is None:
        return Q(**{f"{prefix}pk__in": []})
    return Q(**{f"{prefix}verified_on__lt": limit})


def expired_before(day):
    """Gone lifts and pistes last seen before this time did not exist on ``day``, a local date."""
    return datetime.combine(day - EXISTS_AFTER_LAST_SEEN, time.min, tzinfo=timezone.utc)


def absent_lifts(day, box, limit=None):
    """
    The ids of the lifts in ``box``, as (west, south, east, north), that a ride on ``day`` can't have been on.

    A gone lift is absent long after it was last seen, or if it was drawn again as the same type. A lift of another
    type in its place is absent as long as the gone one existed. ``limit`` is ``cutoff()``, if already read.
    """
    limit = limit or cutoff()
    if limit is None:
        return frozenset()
    # Lifts of an excluded type are never ridden and never confirmed: their dates say nothing
    lifts = [lift for lift in _lifts_in(box) if lift.aerialway not in LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES]
    gone = [lift for lift in lifts if lift.verified_on and lift.verified_on < limit]
    living = [lift for lift in lifts if not (lift.verified_on and lift.verified_on < limit)]
    absent = {old.id for old in gone if old.verified_on < expired_before(day)}
    redrawn, replaced_by_other = set(), []
    nearby = _by_end(living)
    for old in gone:
        for new in _with_an_end_near(old, nearby):
            # Both in the map at the same time: they are two lifts. An import could store rows up to SPREAD after the
            # time it dated them with
            if new.created_on <= old.verified_on + SPREAD or not _same_ends(old, new):
                continue
            if new.aerialway == old.aerialway:
                redrawn.add(old.id)
            else:
                replaced_by_other.append((old.id, new.id))
    # The new lift was not there yet on the days of the old one
    absent_new = {new for old, new in replaced_by_other if old not in absent and old not in redrawn}
    return frozenset(absent | redrawn | absent_new)


class _Lift(NamedTuple):
    id: int
    aerialway: str
    created_on: datetime
    verified_on: datetime | None
    ends: tuple  # ((lon, lat), (lon, lat)) of the line, or () without one


def _lifts_in(box):
    """The lifts with a station in ``box``, in one query."""
    tables = {
        "lift": Aerialway,
        "link": Aerialway.station_nodes.through,
        "station": Station,
        "node": Node,
        "way_node": WayNode,
    }
    sql = _LIFTS_IN_BOX_SQL.format(**{key: model._meta.db_table for key, model in tables.items()})
    with connection.cursor() as cursor:
        cursor.execute(sql, box)
        cursor.nextset()  # past the result of SET
        return [_Lift(*row[:4], ((row[4], row[5]), (row[6], row[7])) if row[4] is not None else ()) for row in cursor]


def _cell(point):
    """The cell of a (lon, lat) point. Cells are wider than SAME_END_M, up to 84 degrees of latitude."""
    return int(point[0] // 0.01), int(point[1] // 0.01)


def _by_end(lifts):
    """{cell: the lifts with an end in it}, so that a box of any size is compared in little time."""
    cells = defaultdict(set)
    for lift in lifts:
        for end in lift.ends:
            cells[_cell(end)].add(lift)
    return cells


def _with_an_end_near(lift, cells):
    """The lifts of ``_by_end`` that may have an end within SAME_END_M of the first end of ``lift``."""
    if not lift.ends:
        return set()
    x, y = _cell(lift.ends[0])
    return set().union(*(cells.get((x + dx, y + dy), ()) for dx in (-1, 0, 1) for dy in (-1, 0, 1)))


def _same_ends(a, b):
    """Whether both ends of two lifts are within SAME_END_M of each other's, in either direction."""

    def near(p, q):
        return _GEOD.inv(*p, *q)[2] <= SAME_END_M

    if not a.ends or not b.ends:
        return False
    return any(near(a.ends[0], first) and near(a.ends[1], second) for first, second in (b.ends, b.ends[::-1]))
