"""Correcting a day's rides: what can be changed, and the changes. The writes are ``activities.ride_edits``."""

from contextlib import contextmanager
from datetime import time, timedelta
from typing import Annotated

from django.http import Http404
from ninja import Schema, Status
from pydantic import ConfigDict, Field, StrictBool

from activities import days, ride_edits
from activities.models import Lap, LiftRide
from activities.utils.seasons import local_date
from osm import area_map as area_maps
from osm.models import Aerialway, LiftFilterConfig, Piste
from osm.nearby import lifts_near

from .base import ScopedRouter
from .days import PisteRideOut, PlaceOut, StartPoint, _day
from .errors import ApiError, ErrorOut
from .schemas import Instant, Metres

router = ScopedRouter()

TimeOfDay = Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9])?$")]
Revision = Annotated[str, Field(max_length=40)]
PisteIds = Annotated[list[int], Field(min_length=1, max_length=100)]


class RideOut(Schema):
    ride_id: int
    lift_id: int
    name: str | None
    type: str | None
    at: Instant
    uphill: bool | None
    corrected: bool


class RunPisteOut(PisteRideOut):
    ride_ids: list[int]


class RidesRun(Schema):
    id: int
    from_: Instant = Field(alias="from")  # a keyword: the operations answer by alias
    started_at: Instant  # of the recording: ``from`` is the end of the run before
    until: Instant
    add_at: Instant
    start: StartPoint
    lifts: list[RideOut]
    pistes: list[RunPisteOut]


class AddedLapOut(Schema):
    at: int  # its minute, in epoch seconds: the id of the lap
    lifts: list[RideOut]
    pistes: list[RunPisteOut]


class RidesOut(Schema):
    revision: str
    runs: list[RidesRun]
    laps: list[AddedLapOut] = []  # added by hand, not among the runs; optional for stored answers


class AddedRideOut(RidesOut):
    ride_id: int


class NearbyLiftOut(Schema):
    id: int
    name: str | None
    type: str
    metres: int
    counts: bool


class AddRideIn(Schema):
    model_config = ConfigDict(extra="forbid")

    run_id: int
    lift_id: int
    time: TimeOfDay
    uphill: StrictBool
    revision: Revision


class EditRideIn(Schema):
    """What is left out, or null, stays."""

    model_config = ConfigDict(extra="forbid")

    lift_id: int | None = None
    time: TimeOfDay | None = None
    uphill: StrictBool | None = None
    revision: Revision


class NearbyPisteOut(Schema):
    piste_ids: list[int]
    name: str | None
    ref: str | None
    difficulty: str | None
    place: PlaceOut | None = None  # as ``PisteRideOut``
    length: Metres | None = None
    metres: int  # from the run


class AddPisteIn(Schema):
    model_config = ConfigDict(extra="forbid")

    run_id: int
    piste_ids: PisteIds
    revision: Revision


class LapPisteIn(Schema):
    model_config = ConfigDict(extra="forbid")

    piste_ids: PisteIds


class LapIn(Schema):
    model_config = ConfigDict(extra="forbid")

    time: Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
    lifts: Annotated[list[int], Field(min_length=1, max_length=3)]
    pistes: Annotated[list[LapPisteIn], Field(max_length=10)]
    revision: Revision


class SwapPisteIn(Schema):
    model_config = ConfigDict(extra="forbid")

    piste_ids: PisteIds
    revision: Revision


def _rides(request, activity):
    """Every run of the day with its rides, and the revision to send with a change of them."""
    # Read before the rides: a change in between makes the revision old, never the rides
    revision = ride_edits.revision(activity)
    bounds = days.season_of(activity)[1]
    rides = days.day_rides(request.scope, request.user, [activity.pk], bounds, place_names=True)
    found = rides[activity.pk]
    laps = request.scope.mine(Lap).filter(activity=activity).order_by("lap_index")
    lift_ids = {lift["lift_id"] for lap in found.values() for lift in lap["lifts"]}
    minutes = dict(request.scope.shared(Aerialway).filter(pk__in=lift_ids).values_list("pk", "aerialway_duration"))
    corrected = ride_edits.corrected_ride_ids(activity)

    def listed(rides):
        return [
            {**lift, "at": lift["started_at"], "corrected": lift["ride_id"] in corrected} for lift in rides["lifts"]
        ]

    runs, start = [], activity.start_time
    for lap in laps:
        ride = found[lap.pk]
        lifts = listed(ride)
        add_at = start
        # A lift is added before the run: rides after it, at the end of the day, do not count here
        before = [lift for lift in lifts if lift["at"] < ride_edits.lap_end(lap)]
        if before:
            after = before[-1]["at"] + timedelta(minutes=minutes[before[-1]["lift_id"]] or 1)
            add_at = max(start, min(after, lap.start_time))
        runs.append(
            {
                "id": lap.pk,
                "from": start,
                "started_at": lap.start_time,
                "until": ride_edits.lap_end(lap),
                "add_at": add_at,
                "start": {"lat": round(lap.start_position.y, 3), "lon": round(lap.start_position.x, 3)},
                "lifts": lifts,
                "pistes": ride["pistes"],
            }
        )
        start = ride_edits.lap_end(lap)
    # What is keyed by (lap id, minute) is an added lap
    added = sorted((key for key in found if isinstance(key, tuple)), key=lambda key: (key[1], key[0]))
    added = [
        {"at": int(key[1].timestamp()), "lifts": listed(found[key]), "pistes": found[key]["pistes"]} for key in added
    ]
    return {"revision": revision, "runs": runs, "laps": added}


