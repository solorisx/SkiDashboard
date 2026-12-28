"""What was ridden on a ski day, and what was new on it. A day is one activity.

Every function that reads rides takes the user's ``api.base.Scope``, so all of them come from ``scope.mine()``.
"""

import math
from collections import defaultdict
from typing import NamedTuple

from django.contrib.gis.geos import LineString
from django.db.models import Q

from activities.added_laps import added_pistes, lap_keys
from activities.models import Activity, LiftRide, PisteRide, RideCorrection
from activities.utils.seasons import get_season_bounds, local_date
from osm import area_map, history, piste_places
from osm.models import LiftFilterConfig, Piste, WayNode
from osm.piste_groups import redrawn, whole_pistes as _whole_pistes

MIN_COUNTED_PISTE_M = 100  # as in osm.area_map.PISTE_MEMBERS_SQL
NEAR_LIFT_M = 75
SHORT_UNLABELLED_M = 250  # a shorter piece without a name and number is short
SHORT_CONNECTION_M = 100  # so is a shorter connection, with them or without
GAP_M = 500  # a longer step between two points is a gap in the recording, not a way
METRES_PER_DEGREE = 111_200


def cutoff_of(scope):
    """``osm.history.cutoff()``, read once per request."""
    if not hasattr(scope, "_cutoff"):
        scope._cutoff = history.cutoff()
    return scope._cutoff


# Rides by start of the day, never by import order
_ORDER = ("lap__activity__start_time", "lap__activity_id", "timestamp", "id")


def _first_rides(rides, field, line_ids, bounds=None):
    """Ids of the user's first ride on each line: by start of the day, never by import order."""
    if bounds:
        rides = rides.filter(lap__activity__start_time__range=bounds)
    order = (field, *_ORDER)
    return set(rides.filter(**{f"{field}__in": line_ids}).order_by(*order).distinct(field).values_list("id", flat=True))


def _counted(ride):
    """Whether a piste ride counts, by the rule of ``osm.area_map.PISTE_MEMBERS_SQL``."""
    return (
        ride["piste__piste_type"] == "downhill"
        and (ride["piste__length"] or 0) > MIN_COUNTED_PISTE_M
        and ride["piste__piste_difficulty"] != "freeride"
        and ride["piste__piste_grooming"] != "backcountry"
    )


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
    metres: dict  # {way: length} of them
    before: frozenset  # the ways ridden before ``ride``
    passed: tuple | None  # where ``ride`` is among all rides, as ``_ORDER``


def piste_progress(rides, pistes=None, cutoff=None):
    """{piste key: PisteProgress} of the whole pistes with a counted ride.

    A piste is ridden once more than half of the length of its counted ways was, over all the given rides. Without
    ``pistes`` ({way id: piste key}, with all parts), they are those of the ridden ways. With ``cutoff``, a way that
    is gone from OSM counts only if one of the rides was on it.
    """
    return piste_lengths(rides, pistes, cutoff)[0]


def piste_lengths(rides, pistes=None, cutoff=None):
    """``piste_progress``, and {piste key: (metres ridden, metres left)} of the counted ways of every whole piste.

    Also of the pistes without a ride. Each way is in one of the two once, however often it was ridden.
    """
    rides = rides.filter(_counted_q("piste__"))
    if pistes is not None:
        rides = rides.filter(piste__in=list(pistes))
    fields = ("piste", "piste__length", *_ORDER)
    first = list(rides.order_by("piste", *_ORDER).distinct("piste").values_list(*fields))  # of each way
    if pistes is None:
        pistes = _whole_pistes([row[0] for row in first], cutoff)
        for row in first:
            pistes.setdefault(row[0], row[0])  # not of a type that has parts
    length, ways = defaultdict(float), defaultdict(dict)
    rode, left = {row[0] for row in first}, defaultdict(float)
    parts = Piste.objects.filter(_counted_q(), pk__in=list(pistes))
    if cutoff:
        parts = parts.exclude(Q(verified_on__lt=cutoff) & ~Q(pk__in=[row[0] for row in first]))
    for way, metres in parts.values_list("pk", "length"):
        length[pistes[way]] += metres
        ways[pistes[way]][way] = metres
        if way not in rode:
            left[pistes[way]] += metres
    done, started, passed, before = defaultdict(float), {}, {}, defaultdict(set)
    for way, metres, *at in sorted(first, key=lambda row: row[2:6]):
        key, activity, ride = pistes[way], at[1], at[3]
        started.setdefault(key, activity)
        done[key] += metres
        if key in passed:
            continue
        if done[key] > length[key] / 2:
            passed[key] = (activity, ride, tuple(at))
        else:
            before[key].add(way)
    progress = {}
    for key, activity in started.items():
        ridden, ride, at = passed.get(key, (None, None, None))
        progress[key] = PisteProgress(
            done[key] / length[key], activity, ridden, ride, frozenset(ways[key]), ways[key], frozenset(before[key]), at
        )
    return progress, {key: (done.get(key, 0.0), left.get(key, 0.0)) for key in ways}


