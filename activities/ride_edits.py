"""Manual corrections of a day's rides, the only writes of the old page and of the API.

Each write is one transaction: the ride, its log row (ADR-0011), the day's flag and lift count, and its badges, or
none of them. It locks the user's row and then the day, so that the user's corrections, and a re-parse of the day,
wait for each other instead of overwriting each other.
"""

from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone as dt_timezone
from itertools import zip_longest
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.contrib.auth.models import User
from django.core.cache import caches
from django.core.cache.backends.db import DatabaseCache
from django.db import OperationalError, connection, transaction
from django.db.models import DateTimeField, ExpressionWrapper, F, Prefetch

from osm import area_map, history, piste_places
from osm.models import Aerialway, Piste, Station
from osm.nearby import along, gone_parts, pistes_from, pistes_near

from .activity_parser import NEWER_PISTE_METERS, REDRAWN_PISTE_SHARE, _leg_uphill, _stations_along_lifts
from .added_laps import added_pistes, lap_keys, minute_of
from .badges import assign_badges, ridden_lines, schedule_badge_refresh
from .corrections import record, snapshot
from .days import _counted_q, _day_piste_rides, _text, _whole_pistes
from .models import Activity, Lap, LiftRide, PisteRide, RideCorrection
from .utils import completeness_cache
from .utils.seasons import activity_timezone, local_date

LOCK_TIMEOUT = "3s"
# lock_not_available (the timeout) and deadlock_detected (with a re-parse of another day)
LOCK_ERRORS = ("55P03", "40P01")


class Busy(Exception):
    """The day is being written by someone else, or is not parsed yet. Nothing was written."""


class Changed(Exception):
    """The day is not at the revision the writer has seen."""


class OutsideRun(Exception):
    """The time of day is not within the run."""


class NotOnePiste(Exception):
    """The ways are not all of one piste that a ride can be added to."""


class AlreadyInRun(Exception):
    """The run has the piste already, so that nothing would change."""


class NoRoom(Exception):
    """The minute of an added lap is in a run, a ride or another recording, or the day has no run.

    Also: a lift would join an added lap.
    """


class Gone(Exception):
    """The day, or the "ride", the "lap" or the "target" lap of a move, is not the user's any more."""


def revision(activity):
    """Changes with every parse (the version) and every correction (the id of the last log row)."""
    last = RideCorrection.objects.filter(activity=activity).order_by("-pk").values_list("pk", flat=True).first()
    return f"{activity.version}-{last or 0}"


def corrected_ride_ids(activity):
    """Ids of the rides that the user has added or edited. Read for display only, never re-applied."""
    kinds = (RideCorrection.Kind.LIFT_ADD, RideCorrection.Kind.LIFT_EDIT)
    return set(RideCorrection.objects.filter(activity=activity, kind__in=kinds).values_list("ride_id", flat=True))


def lap_end(lap):
    return lap.end_time or lap.start_time + lap.total_elapsed_time


def _of_run(ride):
    """A ride as ``added_laps.lap_keys`` takes a lift ride."""
    lap = ride.lap
    return lap.pk, lap.start_time, lap.end_time, lap.total_elapsed_time, ride.timestamp


def _keys(activity_id, lifts, pistes):
    """``added_laps.lap_keys`` of the day's rides."""
    kinds = (RideCorrection.Kind.PISTE_ADD, RideCorrection.Kind.LIFT_ADD)
    rows = RideCorrection.objects.filter(activity=activity_id, kind__in=kinds)
    added = added_pistes(rows.values_list("activity_id", "kind", "ride_id", "after"))
    piste_rides = [(*_of_run(ride), added(activity_id, ride.pk, ride.timestamp)) for ride in pistes]
    return lap_keys(map(_of_run, lifts), piste_rides)


