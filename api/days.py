"""Ski days: what was ridden, and what was new."""

import datetime
from collections import defaultdict
from typing import Literal

from django.contrib.gis.db.models.functions import Area
from django.db.models import BigIntegerField, Case, Exists, F, Func, OuterRef, Subquery, Value, When
from django.db.models.functions import Cast
from django.http import Http404
from ninja import Schema, Status

from activities import area_badges, days, piste_check
from activities.badges import BADGE_CONFIGS, shown
from activities.delete_day import delete_day
from activities.ride_edits import Busy
from activities.devices import shown_device
from activities.models import Activity, ActivityBadge, ActivitySource, Lap, LiftRide, PisteRide, Trip
from activities.utils.seasons import activity_timezone, local_date
from core.premium import get_current_season_label, is_premium_user
from cost.models import SeasonPass
from osm import area_map as area_maps
from osm.models import SkiArea

from .areas import Completeness
from .base import ScopedRouter
from .errors import ApiError, ErrorOut
from .passes import SkiDays
from .schemas import BadgeFamily, Instant, Metres, NamedArea, NamedPlace, Rarity, paged

router = ScopedRouter()

# What a row of the list reads
LIST_FIELDS = (
    "id",
    "user_id",
    "start_time",
    "timezone",
    "ski_area__id",
    "ski_area__name",
    "processed_on",
    "total_descent",
    "device_name",
)


class NewCounts(Schema):
    lifts: int
    pistes: int


class DayRow(Schema):
    id: int
    date: datetime.date
    season: str
    area: NamedArea | None
    processed: bool
    lift_rides: int
    descent: Metres | None
    new: NewCounts
    device: str | None


class LiftRideOut(Schema):
    lift_id: int
    name: str | None
    type: str | None
    recorded: bool
    is_new_ever: bool
    is_new_season: bool


class PlaceOut(Schema):
    """The lift that a piste without name and number is called after (``osm.piste_places``)."""

    kind: Literal["from", "to", "near"]
    lift: str


class PisteRideOut(Schema):
    piste_ids: list[int]
    name: str | None
    ref: str | None
    difficulty: str | None
    place: PlaceOut | None = None  # only of a piste without name and number; optional for stored answers
    length: Metres | None = None  # of such a piste, the whole of it
    is_new_ever: bool
    is_new_season: bool
    listed: bool  # false: a short piece beside another piste, drawn on the map but not named on the day


class RunOut(Schema):
    started_at: Instant
    lifts: list[LiftRideOut]
    pistes: list[PisteRideOut]


class BadgeOut(Schema):
    name: str
    rarity: Rarity
    description: str  # what the badge is awarded for; empty if there is no text
    family: BadgeFamily | None = None  # this and what follows is optional for stored answers
    step: Literal[25, 50, 75, 100] | None = None  # of lifts, pistes, or the areas of a country or region
    area: NamedArea | None = None  # null also for a pass network, a country or a region
    place: NamedPlace | None = None  # of the families "region" and "country"

    @staticmethod
    def resolve_description(badge):
        # The stored text is only brought up to date when the badge is next awarded: the code's is newer
        return BADGE_CONFIGS.get(badge.natural_key, {}).get("description", badge.description).strip()


class StartPoint(Schema):
    lat: float
    lon: float


class AreaLifts(Completeness):
    new: int
    today: int | None = None  # lifts ridden on this day, new ones included; optional for stored answers


class TripRef(Schema):
    id: int
    name: str | None  # the user's own; null if the trip has its automatic name
    areas: list[NamedArea]  # in the order visited
    days: int  # ski days: two recordings on a date are one


class DayOut(DayRow):
    trip: TripRef | None = None  # optional for stored answers
    time_zone: str
    started_at: Instant
    ended_at: Instant
    other_areas: list[NamedArea]
    new_in_season: NewCounts
    distance: Metres | None
    longest_run: Metres | None
    season_day: int
    area_lifts: AreaLifts | None
    runs: list[RunOut]
    badges: list[BadgeOut]
    season_pass: str | None
    season_pass_id: int | None
    corrected: bool
    from_polar: bool  # made from Polar's data, not only holding a copy of it
    strava_url: str | None
    uncovered_start: StartPoint | None


