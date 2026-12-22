"""Importing bulk files (ADR-0013): one at a time across all users, taking users in turn.

The pending bulk rows of ``UploadedFile`` are the queue. A chain of steps works through them: each step imports one
file and then queues the next step behind whatever else is waiting, so there is never more than one bulk message and
other tasks start after at most the current file.

The state is in the cache: a lease naming the chain that is alive, and the file being imported with the number of
times it was tried. ``kick()`` starts a chain; ``scheduled_strava_sync`` calls it on every tick, which restarts a
chain that was lost. Losing the cache costs at most one more attempt per file, not correctness.
"""

import logging
import uuid
from typing import Optional

from django.core.cache import cache
from django.db.models import QuerySet
from django.utils import timezone

from activities.models import UploadedFile

from .uploads import MSG_STALE, import_upload

logger = logging.getLogger(__name__)

# "zz-" keys are culled last (see core/ratelimit.py). These two are the only ones, however many files are waiting
LEASE_KEY = "zz-bulk:lease"  # token of the chain that is alive
ATTEMPT_KEY = "zz-bulk:attempt"  # {"pk", "tries"} of the file being imported
LEASE_SECONDS = 900  # longer than one step plus the usual wait in the queue
MAX_TRIES = 2  # a file whose import did not finish this often is marked failed


def _pending() -> QuerySet:
    return UploadedFile.objects.filter(bulk=True, status=UploadedFile.Status.PENDING)


def _queue_step(token: str, after_user: int) -> None:
    from activities.tasks import import_bulk_file_task

    import_bulk_file_task.delay(token, after_user=after_user)


def _release(token: str) -> None:
    if cache.get(LEASE_KEY) == token:
        cache.delete(LEASE_KEY)


def kick() -> None:
    """Start the chain of steps, unless one is alive. Cheap to call when there is nothing to do."""
    if not _pending().exists():
        return
    token = uuid.uuid4().hex
    if cache.add(LEASE_KEY, token, LEASE_SECONDS):
        try:
            _queue_step(token, 0)
        except Exception:
            cache.delete(LEASE_KEY)  # nothing was started, so the next tick may try again
            raise


def step(token: str, after_user: int = 0) -> None:
    """Import one file, of the next user after ``after_user``, and queue the next step."""
    if cache.get(LEASE_KEY) not in (None, token):
        return  # another chain has taken over
    try:
        cache.set(LEASE_KEY, token, LEASE_SECONDS)
        user_id = _import_next(after_user)
        waiting = _pending().count()
        logger.info("Bulk import: step done for user %s, %s waiting", user_id, waiting)
        if waiting:
            _queue_step(token, user_id)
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


def _import_next(after_user: int) -> int:
    """Import one file, an unfinished one first. Returns its user id, or ``after_user`` if there was none."""
    attempt = cache.get(ATTEMPT_KEY)
    file = tries = None
    if attempt:
        file = _pending().filter(pk=attempt["pk"]).values_list("pk", "user_id").first()
        tries = attempt["tries"]
    if file is None:
        file, tries = _next_file(after_user), 0
    if file is None:
        cache.delete(ATTEMPT_KEY)
        return after_user

    pk, user_id = file
    if tries >= MAX_TRIES:
        logger.warning("Bulk import: upload %s did not finish %s times, giving up", pk, tries)
        _pending().filter(pk=pk).update(
            status=UploadedFile.Status.FAILED, error=MSG_STALE, data=b"", processed_on=timezone.now()
        )
    else:
        # Written before the import and without expiry: it must outlive a killed worker
        cache.set(ATTEMPT_KEY, {"pk": pk, "tries": tries + 1}, None)
        import_upload(pk)
    cache.delete(ATTEMPT_KEY)
    return user_id
