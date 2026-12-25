"""The area badges of the days that were there before them: once, user by user, in the background.

Started like ``reprocess_campaign``: applying ``MIGRATION`` sets the time, and ``scheduled_strava_sync`` calls
``kick()`` on every tick. It waits until all workers run the new code and while that campaign is at work. A chain of
steps takes one user at a time; a step that is lost is queued again by a later tick. Users who fail are tried again
after a pause that doubles up to ``LONGEST_PAUSE``.
The state is in the cache, under keys that are culled last.
"""

import logging
from datetime import datetime, timedelta
from typing import Optional

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone

from core.cache_lock import add_if_free

from . import area_badges, reprocess_campaign
from .models import Activity

logger = logging.getLogger(__name__)

MIGRATION = "0038_area_badges"
ROLLOUT_SECONDS = 600
# Done for good; where the walk has got to; who holds the chain of steps. "zz-" keys are culled last
DONE, STATE, LEASE = (f"zz-area-backfill:{MIGRATION}:{kind}" for kind in ("done", "state", "lease"))
LEASE_SECONDS = 3600  # longer than any step
STEP_SECONDS = 5
FIRST_PAUSE = timedelta(hours=1)  # before those who failed are tried again
LONGEST_PAUSE = timedelta(hours=8)


def marker() -> Optional[datetime]:
    """When the work may start, None if the migration is not applied."""
    applied = (
        MigrationRecorder(connection)
        .migration_qs.filter(app="activities", name=MIGRATION)
        .values_list("applied", flat=True)
        .first()
    )
    return applied + timedelta(seconds=ROLLOUT_SECONDS) if applied else None


def _must_wait() -> bool:
    before = marker()
    return before is None or timezone.now() < before or reprocess_campaign.running()


def _queue_step(countdown: int = 0) -> None:
    from .tasks import area_backfill_step_task

    area_backfill_step_task.apply_async(countdown=countdown)


def _pausing() -> bool:
    until = (cache.get(STATE) or {}).get("not_before")
    return until is not None and timezone.now() < until


def kick() -> None:
    """Start the chain of steps, or start it again if it was lost. Cheap to call when there is nothing to do."""
    if cache.get(DONE) or _pausing() or _must_wait():
        return
    if not Activity.objects.exists():
        cache.set(DONE, True, None)
        return
    if add_if_free(LEASE, True, LEASE_SECONDS):
        try:
            _queue_step()
        except Exception:
            cache.delete(LEASE)  # nothing was started, so the next tick may try again
            raise


def step() -> None:
    """The next user, then the next step."""
    if cache.get(DONE) or _pausing() or _must_wait():
        cache.delete(LEASE)
        return
    cache.set(LEASE, True, LEASE_SECONDS)
    state = cache.get(STATE) or {"after": 0, "only": None, "failed": {}, "rounds": 0}
    days = Activity.objects.filter(user_id__gt=state["after"])
    if state["only"] is not None:
        days = days.filter(user_id__in=state["only"])
    user_id = days.order_by("user_id").values_list("user_id", flat=True).first()
    if user_id is None:
        failed, rounds = state["failed"], state["rounds"] + 1
        if failed:
            pause = min(FIRST_PAUSE * 2 ** min(rounds - 1, 10), LONGEST_PAUSE)
            again = {"after": 0, "only": list(failed), "failed": {}, "rounds": rounds}
            cache.set(STATE, {**again, "not_before": timezone.now() + pause}, None)
            logger.error("Area badge backfill: failed, next try in %s: users %s", pause, failed)
        else:
            cache.set(DONE, True, None)
            logger.info("Area badge backfill: done")
        cache.delete(LEASE)
        return
    try:
        area_badges.backfill(get_user_model().objects.select_related("userprofile").get(pk=user_id))
    except Exception as exc:  # also a time limit: the others are not held up
        state["failed"][user_id] = type(exc).__name__
    state["after"] = user_id
    cache.set(STATE, state, None)
    _queue_step(STEP_SECONDS)