def _check_no_added_lap(activity, timestamp):
    """``NoRoom`` for the minute of an added lap: a lift put there would be a part of it."""
    pistes = list(PisteRide.objects.filter(lap__activity=activity).select_related("lap"))
    keys = _keys(activity.pk, (), pistes)[1]
    if any(isinstance(key, tuple) and key[1] == minute_of(timestamp) for key in keys):
        raise NoRoom


def _run_pistes(lap):
    """The piste rides of the run itself, without those of added laps."""
    rides = list(PisteRide.objects.filter(lap=lap).select_related("lap", "piste__way").order_by("timestamp", "id"))
    keys = _keys(lap.activity_id, (), rides)[1]
    return [ride for ride, key in zip(rides, keys) if key == lap.pk]


def piste_rides_of(lap, piste_id):
    """The rides of the run on any way of the whole piste that the way ``piste_id`` is part of."""
    rides = _run_pistes(lap)
    ways = {ride.piste_id for ride in rides} | {piste_id}
    cutoff = history.cutoff()
    if cutoff:
        # From the same ways as there: gone ones join only if the user rode them, on this day or another
        mine = PisteRide.objects.filter(lap__activity__user=lap.activity.user_id)
        _, ways = _day_piste_rides(mine, [lap.activity_id], cutoff)
    whole = _whole_pistes(ways, cutoff)
    wanted = whole.get(piste_id, piste_id)
    return [ride for ride in rides if whole.get(ride.piste_id, ride.piste_id) == wanted]


def _ridden_gone(user_id, cutoff):
    """Ids of the ways that are gone from OSM and that the user has ridden, which still join parts of a piste."""
    if not cutoff:
        return set()
    mine = PisteRide.objects.filter(lap__activity__user=user_id, piste__verified_on__lt=cutoff)
    return set(mine.values_list("piste_id", flat=True))


def nearby_pistes(activity, lap):
    """The whole pistes near a run, the best match first: ``{piste_ids, name, ref, difficulty, metres}``.

    ``piste_ids`` are all counted ways, also those that are further away. ``metres`` is that of the nearest way, by
    ``osm.nearby.pistes_near``.
    """

    def find(day, redrawn, on_day):
        return pistes_near(lap.geom, lap.start_position, day, redrawn, on_day)

    return _whole_pistes_found(activity, find, lap.geom, lap.start_position)


def lift_top(lift):
    """The position of the station at which the lift arrives going up, or None for a lift without stations."""
    stations = Prefetch("station_nodes", Station.objects.select_related("node"))
    ordered = _stations_along_lifts(Aerialway.objects.filter(pk=lift.pk).prefetch_related(stations))[lift.pk]
    if not ordered:
        return None
    first, last = ordered[0], ordered[-1]
    return (last if _leg_uphill(first, last) else first).node.geom


def pistes_of_lift(activity, lift):
    """As ``nearby_pistes``, around the top of the lift: ``metres`` is how near the nearest way comes to it."""
    top = lift_top(lift)
    if top is None:
        return []

    def find(day, redrawn, on_day):
        return pistes_from(top, day, redrawn, on_day)

    return _whole_pistes_found(activity, find, None, top)


