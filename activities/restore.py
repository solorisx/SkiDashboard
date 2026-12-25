"""Letting a deleted day be imported again (ADR-0009): the steps the current page and the API share."""

import logging
from dataclasses import dataclass

from django.db import transaction

from core.ratelimit import RateLimitResult, hit, refund

from . import strava_link
from .models import IgnoredSource
from .sources import ImportsRunning, restore_ignored
from .tasks import sync_strava_activity_task

logger = logging.getLogger(__name__)


class Limited(Exception):
    """The limit of syncs doesn't allow one now; ``limit`` says when."""

    def __init__(self, limit: RateLimitResult):
        self.limit = limit


@dataclass
class Restored:
    """``importing``: with a Strava link an import is queued, else the block is only removed.

    ``failed`` is set when the queue didn't take the import: the row is there again. It is known once the
    transaction has committed, so for a caller outside one, when ``restore_deleted`` returns.
    """

    importing: bool
    failed: bool = False


def restore_deleted(user, pk: int, delay=None, on_queued=None) -> Restored | None:
    """Remove the user's ignore row ``pk`` and queue the import; ``None`` when the user has no such row.

    Raises ``ImportsRunning`` or ``Limited``, with the row left and no allowance used. ``delay`` stands in for the
    task's own; ``on_queued(restored)`` is told what came of the queueing.
    """
    if not strava_link.connected(user):
        return Restored(importing=False) if restore_ignored(user, pk) is not None else None
    limit = hit("strava_sync", user)
    if not limit.allowed:
        raise Limited(limit)
    restored = Restored(importing=True)

    def queue_import(ignored):
        try:
            (delay or sync_strava_activity_task.delay)(
                user.id, int(ignored.external_id), restored=ignored.ignored_on.isoformat()
            )
        except Exception as e:
            # Put the row back so the user can try again
            IgnoredSource.objects.bulk_create([ignored], ignore_conflicts=True)
            refund(limit)
            logger.error(f"Failed to queue a restore for user {user.id}: {type(e).__name__}")
            restored.failed = True
        if on_queued:
            on_queued(restored)

    try:
        with transaction.atomic():
            ignored = restore_ignored(user, pk)
            if ignored is None:
                refund(limit)
                return None
            transaction.on_commit(lambda: queue_import(ignored))
    except ImportsRunning:
        refund(limit)
        raise
    return restored
