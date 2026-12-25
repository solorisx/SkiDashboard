"""What was ridden on a ski day, and what was new on it. A day is one activity.

Every function that reads rides takes the user's ``api.base.Scope``, so all of them come from ``scope.mine()``.
"""

import math
from collections import defaultdict
from typing import NamedTuple

from django.contrib.gis.geos import LineString
from django.db import connection, transaction
from django.db.models import Q

from activities.models import Activity, LiftRide, PisteRide, RideCorrection
from activities.utils.seasons import get_season_bounds, local_date
from osm import area_map, history
from osm.models import LiftFilterConfig, Piste, WayNode

MIN_COUNTED_PISTE_M = 100  # as in osm.area_map.PISTE_MEMBERS_SQL
NEAR_LIFT_M = 75
SHORT_UNLABELLED_M = 250  # a shorter piece without a name and number is short
SHORT_CONNECTION_M = 100  # so is a shorter connection, with them or without
GAP_M = 500  # a longer step between two points is a gap in the recording, not a way
METRES_PER_DEGREE = 111_200

# The walk over the parts of the given pistes, by the rules at area_map.SAME_PISTE_M, TOUCH_M and NUMBER_PATTERN:
# (a, b, state, by number) says that b is reached from a, and whether only a number joins them, which
# area_map.join_pistes decides. The state tells whether b has a label and how the walk goes on from it:
#   open    labelled: to the parts by label and by number, and to unlabelled ways that touch it ("inner")
#   given   unlabelled and one of the given ways: to its group (given) and the labelled ways that touch it (open)
#   inner   unlabelled: to its group (inner) and the labelled ways that touch it ("closed")
#   closed  labelled: no further. It only decides whether the group is part of one piste
# The degree boxes only narrow the search through the spatial index; geography measures. LATERAL with OFFSET 0 keeps
# the planner on the indexes: it would otherwise join all pistes by name. The inner one of the neighbours does the cheap
# filters first, so that text is compared for few rows. With a cutoff, a way that is gone from OSM is a neighbour by
# label only if it is one of the given pistes, and no way joins it by touching, as on the area's map.
_LIVING = "({0}.verified_on < %(cutoff)s::timestamptz) IS NOT TRUE"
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
            WHERE id = link.b AND piste_type IN ('downhill', 'connection') OFFSET 0
        ) part
        CROSS JOIN LATERAL (
            SELECT other.id, false AS bare, false AS by_number FROM (
                SELECT id, geom, {area_map.piste_keys_sql("candidate")} FROM osm_piste candidate
                WHERE COALESCE(part.name_key, part.ref_key) IS NOT NULL
                    AND candidate.geom && ST_Expand(
                        part.geom,
                        %(metres)s / (100000 * GREATEST(cos(radians(ST_Y(ST_StartPoint(part.geom)))), 0.1)),
                        %(metres)s / 100000.0
                    )
                    AND candidate.piste_type IN ('downhill', 'connection')
                    AND {area_map.grade_sql("candidate")} = part.grade
                    AND ({_LIVING.format("candidate")} OR candidate.id = ANY(%(ids)s))
                OFFSET 0
            ) other
            WHERE (
                    COALESCE(other.name_key, other.ref_key) = COALESCE(part.name_key, part.ref_key)
                    OR (other.ref_key = part.ref_key AND (other.name_key IS NULL) <> (part.name_key IS NULL))
                )
                AND ST_DWithin(
                    part.geom::geography,
                    other.geom::geography,
                    CASE WHEN COALESCE(other.name_key, other.ref_key) = COALESCE(part.name_key, part.ref_key)
                        THEN %(metres)s ELSE %(ref_metres)s END
                )
          UNION ALL
            SELECT other.id, COALESCE(other.name_key, other.ref_key) IS NULL,
                COALESCE({area_map.same_number_sql("part", "other")}, false)
            FROM (
                SELECT id, geom, ref, {area_map.piste_keys_sql("piste")}
                FROM osm_piste piste
                WHERE part.touches AND piste.id <> part.id
                    AND piste.geom && ST_Expand(
                        part.geom,
                        %(touch)s / (100000 * GREATEST(cos(radians(ST_Y(ST_StartPoint(part.geom)))), 0.1)),
                        %(touch)s / 100000.0
                    )
                    AND {area_map.MAP_PISTES}
                    AND (
                        {area_map.grade_sql("piste")} = part.grade
                        OR {area_map.key_sql("piste.name")} = part.name_key
                    )
                    AND {_LIVING.format("piste")}
                OFFSET 0
            ) other
            -- Two with a label are compared only if their number or their name can join them
            WHERE (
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
                )
            OFFSET 0
        ) near
    )
    SELECT a, b, state, by_number, {area_map.key_sql("way.ref")} FROM link JOIN osm_piste way ON way.id = link.b
