"""Queue the import of a user's ski history once Strava is linked."""

import logging

from django.core.cache import cache
from django.db import transaction

from core.models import UserProfile
from core.ratelimit import RateLimitResult, hit, refund

from . import sync_status
from .tasks import sync_user_activities_task

logger = logging.getLogger(__name__)

# Allauth can send both signals for one signup. "zz-" keys are culled last (see core/ratelimit.py)
DEDUP_TIMEOUT = 600
# First imports per user. Each new link asks for one, and links can be made over and over
IMPORT_LIMITS = [(5, 86400)]


def _private_key(user_id, account_pk):
    return f"zz-first-import:{user_id}:{account_pk}:private"


def queue_private_import(user, account_pk):
    """Queue the full import again, now with private days. Limits and errors are as for a first import."""
    _queue_full_import(user, _private_key(user.id, account_pk))


def forget_private_import(user_id, account_pk):
    """Private days went off: the import may have missed some, so it has to run again when they go on again."""
    try:
        cache.delete(_private_key(user_id, account_pk))
    except Exception as exc:
        logger.warning(f"Could not release the private import key of user {user_id}: {type(exc).__name__}")


def queue_first_import(user, account_pk):
    """Queue the full import for ``user``. Never raises: this runs inside the OAuth and signup requests.

    ``account_pk`` names the link: a new link gets the import, however soon after the last one.
    """
    _queue_full_import(user, f"zz-first-import:{user.id}:{account_pk}")


def _queue_full_import(user, dedup_key):
    allowance = RateLimitResult(True)
    try:
        if not cache.add(dedup_key, 1, DEDUP_TIMEOUT):
            return
        UserProfile.objects.get_or_create(user=user)
        allowance = hit("first_import", user, limits=IMPORT_LIMITS)
        if not allowance.allowed:
            logger.warning("A first Strava import was not queued: the daily limit is reached")
            # A running import keeps its progress. Without one the card reads "Sync failed" (no reason) and offers
            # "Sync now", which brings the recent days
            if sync_status.get(user.id)["state"] not in sync_status.ACTIVE_STATES:
                sync_status.start(user.id, sync_status.FAILED)
            return
        # Uses up the allowance, so that "Sync now" right after does not list the same history again
        hit("strava_sync", user)
        sync_status.start(user.id, sync_status.QUEUED)
        transaction.on_commit(lambda: _queue(user.id, dedup_key, allowance))
    except Exception as exc:
        _fail(user.id, dedup_key, allowance, exc)


def _queue(user_id, dedup_key, allowance):
    try:
        sync_user_activities_task.delay(user_id, all=True, update=False)
    except Exception as exc:
        _fail(user_id, dedup_key, allowance, exc)


def _fail(user_id, dedup_key, allowance, exc):
    """Record the failure and allow another attempt. Only the exception type is logged."""
    logger.error(f"Could not queue the first Strava import for user {user_id}: {type(exc).__name__}")
    sync_status.fail(user_id, sync_status.STRAVA_ERROR)
    refund(allowance)  # nothing was queued
    try:
        cache.delete(dedup_key)
    except Exception:
        logger.warning(f"Could not release the first import key of user {user_id}")