class MapLine(Schema):
    id: int
    coordinates: list[list[float]]


class PisteMapLine(MapLine):
    difficulty: str | None = None  # the way's own: a piste of a run can have two; optional for stored answers


class DayMapOut(Schema):
    track: list[list[list[float]]]
    lifts: list[MapLine]
    pistes: list[PisteMapLine]


class CheckLimits(Schema):
    """What the figures are compared with; every share is of 1."""

    metres: Metres  # a piste is covered where a run was this near,
    share: float  # and has to be for this share of its length
    along: float  # the run has to go along more than this share of it
    redrawn_overlap: float  # an old line goes if this share of it lies near the new one
    beside_overlap: float  # a piste goes only for another that lies beside this share of it,
    fitting_metres: Metres  # and if, with the run this near,
    fitting: float  # it was covered for less than this share and the other for at least this,
    nearer_metres: Metres  # and the run was this much nearer to the other
    run_descent: Metres  # less is no run
    gap_seconds: int  # a longer gap ends the run
    short_metres: Metres  # not listed beside another piste: a shorter one without a name and number,
    short_connection_metres: Metres  # or a shorter connection
    counted_metres: Metres  # a way without a name and number up to this length is not listed at all


class CheckedBeside(Schema):
    """The way that took the place: ``overlap`` of the piste lies near it. The rest is null if it was redrawn."""

    way: int
    overlap: float
    fitting: float | None
    its_fitting: float | None
    metres: Metres | None  # median distance of the run from the piste, and from the other
    its_metres: Metres | None


class CheckedRun(Schema):
    started_at: Instant
    share: float | None  # null without a line of the run, and on one that climbs
    along: float | None  # null unless the share was enough
    reason: Literal[piste_check.REASONS] | None  # null: the way counts on this run
    beside: CheckedBeside | None


class CheckedWay(Schema):
    """One way of the map, with its own name. The figures after ``runs`` are of all runs of the day together."""

    id: int
    osm_way: int  # OpenStreetMap's number of the way
    name: str | None
    ref: str | None
    metres: Metres
    coordinates: list[list[float]]
    covered: list[list[list[float]]]  # the lines of it that were near a run
    spans: list[list[float]]  # the same as shares of its length: from, to
    runs: list[CheckedRun]  # those near the way, and those with a ride on it, stored or removed
    together: float
    within_75: float
    within_100: float
    farthest: Metres | None  # null on a day without a run


class CheckedPiste(Schema):
    """A whole piste, with its ways near the track. ``name`` and ``ref`` are those of the day's page."""

    piste_ids: list[int]
    name: str | None
    ref: str | None
    difficulty: str | None
    place: PlaceOut | None = None
    length: Metres | None = None
    counted: bool  # listed on the day
    reason: Literal[piste_check.REASONS] | None  # null if it is counted, also if some of its ways are not
    ways: list[CheckedWay]


class PisteCheckOut(Schema):
    limits: CheckLimits
    pistes: list[CheckedPiste]


def _row(activity, laps):
    area = activity.ski_area
    return {
        "id": activity.pk,
        "date": local_date(activity),
        "season": days.season_of(activity)[0],
        "area": {"id": area.pk, "name": area.name} if area else None,
        "processed": activity.processed_on is not None,
        "lift_rides": sum(len(lap["lifts"]) for lap in laps),
        "descent": activity.total_descent,
        "new": days.new_counts(laps),
        "device": shown_device(activity.device_name),
    }


def _activities(request):
    return request.scope.mine(Activity).select_related("ski_area", "user__userprofile")


class _Rows:
    """The list for the paginator: only the days of the page are read and counted."""

    def __init__(self, request, activities):
        self.request, self.activities = request, activities

    def count(self):
        return self.activities.count()

    def __len__(self):
        return self.count()

    def __getitem__(self, page):
        activities = list(self.activities[page])
        rides = days.day_rides(self.request.scope, self.request.user, [activity.pk for activity in activities])
        return [_row(activity, rides[activity.pk].values()) for activity in activities]