"""


def cutoff_of(scope):
    """``osm.history.cutoff()``, read once per request."""
    if not hasattr(scope, "_cutoff"):
        scope._cutoff = history.cutoff()
    return scope._cutoff


def _first_rides(rides, field, line_ids, bounds=None):
    """Ids of the user's first ride on each line: by start of the day, never by import order."""
    if bounds:
        rides = rides.filter(lap__activity__start_time__range=bounds)
    order = (field, "lap__activity__start_time", "lap__activity_id", "timestamp", "id")
    return set(rides.filter(**{f"{field}__in": line_ids}).order_by(*order).distinct(field).values_list("id", flat=True))


def _counted(ride):
    """Whether a piste ride counts, by the rule of ``osm.area_map.PISTE_MEMBERS_SQL``."""
    return (
        ride["piste__piste_type"] == "downhill"
        and (ride["piste__length"] or 0) > MIN_COUNTED_PISTE_M
        and ride["piste__piste_difficulty"] != "freeride"
        and ride["piste__piste_grooming"] != "backcountry"
    )


def _whole_pistes(piste_ids, cutoff=None):
    """{part id: piste key} for the given pistes and all other OSM parts of them, in one query.

    Parts are chained: one within reach of two others joins them into one piste. The key is the lowest part id.
    Ways without a name and number follow ``area_map.TOUCH_M``, so give those too.
    With ``cutoff``, a gone way is a part only if it is one of ``piste_ids``, so give it those the user has ridden.
    """
    if not piste_ids:
        return {}
    params = {"ids": list(piste_ids), "metres": area_map.SAME_PISTE_M, "ref_metres": area_map.SAME_REF_M}
    params["touch"], params["cutoff"] = area_map.TOUCH_M, cutoff
    with transaction.atomic(), connection.cursor() as cursor:
        # The estimated cost grows with the table, so Postgres would compile the query, which takes longer than it
        cursor.execute("SET LOCAL jit = off")
        cursor.execute(PARTS_SQL, params)
        rows = cursor.fetchall()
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
    return {way: piste for way, piste in pistes.items() if way in reached}


def _text(value):
    """A stored name or ref, None if it is empty or only spaces."""
    return value if value and value.strip(" ") else None


def _counted_q(prefix=""):
    """The ways that count, by the rule of ``osm.area_map.PISTE_MEMBERS_SQL``."""
    return (
        Q(**{f"{prefix}piste_type": "downhill", f"{prefix}length__gt": MIN_COUNTED_PISTE_M})
        & ~Q(**{f"{prefix}piste_difficulty": "freeride"})
        & ~Q(**{f"{prefix}piste_grooming": "backcountry"})
    )


class PisteProgress(NamedTuple):
    share: float  # of the length of the piste's counted ways
    started: int  # activity of the first ride
    ridden: int | None  # activity on which the share passed half
    ride: int | None  # the ride that did it
    ways: frozenset  # all counted ways of the piste, ridden or not