@contextmanager
def _refusals():
    try:
        yield
    except ride_edits.Busy:
        raise ApiError(409, "day_busy") from None
    except ride_edits.Changed:
        raise ApiError(409, "day_changed") from None
    except ride_edits.OutsideRun:
        raise ApiError(422, "outside_run") from None
    except ride_edits.NotOnePiste:
        raise ApiError(422, "not_one_piste") from None
    except ride_edits.AlreadyInRun:
        raise ApiError(422, "already_in_run") from None
    except ride_edits.NoRoom:
        raise ApiError(422, "no_room") from None
    except ride_edits.Gone:
        raise Http404 from None


def _time(value):
    return None if value is None else time.fromisoformat(value)


def _run(request, activity, run_id):
    return request.scope.get(Lap, pk=run_id, activity=activity)


def _ways(request, piste_ids):
    """The pistes of the ids, or 404 if one of them is none."""
    ids = set(piste_ids)
    pistes = list(request.scope.shared(Piste).filter(pk__in=ids).select_related("way"))
    if len(pistes) != len(ids):
        raise Http404
    return pistes


@router.get("/days/{day_id}/rides", response=RidesOut, by_alias=True)
def get_rides(request, day_id: int):
    return _rides(request, _day(request, day_id))


@router.get("/days/{day_id}/runs/{run_id}/lifts", response=list[NearbyLiftOut])
def list_nearby_lifts(request, day_id: int, run_id: int):
    """The lifts near the start of the run, nearest first. ``counts``: false for a type the user leaves out."""
    # Lifts that are gone from the map are offered for the days on which they still existed
    activity = _day(request, day_id)
    lap = _run(request, activity, run_id)
    on_day = request.scope.mine(LiftRide).filter(lap__activity=activity).values_list("aerialway_id", flat=True)
    excluded = LiftFilterConfig.get_excluded_lift_types(request.user)
    return [
        {
            "id": pk,
            "name": None if not name or name.startswith(area_maps.NO_NAME) else name,
            "type": kind,
            "metres": round(metres),
            "counts": kind not in excluded,
        }
        for pk, name, kind, metres in lifts_near(lap.start_position, local_date(activity), on_day)
    ]


# Every id of a request is looked up before the write, so that an id that isn't the day's is 404 and never 409


@router.post("/days/{day_id}/rides/lifts", response={201: AddedRideOut, 409: ErrorOut}, by_alias=True)
def add_lift_ride(request, day_id: int, data: AddRideIn):
    """``time`` is the local time of day, on the date that puts it within the run."""
    activity = _day(request, day_id)
    lap = _run(request, activity, data.run_id)
    lift = request.scope.get(Aerialway, pk=data.lift_id)
    with _refusals():
        ride = ride_edits.add_lift_ride(
            request.user, activity.pk, lap.pk, lift, _time(data.time), data.uphill, seen=data.revision
        )
    return Status(201, {**_rides(request, _day(request, day_id)), "ride_id": ride.pk})


@router.patch("/days/{day_id}/rides/lifts/{ride_id}", response={200: RidesOut, 409: ErrorOut}, by_alias=True)
def change_lift_ride(request, day_id: int, ride_id: int, data: EditRideIn):
    activity = _day(request, day_id)
    ride = request.scope.get(LiftRide, pk=ride_id, lap__activity=activity)
    lift = None if data.lift_id is None else request.scope.get(Aerialway, pk=data.lift_id)
    with _refusals():
        ride_edits.edit_lift_ride(
            request.user,
            activity.pk,
            ride.pk,
            aerialway=lift,
            time_of_day=_time(data.time),
            uphill=data.uphill,
            seen=data.revision,
        )
    return _rides(request, _day(request, day_id))


@router.delete("/days/{day_id}/rides/lifts/{ride_id}", response={200: RidesOut, 409: ErrorOut}, by_alias=True)
def remove_lift_ride(request, day_id: int, ride_id: int, revision: Revision):
    activity = _day(request, day_id)
    ride = request.scope.get(LiftRide, pk=ride_id, lap__activity=activity)
    with _refusals():
        ride_edits.delete_lift_ride(request.user, activity.pk, ride.pk, seen=revision)
    return _rides(request, _day(request, day_id))


