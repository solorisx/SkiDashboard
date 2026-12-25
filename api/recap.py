"""One season: what was new, in which areas, and the metres."""

import datetime

from django.db.models import Sum
from ninja import Schema

from activities import days
from activities.models import Activity, Lap
from activities.utils.seasons import local_date
from osm import area_map as area_maps

from .base import ScopedRouter
from .days import NewCounts
from .schemas import Metres

router = ScopedRouter()


class RecapArea(Schema):
    id: int
    name: str
    page: bool  # false: the app doesn't cover the area, so it has no page
    days: int
    new: NewCounts
    first_time: bool


class RecapOut(Schema):
    season: str
    first: datetime.date | None
    last: datetime.date | None
    days: int
    new: NewCounts
    areas: list[RecapArea]
    days_without_area: int
    lift_rides: int
    descent: Metres
    distance: Metres


def recap(scope, user, label):
    """The season ``label`` of the user. Ski days are local dates; the number of queries doesn't depend on them.

    A day belongs to the season whose bounds contain its start, and to the area it is assigned to.
    """
    bounds = scope.season(label)
    mine = scope.mine(Activity)
    activities = list(
        mine.filter(start_time__range=bounds)
        .select_related("ski_area", "user__userprofile")
        .only("start_time", "timezone", "total_descent", "ski_area__name", "user__userprofile__timezone")
    )
    rides = days.day_rides(scope, user, [activity.pk for activity in activities])

    dates, areas = set(), {}
    for activity in activities:
        date = local_date(activity)
        dates.add(date)
        if activity.ski_area_id is not None:
            area = areas.setdefault(activity.ski_area_id, {"name": activity.ski_area.name or "", "dates": set()})
            area["dates"].add(date)
            area.setdefault("laps", []).extend(rides[activity.pk].values())
    covered = set(area_maps.covered().filter(pk__in=list(areas)).values_list("pk", flat=True))
    earlier = mine.filter(ski_area__in=list(areas), start_time__lt=bounds[0]).order_by()
    visited = set(earlier.values_list("ski_area", flat=True).distinct())

    laps = [lap for activity in activities for lap in rides[activity.pk].values()]
    distance = scope.mine(Lap).filter(activity__in=[activity.pk for activity in activities])
    return {
        "season": label,
        "first": min(dates, default=None),
        "last": max(dates, default=None),
        "days": len(dates),
        "new": days.new_counts(laps),
        "areas": [
            {
                "id": pk,
                "name": area["name"],
                "page": pk in covered,
                "days": len(area["dates"]),
                "new": days.new_counts(area["laps"]),
                "first_time": pk not in visited,
            }
            for pk, area in sorted(
                areas.items(), key=lambda item: (-len(item[1]["dates"]), item[1]["name"].casefold(), item[0])
            )
        ],
        "days_without_area": len(dates.difference(*(area["dates"] for area in areas.values()))),
        "lift_rides": sum(len(lap["lifts"]) for lap in laps),
        "descent": sum(activity.total_descent or 0 for activity in activities),
        # Activity.total_distance of days imported before 2.0 includes the lifts
        "distance": distance.aggregate(metres=Sum("total_distance"))["metres"] or 0,
    }


@router.get("/recap", response=RecapOut)
def get_recap(request, season: str = ""):
    """What was new in a season, its areas with the most days first, and its figures.

    ``new``: lifts and pistes ridden for the first time ever, as on the days; ``first_time``: no earlier day there.
    404 for a malformed or missing season, 403 ``plan_limit`` for one outside the plan.
    """
    return recap(request.scope, request.user, season)
