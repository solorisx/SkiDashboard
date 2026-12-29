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
from .models import Aerialway, LiftFilterConfig, Node, Station, Way, WayNode

# The former import dated rows batch by batch, so those of one import are not all equal
SPREAD = timedelta(days=1)
# A gone lift or piste still existed on the days up to this long after it was last seen
EXISTS_AFTER_LAST_SEEN = timedelta(days=180)
# A lift replaces a gone one if both its ends are this near to the other's
SAME_END_M = 100

_GEOD = Geod(ellps="WGS84")

# Lifts with the first date of their way and the ends of their lines. The estimated cost grows with the tables, so
# Postgres would compile the query, which takes longer than it. Inside a transaction the setting lasts until it ends
_LIFTS_SQL = """
SET LOCAL jit = off;
SELECT lift.id, lift.aerialway, lift.created_on, lift.verified_on, way.created_on,
    first.lon, first.lat, last.lon, last.lat
FROM {lift} AS lift
LEFT JOIN {way} AS way ON way.id = lift.way_id
LEFT JOIN LATERAL (
    SELECT ST_X(node.geom) AS lon, ST_Y(node.geom) AS lat
    FROM (
        SELECT way_node.node_id FROM {way_node} AS way_node
        WHERE way_node.way_id = lift.way_id ORDER BY way_node.sequence, way_node.id LIMIT 1
    ) AS end_of_line JOIN {node} AS node ON node.id = end_of_line.node_id
) AS first ON TRUE
LEFT JOIN LATERAL (
    SELECT ST_X(node.geom) AS lon, ST_Y(node.geom) AS lat
    FROM (
        SELECT way_node.node_id FROM {way_node} AS way_node
        WHERE way_node.way_id = lift.way_id ORDER BY way_node.sequence DESC, way_node.id DESC LIMIT 1
    ) AS end_of_line JOIN {node} AS node ON node.id = end_of_line.node_id
) AS last ON TRUE
WHERE """