def _whole_pistes_found(activity, find, line, start):
    """The whole pistes of the ways that ``find`` gives, ``line`` and ``start``: where it has looked."""
    cutoff = history.cutoff()
    day = local_date(activity)
    on_day = set()
    if cutoff:
        on_day = set(PisteRide.objects.filter(lap__activity=activity).values_list("piste_id", flat=True))
    redrawn = (NEWER_PISTE_METERS, REDRAWN_PISTE_SHARE)
    found = find(day, redrawn, on_day)
    counted = Piste.objects.filter(_counted_q())
    near = list(counted.filter(pk__in=list(found)))
    ids = {piste.pk for piste in near}
    if cutoff:
        # Other parts of a piste that is gone, further from the run, existed with it
        names = [piste.name for piste in near if piste.name]
        refs = [piste.ref for piste in near if piste.ref]
        ids |= set(
            counted.filter(pk__in=gone_parts(line, start, names, refs, day, redrawn)).values_list("pk", flat=True)
        )
    # Gone ways the user has ridden join parts here as on the day and in ``_check_one_piste``, but are not offered
    whole = _whole_pistes(ids | _ridden_gone(activity.user_id, cutoff), cutoff)
    keys = {whole.get(piste.pk, piste.pk) for piste in near}
    parts = {part for part, key in whole.items() if key in keys} | {piste.pk for piste in near}
    if cutoff:
        lost = Piste.objects.filter(pk__in=list(parts - ids), verified_on__lt=cutoff)
        parts -= set(lost.values_list("pk", flat=True))
    # The grade is that of the whole piste as on the area's page, also of parts that don't count
    graded = defaultdict(list)
    ways = Piste.objects.filter(pk__in=list(parts), piste_type__in=("downhill", "connection"))
    ways = ways.exclude(piste_difficulty="freeride").exclude(piste_grooming="backcountry")
    for pk, length, difficulty in ways.order_by("pk").values_list("pk", "length", "piste_difficulty"):
        graded[whole.get(pk, pk)].append((length, difficulty))
    groups = defaultdict(list)
    for piste in counted.filter(pk__in=list(parts)).order_by("pk"):
        groups[whole.get(piste.pk, piste.pk)].append(piste)
    # A piste can have two names: that of its longest way, of two as long that of the lowest, as on the day's page
    longest = {key: sorted(ways, key=lambda piste: (-(piste.length or 0), piste.pk)) for key, ways in groups.items()}
    unnamed = {
        key for key, ways in groups.items() if key in keys and not any(_text(p.name) or _text(p.ref) for p in ways)
    }
    places = piste_places.of_ways({**{piste.pk: piste.pk for piste in near}, **whole}, unnamed, cutoff)
    result = [
        {
            **piste_places.fields(places.get(key)),
            "piste_ids": [piste.pk for piste in ways],
            "name": next(filter(None, (_text(piste.name) for piste in longest[key])), None),
            "ref": next(filter(None, (_text(piste.ref) for piste in longest[key])), None),
            "difficulty": area_map.shown_grade(graded[key]),
            "metres": min(found[piste.pk] for piste in ways if piste.pk in found),
        }
        for key, ways in groups.items()
        if key in keys
    ]
    return sorted(result, key=lambda item: (item["metres"], item["piste_ids"][0]))


def _addable(piste):
    return (
        piste.piste_type == "downhill"
        and piste.piste_difficulty != "freeride"
        and piste.piste_grooming != "backcountry"
    )


def _removed_from(activity, lap):
    """Ids of the ways that a correction has taken off this run."""
    kinds = (RideCorrection.Kind.PISTE_DELETE, RideCorrection.Kind.PISTE_EDIT)
    rows = RideCorrection.objects.filter(activity=activity, activity_version=activity.version, kind__in=kinds)
    return {
        before["piste"]
        for before in rows.values_list("before", flat=True)
        if before and before["lap_index"] == lap.lap_index
    }


def _check_one_piste(user, activity, lap, pistes, ridden):
    """``NotOnePiste`` unless the ways are all of one whole piste, downhill, not freeride or backcountry.

    Ways that are on the run (``ridden``), or that a correction took off it, can be put back whatever they are.
    """
    others = [piste for piste in pistes if not _addable(piste)]
    if others:
        allowed = ridden | _removed_from(activity, lap)
        if any(piste.pk not in allowed for piste in others):
            raise NotOnePiste
    if len(pistes) == 1:
        return
    cutoff = history.cutoff()
    whole = _whole_pistes({piste.pk for piste in pistes} | _ridden_gone(user.pk, cutoff), cutoff)
    if len({whole.get(piste.pk, piste.pk) for piste in pistes}) != 1:
        raise NotOnePiste


def _ridden_ways(lap):
    return {ride.piste_id for ride in _run_pistes(lap)}