@router.get("/days/{day_id}/runs/{run_id}/pistes", response=list[NearbyPisteOut])
def list_nearby_pistes(request, day_id: int, run_id: int):
    """The whole pistes near the run, the best match first. ``metres``: how far the piste is from the run."""
    # Pistes that are gone from the map are offered for the days on which they still existed
    activity = _day(request, day_id)
    lap = _run(request, activity, run_id)
    return [{**item, "metres": round(item["metres"])} for item in ride_edits.nearby_pistes(activity, lap)]


@router.post("/days/{day_id}/rides/pistes", response={201: RidesOut, 409: ErrorOut}, by_alias=True)
def add_piste_ride(request, day_id: int, data: AddPisteIn):
    """One ride on each way of one piste, from the start of the run."""
    activity = _day(request, day_id)
    lap = _run(request, activity, data.run_id)
    pistes = _ways(request, data.piste_ids)
    with _refusals():
        ride_edits.add_piste(request.user, activity.pk, lap.pk, pistes, seen=data.revision)
    return Status(201, _rides(request, _day(request, day_id)))


@router.put("/days/{day_id}/runs/{run_id}/pistes/{piste_id}", response={200: RidesOut, 409: ErrorOut}, by_alias=True)
def swap_piste_ride(request, day_id: int, run_id: int, piste_id: int, data: SwapPisteIn):
    """Put another piste in place of the one that ``piste_id`` is part of."""
    activity = _day(request, day_id)
    lap = _run(request, activity, run_id)
    if not ride_edits.piste_rides_of(lap, piste_id):
        raise Http404
    pistes = _ways(request, data.piste_ids)
    with _refusals():
        ride_edits.swap_piste(request.user, activity.pk, lap.pk, piste_id, pistes, seen=data.revision)
    return _rides(request, _day(request, day_id))


@router.delete("/days/{day_id}/runs/{run_id}/pistes/{piste_id}", response={200: RidesOut, 409: ErrorOut}, by_alias=True)
def remove_piste(request, day_id: int, run_id: int, piste_id: int, revision: Revision):
    """All rides of the whole piste in the run. ``piste_id`` is any of its ``piste_ids``."""
    activity = _day(request, day_id)
    lap = _run(request, activity, run_id)
    if not ride_edits.piste_rides_of(lap, piste_id):
        raise Http404
    with _refusals():
        ride_edits.delete_piste(request.user, activity.pk, lap.pk, piste_id, seen=revision)
    return _rides(request, _day(request, day_id))


@router.get("/days/{day_id}/lifts/{lift_id}/pistes", response=list[NearbyPisteOut])
def list_lift_pistes(request, day_id: int, lift_id: int):
    """The whole pistes within 2 km of the lift's top, nearest first. ``metres``: how near the piste comes to it."""
    activity = _day(request, day_id)
    lift = request.scope.get(Aerialway, pk=lift_id)
    return [{**item, "metres": round(item["metres"])} for item in ride_edits.pistes_of_lift(activity, lift)]


def _lap_parts(request, data):
    """(lifts, pistes) of the ids, or 404 if one of them is none."""
    lifts = [request.scope.get(Aerialway, pk=lift_id) for lift_id in data.lifts]
    return lifts, [_ways(request, piste.piste_ids) for piste in data.pistes]


def _added_lap(activity, at):
    if ride_edits.added_lap(activity, at) is None:
        raise Http404


@router.post("/days/{day_id}/laps", response={201: RidesOut, 409: ErrorOut}, by_alias=True)
def add_lap(request, day_id: int, data: LapIn):
    """A lap that the recording missed. ``time``: about when, as local time of day, on a date of the recording."""
    activity = _day(request, day_id)
    lifts, pistes = _lap_parts(request, data)
    with _refusals():
        ride_edits.add_lap(request.user, activity.pk, lifts, pistes, _time(data.time), seen=data.revision)
    return Status(201, _rides(request, _day(request, day_id)))


@router.put("/days/{day_id}/laps/{at}", response={200: RidesOut, 409: ErrorOut}, by_alias=True)
def change_lap(request, day_id: int, at: int, data: LapIn):
    """Put this lap in place of the added one at the minute ``at``."""
    activity = _day(request, day_id)
    _added_lap(activity, at)
    lifts, pistes = _lap_parts(request, data)
    with _refusals():
        ride_edits.replace_lap(request.user, activity.pk, at, lifts, pistes, _time(data.time), seen=data.revision)
    return _rides(request, _day(request, day_id))


@router.delete("/days/{day_id}/laps/{at}", response={200: RidesOut, 409: ErrorOut}, by_alias=True)
def remove_lap(request, day_id: int, at: int, revision: Revision):
    activity = _day(request, day_id)
    _added_lap(activity, at)
    with _refusals():
        ride_edits.delete_lap(request.user, activity.pk, at, seen=revision)
    return _rides(request, _day(request, day_id))
