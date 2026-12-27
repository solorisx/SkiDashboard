"""Importing bulk files (ADR-0013): one at a time across all users, taking users in turn.

The pending bulk rows of ``UploadedFile`` are the queue. A chain of steps works through them: each step imports one
file and then queues the next step behind whatever else is waiting, so there is never more than one bulk message and
other tasks start after at most the current file.

The requests of the import page (``views/upload_bulk.py``) use the functions below the chain. All of it is behind
``BULK_IMPORT_ENABLED``: off, no chain starts, a queued step imports nothing and waiting files stay.

The state is in the cache: a lease naming the chain that is alive, and the file being imported with the number of
times it was tried. ``kick()`` starts a chain; ``scheduled_strava_sync`` calls it on every tick, which restarts a
chain that was lost. Losing the cache costs at most one more attempt per file, not correctness.
"""

import logging
import uuid
from datetime import timedelta
from typing import Optional

from django.conf import settings
from django.core.cache import cache
from django.db import OperationalError, transaction
from django.db.models import Count, Q, QuerySet
from django.utils import timezone

from activities.models import ActivitySource, UploadedFile
from activities.sources import (
    ImportsRunning,
    delete_failed_uploads,
    find_strava_imports,
    ignored_external_ids,
    move_file_ids,
    try_lock_user_imports,
)
from core.cache_lock import add_if_free

from .uploads import MAX_STRAVA_ID, MSG_BUSY, MSG_STALE, import_upload

logger = logging.getLogger(__name__)

# "zz-" keys are culled last (see core/ratelimit.py). These two are the only ones, however many files are waiting
LEASE_KEY = "zz-bulk:lease"  # token of the chain that is alive
ATTEMPT_KEY = "zz-bulk:attempt"  # {"pk", "tries"} of the file being imported; "held": {pk: tries} of busy ones
LEASE_SECONDS = 900  # longer than one step plus the usual wait in the queue
MAX_TRIES = 2  # a file whose import did not finish this often is marked failed
BUSY_WAIT_SECONDS = 15  # before the next step, when the user's import lock was taken

FILE_EXTENSIONS = (".gpx", ".fit", ".gpx.gz", ".fit.gz")
MAX_KNOWN_IDS = 2000
PROGRESS_WINDOW = timedelta(hours=48)
PROGRESS_FILES = 50
MSG_ATTACHED = "Added to an activity you already have."

REMOVED = "removed"
BUSY = "busy"
IS_DAY = "is_day"
LOCK_NOT_AVAILABLE = "55P03"  # SQLSTATE of a refused NOWAIT


def _pending() -> QuerySet:
    return UploadedFile.objects.filter(bulk=True, status=UploadedFile.Status.PENDING)


def _queue_step(token: str, after_user: int, countdown: int = 0) -> None:
    from activities.tasks import import_bulk_file_task

    if countdown:
        import_bulk_file_task.apply_async((token,), {"after_user": after_user}, countdown=countdown)
    else:
        import_bulk_file_task.delay(token, after_user=after_user)


def _release(token: str) -> None:
    if cache.get(LEASE_KEY) == token:
        cache.delete(LEASE_KEY)


def kick() -> None:
    """Start the chain of steps, unless one is alive. Cheap to call when there is nothing to do."""
    if not settings.BULK_IMPORT_ENABLED or not _pending().exists():
        return
    token = uuid.uuid4().hex
    if add_if_free(LEASE_KEY, token, LEASE_SECONDS):
        try:
            _queue_step(token, 0)
        except Exception:
            cache.delete(LEASE_KEY)  # nothing was started, so the next tick may try again
            raise


def step(token: str, after_user: int = 0) -> None:
    """Import one file, of the next user after ``after_user``, and queue the next step."""
    if cache.get(LEASE_KEY) not in (None, token):
        return  # another chain has taken over
    if not settings.BULK_IMPORT_ENABLED:
        _release(token)
        return
    try:
        cache.set(LEASE_KEY, token, LEASE_SECONDS)
        user_id, busy = _import_next(after_user)
        waiting = _pending().count()
        logger.info("Bulk import: step %s for user %s, %s waiting", "busy" if busy else "done", user_id, waiting)
        if waiting and settings.BULK_IMPORT_ENABLED:
            _queue_step(token, user_id, BUSY_WAIT_SECONDS if busy else 0)
        else:
            _release(token)
            kick()  # a file stored while the lease was still held
    except Exception as exc:
        # Nothing is queued: the next tick starts a new chain. The type only, as messages can quote file contents
        logger.error("Bulk import: step failed (%s)", type(exc).__name__)
        _release(token)


def _next_file(after_user: int) -> Optional[tuple]:
    """(pk, user id) of the oldest pending file of the next user, wrapping around."""
    users = _pending().order_by("user_id").values_list("user_id", flat=True)
    user_id = users.filter(user_id__gt=after_user).first() or users.first()
    if user_id is None:
        return None
    return _pending().filter(user_id=user_id).order_by("pk").values_list("pk", "user_id").first()


