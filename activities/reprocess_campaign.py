"""One-time background reprocess of every activity, after a parser change has reached production.

Off while ``MIGRATION`` is None. Once it names a migration, applying that migration starts it.
``scheduled_strava_sync`` calls ``kick()`` on every tick, which queues a chain of steps. Each step queues a small batch
and then the next step, and waits while Strava usage is high.

A manually corrected day is not parsed again, which would undo the corrections: only its pistes are matched again
and rides on redrawn lifts moved (``corrected_days``), from what is stored.

An activity is pending until it was processed after the marker: the time of the migration plus ``ROLLOUT_SECONDS``,
by when all workers should run the new code.
At the end it goes ``EXTRA_ROUNDS`` times more over what is still pending and has a source: a queued task can be lost, to
a killed worker or a rollback. Workers that import during the rollout may still run the old code, so
those activities are synced a second time. That costs quota but is harmless.

The state is in the cache, so losing it costs time, not correctness: the marker keeps processed activities out.
To stop the campaign, turn off both toggles in Strava Sync Settings; see ``docs/dev-guide.md``.
"""

import logging
from datetime import datetime, timedelta
from typing import Optional

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone

from core.cache_lock import add_if_free

from . import strava_quota
from .models import Activity, ActivitySource, Lap, StravaSyncSettings
from .reprocess import STORED_PROVIDERS, reprocess_provider

logger = logging.getLogger(__name__)

# To start another reprocess, set this to the name of a new, empty migration in this app. None: none is planned
MIGRATION: Optional[str] = "0037_reprocess_after_parser_fixes"
ROLLOUT_SECONDS = 600

# What is kept in the cache: the highest activity id queued so far, the extra round, whether all is done, and who
# holds the chain of steps
CURSOR, ROUND, DONE, LEASE = "cursor", "round", "done", "lease"
EXTRA_ROUNDS = 1  # fixed, so that a day that always fails can't keep the campaign going
LEASE_SECONDS = 3600  # longer than any wait between two steps

BATCH_SIZE = 10
MIN_STEP_SECONDS = 30
# Well below the limits of the other Strava tasks, so the campaign leaves room for imports and webhooks
MAX_SHORT_USAGE = 0.5
MAX_DAILY_USAGE = 0.6
USAGE_WAIT_SECONDS = 900
# How long people are told that their days were read again
READ_AGAIN_DAYS = 30


def cache_key(kind: str) -> str:
    """With the migration's name, so that keys left over from one campaign don't cut a later one short."""
    return f"zz-reprocess:{MIGRATION}:{kind}"  # "zz-" keys are culled last (see core/ratelimit.py)


def marker() -> Optional[datetime]:
    """Activities processed before this time are redone. None if no migration is named or it is not applied."""
    applied = (
        MigrationRecorder(connection)
        .migration_qs.filter(app="activities", name=MIGRATION)
        .values_list("applied", flat=True)
        .first()
    )
    return applied + timedelta(seconds=ROLLOUT_SECONDS) if applied else None


def read_again(user) -> bool:
    """Whether to tell ``user`` that older days of theirs were read again, for 30 days from the marker."""
    if MIGRATION is None:
        return False
    before = marker()
    if before is None or timezone.now() >= before + timedelta(days=READ_AGAIN_DAYS):
        return False
    return Activity.objects.filter(user=user, created_on__lt=before, processed_on__gte=before).exists()


def usage_high() -> bool:
    usage = strava_quota.current_usage()
    return usage["short"] >= MAX_SHORT_USAGE or usage["daily"] >= MAX_DAILY_USAGE


def _switched_on() -> bool:
    return StravaSyncSettings.objects.filter(Q(enable_scheduled_sync=True) | Q(enable_webhook_sync=True)).exists()


def running() -> bool:
    """Whether the campaign is at work or about to be: other work on all users waits for it."""
    if MIGRATION is None:
        return False
    if cache.get(cache_key(LEASE)):
        return True
    if settings.DEBUG or cache.get(cache_key(DONE)):
        return False
    return marker() is not None and _switched_on()


def _pending(before: datetime) -> QuerySet:
    return Activity.objects.filter(Q(processed_on__isnull=True) | Q(processed_on__lt=before)).order_by("pk")