def piste_progress(rides, pistes=None, cutoff=None):
    """{piste key: PisteProgress} of the whole pistes with a counted ride.

    A piste is ridden once more than half of the length of its counted ways was, over all the given rides. Without
    ``pistes`` ({way id: piste key}, with all parts), they are those of the ridden ways. With ``cutoff``, a way that
    is gone from OSM counts only if one of the rides was on it.
    """
    rides = rides.filter(_counted_q("piste__"))
    if pistes is not None:
        rides = rides.filter(piste__in=list(pistes))
    # The first ride on each way, by start of the day, never by import order
    order = ("lap__activity__start_time", "lap__activity_id", "timestamp", "id")
    fields = ("piste", "piste__length", *order)
    first = list(rides.order_by("piste", *order).distinct("piste").values_list(*fields))
    if pistes is None:
        pistes = _whole_pistes([row[0] for row in first], cutoff)
        for row in first:
            pistes.setdefault(row[0], row[0])  # not of a type that has parts
    length, ways = defaultdict(float), defaultdict(set)
    parts = Piste.objects.filter(_counted_q(), pk__in=list(pistes))
    if cutoff:
        parts = parts.exclude(Q(verified_on__lt=cutoff) & ~Q(pk__in=[row[0] for row in first]))
    for way, metres in parts.values_list("pk", "length"):
        length[pistes[way]] += metres
        ways[pistes[way]].add(way)
    done, started, passed = defaultdict(float), {}, {}
    for way, metres, _, activity, _, ride, *_ in sorted(first, key=lambda row: row[2:6]):
        key = pistes[way]
        started.setdefault(key, activity)
        done[key] += metres
        if key not in passed and done[key] > length[key] / 2:
            passed[key] = (activity, ride)
    return {
        key: PisteProgress(done[key] / length[key], activity, *passed.get(key, (None, None)), frozenset(ways[key]))
        for key, activity in started.items()
    }


def _first_piste_rides(rides, pistes, bounds=None, cutoff=None):
    """Ids of the rides with which the user's share of a whole piste passed half."""
    if bounds:
        rides = rides.filter(lap__activity__start_time__range=bounds)
    return {progress.ride for progress in piste_progress(rides, pistes, cutoff).values()} - {None}


def _label_keys(ride, fields=("piste__name", "piste__ref")):
    """The texts by which a way can be a part of another's piste, about as ``area_map.piste_keys_sql`` compares them."""
    keys = {(_text(ride[field]) or "").replace(" ", "").lower() for field in fields}
    return keys - {""}


def _day_piste_rides(mine, activity_ids, cutoff):
    """(the piste rides of the activities, the ids of the ways to find their whole pistes from).

    ``mine`` are the piste rides of the activities' user.
    """
    wanted = Q(lap__activity__in=activity_ids)
    if cutoff:
        # In the same query: the user's rides on gone ways, which count as parts although the database lost them
        wanted |= Q(piste__verified_on__lt=cutoff)
    rows = list(
        mine.filter(wanted)
        .order_by("lap__lap_index", "timestamp", "id")
        .values(
            "id", "lap_id", "lap__activity_id", "piste_id", "piste__name", "piste__ref", "piste__piste_difficulty",
            "piste__piste_type", "piste__piste_grooming", "piste__length", "piste__verified_on",
        )  # fmt: skip
    )
    if not cutoff:
        return rows, {ride["piste_id"] for ride in rows}
    ids = set(activity_ids)
    found = [ride for ride in rows if ride["lap__activity_id"] in ids]
    keys = set().union(*(_label_keys(ride) for ride in found))
    ways = {ride["piste_id"] for ride in found}
    # And only the gone ones that can be a part of one of these pistes, so that the search stays small
    ways |= {
        ride["piste_id"]
        for ride in rows
        if ride["piste__verified_on"] and ride["piste__verified_on"] < cutoff and _label_keys(ride) & keys
    }
    return found, ways