def _import_next(after_user: int) -> tuple[int, bool]:
    """Import one file, an unfinished one first.

    Returns its user id, or ``after_user`` if there was none, and whether the user's import lock was taken.
    """
    attempt = cache.get(ATTEMPT_KEY) or {}
    held = attempt.get("held", {})
    file = tries = None
    if attempt.get("pk"):
        file = _pending().filter(pk=attempt["pk"]).values_list("pk", "user_id").first()
        tries = attempt["tries"]
    if file is None:
        file = _next_file(after_user)
        tries = held.pop(file[0], 0) if file else 0
    if file is None:
        cache.delete(ATTEMPT_KEY)
        return after_user, False

    pk, user_id = file
    busy = False
    if tries >= MAX_TRIES:
        logger.error("Bulk import: upload %s did not finish %s times, giving up", pk, tries)
        failed = {"status": UploadedFile.Status.FAILED, "error": MSG_STALE}
        # A kept file (``processed_on`` set already) keeps its data: ``requeue_lost`` tries it again
        _pending().filter(pk=pk, processed_on__isnull=False).update(**failed, processed_on=timezone.now())
        _pending().filter(pk=pk).update(**failed, data=b"", processed_on=timezone.now())
    else:
        # Written before the import and without expiry: it must outlive a killed worker
        cache.set(ATTEMPT_KEY, {"pk": pk, "tries": tries + 1, "held": held}, None)
        try:
            import_upload(pk)
        except ImportsRunning:
            busy = True  # not a try, and no longer the unfinished file: the next step takes the next user's
            if tries:
                held[pk] = tries  # it did not finish before: that still counts
    if held:
        cache.set(ATTEMPT_KEY, {"pk": None, "tries": 0, "held": held}, None)
    else:
        cache.delete(ATTEMPT_KEY)
    return user_id, busy


def parse_strava_id(value: object) -> int:
    """A Strava id from a request, as text or a JSON number. Raises ValueError for anything else."""
    if isinstance(value, str):
        # The digits are checked first: int() also takes signs, spaces and underscores
        if not (value.isascii() and value.isdigit() and len(value) <= len(str(MAX_STRAVA_ID))):
            raise ValueError("Not a Strava id")
        value = int(value)
    if type(value) is not int or not 1 <= value <= MAX_STRAVA_ID:
        raise ValueError("Not a Strava id")
    return value


def known_ids(user, strava_ids: list[int]) -> tuple[list[str], list[str]]:
    """Which of ``strava_ids`` the user holds and which they deleted, in a constant number of queries."""
    ids = list(dict.fromkeys(str(strava_id) for strava_id in strava_ids))
    deleted = ignored_external_ids(user, ActivitySource.Provider.STRAVA.value)
    held = find_strava_imports(user, ids)
    # A deleted id is not imported, whatever else holds it (as in ``store_upload``)
    return [i for i in ids if i in held and i not in deleted], [i for i in ids if i in deleted]


def progress(user) -> dict:
    """The user's bulk files that wait or finished lately: counts by state, and the latest ones that need a word."""
    Status = UploadedFile.Status
    # A file may wait longer than the window: waiting ones always count, finished ones by when they finished
    since = timezone.now() - PROGRESS_WINDOW
    recent = UploadedFile.objects.filter(Q(status=Status.PENDING) | Q(processed_on__gte=since), user=user, bulk=True)
    counts = dict(recent.values_list("status").annotate(Count("pk")))
    files = (
        recent.filter(status__in=(Status.FAILED, Status.ATTACHED))
        .order_by("-processed_on", "-pk")
        .values_list("pk", "original_name", "status", "error", "source__activity_id")[:PROGRESS_FILES]
    )
    return {
        "waiting": counts.get(Status.PENDING, 0),
        "done": counts.get(Status.DONE, 0),
        "attached": counts.get(Status.ATTACHED, 0),
        "failed": counts.get(Status.FAILED, 0),
        "files": [
            {
                "id": pk,
                "name": name,
                "message": MSG_ATTACHED if status == Status.ATTACHED else error,
                "activity_id": activity_id,
            }
            for pk, name, status, error, activity_id in files
        ],
    }


@transaction.atomic
def cancel_waiting(user) -> int:
    """Delete the user's waiting bulk files, with their busy notes, and return the number of files.

    Never waits: the row an import is writing is locked and stays, so that file ends up complete.
    Kept files (``processed_on`` set already) were a day once and stay.
    """
    waiting = dict(
        _pending().filter(user=user, processed_on=None).select_for_update(skip_locked=True).values_list("pk", "sha256")
    )
    UploadedFile.objects.filter(pk__in=waiting).delete()
    delete_failed_uploads(user=user, sha256__in=waiting.values(), error=MSG_BUSY)
    return len(waiting)


def remove_upload(user, upload_id: int) -> Optional[str]:
    """Remove one of the user's uploaded files, never an activity. Never waits for an import.

    A waiting or failed row is deleted. An attached file loses its ``file`` source, which takes the row with it.
    Returns REMOVED, BUSY (an import holds it), IS_DAY (the activity was made from it) or None (no such file).
    """
    try:
        return _remove_upload(user, upload_id)
    except OperationalError as exc:
        if getattr(exc.__cause__, "sqlstate", None) != LOCK_NOT_AVAILABLE:
            raise
        return BUSY


@transaction.atomic
def _remove_upload(user, upload_id: int) -> Optional[str]:
    # Same lock order as ``import_upload``: the upload row, then the user's import lock
    upload = UploadedFile.objects.select_for_update(nowait=True).defer("data").filter(pk=upload_id, user=user).first()
    if upload is None:
        return None
    if upload.status == UploadedFile.Status.DONE:
        return IS_DAY
    if upload.source_id is None:
        if upload.status == UploadedFile.Status.PENDING:
            delete_failed_uploads(user=user, sha256=upload.sha256, error=MSG_BUSY)
        upload.delete()
        return REMOVED

    # Tried, not waited for: a delete or an import of this user holds it, and may be waiting for our row
    if not try_lock_user_imports(user.pk):
        return BUSY
    source = ActivitySource.objects.select_for_update(nowait=True).get(pk=upload.source_id)
    if source.canonical:
        return IS_DAY
    move_file_ids(upload, source)
    source.delete()
    return REMOVED