def trip_days(request):
    """The user's recordings that belong to a trip; without premium features only those of the current season."""
    activities = _activities(request).filter(trip__in=request.scope.mine(Trip)).select_related("trip")
    if not is_premium_user(request.user):
        activities = activities.filter(start_time__range=request.scope.season(get_current_season_label(request.user)))
    return activities.only(*LIST_FIELDS, "trip__name", "trip__name_modified")


def trip_summary(activities):
    """What the list, the trip's page and the day's page say about a trip. ``activities``: its ``trip_days``, not none."""
    visited = sorted(((local_date(a), a.start_time, a.pk, a) for a in activities))
    dates = [date for date, *_ in visited]
    first = visited[0][-1]
    areas = {a.ski_area.pk: a.ski_area.name for *_, a in visited if a.ski_area}
    descents = [a.total_descent for a in activities if a.total_descent is not None]
    return {
        "id": first.trip_id,
        "name": first.trip.name if first.trip.name_modified else None,
        "areas": [{"id": pk, "name": name} for pk, name in areas.items()],
        "start": dates[0],
        "end": dates[-1],
        "season": days.season_of(first)[0],
        "days": len(set(dates)),
        "descent": sum(descents) if descents else None,
    }


def _day_trip(request, activity):
    if activity.trip_id is None:
        return None
    activities = list(trip_days(request).filter(trip=activity.trip_id))
    return trip_summary(activities) if activities else None


def _piste_rides(scope, piste_id):
    """The user's counted rides on any way of the whole piste that the way ``piste_id`` is part of."""
    # The whole piste as the day's page joins it: a gone way is a part only if the user rode it
    cutoff = days.cutoff_of(scope)
    seeds = {piste_id}
    if cutoff:
        gone = scope.mine(PisteRide).filter(piste__verified_on__lt=cutoff)
        seeds.update(gone.values_list("piste", flat=True).distinct())
    whole = days._whole_pistes(seeds, cutoff)
    ways = [way for way, piste in whole.items() if piste == whole.get(piste_id)]
    return (
        scope.mine(PisteRide)
        .filter(piste__in=ways, piste__piste_type="downhill", piste__length__gt=days.MIN_COUNTED_PISTE_M)
        .exclude(piste__piste_difficulty="freeride")
        .exclude(piste__piste_grooming="backcountry")
    )


@router.get("/days", response=list[DayRow])
@paged
def list_days(
    request, season: str = "", area_id: int | None = None, lift_id: int | None = None, piste_id: int | None = None
):
    """Newest first. Without premium features only the current season is listed.

    ``lift_id``: the days with a ride on the lift. ``piste_id``: the days with a counted ride on any way of the piste.
    """
    activities = _activities(request).only(*LIST_FIELDS).order_by("-start_time", "-id")
    if not season and not is_premium_user(request.user):
        season = get_current_season_label(request.user)
    if season:
        activities = activities.filter(start_time__range=request.scope.season(season))
    if area_id is not None:
        activities = activities.filter(ski_area=area_id)
    # Subqueries, not joins: a day with several rides is one row
    if lift_id is not None:
        rides = request.scope.mine(LiftRide).filter(aerialway=lift_id)
        activities = activities.filter(pk__in=rides.values("lap__activity"))
    if piste_id is not None:
        activities = activities.filter(pk__in=_piste_rides(request.scope, piste_id).values("lap__activity"))
    return _Rows(request, activities)


def _day(request, day_id):
    """The user's activity, or 404; 403 ``plan_limit`` for a season outside the plan."""
    polar = request.scope.mine(Activity).filter(
        pk=OuterRef("pk"), sources__provider=ActivitySource.Provider.POLAR, sources__canonical=True
    )
    activity = _activities(request).annotate(from_polar=Exists(polar)).filter(pk=day_id).first()
    if activity is None:
        raise Http404
    if not is_premium_user(request.user):
        request.scope.season(days.season_of(activity)[0])
    return activity


def _other_areas(scope, activity):
    """Areas in which runs started outside the day's own area; of nested areas the smallest."""
    laps = scope.mine(Lap).filter(activity=activity).order_by()
    if activity.ski_area and activity.ski_area.geom:
        laps = laps.exclude(start_position__within=activity.ski_area.geom)
    inside = area_maps.covered().filter(geom__contains=OuterRef("start_position")).annotate(size=Area("geom"))
    inside = inside.order_by("size", "pk").values("pk")[:1]
    found = laps.annotate(area=Subquery(inside)).values_list("area", flat=True).distinct()
    return list(scope.shared(SkiArea).filter(pk__in=[pk for pk in found if pk]).order_by("name").values("id", "name"))