def _label(name, ref):
    """(name, ref), each None if empty or only spaces."""
    return _text(name), _text(ref)


def _borrowed_labels(rides, pistes):
    """{piste key: (name, ref)} for the pistes of which a lap has no ridden way with a label, but another way has one.

    That of the longest such way, of two as long that of the lowest id. One query at most.
    """
    labelled = {(ride["lap_id"], pistes[ride["piste_id"]]): False for ride in rides}
    unlabelled = set()
    for ride in rides:
        if any(_label(ride["piste__name"], ride["piste__ref"])):
            labelled[ride["lap_id"], pistes[ride["piste_id"]]] = True
        else:
            unlabelled.add(ride["piste_id"])
    wanted = {key for (_, key), found in labelled.items() if not found}
    # Without another way than the ridden ones without a label there is nothing to look up
    others = [way for way, key in pistes.items() if key in wanted and way not in unlabelled]
    found = {}
    if others:
        rows = Piste.objects.filter(pk__in=others).order_by("-length", "pk").values_list("pk", "name", "ref")
        for way, name, ref in rows:
            if any(_label(name, ref)):
                found.setdefault(pistes[way], _label(name, ref))
    return found


def _is_short(labelled, rides, changed):
    """Whether what a lap rode of one piste is only a short piece of it. Never one with a ride changed by hand."""
    lengths = {ride["piste_id"]: ride["piste__length"] for ride in rides}
    if None in lengths.values() or any(ride["id"] in changed for ride in rides):
        return False
    total = sum(lengths.values())
    if not labelled and total < SHORT_UNLABELLED_M:
        return True
    return total < SHORT_CONNECTION_M and all(ride["piste__piste_type"] == "connection" for ride in rides)


def _list_pistes(items):
    """Sets ``listed`` on the (item, is short) of one lap: a short one is left out beside one that is not."""
    all_short = all(short for _, short in items)
    for item, short in items:
        item["listed"] = all_short or not short
    return [item for item, _ in items]


def _piste_items(rides, pistes, borrowed, ever, season, changed):
    """One item per whole piste of a lap. ``borrowed`` are the labels of ``_borrowed_labels``."""
    items = []
    groups = defaultdict(list)
    for ride in rides:
        groups[pistes[ride["piste_id"]]].append(ride)
    for key, parts in groups.items():
        # A piste can have two names: that of the longest part ridden in the run, of two as long that of the lowest way
        longest = sorted(parts, key=lambda ride: (-(ride["piste__length"] or 0), ride["piste_id"]))
        name = next(filter(None, (_text(ride["piste__name"]) for ride in longest)), None)
        ref = next(filter(None, (_text(ride["piste__ref"]) for ride in longest)), None)
        if not (name or ref):
            name, ref = borrowed.get(key, (None, None))
        # Without either there is nothing to tell about it: it is never new, though it counts in the totals, and only
        # its counted ways are shown
        labelled = bool(name or ref)
        short = _is_short(labelled, parts, changed)  # by all the ways ridden, also those that are not shown
        if not labelled:
            parts = [ride for ride in parts if _counted(ride)]
            if not parts:
                continue
        item = {
            "piste_ids": sorted({ride["piste_id"] for ride in parts}),
            "ride_ids": [ride["id"] for ride in parts],
            "name": name,
            "ref": ref,
            "difficulty": area_map.shown_grade(
                [(ride["piste__length"], ride["piste__piste_difficulty"]) for ride in parts]
            ),
            # The ride with which the whole piste was ridden is one of this item's
            "is_new_ever": labelled and any(ride["id"] in ever for ride in parts),
            "is_new_season": labelled and any(ride["id"] in season for ride in parts),
        }
        items.append((item, short))
    return _list_pistes(items)


