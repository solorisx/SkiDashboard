"""Queue the import of a user's ski history once Strava is linked."""

import logging

from django.core.cache import cache
from django.db import transaction

from core.models import UserProfile
from core.ratelimit import hit

from . import sync_status
from .tasks import sync_user_activities_task

logger = logging.getLogger(__name__)

# Allauth can send both signals for one signup. "zz-" keys are culled last (see core/ratelimit.py)
DEDUP_TIMEOUT = 600


def queue_first_import(user, account_pk):
    """Queue the full import for ``user``. Never raises: this runs inside the OAuth and signup requests.

    ``account_pk`` names the link: a new link gets the import, however soon after the last one.
    """
    dedup_key = f"zz-first-import:{user.id}:{account_pk}"
    try:
        if not cache.add(dedup_key, 1, DEDUP_TIMEOUT):
            return
        UserProfile.objects.get_or_create(user=user)
        # Uses up the allowance, so that "Sync now" right after does not list the same history again
        hit("strava_sync", user)
        sync_status.start(user.id, sync_status.QUEUED)
        transaction.on_commit(lambda: _queue(user.id, dedup_key))
    except Exception as exc:
        _fail(user.id, dedup_key, exc)


def _queue(user_id, dedup_key):
    try:
        sync_user_activities_task.delay(user_id, all=True, update=False)
    except Exception as exc:
        _fail(user_id, dedup_key, exc)


def _fail(user_id, dedup_key, exc):
    """Record the failure and allow another attempt. Only the exception type is logged."""
    logger.error(f"Could not queue the first Strava import for user {user_id}: {type(exc).__name__}")
    sync_status.fail(user_id, sync_status.STRAVA_ERROR)
    try:
        cache.delete(dedup_key)
    except Exception:
        logger.warning(f"Could not release the first import key of user {user_id}")
