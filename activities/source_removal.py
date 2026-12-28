"""Deleting one user's days of one source (ADR-0020): at disconnecting, and for everybody if Polar's agreement ends.

``remove`` is one transaction, so all of the days go or none. A day that has another copy comes back from it after the
commit. A file waits for that as a pending bulk file with ``processed_on``, which no new upload has: whatever stops
the run in between, the bulk import takes it, or the next removal. Of an error only the type is logged.
"""

import logging
from dataclasses import dataclass, field

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from allauth.socialaccount.models import SocialAccount

from core.models import DataDownload

from . import polar_history, polar_sync
from .badges import ridden_lines
from .ingest.uploads import import_upload, kept_files
from .models import (
    Activity,
    ActivitySource,
    IgnoredSource,
    LiftRide,
    PisteRide,
    PolarConnection,
    UploadedFile,
)
from .ride_edits import _lock_cache_version
from .sources import lock_user_imports, overlapping_ignored
from .tasks import drain_strava_sync_task, import_uploaded_file_task, recalculate_completeness_task
from .utils.data_processing import load_analysis_libraries

logger = logging.getLogger(__name__)

POLAR = ActivitySource.Provider.POLAR.value
STRAVA = ActivitySource.Provider.STRAVA.value
LOCK_TIMEOUT = "2s"
# Set from the queuing of a removal to its end, at most 6 hours: without it the task deletes nothing. "zz-" is culled last
REMOVING_KEY = "zz-source-removal:%s:%s"
REMOVING_SECONDS = 6 * 3600
# What the cache holds of one user's Polar
POLAR_USER_KEYS = (polar_sync.LEASE_KEY, polar_sync.MORE_KEY, "zz-polar:history:%s")


@dataclass(frozen=True)
class Copies:
    """What else there was of a day with files, should none of them make it a day again."""

    files: tuple
    strava_ids: tuple
    polar: bool


@dataclass
class Removed:
    user_id: int
    days: int = 0
    with_files: list = field(default_factory=list)  # of ``Copies``


class _Connected(Exception):
    """Connected again while the days went: the transaction is rolled back."""


def days_of(provider):
    """The days made from ``provider``: those that go."""
    canonical = ActivitySource.objects.filter(activity=OuterRef("pk"), canonical=True)
    made_from = Q(Exists(canonical.filter(provider=provider)))
    if provider == STRAVA:
        # A day from before there were sources, or from the previous release during a rollout
        made_from |= Q(strava_id__isnull=False) & ~Q(Exists(canonical))
    return Activity.objects.filter(made_from)


def day_count(user_id, provider) -> int:
    return days_of(provider).filter(user_id=user_id).count()


def is_connected(user_id, provider) -> bool:
    if provider == POLAR:
        return PolarConnection.objects.filter(user_id=user_id).exists()
    return SocialAccount.objects.filter(user_id=user_id, provider=STRAVA).exists()


# ── In the background ──


def is_removing(user_id, provider) -> bool:
    try:
        return bool(cache.get(REMOVING_KEY % (user_id, provider)))
    except Exception as exc:  # the page is answered without it
        logger.warning("Could not read the removal of user %s: %s", user_id, type(exc).__name__)
        return False


def done_removing(user_id, provider):
    cache.delete(REMOVING_KEY % (user_id, provider))


def queue(user_id, provider):
    """Queue the removal. Raises what queuing raises."""
    from .tasks import remove_source_task

    # Before the task is queued, so that a fast one is not reported as still running
    cache.set(REMOVING_KEY % (user_id, provider), True, REMOVING_SECONDS)
    try:
        remove_source_task.delay(user_id, provider)
    except Exception:
        done_removing(user_id, provider)
        raise


# ── Removing ──


