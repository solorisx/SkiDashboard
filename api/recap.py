"""One season or all of them: what was new, in which areas, on which dates, the best days and the metres."""

import datetime
from typing import Literal

from django.db.models import Count, Sum
from ninja import Schema

from activities import days
from activities.models import Activity, Lap, LiftRide, PisteRide
from activities.utils.seasons import local_date
from osm import area_map as area_maps
from osm.piste_groups import whole_pistes

from .areas import _period
from .base import ScopedRouter
from .days import NewCounts
from .schemas import Metres

router = ScopedRouter()


class RecapArea(Schema):
    id: int
    name: str
    page: bool  # false: the app doesn't cover the area, so it has no page
    days: int
    new: NewCounts | None  # null over all time
    first_time: bool | None  # likewise


class BestDay(Schema):
    kind: Literal["lift_rides", "pistes", "new", "descent"]
    value: int
    date: datetime.date
    day_id: int  # the recording of the date with the most of it
    area: str | None  # its area


class RecapDate(Schema):
    date: datetime.date
    day_id: int  # the recording of the date with the most lift rides
    area: str | None  # its area
    new: int  # lifts and pistes first ridden on the date


class RecapMonth(Schema):
    month: datetime.date  # its first day
    days: int


class RecapSeason(Schema):
    season: str
    days: int
    months: list[RecapMonth]  # those with a ski day, oldest first


class RecapOut(Schema):
    season: str | None  # null: all time
    first: datetime.date | None
    last: datetime.date | None
    days: int
    new: NewCounts | None  # null over all time: GET /areas/totals says what was ridden
    areas: list[RecapArea]
    days_without_area: int
    lift_rides: int
    descent: Metres
    distance: Metres
    best: list[BestDay] = []  # optional for stored answers, as is ``seasons``
    seasons: list[RecapSeason] | None = None  # only for all time, newest first
    dates: list[RecapDate] | None = None  # only for a season: its ski days, oldest first


def _day_pistes(scope, activity_ids):
    """{activity id: the whole pistes with a counted ride on it}, by the grouping of the Day page."""
    rides = scope.mine(PisteRide)
    pairs = rides.filter(days._counted_q("piste__"), lap__activity__in=activity_ids)
    pairs = list(pairs.values_list("lap__activity_id", "piste_id").order_by().distinct())
    cutoff = days.cutoff_of(scope)
    ways = {way for _, way in pairs}
    if cutoff:
        # The user's gone ways join the parts of a piste
        gone = rides.filter(piste__verified_on__lt=cutoff).values_list("piste_id", flat=True)
        ways.update(gone.order_by().distinct())
    pistes = whole_pistes(ways, cutoff)
    found = {}
    for activity_id, way in pairs:
        found.setdefault(activity_id, set()).add(pistes.get(way, way))
    return found


def _best(activities, figures):
    """The record ski day of each of ``figures``, {kind: {activity id: a number, or for "pistes" a set}}.

    A ski day is all recordings of a local date; those still being analysed make it a day but count for nothing.
    At a tie the earlier date; 0 is no record; none with fewer than two ski days.
    """
    dates = {}
    for activity in sorted(activities, key=lambda activity: (activity.start_time, activity.pk)):
        recordings = dates.setdefault(local_date(activity), [])
        if activity.processed_on:
            recordings.append(activity)
    if len(dates) < 2:
        return []
    found = []
    for kind, figure in figures.items():
        best = None
        for date in sorted(dates):
            if kind == "pistes":  # each once a day
                values = [figure.get(activity.pk, set()) for activity in dates[date]]
                value, sizes = len(set().union(*values)), [len(value) for value in values]
            else:
                sizes = [figure.get(activity.pk) or 0 for activity in dates[date]]
                value = round(sum(sizes))
            if value > (best["value"] if best else 0):
                recording = dates[date][sizes.index(max(sizes))]  # of two alike the earlier
                area = recording.ski_area.name if recording.ski_area_id else None
                best = {"kind": kind, "value": value, "date": date, "day_id": recording.pk, "area": area or None}
        if best:
            found.append(best)
    return found


def _dates(activities, lift_rides, new):
    """[{date, day_id, area, new}] of the ski days, oldest first.

    A tap leads to the recording with the most lift rides, of those alike to the earliest.
    """
    dates = {}
    for activity in sorted(activities, key=lambda activity: (activity.start_time, activity.pk)):
        dates.setdefault(local_date(activity), []).append(activity)
    found = []
    for date, recordings in sorted(dates.items()):
        main = max(recordings, key=lambda activity: lift_rides.get(activity.pk, 0))  # the first of those alike
        counts = [new[activity.pk] for activity in recordings if activity.pk in new]
        area = main.ski_area.name if main.ski_area_id else None
        total = sum(count["lifts"] + count["pistes"] for count in counts)
        found.append({"date": date, "day_id": main.pk, "area": area or None, "new": total})
    return found