def day_rides(scope, user, activity_ids, bounds=None):
    """{activity id: {lap id: {"lifts": [...], "pistes": [...]}}} of the rides in the given activities.

    The number of queries does not depend on the number of days or rides. Without ``bounds`` (the season),
    nothing is new this season.
    """
    lift_rides = list(
        scope.mine(LiftRide)
        .filter(lap__activity__in=activity_ids)
        .order_by("lap__lap_index", "timestamp", "id")
        .values(
            "id", "lap_id", "lap__activity_id", "aerialway_id", "aerialway__name", "aerialway__aerialway", "timestamp",
            "uphill",
        )  # fmt: skip
    )
    cutoff = cutoff_of(scope)
    piste_rides, ways = _day_piste_rides(scope.mine(PisteRide), activity_ids, cutoff)
    lift_ids = {ride["aerialway_id"] for ride in lift_rides}
    pistes = _whole_pistes(ways, cutoff)
    for ride in piste_rides:
        pistes.setdefault(ride["piste_id"], ride["piste_id"])  # not of a type that has parts
    lifts_ever = _first_rides(scope.mine(LiftRide), "aerialway", lift_ids)
    pistes_ever = _first_piste_rides(scope.mine(PisteRide), pistes, cutoff=cutoff)
    lifts_season = _first_rides(scope.mine(LiftRide), "aerialway", lift_ids, bounds) if bounds else set()
    pistes_season = _first_piste_rides(scope.mine(PisteRide), pistes, bounds, cutoff) if bounds else set()

    excluded = LiftFilterConfig.get_excluded_lift_types(user)
    days = defaultdict(lambda: defaultdict(lambda: {"lifts": [], "pistes": []}))
    for ride in lift_rides:
        name = ride["aerialway__name"]
        counts = ride["aerialway__aerialway"] not in excluded
        days[ride["lap__activity_id"]][ride["lap_id"]]["lifts"].append(
            {
                "ride_id": ride["id"],
                "uphill": ride["uphill"],
                "lift_id": ride["aerialway_id"],
                "name": None if not name or name.startswith(area_map.NO_NAME) else name,
                "type": ride["aerialway__aerialway"],
                "started_at": ride["timestamp"],
                "is_new_ever": counts and ride["id"] in lifts_ever,
                "is_new_season": counts and ride["id"] in lifts_season,
            }
        )
    borrowed = _borrowed_labels(piste_rides, pistes)
    changed = set(
        RideCorrection.objects.filter(
            activity__in=activity_ids,
            activity__user=user,
            kind__in=(RideCorrection.Kind.PISTE_ADD, RideCorrection.Kind.PISTE_EDIT),
        ).values_list("ride_id", flat=True)
    )
    by_lap = defaultdict(list)
    for ride in piste_rides:
        by_lap[ride["lap__activity_id"], ride["lap_id"]].append(ride)
    for (activity_id, lap_id), rides in by_lap.items():
        items = _piste_items(rides, pistes, borrowed, pistes_ever, pistes_season, changed)
        days[activity_id][lap_id]["pistes"] = items
    return days


def new_counts(laps, flag="is_new_ever"):
    """Lifts and pistes that were new. Only the item with the first ride is flagged, so each counts once."""
    laps = list(laps)
    return {kind: sum(item[flag] for lap in laps for item in lap[kind]) for kind in ("lifts", "pistes")}


def season_of(activity):
    """(label, (start, end)) of the season whose bounds contain the day's start.

    The bounds are in the profile's time zone, so this can differ from the season of the day's local date.
    """
    year = activity.start_time.year + 1  # the UTC year can be one behind the profile's
    bounds = get_season_bounds(year, activity.user)
    while activity.start_time < bounds[0]:
        year -= 1
        bounds = get_season_bounds(year, activity.user)
    return f"{year}-{year + 1}", bounds


