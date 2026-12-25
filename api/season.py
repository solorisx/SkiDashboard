"""This season so far, against the one before by the same day."""

import datetime
from collections import defaultdict

from ninja import Schema

from activities import days
from activities.models import Activity
from activities.utils.seasons import (
    get_season_dates_containing,
    last_season_until,
    local_date,
    until_day,
    user_today,
)
from core.premium import filter_seasons_for_user

from .base import ScopedRouter
from .days import NewCounts
from .schemas import Metres

router = ScopedRouter()


class SeasonNow(Schema):
    days: int
    descent: Metres
    new: NewCounts


class SeasonBefore(Schema):
    days: int
    descent: Metres


class LineDay(Schema):
    day: int
    descent: Metres


class SeasonLines(Schema):
    now: list[LineDay]
    before: list[LineDay]
    end: int
    before_until: int


class SeasonsOut(Schema):
    seasons: list[str]


class SeasonOut(Schema):
    season: str
    until: datetime.date
    first_before: datetime.date | None
    now: SeasonNow
    before: SeasonBefore | None
    line: SeasonLines


def _label(first_day):
    return f"{first_day.year}-{first_day.year + 1}"


def _descent(activities):
    return sum(activity.total_descent or 0 for activity in activities)


def _line(activities, first_day):
    """The descent of each ski day, ``day`` counted from ``first_day`` (0)."""
    by_day = defaultdict(float)
    for activity in activities:
        by_day[(local_date(activity) - first_day).days] += activity.total_descent or 0
    return [{"day": day, "descent": descent} for day, descent in sorted(by_day.items())]


@router.get("/season", response=SeasonOut)
def get_season(request):
    """The season that holds today in the user's time zone. The one before is shown in every plan.

    ``until``: the last day of the season before that counts in ``before``. ``before``: None without a ski day in that
    season. ``line``: days counted from the first day of their own season, 0 for that day. ``end``: the day of this
    season at which the line ends: today, or a later day of ``now``, which can be dated ahead of the person's zone.
    ``before_until``: ``until`` counted that way, the last day of ``line.before`` that is in ``before``.
    """
    user = request.user
    today = user_today(user)
    first_day = get_season_dates_containing(today, user)[0].date()
    previous_first_day = get_season_dates_containing(first_day - datetime.timedelta(days=1), user)[0].date()

    mine = request.scope.mine(Activity).select_related("user__userprofile")
    mine = mine.only("start_time", "timezone", "total_descent", "user__userprofile__timezone")
    now = mine.filter(start_time__range=request.scope.season(_label(first_day), any_plan=True))
    previous = mine.filter(start_time__range=request.scope.season(_label(previous_first_day), any_plan=True))
    until = last_season_until(user, first_day)
    this_season, last_season = list(now), list(previous)
    # Only last season's activities: its end can lie before ``until``
    by_then = list(until_day(previous, until)) if last_season else []

    line_now = _line(this_season, first_day)
    rides = days.day_rides(request.scope, user, [activity.pk for activity in this_season])
    return {
        "season": _label(first_day),
        "until": until,
        "first_before": min(map(local_date, last_season), default=None),
        "now": {
            "days": len(set(map(local_date, this_season))),
            "descent": _descent(this_season),
            "new": days.new_counts(lap for laps in rides.values() for lap in laps.values()),
        },
        "before": {"days": len(set(map(local_date, by_then))), "descent": _descent(by_then)} if last_season else None,
        "line": {
            "now": line_now,
            "before": _line(last_season, previous_first_day),
            "end": max([(today - first_day).days] + [entry["day"] for entry in line_now]),
            "before_until": (until - previous_first_day).days,
        },
    }


@router.get("/seasons", response=SeasonsOut)
def get_season_labels(request):
    """The seasons with at least one ski day, newest first; in a limited plan only the current one.

    A day counts in the season whose bounds contain its start, as the season filter of the other addresses does.
    """
    activities = (
        request.scope.mine(Activity)
        .select_related("user__userprofile")
        .only(
            "start_time",
            "user",
            "user__userprofile__season_start_month",
            "user__userprofile__season_start_day",
            "user__userprofile__timezone",
        )
    )
    labels = sorted({days.season_of(activity)[0] for activity in activities}, reverse=True)
    return {"seasons": filter_seasons_for_user(labels, request.user)}