def _queue_step(countdown: int = 0) -> None:
    from .tasks import reprocess_campaign_step_task

    reprocess_campaign_step_task.apply_async(countdown=countdown)


def kick() -> None:
    """Start the chain of steps, or start it again if it was lost. Cheap to call when there is nothing to do."""
    if settings.DEBUG or cache.get(cache_key(DONE)):
        return
    before = marker()
    if before is None or timezone.now() < before or not _switched_on():
        return
    if add_if_free(cache_key(LEASE), True, LEASE_SECONDS):
        try:
            _queue_step()
        except Exception:
            cache.delete(cache_key(LEASE))  # nothing was started, so the next tick may try again
            raise


def step() -> None:
    """Queue the next batch and the next step."""
    before = marker()
    if settings.DEBUG or before is None or not _switched_on():
        cache.delete(cache_key(LEASE))
        logger.info("Reprocess campaign: stopped")
        return
    cache.set(cache_key(LEASE), True, LEASE_SECONDS)
    if usage_high():
        logger.info("Reprocess campaign: Strava API usage high, waiting %s s", USAGE_WAIT_SECONDS)
        _queue_step(USAGE_WAIT_SECONDS)
        return

    batch = list(_pending(before).filter(pk__gt=cache.get(cache_key(CURSOR)) or 0)[:BATCH_SIZE])
    if not batch:
        left = [activity.pk for activity in _pending(before) if reprocess_provider(activity)]
        rounds = cache.get(cache_key(ROUND)) or 0
        if not left or rounds >= EXTRA_ROUNDS:
            _finish(before, left)
            return
        cache.set(cache_key(ROUND), rounds + 1, None)
        cache.delete(cache_key(CURSOR))
        logger.info("Reprocess campaign: going over %s days again", len(left))
        _queue_step(USAGE_WAIT_SECONDS)  # the tasks queued last may still be waiting or running
        return
    strava = _dispatch(batch)
    cache.set(cache_key(CURSOR), batch[-1].pk, None)
    _queue_step(max(MIN_STEP_SECONDS, strava * settings.STRAVA_FANOUT_STAGGER_SECONDS))


def _dispatch(batch) -> int:
    """Queue each activity by its source; returns the number of Strava activities."""
    from .tasks import reprocess_corrected_day_task, reprocess_strava_activity_task, reprocess_uploaded_activity_task

    strava = files = corrected = 0
    for activity in batch:
        provider = reprocess_provider(activity)
        if provider and activity.manually_modified:
            reprocess_corrected_day_task.delay(activity.pk)
            corrected += 1
        elif provider == ActivitySource.Provider.STRAVA:
            reprocess_strava_activity_task.apply_async(
                args=(activity.pk,), countdown=strava * settings.STRAVA_FANOUT_STAGGER_SECONDS
            )
            strava += 1
        elif provider in STORED_PROVIDERS:
            reprocess_uploaded_activity_task.delay(activity.pk, notify_admin=False)
            files += 1
    logger.info(
        "Reprocess campaign: queued strava=%s file=%s corrected=%s, skipped=%s, up to activity %s",
        strava,
        files,
        corrected,
        len(batch) - strava - files - corrected,
        batch[-1].pk,
    )
    return strava


def _finish(before: datetime, left: list) -> None:
    cache.set(cache_key(DONE), True, None)
    cache.delete(cache_key(LEASE))
    # Their runs without a line keep their pistes, and their piste segments can't be recomputed either:
    # some of their laps were parsed before laps had a geometry
    laps = Lap.objects.filter(activity=OuterRef("pk"), geom__isnull=True)
    without_geometry = list(
        Activity.objects.filter(Exists(laps), manually_modified=True).order_by("pk").values_list("pk", flat=True)
    )
    logger.info(
        "Reprocess campaign: done. processed=%s not_processed=%s manual=%s",
        Activity.objects.filter(processed_on__gte=before).count(),
        _pending(before).count(),
        Activity.objects.filter(manually_modified=True).count(),
    )
    logger.info("Reprocess campaign: %s days with a source left: %s", len(left), left)
    logger.info(
        "Reprocess campaign: %s manually corrected activities have laps without geometry: %s",
        len(without_geometry),
        without_geometry,
    )