def season_day(scope, activity, bounds):
    """The day's number in its season: 1 for the first. Two recordings on one date are one ski day."""
    activities = (
        scope.mine(Activity)
        .filter(start_time__range=bounds)
        .select_related("user__userprofile")
        .only("start_time", "timezone", "user", "user__userprofile__timezone")
    )
    today = local_date(activity)
    return len({day for day in map(local_date, activities) if day <= today})


def area_lifts(scope, user, area_id, laps):
    """How many of the area's lifts the user has ridden by now, and how many of them were new on the day of ``laps``.

    The rule of ``GET /areas``. None for an area without lifts.
    """
    excluded = LiftFilterConfig.get_excluded_lift_types(user)
    lifts = {
        pk for pk, kind in area_map.members([area_id], cutoff_of(scope)).lifts[area_id].items() if kind not in excluded
    }
    if not lifts:
        return None
    ridden = scope.mine(LiftRide).filter(aerialway__in=lifts).order_by().values("aerialway").distinct().count()
    new = {lift["lift_id"] for lap in laps for lift in lap["lifts"] if lift["is_new_ever"]}
    return {"ridden": ridden, "total": len(lifts), "new": len(new & lifts)}


def _marks(line):
    """Points at a quarter, half and three quarters of a line."""
    lengths = [math.dist(a, b) for a, b in zip(line, line[1:])]
    marks = []
    for share in (0.25, 0.5, 0.75):
        left = share * sum(lengths)
        for a, b, length in zip(line, line[1:], lengths):
            if length and left <= length:
                marks.append((a[0] + (b[0] - a[0]) * left / length, a[1] + (b[1] - a[1]) * left / length))
                break
            left -= length
    return marks


def _metres(a, b):
    """Approximate distance between two (lon, lat) points that are close to each other."""
    lon = math.cos(math.radians(a[1]))
    return math.hypot((a[0] - b[0]) * lon, a[1] - b[1]) * METRES_PER_DEGREE


def unrecorded_lifts(activity, laps, lift_ids_by_lap, after_run=False):
    """{(lap id, lift id)} of the rides without a recorded point near the lift.

    Such a ride follows from what came before and after. ``Activity.geom`` has one point per sample, so the
    laps' stream indexes also index its points. With ``after_run`` the rides are those after their lap's run.
    """
    if not activity.geom:
        return set()
    lift_ids = {lift_id for ids in lift_ids_by_lap.values() for lift_id in ids}
    lines = defaultdict(list)
    nodes = (
        WayNode.objects.filter(way__aerialway__in=lift_ids)
        .order_by("way_id", "sequence")
        .values_list("way__aerialway", "node__geom")
    )
    for lift_id, point in nodes:
        lines[lift_id].append((point.x, point.y))

    points = activity.geom.coords
    found, before = set(), 0
    for lap in laps:
        start, end = lap["start_index_stream"], lap["end_index_stream"]
        if start is None or end is None:
            continue
        # The lifts of a lap are on the track between the run before and this one, or after its run
        if after_run:
            track = points[end:]
        else:
            track = points[before : start + 1] if start < len(points) else ()
        # Without such a track nothing is known, and the rides count as recorded
        for lift_id in lift_ids_by_lap.get(lap["id"], ()) if track else ():
            marks = _marks(lines[lift_id])
            if marks and all(_metres(mark, point) > NEAR_LIFT_M for mark in marks for point in track):
                found.add((lap["id"], lift_id))
        before = end
    return found


def track_parts(activity, tolerance=0.00005, decimals=5):
    """The track as simplified lines, cut where the recording stopped."""
    if not activity.geom:
        return []
    points = activity.geom.coords
    parts, part = [], [points[0]]
    for a, b in zip(points, points[1:]):
        if _metres(a, b) > GAP_M:
            parts.append(part)
            part = []
        part.append(b)
    parts.append(part)
    lines = (LineString(part).simplify(tolerance) for part in parts if len(part) > 1)
    return [[[round(x, decimals), round(y, decimals)] for x, y in line.coords] for line in lines]
