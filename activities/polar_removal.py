"""Taking all of Polar's data out if the agreement ends (ADR-0019), and bringing back days that have another copy.

Used by the command ``remove_polar_data`` only. It can be stopped at any point and run again: a day that waits for its
other copy is known by its row alone. For a file that is a pending bulk row with ``processed_on``, which no new upload
has; for Strava an ignore row of ``KEPT_ON``. Of an error only the type is logged.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Exists, OuterRef, Q

from core.models import DataDownload

from . import strava_link, strava_quota
from .ingest.uploads import import_upload
from .models import Activity, ActivitySource, IgnoredSource, PolarConnection, StoredTrack, UploadedFile
from .ride_edits import _lock_cache_version
from .sources import ImportsRunning, find_strava_import, lock_user_imports, overlapping_ignored, restore_ignored
from .tasks import recalculate_completeness_task, sync_strava_activity_task
from .utils.data_processing import load_analysis_libraries

logger = logging.getLogger(__name__)

POLAR = ActivitySource.Provider.POLAR
STRAVA = ActivitySource.Provider.STRAVA
LOCK_TIMEOUT = "30s"
# Older than any upload, so ``uploads.requeue_lost`` doesn't take the row for a new deletion. At noon: no time zone
# shows the year before
KEPT_ON = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)
# Of the look and the history of one user, and of the pause for everybody
USER_KEYS = ("zz-polar:look:%s", "zz-polar:history:%s")
PAUSE_KEY = "zz-polar:pause"


def _polar_days():
    return Activity.objects.filter(sources__provider=POLAR, sources__canonical=True)


def _files_of(activity):
    """The uploaded files of a day that can be read again."""
    return UploadedFile.objects.filter(source__activity=activity).exclude(data=b"")


def _kept_files():
    return UploadedFile.objects.filter(
        status=UploadedFile.Status.PENDING, bulk=True, source=None, processed_on__isnull=False
    )


def _kept_days():
    return IgnoredSource.objects.filter(provider=STRAVA, ignored_on=KEPT_ON)


def counts() -> dict[str, int]:
    """What there is of Polar. Only reads."""
    days = _polar_days()
    with_file = Exists(_files_of(OuterRef("pk")))
    at_strava = Exists(ActivitySource.objects.filter(activity=OuterRef("pk"), provider=STRAVA))
    return {
        "Connections": PolarConnection.objects.count(),
        "Stored tracks": StoredTrack.objects.filter(source__provider=POLAR).count(),
        "Polar sources": ActivitySource.objects.filter(provider=POLAR).count(),
        "Deleted days noted from Polar": IgnoredSource.objects.filter(provider=POLAR).count(),
        "Days that go": days.count(),
        "  with a file": days.filter(with_file).count(),
        "  with only Strava": days.filter(~with_file, at_strava | Q(strava_id__isnull=False)).count(),
    }


# ── Removing ──


def remove() -> int:
    """Delete all of Polar's data. Returns for how many users that failed, mostly as an import was running."""
    cache.delete(PAUSE_KEY)
    # First of all, so that no look can write any more: it checks its connection under the import lock
    connected = list(PolarConnection.objects.order_by("user_id").values_list("user_id", flat=True))
    for user_id in connected:
        _tried(_forget, user_id)
    users = User.objects.filter(
        Q(pk__in=connected)  # also without a day: a look may still be writing the first one
        | Q(pk__in=Activity.objects.filter(sources__provider=POLAR).values("user_id"))
        | Q(pk__in=IgnoredSource.objects.filter(provider=POLAR).values("user_id"))
    )
    left = list(users.order_by("pk").values_list("pk", flat=True))
    for _ in range(2):
        left = [user_id for user_id in left if not _tried(_remove_user, user_id)]
    return len(left)


def _tried(step, user_id) -> bool:
    """Run ``step`` in a transaction. False if it failed: nothing is changed then, and the other users go on."""
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
            step(user_id)
    except Exception as exc:
        logger.warning("Polar data of user %s not removed: %s", user_id, type(exc).__name__)
        return False
    return True


def _forget(user_id):
    """The connection, the prepared data download, which can hold Polar days, and the cache keys."""
    # As in core.data_download: the user's row before the download
    list(User.objects.select_for_update(no_key=True).filter(pk=user_id).values_list("pk", flat=True))
    DataDownload.objects.filter(user_id=user_id).delete()
    PolarConnection.objects.filter(user_id=user_id).delete()
    cache.delete_many([key % user_id for key in USER_KEYS])


def _remove_user(user_id):
    # Locked in the order of ``delete_account``: the user's row, the import lock, the days
    _forget(user_id)
    lock_user_imports(user_id)
    days = _polar_days().filter(user_id=user_id).select_for_update(of=("self",)).order_by("pk")
    days = list(days.values_list("pk", flat=True))
    _lock_cache_version(user_id)

    ignored = IgnoredSource.objects.filter(user_id=user_id, provider=POLAR)
    for start, end in ignored.filter(start__isnull=False, end__isnull=False).values_list("start", "end"):
        # Their times can be Polar's
        same_day = overlapping_ignored(user_id, start, end)
        IgnoredSource.objects.filter(pk__in=same_day).update(start=None, end=None)
    ignored.delete()

    for pk in days:
        activity = Activity.objects.get(pk=pk)
        _keep_other_copy(activity)
        activity.delete()
    ActivitySource.objects.filter(activity__user_id=user_id, provider=POLAR).delete()
    if days:
        transaction.on_commit(lambda: _recalculate(user_id))


