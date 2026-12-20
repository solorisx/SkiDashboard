"""Small per-user throttle for user-triggered actions, built on the default cache.

Works on ``DatabaseCache`` (see ``CACHES`` in settings), so it deliberately avoids the cache backend's increment helper:
on Django 5.2 it is a ``get`` followed by a ``set`` *without* a timeout, which would reset every
counter's expiry to the default timeout. Counters are bumped with ``_bump`` and an explicit timeout.

Limits are fixed (calendar-aligned) windows, configured in ``settings.USER_ACTION_RATE_LIMITS`` as
``{action: [(limit, window_seconds), ...]}``.

Concurrency: ``cache.add`` on a missing key is atomic, so a window with ``limit == 1`` is race-free.
For larger limits the ``get`` + ``set`` in ``_bump`` can lose updates, so N concurrent requests can
overshoot a window by up to N - 1. That is accepted.
"""

import logging
import math
import time
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.cache import cache

logger = logging.getLogger(__name__)

# The DB cache culls the alphabetically first keys once MAX_ENTRIES is exceeded, after expired rows.
# The "zz-" prefix makes these keys sort last, so they are culled last.
KEY_PREFIX = "zz-rl"

_EXPIRY_MARGIN = 60  # seconds a counter outlives its window


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    retry_after: int = 0  # seconds until the denying window resets, 0 if allowed
    keys: tuple[tuple[str, int], ...] = ()  # (key, timeout) bumped, for refund()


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


def _windows(action, user, now):
    """Yield (key, timeout, limit, retry_after) for each configured window of an action."""
    for limit, window in settings.USER_ACTION_RATE_LIMITS[action]:
        window_end = (int(now // window) + 1) * window
        key = f"{KEY_PREFIX}:{action}:{user.id}:{window}:{int(now // window)}"
        yield key, int(window_end - now + _EXPIRY_MARGIN), limit, max(1, math.ceil(window_end - now))


def hit(action, user):
    """Check and consume one allowance for ``user``. Staff are never throttled; cache errors fail open."""
    if getattr(user, "is_staff", False):
        return RateLimitResult(True)
    if action not in settings.USER_ACTION_RATE_LIMITS:
        # A programming error, not a cache error: never fail open on it.
        raise ImproperlyConfigured(f"Unknown rate limit action: {action!r}")
    bumped = []
    try:
        now = time.time()
        windows = list(_windows(action, user, now))

        # Check first: a refused attempt consumes nothing in any window.
        denied = [retry for key, _t, limit, retry in windows if (cache.get(key) or 0) >= limit]
        if denied:
            return RateLimitResult(False, max(denied))

        # Bump, then verify: another request may have got in between check and bump.
        for key, timeout, limit, retry in windows:
            value = _bump(key, timeout)
            bumped.append((key, timeout))
            if value > limit:
                refund(RateLimitResult(True, keys=tuple(bumped)))
                return RateLimitResult(False, retry)
        return RateLimitResult(True, keys=tuple(bumped))
    except Exception:
        logger.warning("Rate limit check failed for action %s, user %s; allowing", action, user.id, exc_info=True)
        return RateLimitResult(True)


def refund(result):
    """Undo the bumps of a ``hit()``, e.g. when the action could not be queued. Never goes below 0."""
    for key, timeout in result.keys:
        try:
            value = cache.get(key)
            if value is None:
                continue
            if value <= 1:
                # Delete rather than store 0, so the next hit goes through the atomic ``add`` again.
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
        return f"about {hours} hours"
    return f"about {minutes} minute{'s' if minutes != 1 else ''}"