def remove(user_id, provider, everything=False):
    """Delete the user's days of ``provider``, and its copies attached to other days. Returns a ``Removed``, or None
    if nothing was done.

    Days get no ignore row, so connecting again brings them back; the user's ignore rows stay. While ``provider`` is
    connected nothing is done. Days with another copy come back from it.

    ``everything``, for the end of Polar's agreement: whatever is connected, and the connection, its cache keys and the
    ignore rows go too. Files are then left waiting: the caller calls ``bring_back``, once everybody's data is gone.
    Raises ``OperationalError``, with nothing changed, if a lock is not free within ``LOCK_TIMEOUT``.
    """
    if provider not in (POLAR, STRAVA) or (everything and provider != POLAR):
        # Strava's connection also has an access to revoke
        raise ValueError("Unsupported provider")
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
            removed = _remove(user_id, provider, everything)
    except _Connected:
        return None
    if removed is not None and not everything:
        bring_back(removed)
    return removed


def forget_polar(user_id):
    """For the end of Polar's agreement: the connection, the prepared data download and the cache keys."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
        _lock_user(user_id)
        _forget_polar(user_id)


def _lock_user(user_id):
    # Locked in the order of ``delete_account`` and ``core.data_download``: the user's row first
    return list(User.objects.select_for_update(no_key=True).filter(pk=user_id).values_list("pk", flat=True))


def _forget_polar(user_id):
    DataDownload.objects.filter(user_id=user_id).delete()
    PolarConnection.objects.filter(user_id=user_id).delete()
    cache.delete_many([*(key % user_id for key in POLAR_USER_KEYS), REMOVING_KEY % (user_id, POLAR)])


def _remove(user_id, provider, everything):
    # The order of ``delete_account``: the user's row, the import lock, the days
    if not _lock_user(user_id):
        return None
    if everything:
        _forget_polar(user_id)
    lock_user_imports(user_id)
    if not everything and is_connected(user_id, provider):
        return None
    DataDownload.objects.filter(user_id=user_id).delete()
    days = days_of(provider).filter(user_id=user_id).select_for_update(of=("self",)).order_by("pk")
    days = list(days.values_list("pk", flat=True))
    _lock_cache_version(user_id)
    if everything:
        _forget_ignored(user_id, provider)

    removed = Removed(user_id, len(days))
    # What each day had, for the badges, which the signal of its deletion can't read any more
    ridden = {pk: ridden_lines(pk) for pk in days}
    _delete_rides(days)
    strava_ids, polar = [], False  # of the days without a file
    for pk in days:
        activity = Activity.objects.get(pk=pk)
        copies = _keep_other_copy(activity, provider)
        if copies.files:
            removed.with_files.append(copies)
        else:
            strava_ids += copies.strava_ids
            polar = polar or copies.polar
        activity._ridden_before, activity._rides_gone = ridden[pk], True
        activity.delete()

    ActivitySource.objects.filter(user_id=user_id, provider=provider).delete()
    if provider == STRAVA:
        # Of an attached copy the id can also stand on the day itself
        kept = Activity.objects.filter(user_id=user_id, strava_id__isnull=False)
        kept.update(strava_id=None, strava_description_updated=False)
    # A connection that came meanwhile has listed these days as imported: they stay
    if not everything and is_connected(user_id, provider):
        raise _Connected

    _fetch_again(user_id, strava_ids, polar)
    logger.info("Removed %s days of %s of user %s", len(days), provider, user_id)
    return removed


def _delete_rides(days):
    """In one statement each, before their days: the signal of every single ride would replace the user's version of
    cached results, which the deleted days do anyway, at seconds per day of a long history. Nothing refers to a ride."""
    for model in (LiftRide, PisteRide):
        rides = model.objects.filter(lap__activity_id__in=days)
        rides._raw_delete(rides.db)


def _forget_ignored(user_id, provider):
    ignored = IgnoredSource.objects.filter(user_id=user_id, provider=provider)
    for start, end in ignored.filter(start__isnull=False, end__isnull=False).values_list("start", "end"):
        # The times of the other rows of that day can be from this source
        same_day = overlapping_ignored(user_id, start, end)
        IgnoredSource.objects.filter(pk__in=same_day).update(start=None, end=None)
    ignored.delete()


def _keep_other_copy(activity, provider) -> Copies:
    """Before a day goes: note what else there is of it, and let its files wait for their import."""
    others = activity.sources.exclude(provider=provider).order_by("pk")
    others = list(others.values_list("provider", "external_id"))
    strava_ids = []
    if provider != STRAVA:
        strava_ids = [int(external_id) for name, external_id in others if name == STRAVA]
        if activity.strava_id is not None and activity.strava_id not in strava_ids:
            strava_ids.insert(0, activity.strava_id)
    polar = any(name == POLAR for name, _ in others)

    files = UploadedFile.objects.filter(source__activity=activity).exclude(data=b"").order_by("pk")
    files = list(files.values_list("pk", flat=True))
    if files:
        rows = UploadedFile.objects.filter(pk__in=files)
        # Without its source the row outlives the day. ``bulk``: it is imported without mail and never given up
        rows.update(
            source=None,
            bulk=True,
            status=UploadedFile.Status.PENDING,
            processed_on=timezone.now(),
        )
        # An id that another day holds, or that the user deleted, would keep the file from becoming this day again.
        # Of Strava's days no id is handed over
        rows.exclude(strava_id__in=strava_ids).update(strava_id=None)
        if strava_ids and not rows.filter(strava_id__isnull=False).exists():
            UploadedFile.objects.filter(pk=files[0]).update(strava_id=strava_ids[0])
    return Copies(tuple(files), tuple(strava_ids), polar)


# ── Bringing back ──


def _fetch_again(user_id, strava_ids, polar):
    """Once the current transaction commits, fetch these days from the sources that are connected."""
    if strava_ids and is_connected(user_id, STRAVA):
        ids = list(strava_ids)
        transaction.on_commit(lambda: _queue_strava(user_id, ids), robust=True)
    if polar and PolarConnection.objects.filter(user_id=user_id).update(history_from=None):
        polar_history.forget(user_id)
        transaction.on_commit(_start_polar_history, robust=True)


def _queue_strava(user_id, ids):
    try:
        drain_strava_sync_task.delay(user_id, ids, track=False, quiet=True)
    except Exception as exc:
        logger.error("Days of user %s not queued for Strava: %s", user_id, type(exc).__name__)


def _start_polar_history():
    try:
        polar_history.kick()
    except Exception as exc:  # the next tick starts it
        logger.warning("Polar history: could not start: %s", type(exc).__name__)


def waiting_files():
    """The files of removed days that wait for their import."""
    return kept_files(UploadedFile.Status.PENDING)


def bring_back(removed):
    """Import the waiting files of one user, one by one, and recalculate. Call with no transaction of ``remove``."""
    user_id = removed.user_id
    files = list(waiting_files().filter(user_id=user_id).order_by("pk").values_list("pk", flat=True))
    if files:
        load_analysis_libraries()
    for pk in files:
        _import_file(user_id, pk)

    # A day none of whose files could be read comes from its other copy instead
    strava_ids, polar = [], False
    for copies in removed.with_files:
        failed = UploadedFile.objects.filter(pk__in=copies.files, status=UploadedFile.Status.FAILED)
        if failed.count() == len(copies.files):
            strava_ids += copies.strava_ids
            polar = polar or copies.polar
    if strava_ids or polar:
        try:
            with transaction.atomic():
                lock_user_imports(user_id)
                _fetch_again(user_id, strava_ids, polar)
        except Exception as exc:
            logger.error("Other copies of user %s not asked for: %s", user_id, type(exc).__name__)

    if removed.days or files:
        try:
            recalculate_completeness_task.delay(user_id=user_id)
        except Exception as exc:
            logger.error("Completeness of user %s not queued: %s", user_id, type(exc).__name__)


def _import_file(user_id, pk):
    try:
        import_upload(pk)
    except Exception as exc:  # also ``ImportsRunning``
        logger.warning("A kept file of user %s not imported now: %s", user_id, type(exc).__name__)
    # Still waiting, as an import of the user was running: the upload's own task tries until it is its turn
    if UploadedFile.objects.filter(pk=pk, status=UploadedFile.Status.PENDING).exists():
        try:
            import_uploaded_file_task.delay(pk)
        except Exception as exc:
            logger.warning("A kept file of user %s not queued: %s", user_id, type(exc).__name__)
