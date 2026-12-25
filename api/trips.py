"""Trips: the groups of ski days that ``activities.trips`` clusters. Every figure is per ski day, not per recording."""

import datetime
import unicodedata
from collections import defaultdict
from typing import Annotated

from django.http import Http404
from ninja import Schema
from pydantic import AfterValidator, ConfigDict, StringConstraints

from activities import days
from activities.trips import rename_trip

from .base import ScopedRouter
from .days import DayRow, NewCounts, TripRef, _row, trip_days, trip_summary
from .schemas import Metres

router = ScopedRouter()

# Letters and symbols that show as nothing: the Hangul fillers and the blank Braille pattern
BLANK = frozenset("\u115f\u1160\u3164\uffa0\u2800")


def _visible(name):
    """``name`` if anything of it shows: not only format characters, spaces and marks."""
    if all(char in BLANK or unicodedata.category(char) in ("Cf", "Mn", "Me", "Zs", "Zl", "Zp") for char in name):
        raise ValueError("The name is blank.")
    return name


class TripRow(TripRef):
    start: datetime.date
    end: datetime.date
    season: str  # of the first day
    descent: Metres | None


class TripOut(TripRow):
    lift_rides: int
    new: NewCounts
    rides: list[DayRow]


class TripName(Schema):
    model_config = ConfigDict(extra="forbid")

    # None: the automatic name again. No control characters; PostgreSQL stores no NUL anyway
    name: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f-\x9f]*$"),
            AfterValidator(_visible),
        ]
        | None
    )


def _trip(request, trip_id):
    """The listed days of the user's trip; 404 without one, so also for another user's trip."""
    activities = list(trip_days(request).filter(trip=trip_id))
    if not activities:
        raise Http404
    return activities


def _page(request, activities):
    rides = days.day_rides(request.scope, request.user, [activity.pk for activity in activities])
    newest = sorted(activities, key=lambda activity: (activity.start_time, activity.pk), reverse=True)
    rows = [_row(activity, rides[activity.pk].values()) for activity in newest]
    return {
        **trip_summary(activities),
        "lift_rides": sum(row["lift_rides"] for row in rows),
        "new": days.new_counts(lap for activity in activities for lap in rides[activity.pk].values()),
        "rides": rows,
    }


@router.get("/trips", response=list[TripRow])
def list_trips(request):
    """All trips, newest first. Without premium features only days of the current season count."""
    trips = defaultdict(list)
    for activity in trip_days(request):
        trips[activity.trip_id].append(activity)
    return sorted(map(trip_summary, trips.values()), key=lambda trip: (trip["start"], trip["id"]), reverse=True)


@router.get("/trips/{trip_id}", response=TripOut)
def get_trip(request, trip_id: int):
    return _page(request, _trip(request, trip_id))


@router.patch("/trips/{trip_id}", response=TripOut)
def update_trip(request, trip_id: int, body: TripName):
    """Name the trip; ``null`` gives it the automatic name again. Waits while the user's trips are being grouped."""
    _trip(request, trip_id)  # a trip that isn't listed isn't renamed
    if not rename_trip(request.user, trip_id, body.name):
        raise Http404
    return _page(request, _trip(request, trip_id))
