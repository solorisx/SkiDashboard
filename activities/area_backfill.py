"""The area badges of the days that were there before them: once, user by user, in the background.

Started like ``reprocess_campaign``: applying ``MIGRATION`` sets the time, and ``scheduled_strava_sync`` calls
``kick()`` on every tick. It waits until all workers run the new code and while that campaign is at work. A chain of
steps takes one user at a time; a step that is lost is queued again by a later tick. Users who fail are tried again
after a pause that doubles up to ``LONGEST_PAUSE``.
The state is in the cache, under keys that are culled last.

A second round of its own (``PLACES``) awards the badges of countries and regions. It waits for the first run of
``osm.places`` too, without which no area counts, also where the first round was done releases ago.
"""

import logging
from datetime import datetime, timedelta
from typing import NamedTuple, Optional

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone

from core.cache_lock import add_if_free
from osm.models import SkiArea

from . import area_badges, reprocess_campaign
from .models import Activity

logger = logging.getLogger(__name__)

MIGRATION = "0038_area_badges"
ROLLOUT_SECONDS = 600


class Round(NamedTuple):
    name: str  # in the logs
    done: str  # done for good
    state: str  # where the walk has got to
    lease: str  # who holds the chain of steps
    work: str  # the function of ``area_badges`` that does one user
    task: str  # the task of ``activities.tasks`` that takes one step


def _round(name, prefix, work, task):
    # "zz-" keys are culled last
    return Round(name, *(f"zz-{prefix}:{MIGRATION}:{kind}" for kind in ("done", "state", "lease")), work, task)


AREAS = _round("Area badge backfill", "area-backfill", "backfill", "area_backfill_step_task")
PLACES = _round("Region badge backfill", "place-backfill", "backfill_places", "place_backfill_step_task")
DONE, STATE, LEASE = AREAS.done, AREAS.state, AREAS.lease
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


def _must_wait(round: Round) -> bool:
    before = marker()
    if before is None or timezone.now() < before or reprocess_campaign.running():
        return True
    return round == PLACES and not SkiArea.objects.filter(counted_since__isnull=False).exists()


def _queue_step(round: Round, countdown: int = 0) -> None:
    from . import tasks

    getattr(tasks, round.task).apply_async(countdown=countdown)


def _pausing(round: Round) -> bool:
    until = (cache.get(round.state) or {}).get("not_before")
    return until is not None and timezone.now() < until


def kick(round: Round = AREAS) -> None:
    """Start the chain of steps, or start it again if it was lost. Cheap to call when there is nothing to do."""
    if cache.get(round.done) or _pausing(round) or _must_wait(round):
        return
    if not Activity.objects.exists():
        cache.set(round.done, True, None)
        return
    if add_if_free(round.lease, True, LEASE_SECONDS):
        try:
            _queue_step(round)
        except Exception:
            cache.delete(round.lease)  # nothing was started, so the next tick may try again
            raise


def step(round: Round = AREAS) -> None:
    """The next user, then the next step."""
    if cache.get(round.done) or _pausing(round) or _must_wait(round):
        cache.delete(round.lease)
        return
    cache.set(round.lease, True, LEASE_SECONDS)
    state = cache.get(round.state) or {"after": 0, "only": None, "failed": {}, "rounds": 0}
    days = Activity.objects.filter(user_id__gt=state["after"])
    if state["only"] is not None:
        days = days.filter(user_id__in=state["only"])
    user_id = days.order_by("user_id").values_list("user_id", flat=True).first()
    if user_id is None:
        failed, rounds = state["failed"], state["rounds"] + 1
        if failed:
            pause = min(FIRST_PAUSE * 2 ** min(rounds - 1, 10), LONGEST_PAUSE)
            again = {"after": 0, "only": list(failed), "failed": {}, "rounds": rounds}
            cache.set(round.state, {**again, "not_before": timezone.now() + pause}, None)
            logger.error("%s: failed, next try in %s: users %s", round.name, pause, failed)
        else:
            cache.set(round.done, True, None)
            logger.info("%s: done", round.name)
        cache.delete(round.lease)
        return
    try:
        work = getattr(area_badges, round.work)
        work(get_user_model().objects.select_related("userprofile").get(pk=user_id))
    except Exception as exc:  # also a time limit: the others are not held up
        state["failed"][user_id] = type(exc).__name__
    state["after"] = user_id
    cache.set(round.state, state, None)
    _queue_step(round, STEP_SECONDS)