def _seasons(activities):
    """[{season, days, months}] with a ski day, newest first. A recording is in the season that has its start."""
    dates = {}
    for activity in activities:
        dates.setdefault(days.season_of(activity)[0], set()).add(local_date(activity))
    found = []
    for label, of_season in sorted(dates.items(), reverse=True):
        months = {}
        for date in sorted(of_season):
            month = date.replace(day=1)
            months[month] = months.get(month, 0) + 1
        months = [{"month": month, "days": count} for month, count in months.items()]
        found.append({"season": label, "days": len(of_season), "months": months})
    return found


def recap(scope, user, label):
    """The season ``label`` of the user, or all time for ``""``, which the caller has to allow by the plan.

    Ski days are local dates. A day belongs to the season whose bounds contain its start, and to the area it is
    assigned to. The number of queries depends neither on the days nor on the rides.
    """
    bounds = scope.season(label) if label else None
    mine = scope.mine(Activity)
    chosen = mine.filter(start_time__range=bounds) if bounds else mine
    activities = list(
        chosen.select_related("ski_area", "user__userprofile").only(
            "start_time",
            "timezone",
            "total_descent",
            "processed_on",
            "ski_area__name",
            "user__userprofile__timezone",
            "user__userprofile__season_start_month",
            "user__userprofile__season_start_day",
        )
    )
    ids = [activity.pk for activity in activities]
    # Over all time only ids and counts: ``day_rides`` holds every ride
    if bounds:
        rides = days.day_rides(scope, user, ids)
        lift_rides = {pk: sum(len(lap["lifts"]) for lap in laps.values()) for pk, laps in rides.items()}
        new = {pk: days.new_counts(laps.values()) for pk, laps in rides.items()}
    else:
        counted = scope.mine(LiftRide).filter(lap__activity__in=ids).order_by()
        lift_rides = dict(counted.values_list("lap__activity").annotate(Count("pk")))
        new = days.new_by_activity(scope, user)

    dates, areas = set(), {}
    for activity in activities:
        date = local_date(activity)
        dates.add(date)
        if activity.ski_area_id is not None:
            area = areas.setdefault(
                activity.ski_area_id, {"name": activity.ski_area.name or "", "dates": set(), "ids": []}
            )
            area["dates"].add(date)
            area["ids"].append(activity.pk)
    covered = set(area_maps.covered().filter(pk__in=list(areas)).values_list("pk", flat=True))
    visited = set()
    if bounds:
        earlier = mine.filter(ski_area__in=list(areas), start_time__lt=bounds[0]).order_by()
        visited = set(earlier.values_list("ski_area", flat=True).distinct())

    def new_of(activity_ids):
        found = [new[pk] for pk in activity_ids if pk in new]
        return {kind: sum(counts[kind] for counts in found) for kind in ("lifts", "pistes")}

    seasons = None if bounds else _seasons(activities)
    distance = scope.mine(Lap).filter(activity__in=ids)
    return {
        "season": label or None,
        "first": min(dates, default=None),
        "last": max(dates, default=None),
        # Over all time the days of the seasons added up, as their own pages have them
        "days": len(dates) if bounds else sum(season["days"] for season in seasons),
        "new": new_of(ids) if bounds else None,
        "areas": [
            {
                "id": pk,
                "name": area["name"],
                "page": pk in covered,
                "days": len(area["dates"]),
                "new": new_of(area["ids"]) if bounds else None,
                "first_time": pk not in visited if bounds else None,
            }
            for pk, area in sorted(
                areas.items(), key=lambda item: (-len(item[1]["dates"]), item[1]["name"].casefold(), item[0])
            )
        ],
        "days_without_area": len(dates.difference(*(area["dates"] for area in areas.values()))),
        "lift_rides": sum(lift_rides.values()),
        "descent": sum(activity.total_descent or 0 for activity in activities),
        # Activity.total_distance of days imported before 2.0 includes the lifts
        "distance": distance.aggregate(metres=Sum("total_distance"))["metres"] or 0,
        "best": _best(
            activities,
            {
                "lift_rides": lift_rides,
                "pistes": _day_pistes(scope, ids),
                "new": {pk: counts["lifts"] + counts["pistes"] for pk, counts in new.items()},
                "descent": {activity.pk: activity.total_descent for activity in activities},
            },
        ),
        "seasons": seasons,
        "dates": _dates(activities, lift_rides, new) if bounds else None,
    }


@router.get("/recap", response=RecapOut)
def get_recap(request, season: str = ""):
    """A season, or without ``season`` all time: ski days, areas, the best days and the figures.

    ``new``: lifts and pistes ridden for the first time ever, as on the days; ``first_time``: no earlier day there.
    ``best``: by ski day, the most lift rides, different pistes, new lifts and pistes, and metres down. ``seasons``:
    days per month of each season. ``dates``: a
    season's ski days with what was new on each. 404 for a malformed season, 403 ``plan_limit`` for one outside the plan, and for
    all time in a limited plan.
    """
    _period(request, season)
    return recap(request.scope, request.user, season)