def _unnamed_not_new(mine, unnamed, cutoff, found):
    """For each (``piste_progress``, season bounds or None) of ``found``, the pistes of ``unnamed`` that passed half
    and still aren't new: shorter than SHORT_UNLABELLED_M, or more than half of it was ridden before (in the season),
    on its own ways or on the same ground (``piste_groups.redrawn``). ``mine`` are the piste rides of the user.
    """
    not_new, candidates = [], []
    for progress, _ in found:
        passed = {key for key in unnamed if key in progress and progress[key].ride}
        short = {key for key in passed if sum(progress[key].metres.values()) < SHORT_UNLABELLED_M}
        not_new.append(short)
        candidates.append(passed - short)
    ways = {way for (progress, _), keys in zip(found, candidates) for key in keys for way in progress[key].metres}
    on = redrawn(ways, cutoff)
    others = {other for pairs in on.values() for other, _ in pairs}
    if not others:
        return not_new

    rides = mine.filter(piste__in=others)
    for (progress, bounds), keys, old in zip(found, candidates, not_new):
        first = rides.filter(lap__activity__start_time__range=bounds) if bounds else rides
        first = first.order_by("piste", *_ORDER).distinct("piste").values_list("piste", *_ORDER)
        first = {way: tuple(at) for way, *at in first}
        for key in keys:
            piste = progress[key]
            done = 0
            for way, metres in piste.metres.items():
                if way in piste.before:
                    done += metres
                else:
                    ground = (m for other, m in on.get(way, ()) if other in first and first[other] < piste.passed)
                    done += min(metres, sum(ground))
            if done > sum(piste.metres.values()) / 2:
                old.add(key)
    return not_new


def _new_piste_rides(progress, not_new):
    """Ids of the rides with which a whole piste became new."""
    return {piste.ride for key, piste in progress.items() if key not in not_new} - {None}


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
            "timestamp", "lap__start_time", "lap__end_time", "lap__total_elapsed_time",
        )  # fmt: skip
    )
    ids = set(activity_ids)
    found = [ride for ride in rows if ride["lap__activity_id"] in ids]
    return found, {ride["piste_id"] for ride in rows}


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


def _piste_items(rides, pistes, borrowed, places, ever, season, changed):
    """One item per whole piste of a lap. ``borrowed`` are the labels of ``_borrowed_labels``, ``places`` those of
    ``osm.piste_places``.
    """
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
        # Without either only its counted ways are shown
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
            **piste_places.fields(None if labelled else places.get(key)),
            "difficulty": area_map.shown_grade(
                [(ride["piste__length"], ride["piste__piste_difficulty"]) for ride in parts]
            ),
            # The ride with which the whole piste was ridden is one of this item's
            "is_new_ever": any(ride["id"] in ever for ride in parts),
            "is_new_season": any(ride["id"] in season for ride in parts),
        }
        # What is new is listed: a run can hold a short piece of a long piste without a name
        items.append((item, short and not (item["is_new_ever"] or item["is_new_season"])))
    return _list_pistes(items)


def _of_run(ride):
    """A ride as ``added_laps.lap_keys`` takes it."""
    fields = ("lap_id", "lap__start_time", "lap__end_time", "lap__total_elapsed_time", "timestamp")
    return tuple(ride[field] for field in fields)


def _unnamed_keys(rides, pistes, borrowed):
    """The pistes of which neither a ridden way nor another one has a name or number."""
    labelled = {pistes[ride["piste_id"]] for ride in rides if any(_label(ride["piste__name"], ride["piste__ref"]))}
    return {pistes[ride["piste_id"]] for ride in rides} - labelled - borrowed.keys()