# Those with a station in the box. As an array, not IN: the ids are looked up first, and only their lifts are read.
# With IN, Postgres reads the ends of every lift on the map before it keeps those in the box
_IN_BOX_SQL = """lift.id = ANY(ARRAY(
    SELECT link.aerialway_id
    FROM {link} AS link
    JOIN {station} AS station ON station.id = link.station_id
    JOIN {node} AS node ON node.id = station.node_id
    WHERE node.geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
))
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


def is_newer(row, gone):
    """
    Whether a lift or piste was first stored after a gone one was last seen: the two were never in the map together.

    An import could store rows up to SPREAD after the time it dated them with.
    """
    return row.created_on > gone.verified_on + SPREAD


def took_place(lift, gone):
    """
    Whether a lift took the place of a gone one of the same ends: it is newer, or, if both are of one type, one of the
    two came back while the other was there.

    A lift that came back has a later ``created_on`` than its way, which keeps the date it was first stored. Its way
    says whether it is newer, so that it never counts as newer than a twin of its first import.

    Accepted: where a way was stored before it became a lift, or with three or more lifts in one place, rides can
    stay on a gone lift or join a twin's, as the stored dates don't tell these apart.
    """
    first = lift.way_created_on
    if not _came_back(lift):
        if is_newer(lift, gone):
            return True
    elif first > gone.verified_on + SPREAD:
        return True
    elif lift.aerialway == gone.aerialway and first + SPREAD < gone.created_on < lift.created_on - SPREAD:
        return True
    # The gone one had come back beside this one, which was drawn after it: rides of that time are on the gone one
    return (
        lift.aerialway == gone.aerialway
        and _came_back(gone)
        and first is not None
        and gone.way_created_on + SPREAD < first
        and lift.created_on + SPREAD < gone.created_on
    )


def _came_back(lift):
    return lift.way_created_on is not None and lift.way_created_on + SPREAD < lift.created_on


def came_back(osm_ids, limit):
    """
    The ids of the gone lifts that are on the map again, as the ways ``osm_ids``, after another took their place.

    For the import, before it dates the lifts of its file; ``limit`` is ``compute_cutoff()`` of the rows as they are.
    """
    osm_ids = set(osm_ids)
    gone = Aerialway.objects.filter(verified_on__lt=limit).values_list("pk", "aerialway", "way__osm_id")
    back = {pk: kind for pk, kind, osm_id in gone if osm_id in osm_ids}
    if not back:
        return []
    # Living and gone ones: the lift that took the place may be gone again by now
    lifts = _lifts_where("lift.aerialway = ANY(%s)", [sorted(set(back.values()))])
    nearby = _by_end(lifts)
    return [
        old.id
        for old in lifts
        if old.id in back
        and any(
            new.aerialway == old.aerialway and took_place(new, old) and _same_ends(old, new)
            for new in _with_an_end_near(old, nearby)
        )
    ]


def absent_lifts(day, box, limit=None):
    """
    The ids of the lifts in ``box``, as (west, south, east, north), that a ride on ``day`` can't have been on.

    A gone lift is absent long after it was last seen, or if another of the same type took its place. A newer
    lift of another type counts from the day it was first stored, the gone one only before it.
    ``limit`` is ``cutoff()``, if already read.
    """
    limit = limit or cutoff()
    if limit is None:
        return frozenset()
    # Lifts of an excluded type are never ridden and never confirmed: their dates say nothing
    lifts = [lift for lift in _lifts_in(box) if lift.aerialway not in LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES]
    gone = [lift for lift in lifts if lift.verified_on and lift.verified_on < limit]
    living = [lift for lift in lifts if not (lift.verified_on and lift.verified_on < limit)]
    absent = {old.id for old in gone if old.verified_on < expired_before(day)}
    replaced_by_other = []
    nearby = _by_end(living)
    for old in gone:
        for new in _with_an_end_near(old, nearby):
            if not took_place(new, old) or not _same_ends(old, new):
                continue
            stored = (new.way_created_on if _came_back(new) else new.created_on).astimezone(timezone.utc).date()
            if new.aerialway == old.aerialway or day >= stored:
                absent.add(old.id)
            else:
                replaced_by_other.append((old.id, new.id))
    # The new lift was not in the map yet: it waits for as long as the old one counts
    absent |= {new for old, new in replaced_by_other if old not in absent}
    return frozenset(absent)


def replacements(lift_ids, box):
    """
    {id of a gone lift in ``lift_ids``: id of the lift that was redrawn in its place}, among the lifts in ``box``.

    The living lift is of the same type, took its place and ends where the gone one did (see ``took_place``). Of several,
    the one with the gone one's name; without exactly one such, there is no replacement.
    """
    limit = cutoff()
    if limit is None or not lift_ids:
        return {}
    lifts = [lift for lift in _lifts_in(box) if lift.aerialway not in LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES]
    living = [lift for lift in lifts if not (lift.verified_on and lift.verified_on < limit)]
    nearby = _by_end(living)
    found = {}
    for old in lifts:
        if old.id not in lift_ids or not (old.verified_on and old.verified_on < limit):
            continue
        matches = [
            new.id
            for new in _with_an_end_near(old, nearby)
            if new.aerialway == old.aerialway and took_place(new, old) and _same_ends(old, new)
        ]
        if len(matches) > 1:
            names = dict(Aerialway.objects.filter(pk__in=[old.id, *matches]).values_list("pk", "name"))
            matches = [pk for pk in matches if names[old.id] and names[pk] == names[old.id]]
        if len(matches) == 1:
            found[old.id] = matches[0]
    return found


def drawn_again(gone_ids, new_ids):
    """{id of a gone lift: id of a new one of the same type and ends}, each lift in one pair at most."""
    lifts = {lift.id: lift for lift in _lifts_where("lift.id = ANY(%s)", [[*gone_ids, *new_ids]])}
    nearby = _by_end(lifts[pk] for pk in new_ids if pk in lifts)
    pairs, taken = {}, set()
    for old in (lifts[pk] for pk in sorted(gone_ids) if pk in lifts):
        for new in sorted(_with_an_end_near(old, nearby), key=lambda lift: lift.id):
            if new.id not in taken and new.aerialway == old.aerialway and _same_ends(old, new):
                pairs[old.id] = new.id
                taken.add(new.id)
                break
    return pairs


class _Lift(NamedTuple):
    id: int
    aerialway: str
    created_on: datetime
    verified_on: datetime | None
    way_created_on: datetime | None
    ends: tuple  # ((lon, lat), (lon, lat)) of the line, or () without one


def _lifts_in(box):
    """The lifts with a station in ``box``, in one query."""
    return _lifts_where(_IN_BOX_SQL, box)


def _lifts_where(where, params):
    tables = {
        "lift": Aerialway,
        "way": Way,
        "link": Aerialway.station_nodes.through,
        "station": Station,
        "node": Node,
        "way_node": WayNode,
    }
    sql = (_LIFTS_SQL + where).format(**{key: model._meta.db_table for key, model in tables.items()})
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        cursor.nextset()  # past the result of SET
        return [_Lift(*row[:5], ((row[5], row[6]), (row[7], row[8])) if row[5] is not None else ()) for row in cursor]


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
