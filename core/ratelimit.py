"""Small per-user throttle for user-triggered actions, built on the default cache.

Works on ``DatabaseCache`` (see ``CACHES`` in settings), so it deliberately avoids the cache backend's increment helper:
on Django 5.2 it is a ``get`` followed by a ``set`` *without* a timeout, which would reset every
counter's expiry to the default timeout. Counters are bumped with ``_bump`` and an explicit timeout.

Limits are fixed (calendar-aligned) windows, configured in ``settings.USER_ACTION_RATE_LIMITS`` as
``{action: [(limit, window_seconds), ...]}``.

Concurrency: ``hit`` and ``refund`` run in a transaction that first takes a PostgreSQL advisory lock for the
user, so the read-modify-write of the counters is one at a time per user, across processes and whatever the cache
backend. Different users don't wait for each other. Inside a caller's transaction the lock is held until that ends.

On an error nothing is counted or refunded and the action is allowed: the limits guard against heavy use, and an
outage of ours should lock nobody out.
"""

import logging
import math
import time
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.cache import cache
from django.db import connection, transaction
from django.utils.translation import ngettext

logger = logging.getLogger(__name__)

# The DB cache culls the alphabetically first keys once MAX_ENTRIES is exceeded, after expired rows.
# The "zz-" prefix makes these keys sort last, so they are culled last.
KEY_PREFIX = "zz-rl"

_EXPIRY_MARGIN = 60  # seconds a counter outlives its window

# First key of the two-key advisory lock; the second is the user id.
USER_LOCK_NAMESPACE = 0x524C494D  # "RLIM"


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    retry_after: int = 0  # seconds until the denying window resets, 0 if allowed
    keys: tuple[tuple[str, int], ...] = ()  # (key, timeout) bumped, for refund()
    user_id: int | None = None  # whose lock refund() takes


def _lock(user_id):
    """Wait for the user's counters; held until the current transaction ends."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [USER_LOCK_NAMESPACE, user_id])


def _bump(key, timeout):
    """Increment a counter, always setting an explicit timeout. Returns the new value."""
    if cache.add(key, 1, timeout):
        return 1
    value = cache.get(key)
    if value is None:
        cache.set(key, 1, timeout)
        return 1
    cache.set(key, value + 1, timeout)
    return value + 1


def _windows(action, user, now, limits=None):
    """Yield (key, timeout, limit, retry_after) for each window of an action, by default those of the setting."""
    for limit, window in settings.USER_ACTION_RATE_LIMITS[action] if limits is None else limits:
        window_end = (int(now // window) + 1) * window
        key = f"{KEY_PREFIX}:{action}:{user.id}:{window}:{int(now // window)}"
        yield key, int(window_end - now + _EXPIRY_MARGIN), limit, max(1, math.ceil(window_end - now))


def hit(action, user, limits=None):
    """Check and consume one allowance for ``user``. Staff are never throttled; cache errors fail open.

    ``limits``, as in the setting, is for an action that only its caller knows.
    """
    if getattr(user, "is_staff", False):
        return RateLimitResult(True)
    if limits is None:
        if action not in settings.USER_ACTION_RATE_LIMITS:
            # A programming error, not a cache error: never fail open on it.
            raise ImproperlyConfigured(f"Unknown rate limit action: {action!r}")
        limits = settings.USER_ACTION_RATE_LIMITS[action]
    try:
        with transaction.atomic():
            _lock(user.id)
            windows = list(_windows(action, user, time.time(), limits))

            # Check first: a refused attempt consumes nothing in any window.
            denied = [retry for key, _t, limit, retry in windows if (cache.get(key) or 0) >= limit]
            if denied:
                return RateLimitResult(False, max(denied))

            for key, timeout, _limit, _retry in windows:
                _bump(key, timeout)
        return RateLimitResult(True, keys=tuple((key, timeout) for key, timeout, _l, _r in windows), user_id=user.id)
    except Exception:
        # The transaction rolled back, so there is nothing to refund
        logger.warning("Rate limit check failed for action %s, user %s; allowing", action, user.id, exc_info=True)
        return RateLimitResult(True)


def refund(result):
    """Undo the bumps of a ``hit()``, e.g. when the action could not be queued. Never goes below 0."""
    if not result.keys:
        return
    try:
        with transaction.atomic():
            _lock(result.user_id)
            for key, timeout in result.keys:
                value = cache.get(key)
                if value is None:
                    continue
                if value <= 1:
                    # Delete rather than store 0, so the next hit goes through ``add`` again.
                    cache.delete(key)
                else:
                    cache.set(key, value - 1, timeout)
    except Exception:
        logger.warning("Rate limit refund failed", exc_info=True)


def wait_text(result):
    """Human-readable wait time: minutes, or hours from 90 minutes on."""
    minutes = max(1, math.ceil(result.retry_after / 60))
    if minutes >= 90:
        hours = math.ceil(minutes / 60)
        return ngettext("about %(count)s hour", "about %(count)s hours", hours) % {"count": hours}
    return ngettext("about %(count)s minute", "about %(count)s minutes", minutes) % {"count": minutes}