def _new_ways(lap, pistes, present):
    """The ways not in ``present``, in the order of the run."""
    wanted = {piste.pk: piste for piste in pistes if piste.pk not in present}
    return [wanted[pk] for pk in along(lap.geom, lap.start_position, wanted)]


def _in_run(lap, first, index):
    """The time of the way ``index`` of a piste from ``first`` on: one second apart, and not past the end of the run."""
    return min(first + timedelta(seconds=index), lap_end(lap))


def add_piste(user, activity_id, lap_id, pistes, seen):
    """One ride per way, one second apart from the start of the run. Ways that the run has already stay as they are."""
    with _correction(user, activity_id, seen) as activity:
        lap = _lap_of(lap_id, activity)
        ridden = _ridden_ways(lap)
        _check_one_piste(user, activity, lap, pistes, ridden)
        new = _new_ways(lap, pistes, ridden)
        if not new:
            raise AlreadyInRun
        for index, piste in enumerate(new):
            ride = PisteRide.objects.create(lap=lap, piste=piste, timestamp=_in_run(lap, lap.start_time, index))
            record(activity, RideCorrection.Kind.PISTE_ADD, ride.pk, None, snapshot(ride))


def swap_piste(user, activity_id, lap_id, piste_id, pistes, seen):
    """Put the ways in place of the whole piste that ``piste_id`` is part of, from the time of its first ride on."""
    with _correction(user, activity_id, seen) as activity:
        lap = _lap_of(lap_id, activity)
        old = piste_rides_of(lap, piste_id)
        if not old:
            raise Gone("ride")
        ridden = _ridden_ways(lap)
        _check_one_piste(user, activity, lap, pistes, ridden)
        replaced = {ride.pk for ride in old}
        elsewhere = {ride.piste_id for ride in _run_pistes(lap) if ride.pk not in replaced}
        new = _new_ways(lap, pistes, elsewhere)
        if not new or {piste.pk for piste in new} == {ride.piste_id for ride in old}:
            raise AlreadyInRun
        start = old[0].timestamp
        for index, (ride, piste) in enumerate(zip_longest(old, new)):
            if piste is None:
                _delete_piste_rides(activity, [ride])
                continue
            before = snapshot(ride) if ride else None
            ride = ride or PisteRide(lap=lap)
            ride.piste, ride.timestamp = piste, _in_run(lap, start, index)
            ride.save()
            kind = RideCorrection.Kind.PISTE_EDIT if before else RideCorrection.Kind.PISTE_ADD
            record(activity, kind, ride.pk, before, snapshot(ride))


def _old_page_zone(activity):
    try:
        return ZoneInfo(activity.timezone) if activity.timezone else dt_timezone.utc
    except (ZoneInfoNotFoundError, ValueError):
        return dt_timezone.utc


def _on_start_date(activity, time_of_day):
    """The old page's rule, which accepts any time: on the day's local date, without a timezone as UTC."""
    zone = _old_page_zone(activity)
    date = activity.start_time.astimezone(zone).date()
    return datetime.combine(date, time_of_day, zone).astimezone(dt_timezone.utc)


def _unchanged(activity, ride, time_of_day, seen):
    """Whether ``time_of_day``, given without seconds, is the minute the ride already has.

    The old page shows and sends the minute only. Setting it again would cut the seconds, and a ride taken at the end
    of a run would then be before that end.
    """
    zone = activity_timezone(activity) if seen is not None else _old_page_zone(activity)
    shown = ride.timestamp.astimezone(zone)
    return not time_of_day.second and (shown.hour, shown.minute) == (time_of_day.hour, time_of_day.minute)


