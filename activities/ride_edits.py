"""Manual corrections of a day's rides, the only writes of the old page and of the API.

Each write is one transaction: the ride, its log row (ADR-0011), the day's flag and lift count, and its badges, or
none of them. It locks the user's row and then the day, so that the user's corrections, and a re-parse of the day,
wait for each other instead of overwriting each other.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.contrib.auth.models import User
from django.core.cache import caches
from django.core.cache.backends.db import DatabaseCache
from django.db import OperationalError, connection, transaction

from osm import history

from .badges import assign_badges, schedule_badge_refresh
from .corrections import record, snapshot
from .days import _day_piste_rides, _whole_pistes
from .models import Activity, Lap, LiftRide, PisteRide, RideCorrection
from .utils import completeness_cache
from .utils.seasons import activity_timezone

LOCK_TIMEOUT = "3s"
# lock_not_available (the timeout) and deadlock_detected (with a re-parse of another day)
LOCK_ERRORS = ("55P03", "40P01")


class Busy(Exception):
    """The day is being written by someone else, or is not parsed yet. Nothing was written."""


class Changed(Exception):
    """The day is not at the revision the writer has seen."""


class OutsideRun(Exception):
    """The time of day is not within the run."""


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


def piste_rides_of(lap, piste_id):
    """The rides of the lap on any way of the whole piste that the way ``piste_id`` is part of."""
    rides = list(PisteRide.objects.filter(lap=lap).select_related("lap", "piste__way").order_by("timestamp", "id"))
    # As on the Day page: an unnamed piste is its own
    named = {ride.piste_id for ride in rides if (ride.piste.name or "").strip() or (ride.piste.ref or "").strip()}
    cutoff = history.cutoff()
    if cutoff:
        # From the same ways as there: gone ones join only if the user rode them, on this day or another
        mine = PisteRide.objects.filter(lap__activity__user=lap.activity.user_id)
        _, named = _day_piste_rides(mine, [lap.activity_id], cutoff)
    elif named:
        named.add(piste_id)
    whole = _whole_pistes(named, cutoff) if named else {}
    wanted = whole.get(piste_id, piste_id)
    return [ride for ride in rides if whole.get(ride.piste_id, ride.piste_id) == wanted]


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
            yield activity
            _finish(activity)
    # Outside the transaction: inside, it is broken by then
    except OperationalError as error:
        if getattr(error.__cause__, "sqlstate", None) in LOCK_ERRORS:
            raise Busy from None
        raise


def _finish(activity):
    """What follows from any change of the rides."""
    activity.manually_modified = True
    # Saves the whole row, so it must be the locked one
    activity.set_num_lift_rides()
    assign_badges(activity)
    schedule_badge_refresh(activity.user_id, activity.start_time, activity.timezone, [activity.ski_area_id])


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
        if aerialway:
            ride.aerialway = aerialway
        if target:
            ride.lap = target
        if time_of_day is not None and not _unchanged(activity, ride, time_of_day, seen):
            ride.timestamp = _instant(activity, ride.lap, time_of_day, seen)
        if uphill is not None:
            ride.uphill = uphill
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