def _runs(activity, laps, rides):
    """The laps with rides, in order. Lifts taken after a lap's run are an entry of their own, after it, and so is
    every lap that the user added before or after it.
    """
    added = defaultdict(list)
    for key in rides:
        if isinstance(key, tuple):
            added[key[0]].append(key[1])
    # (lap, entry before its run, entries after it): an entry is (its rides, the minute of an added lap or None)
    found = []
    for lap in laps:
        ride = rides.get(lap["id"])
        end = lap["end_time"]
        minutes = sorted(added.get(lap["id"], ()))
        before = [(rides[lap["id"], minute], minute) for minute in minutes if minute < lap["start_time"]]
        after = [(rides[lap["id"], minute], minute) for minute in minutes if minute >= lap["start_time"]]
        if ride:
            later = [lift for lift in ride["lifts"] if end and lift["started_at"] >= end]
            before.append(({**ride, "lifts": [lift for lift in ride["lifts"] if lift not in later]}, None))
            if later:
                after.append(({"lifts": later, "pistes": []}, None))
        found.append((lap, before, after))
    began, ended = activity.start_time, activity.start_time + activity.total_elapsed_time
    for side, after_run in ((1, False), (2, True)):
        lift_ids = {
            entry[0]["id"]: [lift["lift_id"] for ride, _ in entry[side] for lift in ride["lifts"]]
            for entry in found
            if entry[side]
        }
        if not lift_ids:
            continue
        unrecorded = days.unrecorded_lifts(activity, laps, lift_ids, after_run)
        for entry in found:
            for ride, minute in entry[side]:
                # The recording holds nothing of a lap added for before its start or after its end
                outside = minute is not None and not began <= minute <= ended
                for lift in ride["lifts"]:
                    lift["recorded"] = not outside and (entry[0]["id"], lift["lift_id"]) not in unrecorded
    runs = []
    for lap, before, after in found:
        previous = None  # the start of the added lap before the run
        after_runs = []
        for entries, listed in ((before, runs), (after, after_runs)):
            for ride, minute in entries:
                # A lap with nothing but unnamed pistes that don't count has no items
                if not (ride["lifts"] or ride["pistes"]):
                    continue
                started = min((lift["started_at"] for lift in ride["lifts"]), default=minute or lap["start_time"])
                # A run with a lift from before the added lap would stand after it with an earlier time
                if entries is before and minute is None and previous and started < previous:
                    started = lap["start_time"]
                previous = started if minute is not None else None
                listed.append({"started_at": started, **ride})
        runs += sorted(after_runs, key=lambda run: run["started_at"])
    return runs


def _season_pass(request, activity):
    """The pass under whose days the activity stands, as on the page of the pass."""
    passes = request.scope.mine(SeasonPass).select_related("skiarea", "skiarea_network")
    passes = list(passes.prefetch_related("skiarea_network__members"))
    if not passes or activity.ski_area_id is None:
        return {"season_pass": None, "season_pass_id": None}
    found = SkiDays(request, passes).pass_of(local_date(activity), activity.ski_area_id)
    season_pass = next((p for p in passes if p.pk == found), None)
    covered = season_pass and (season_pass.skiarea or season_pass.skiarea_network)
    return {"season_pass": covered.name or "" if covered else None, "season_pass_id": found}