def _within_run(activity, lap, time_of_day):
    """The instant of a local time of day, on the date that puts it within the run, or ``OutsideRun``.

    A run lasts from the end of the run before, or the start of the day, to its own end, the last one to the end of
    the recording: a lift can be taken after it.
    """
    zone = activity_timezone(activity)
    before = Lap.objects.filter(activity=activity, lap_index__lt=lap.lap_index).order_by("-lap_index").first()
    first = lap_end(before) if before else activity.start_time
    first, last = first.replace(second=0, microsecond=0), lap_end(lap)
    if not Lap.objects.filter(activity=activity, lap_index__gt=lap.lap_index).exists():
        last = max(last, activity.start_time + activity.total_elapsed_time)
    date = first.astimezone(zone).date()
    while date <= last.astimezone(zone).date():
        moment = datetime.combine(date, time_of_day, zone).astimezone(dt_timezone.utc)
        if first <= moment <= last:
            return moment
        date += timedelta(days=1)
    raise OutsideRun


def _instant(activity, lap, time_of_day, seen):
    # Only the old page sends no revision
    return _within_run(activity, lap, time_of_day) if seen is not None else _on_start_date(activity, time_of_day)


def _lock_activity(activity_id, user):
    """The user's activity, row-locked until the transaction ends, or None. Lock it before its rides, as the parser does."""
    # no_key: a re-parse of another day may insert rows pointing at this activity; their FK check must not wait (deadlock)
    return Activity.objects.select_for_update(no_key=True).filter(pk=activity_id, user=user).first()


def _lock_cache_version(user_id):
    """Lock the version of the user's cached results, which every write below replaces.

    An import of another day holds that row of the cache table until its end. Met there, the lock timeout would be
    dropped silently by the database cache, and the bump after the commit would wait without one.
    """
    backend = caches["default"]
    if not isinstance(backend, DatabaseCache):
        return
    key = backend.make_key(completeness_cache._version_key(user_id))
    with connection.cursor() as cursor:
        table = connection.ops.quote_name(backend._table)
        cursor.execute(f"SELECT 1 FROM {table} WHERE cache_key = %s FOR UPDATE", [key])


@contextmanager
def _correction(user, activity_id, seen):
    """The locked day, for one correction. ``seen`` is the revision the writer has seen, or None (the old page)."""
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
            # The user before the day: the badges of one day write rows that point at the user's other days
            owner = User.objects.select_for_update(no_key=True).filter(pk=user.pk).first()
            # None for both when the account or the day was deleted while this waited
            activity = owner and _lock_activity(activity_id, user)
            if activity is None:
                raise Gone("activity")
            if seen is not None:
                if activity.processed_on is None:
                    raise Busy
                if seen != revision(activity):
                    raise Changed
            _lock_cache_version(user.pk)
            ridden = ridden_lines(activity.pk)
            yield activity
            _finish(activity, ridden)
    # Outside the transaction: inside, it is broken by then
    except OperationalError as error:
        if getattr(error.__cause__, "sqlstate", None) in LOCK_ERRORS:
            raise Busy from None
        raise


def _finish(activity, ridden):
    """What follows from any change of the rides. ``ridden`` is ``ridden_lines`` from before it."""
    activity.manually_modified = True
    # Saves the whole row, so it must be the locked one
    activity.set_num_lift_rides()
    assign_badges(activity)
    areas = [activity.ski_area_id]
    schedule_badge_refresh(activity.user_id, activity.start_time, activity.timezone, areas, activity.geom, True, ridden)


def _ride_of(ride_id, activity):
    """The ride, read after the lock: a re-parse or another correction may have replaced it."""
    ride = LiftRide.objects.filter(id=ride_id, lap__activity_id=activity.pk).select_related("lap").first()
    if ride is None:
        raise Gone("ride")
    return ride


def _lap_of(lap_id, activity, what="lap"):
    lap = Lap.objects.filter(id=lap_id, activity_id=activity.pk).first()
    if lap is None:
        raise Gone(what)
    return lap