def day_rides(scope, user, activity_ids, bounds=None, place_names=False):
    """{activity id: {lap id: {"lifts": [...], "pistes": [...]}}} of the rides in the given activities.

    A lap that the user added (``added_laps``) has an entry of its own, with (lap id, minute) in place of the lap id.

    The number of queries does not depend on the number of days or rides. Without ``bounds`` (the season),
    nothing is new this season. With ``place_names``, a piste without name and number has its ``place`` and ``length``.
    """
    lift_rides = list(
        scope.mine(LiftRide)
        .filter(lap__activity__in=activity_ids)
        .order_by("lap__lap_index", "timestamp", "id")
        .values(
            "id", "lap_id", "lap__activity_id", "aerialway_id", "aerialway__name", "aerialway__aerialway", "timestamp",
            "uphill", "lap__start_time", "lap__end_time", "lap__total_elapsed_time",
        )  # fmt: skip
    )
    cutoff = cutoff_of(scope)
    piste_rides, ways = _day_piste_rides(scope.mine(PisteRide), activity_ids, cutoff)
    # What the user added or changed, for added laps and for what is listed
    piste_kinds = (RideCorrection.Kind.PISTE_ADD, RideCorrection.Kind.PISTE_EDIT)
    corrected = list(
        RideCorrection.objects.filter(
            activity__in=activity_ids,
            activity__user=user,
            kind__in=(*piste_kinds, RideCorrection.Kind.LIFT_ADD),
        ).values_list("activity_id", "kind", "ride_id", "after")
    )
    added = added_pistes(corrected)
    lift_keys, piste_keys = lap_keys(
        map(_of_run, lift_rides),
        [(*_of_run(ride), added(ride["lap__activity_id"], ride["id"], ride["timestamp"])) for ride in piste_rides],
    )
    for ride, key in zip(lift_rides + piste_rides, lift_keys + piste_keys):
        ride["lap_id"] = key  # from here on, an added lap is a lap like any other
    lift_ids = {ride["aerialway_id"] for ride in lift_rides}
    pistes = _whole_pistes(ways, cutoff)
    for ride in piste_rides:
        pistes.setdefault(ride["piste_id"], ride["piste_id"])  # not of a type that has parts
    lifts_ever = _first_rides(scope.mine(LiftRide), "aerialway", lift_ids)
    lifts_season = _first_rides(scope.mine(LiftRide), "aerialway", lift_ids, bounds) if bounds else set()
    borrowed = _borrowed_labels(piste_rides, pistes)
    unnamed = _unnamed_keys(piste_rides, pistes, borrowed)
    mine = scope.mine(PisteRide)
    found = [(piste_progress(mine, pistes, cutoff), None)]
    if bounds:
        season = mine.filter(lap__activity__start_time__range=bounds)
        found.append((piste_progress(season, pistes, cutoff), bounds))
    # Only what became new with a ride of these days is asked about
    shown = {ride["id"] for ride in piste_rides}
    asked = {key for key in unnamed for progress, _ in found if key in progress and progress[key].ride in shown}
    new = [
        _new_piste_rides(progress, old)
        for (progress, _), old in zip(found, _unnamed_not_new(mine, asked, cutoff, found))
    ]
    pistes_ever, pistes_season = new[0], new[1] if bounds else set()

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
    places = piste_places.of_ways(pistes, unnamed, cutoff) if place_names else {}
    changed = {ride_id for _, kind, ride_id, _ in corrected if kind in piste_kinds}
    by_lap = defaultdict(list)
    for ride in piste_rides:
        by_lap[ride["lap__activity_id"], ride["lap_id"]].append(ride)
    for (activity_id, lap_id), rides in by_lap.items():
        items = _piste_items(rides, pistes, borrowed, places, pistes_ever, pistes_season, changed)
        days[activity_id][lap_id]["pistes"] = items
    return days


def new_counts(laps, flag="is_new_ever"):
    """Lifts and pistes that were new. Only the item with the first ride is flagged, so each counts once."""
    laps = list(laps)
    return {kind: sum(item[flag] for lap in laps for item in lap[kind]) for kind in ("lifts", "pistes")}


def new_by_activity(scope, user):
    """{activity id: {"lifts": n, "pistes": n}} of the lines the user first rode on it; without one, no entry.

    ``new_counts`` of ``day_rides`` over all the user's activities, with one row per ridden line in memory and not one
    per ride.
    """
    found = defaultdict(lambda: {"lifts": 0, "pistes": 0})
    excluded = LiftFilterConfig.get_excluded_lift_types(user)
    order = ("aerialway", "lap__activity__start_time", "lap__activity_id", "timestamp", "id")
    lifts = scope.mine(LiftRide).order_by(*order).distinct("aerialway")
    for kind, activity_id in lifts.values_list("aerialway__aerialway", "lap__activity_id"):
        if kind not in excluded:
            found[activity_id]["lifts"] += 1

    cutoff = cutoff_of(scope)
    rides = scope.mine(PisteRide)
    ridden = set(rides.order_by().values_list("piste_id", flat=True).distinct())
    pistes = _whole_pistes(ridden, cutoff)
    for way in ridden:
        pistes.setdefault(way, way)  # not of a type that has parts
    progress = piste_progress(rides, pistes, cutoff)
    first = {key: piste.ridden for key, piste in progress.items() if piste.ridden}
    ways = [way for way, key in pistes.items() if key in first]
    labels = Piste.objects.filter(pk__in=ways).values_list("pk", "name", "ref")
    named = {pistes[way] for way, name, ref in labels if any(_label(name, ref))}
    (old,) = _unnamed_not_new(rides, first.keys() - named, cutoff, [(progress, None)])
    for key in first.keys() - old:
        found[first[key]]["pistes"] += 1
    return dict(found)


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
    """How many of the area's lifts the user has ridden by now, on the day of ``laps``, and new on that day.

    The rule of ``GET /areas``. None for an area without lifts.
    """
    excluded = LiftFilterConfig.get_excluded_lift_types(user)
    lifts = {
        pk for pk, kind in area_map.members([area_id], cutoff_of(scope)).lifts[area_id].items() if kind not in excluded
    }
    if not lifts:
        return None
    ridden = scope.mine(LiftRide).filter(aerialway__in=lifts).order_by().values("aerialway").distinct().count()
    rides = [lift for lap in laps for lift in lap["lifts"]]
    today = {lift["lift_id"] for lift in rides}
    new = {lift["lift_id"] for lift in rides if lift["is_new_ever"]}
    return {"ridden": ridden, "total": len(lifts), "new": len(new & lifts), "today": len(today & lifts)}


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