def _badges(scope, activity, day_area):
    """The shown badges of the day, rarest first, each with its family and area or place.

    One query, and one more for the names where the day has a badge of a country or region.
    """
    osm_id = Case(
        When(
            badge__natural_key__regex=r"^AREA:-?[0-9]+:",
            then=Cast(Func(F("badge__natural_key"), Value(":"), Value(2), function="split_part"), BigIntegerField()),
        )
    )
    of_key = area_maps.covered().filter(osm_id=OuterRef("area_osm_id"))
    rows = (
        scope.mine(ActivityBadge)
        .filter(shown(), activity=activity)
        .select_related("badge")
        .annotate(area_osm_id=osm_id)
        .annotate(area_pk=Subquery(of_key.values("pk")), area_name=Subquery(of_key.values("name")))
    )
    found = [(row, area_badges.parse_key(row.badge.natural_key)) for row in rows]
    places = area_badges.place_names({key.place for _, key in found if key and key.place})
    badges = []
    for row, key in found:
        badge = row.badge
        badge.family, badge.step = (key.family, key.step) if key else (None, None)
        badge.place = places.get(key.place) if key else None
        badge.area = {"id": row.area_pk, "name": row.area_name} if row.area_pk else None
        if badge.family == "visit":
            badge.area = day_area
        badges.append(badge)
    return sorted(badges, key=lambda badge: (-badge.rarity_order, badge.name))


def day_figures(scope, user, activity):
    """What was ridden, what was new and the figures of a day, of any season: for its page and its picture."""
    bounds = days.season_of(activity)[1]
    rides = days.day_rides(scope, user, [activity.pk], bounds, place_names=True)[activity.pk]
    laps = list(
        scope.mine(Lap)
        .filter(activity=activity)
        .order_by("lap_index")
        .values("id", "start_time", "end_time", "start_index_stream", "end_index_stream", "total_distance")
    )
    # Areas show all time, which a limited plan doesn't include
    area = activity.ski_area_id if is_premium_user(user) else None
    return {
        **_row(activity, rides.values()),
        "time_zone": str(activity_timezone(activity)),
        "new_in_season": days.new_counts(rides.values(), "is_new_season"),
        # Activity.total_distance of days imported before 2.0 includes the lifts
        "distance": sum(lap["total_distance"] for lap in laps) if laps else None,
        "longest_run": max((lap["total_distance"] for lap in laps if lap["id"] in rides), default=None),
        "season_day": days.season_day(scope, activity, bounds),
        "area_lifts": days.area_lifts(scope, user, area, rides.values()) if area else None,
        "runs": _runs(activity, laps, rides),
    }


@router.get("/days/{day_id}", response=DayOut)
def get_day(request, day_id: int):
    activity = _day(request, day_id)
    figures = day_figures(request.scope, request.user, activity)
    uncovered = figures["processed"] and activity.ski_area is None and not figures["lift_rides"]
    start = activity.start_position
    return {
        **figures,
        "trip": _day_trip(request, activity),
        "started_at": activity.start_time,
        "ended_at": activity.start_time + activity.total_elapsed_time,
        "other_areas": _other_areas(request.scope, activity),
        "badges": _badges(request.scope, activity, figures["area"]),
        **_season_pass(request, activity),
        "corrected": activity.manually_modified,
        "from_polar": activity.from_polar,
        "strava_url": activity.get_strava_url(),
        "uncovered_start": {"lat": round(start.y, 2), "lon": round(start.x, 2)} if uncovered else None,
    }


@router.delete("/days/{day_id}", response={204: None, 409: ErrorOut})
def remove_day(request, day_id: int):
    """Delete the user's day; no sync imports it again. Also a day of a season outside the plan. 409 ``day_busy``."""
    try:
        found = delete_day(request.user, day_id)
    except Busy:
        raise ApiError(409, "day_busy") from None
    if not found:
        raise Http404
    return Status(204, None)


def day_lines(scope, activity):
    """The track of a day and its lifts and pistes as lines, for the maps of its page and its picture."""
    lifts = scope.mine(LiftRide).filter(lap__activity=activity).values_list("aerialway_id", flat=True)
    pistes = scope.mine(PisteRide).filter(lap__activity=activity).values_list("piste_id", flat=True)
    lift_lines, piste_lines = area_maps.lines(set(lifts), set(pistes))
    return {"track": days.track_parts(activity), "lifts": lift_lines, "pistes": piste_lines}


@router.get("/days/{day_id}/map", response=DayMapOut)
def get_day_map(request, day_id: int):
    return day_lines(request.scope, _day(request, day_id))


@router.get("/days/{day_id}/piste-check", response=PisteCheckOut)
def get_piste_check(request, day_id: int):
    """For staff, on days of their own: why the pistes near the track are on the day or not."""
    if not request.user.is_staff:
        raise Http404
    return piste_check.check(request.scope, request.user, _day(request, day_id))