def add_lift_ride(user, activity_id, lap_id, aerialway, time_of_day, uphill, seen=None):
    with _correction(user, activity_id, seen) as activity:
        lap = _lap_of(lap_id, activity)
        timestamp = _instant(activity, lap, time_of_day, seen)
        _check_no_added_lap(activity, timestamp)
        ride = LiftRide.objects.create(aerialway=aerialway, timestamp=timestamp, lap=lap, uphill=uphill)
        record(activity, RideCorrection.Kind.LIFT_ADD, ride.pk, None, snapshot(ride))
    return ride


def edit_lift_ride(
    user, activity_id, ride_id, *, aerialway=None, time_of_day=None, uphill=None, lap_id=None, seen=None
):
    """Change what is given. ``lap_id`` moves the ride to another run of the same day."""
    with _correction(user, activity_id, seen) as activity:
        ride = _ride_of(ride_id, activity)
        target = _lap_of(lap_id, activity, "target") if lap_id else None
        before = snapshot(ride)
        held = ride.lap_id, minute_of(ride.timestamp)
        if aerialway:
            ride.aerialway = aerialway
        if target:
            ride.lap = target
        if time_of_day is not None and not _unchanged(activity, ride, time_of_day, seen):
            ride.timestamp = _instant(activity, ride.lap, time_of_day, seen)
        if uphill is not None:
            ride.uphill = uphill
        # A ride of an added lap may be changed where it is
        if (ride.lap_id, minute_of(ride.timestamp)) != held:
            _check_no_added_lap(activity, ride.timestamp)
        ride.save()
        record(activity, RideCorrection.Kind.LIFT_EDIT, ride.pk, before, snapshot(ride))


def delete_lift_ride(user, activity_id, ride_id, seen=None):
    with _correction(user, activity_id, seen) as activity:
        ride = _ride_of(ride_id, activity)
        record(activity, RideCorrection.Kind.LIFT_DELETE, ride.pk, snapshot(ride), None)
        ride.delete()


def _delete_piste_rides(activity, rides):
    for ride in rides:
        record(activity, RideCorrection.Kind.PISTE_DELETE, ride.pk, snapshot(ride), None)
        ride.delete()


def delete_piste_ride(user, activity_id, ride_id):
    """One way of a piste, as the old page lists them."""
    with _correction(user, activity_id, None) as activity:
        ride = PisteRide.objects.filter(id=ride_id, lap__activity_id=activity.pk).select_related("lap").first()
        if ride is None:
            raise Gone("ride")
        _delete_piste_rides(activity, [ride])


def delete_piste(user, activity_id, lap_id, piste_id, seen):
    """All rides of a whole piste in a run."""
    with _correction(user, activity_id, seen) as activity:
        rides = piste_rides_of(_lap_of(lap_id, activity), piste_id)
        if not rides:
            raise Gone("ride")
        _delete_piste_rides(activity, rides)


def _lap_minute(activity, time_of_day):
    """The instant of a local time of day, on one of the dates of the recording: that nearest to it."""
    zone = activity_timezone(activity)
    start, end = activity.start_time, activity.start_time + activity.total_elapsed_time
    first, last = start.astimezone(zone).date(), end.astimezone(zone).date()
    dates = [first + timedelta(days=days) for days in range((last - first).days + 1)]
    moments = [datetime.combine(date, time_of_day, zone).astimezone(dt_timezone.utc) for date in dates]
    return min(moments, key=lambda moment: (max(start - moment, moment - end, timedelta()), moment))


def _check_room(activity, laps, minute):
    """``NoRoom`` unless the whole minute is outside every run, ride and other recording of the user."""
    until = minute + timedelta(minutes=1)
    if not laps or any(lap.start_time < until and lap_end(lap) >= minute for lap in laps):
        raise NoRoom
    ridden = {"lap__activity__user": activity.user_id, "timestamp__gte": minute, "timestamp__lt": until}
    if LiftRide.objects.filter(**ridden).exists() or PisteRide.objects.filter(**ridden).exists():
        raise NoRoom
    others = Activity.objects.filter(user=activity.user_id, start_time__lt=until).exclude(pk=activity.pk)
    end = ExpressionWrapper(F("start_time") + F("total_elapsed_time"), output_field=DateTimeField())
    if others.annotate(end=end).filter(end__gte=minute).exists():
        raise NoRoom