def _keep_other_copy(activity):
    """Before a day goes: let its files wait for their import, or without one note its Strava ids."""
    strava_ids = activity.sources.filter(provider=STRAVA).order_by("pk").values_list("external_id", flat=True)
    strava_ids = list(strava_ids)
    if activity.strava_id is not None and str(activity.strava_id) not in strava_ids:
        strava_ids.insert(0, str(activity.strava_id))
    files = list(_files_of(activity).order_by("pk").values_list("pk", flat=True))
    if not files:
        _note_strava_ids(activity.user_id, strava_ids)
        return
    files = UploadedFile.objects.filter(pk__in=files)
    # Without its source the row outlives the day. ``bulk``: it is imported without mail and never given up as lost
    files.update(source=None, bulk=True, status=UploadedFile.Status.PENDING)
    # An id that another day holds, or that the user deleted, would keep the file from becoming this day again
    files.exclude(strava_id__in=strava_ids).update(strava_id=None)
    if strava_ids and not files.filter(strava_id__isnull=False).exists():
        oldest = files.order_by("pk").values_list("pk", flat=True).first()
        UploadedFile.objects.filter(pk=oldest).update(strava_id=int(strava_ids[0]))


def _note_strava_ids(user_id, strava_ids):
    """Have these days come from Strava. An id that the user deleted stays deleted."""
    rows = [
        IgnoredSource(user_id=user_id, provider=STRAVA, external_id=str(strava_id), ignored_on=KEPT_ON)
        for strava_id in strava_ids
    ]
    IgnoredSource.objects.bulk_create(rows, ignore_conflicts=True)


def _recalculate(user_id):
    try:
        recalculate_completeness_task.delay(user_id=user_id)
    except Exception as exc:
        logger.error("Completeness of user %s not queued: %s", user_id, type(exc).__name__)


# ── Bringing back ──


@dataclass
class Rebuilt:
    files_left: int
    files_failed: int  # in this run
    days_left: int
    days_without_strava: int
    stopped: bool  # by Strava's limit


def rebuild() -> Rebuilt:
    """Import the days that ``remove`` kept another copy of, one by one, in this process."""
    load_analysis_libraries()
    users = User.objects.filter(Q(pk__in=_kept_files().values("user_id")) | Q(pk__in=_kept_days().values("user_id")))
    failed, stopped = 0, False
    for user in users.order_by("pk"):
        before = _waiting(user)
        failed += _import_files(user)
        if not stopped and strava_link.connected(user):
            stopped = _import_from_strava(user)
        if _waiting(user) != before:
            _recalculate(user.pk)
    days = _kept_days()
    without = days.exclude(user__socialaccount__provider="strava").count()
    return Rebuilt(_kept_files().count(), failed, days.count(), without, stopped)


def _waiting(user):
    return _kept_files().filter(user=user).count(), _kept_days().filter(user=user).count()


def _import_files(user) -> int:
    """Returns how many failed. A failed file is empty: a day that is also at Strava is then noted to come from there."""
    failed = 0
    for pk in list(_kept_files().filter(user=user).order_by("pk").values_list("pk", flat=True)):
        try:
            import_upload(pk)
        except Exception as exc:  # also ``ImportsRunning``: the file stays for the next run
            logger.warning("A kept file of user %s not imported: %s", user.pk, type(exc).__name__)
        file = UploadedFile.objects.filter(pk=pk, status=UploadedFile.Status.FAILED).defer("data").first()
        if file is None:
            continue
        failed += 1
        strava_id = file.strava_id
        # Noted only after the last file with this id: a noted id keeps files out
        if strava_id is None or _kept_files().filter(user=user, strava_id=strava_id).exists():
            continue
        if find_strava_import(user, strava_id) is None:
            _note_strava_ids(user.pk, [strava_id])
    return failed


def _import_from_strava(user) -> bool:
    """Returns whether Strava's limit stopped it."""
    for pk in list(_kept_days().filter(user=user).order_by("pk").values_list("pk", flat=True)):
        if strava_quota.worker_defer_seconds() is not None:
            return True
        try:
            ignored = restore_ignored(user, pk)
            if ignored is None:  # restored by the user meanwhile
                continue
            # Without the day at its end, the task puts the row back; not if Strava no longer has it
            sync_strava_activity_task(user.pk, int(ignored.external_id), quiet=True, restored=KEPT_ON.isoformat())
        except ImportsRunning:
            continue
        except Exception as exc:
            if strava_quota.is_rate_limited(exc):
                strava_quota.mark_exhausted()
                return True
            logger.warning("A day of user %s not imported from Strava: %s", user.pk, type(exc).__name__)
    return False