def _write_lap(user, activity, lifts, pistes, time_of_day):
    """The rides of one added lap: the lifts, then the ways of each piste as met from the top of the last lift."""
    minute = _lap_minute(activity, time_of_day)
    laps = list(Lap.objects.filter(activity=activity).order_by("lap_index"))
    _check_room(activity, laps, minute)
    # The next run holds them, after the last run that one
    lap = next((lap for lap in laps if lap.start_time > minute), laps[-1])
    ridden = _ridden_ways(lap)
    top = lift_top(lifts[-1]) or lap.start_position
    ways = {}
    for piste in pistes:
        _check_one_piste(user, activity, lap, piste, ridden)
        new = {way.pk: way for way in piste if way.pk not in ways}
        ways.update((pk, new[pk]) for pk in along(None, top, new))
    rides = [LiftRide(lap=lap, aerialway=lift, uphill=True) for lift in lifts]
    rides += [PisteRide(lap=lap, piste=way) for way in ways.values()]
    for index, ride in enumerate(rides):
        ride.timestamp = minute + timedelta(minutes=1) * index / len(rides)
        ride.save()
        kind = RideCorrection.Kind.LIFT_ADD if isinstance(ride, LiftRide) else RideCorrection.Kind.PISTE_ADD
        record(activity, kind, ride.pk, None, snapshot(ride))


def added_lap(activity, at):
    """(lift rides, piste rides) of the added lap at the minute ``at``, in epoch seconds, or None.

    None also if one of its rides was not added by hand.
    """
    if at % 60:
        return None
    try:
        minute = datetime.fromtimestamp(at, dt_timezone.utc)
        within = {"lap__activity": activity, "timestamp__gte": minute, "timestamp__lt": minute + timedelta(minutes=1)}
    except (OverflowError, ValueError, OSError):
        return None
    lifts = list(LiftRide.objects.filter(**within).select_related("lap", "aerialway__way").order_by("timestamp", "id"))
    pistes = list(PisteRide.objects.filter(**within).select_related("lap", "piste__way").order_by("timestamp", "id"))
    keys = _keys(activity.pk, lifts, pistes)
    found = []
    for rides, rides_keys, kind in zip(
        (lifts, pistes), keys, (RideCorrection.Kind.LIFT_ADD, RideCorrection.Kind.PISTE_ADD)
    ):
        rides = [ride for ride, key in zip(rides, rides_keys) if key != ride.lap_id]
        rows = RideCorrection.objects.filter(activity=activity, kind=kind, ride_id__in=[ride.pk for ride in rides])
        if {ride.pk for ride in rides} - set(rows.values_list("ride_id", flat=True)):
            return None
        found.append(rides)
    return tuple(found) if found[1] else None


def _remove_lap(activity, at):
    found = added_lap(activity, at)
    if found is None:
        raise Gone("lap")
    lifts, pistes = found
    for ride in lifts:
        record(activity, RideCorrection.Kind.LIFT_DELETE, ride.pk, snapshot(ride), None)
        ride.delete()
    _delete_piste_rides(activity, pistes)


def add_lap(user, activity_id, lifts, pistes, time_of_day, seen):
    """A lap that the recording missed: ``lifts`` in order, ``pistes`` each a list of the ways of one piste."""
    with _correction(user, activity_id, seen) as activity:
        _write_lap(user, activity, lifts, pistes, time_of_day)


def replace_lap(user, activity_id, at, lifts, pistes, time_of_day, seen):
    with _correction(user, activity_id, seen) as activity:
        _remove_lap(activity, at)
        _write_lap(user, activity, lifts, pistes, time_of_day)


def delete_lap(user, activity_id, at, seen):
    with _correction(user, activity_id, seen) as activity:
        _remove_lap(activity, at)
