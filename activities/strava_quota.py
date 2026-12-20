"""Track Strava API usage and tell background work when to wait.

Strava reports usage in response headers (``X-RateLimit-*`` for all requests and ``X-ReadRateLimit-*`` for
non-upload requests), each as ``"<15 minute>,<daily>"``. ``RecordingRateLimiter`` is handed to every stravalib
client, so the headers of every response (errors included) are recorded in one shared cache entry. It never sleeps
and never raises, unlike stravalib's default limiter, which sleeps inside the calling worker.

The cache is database-backed and shares the default connection, so a cache write inside a transaction would hold
the row lock until commit and be rolled back on error. Observations are therefore collected in a thread-local buffer
and written when no transaction is open, on commit, or by ``flush_pending()`` (which the Strava tasks call in a
``finally`` block, after any rollback).
"""

import logging
import random
import threading
import time

from django.conf import settings
from django.core.cache import cache
from django.db import connection, transaction

logger = logging.getLogger(__name__)

USAGE_CACHE_KEY = "zz-strava-usage"  # "zz-" so the cache's culling (which removes the oldest keys first) spares it
USAGE_CACHE_TIMEOUT = 90000  # 25 h: outlives the daily window it describes

WINDOW_15MIN_SECONDS = 900
DAY_SECONDS = 86400

# Header name -> kind. Strava's "read" limit covers every non-upload request (GET and PUT alike).
_HEADERS = {
    "read": ("x-readratelimit-limit", "x-readratelimit-usage"),
    "overall": ("x-ratelimit-limit", "x-ratelimit-usage"),
}
_FIELDS = ("limit_15min", "limit_daily", "usage_15min", "usage_daily")

# Deferral bounds (seconds). Everything stays below the broker's 3,600 s visibility timeout.
MAX_DEFER_SECONDS = 1500
SHORT_JITTER_SECONDS = 600
DAILY_JITTER_SECONDS = 300

_local = threading.local()


def _window_15min(timestamp):
    return int(timestamp // WINDOW_15MIN_SECONDS)


def _day(timestamp):
    return int(timestamp // DAY_SECONDS)


def _parse_pair(value):
    """'12,345' -> (12, 345); None if missing or malformed."""
    try:
        first, second = str(value).split(",")
        first, second = int(first.strip()), int(second.strip())
    except (TypeError, ValueError):
        return None
    if first < 0 or second < 0:
        return None
    return first, second


def parse_headers(headers):
    """Parse response headers into ``{kind: {field: int}}``. Case-insensitive; malformed values are ignored."""
    try:
        lowered = {str(key).lower(): value for key, value in dict(headers).items()}
    except Exception:
        logger.debug("Unreadable Strava rate-limit headers", exc_info=True)
        return {}
    parsed = {}
    for kind, (limit_header, usage_header) in _HEADERS.items():
        usage = _parse_pair(lowered.get(usage_header))
        limit = _parse_pair(lowered.get(limit_header))
        if usage is None:
            if usage_header in lowered:
                logger.debug("Ignoring malformed %s header", usage_header)
            continue
        entry = {"usage_15min": usage[0], "usage_daily": usage[1]}
        if limit is not None:
            entry.update(limit_15min=limit[0], limit_daily=limit[1])
        elif limit_header in lowered:
            logger.debug("Ignoring malformed %s header", limit_header)
        parsed[kind] = entry
    return parsed


def _merge(stored, new):
    """Merge two observations (``{"observed_at": t, "read": {...}, "overall": {...}}``).

    Within the same quarter-hour (or UTC day) the higher usage wins, so a response that is written late can't lower
    the stored value. The newer observation supplies the limits and decides which windows are current.
    """
    if not stored:
        return new
    if not new:
        return stored
    newer, older = (new, stored) if new["observed_at"] >= stored["observed_at"] else (stored, new)
    same_15min = _window_15min(newer["observed_at"]) == _window_15min(older["observed_at"])
    same_day = _day(newer["observed_at"]) == _day(older["observed_at"])
    merged = {"observed_at": newer["observed_at"]}
    for kind in _HEADERS:
        a, b = newer.get(kind), older.get(kind)
        if not a and not b:
            continue
        entry = dict(b or {})
        entry.update(a or {})
        if a and b:
            if same_15min:
                entry["usage_15min"] = max(a.get("usage_15min", 0), b.get("usage_15min", 0))
            if same_day:
                entry["usage_daily"] = max(a.get("usage_daily", 0), b.get("usage_daily", 0))
        elif b:
            # only the older observation has this kind: keep its figures for the windows still current
            if not same_15min:
                entry["usage_15min"] = 0
            if not same_day:
                entry["usage_daily"] = 0
        merged[kind] = {field: entry[field] for field in _FIELDS if field in entry}
    return merged


def _buffer_observation(observation):
    _local.pending = _merge(getattr(_local, "pending", None), observation)


def _flush_registered():
    """True if ``flush_pending`` is already waiting among the open transaction's on-commit hooks."""
    try:
        return any(entry[1] is flush_pending for entry in connection.run_on_commit)
    except Exception:
        return False


def record_headers(headers, method=None):
    """Buffer one response's usage, then write it now (no open transaction) or when the transaction commits."""
    parsed = parse_headers(headers)
    if not parsed:
        return
    _buffer_observation({"observed_at": time.time(), **parsed})
    if connection.in_atomic_block:
        if not _flush_registered():
            transaction.on_commit(flush_pending)
    else:
        flush_pending()


def flush_pending():
    """Write the buffered observation to the shared cache entry (max-merged) and clear the buffer."""
    observation = getattr(_local, "pending", None)
    _local.pending = None
    if not observation:
        return
    try:
        cache.set(USAGE_CACHE_KEY, _merge(cache.get(USAGE_CACHE_KEY), observation), timeout=USAGE_CACHE_TIMEOUT)
    except Exception as exc:
        logger.warning(f"Could not store Strava API usage: {exc}")


class RecordingRateLimiter:
    """stravalib ``rate_limiter``: records usage from the response headers, never sleeps and never raises."""

    def __call__(self, headers, method=None):
        try:
            record_headers(headers, method)
        except Exception:
            logger.debug("Could not record Strava API usage", exc_info=True)


def is_rate_limited(exc):
    """True if ``exc`` is Strava answering 429. stravalib raises ``Fault`` with the response attached for a 429."""
    from stravalib import exc as strava_exc

    if isinstance(exc, strava_exc.RateLimitExceeded):
        return True
    return isinstance(exc, strava_exc.Fault) and getattr(getattr(exc, "response", None), "status_code", None) == 429


def mark_exhausted():
    """After a 429: treat the current 15-minute window as used up, whatever the last headers said."""
    stored = cache.get(USAGE_CACHE_KEY) or {}
    limit = (stored.get("read") or {}).get("limit_15min") or settings.STRAVA_API_LIMIT_15MIN
    _buffer_observation({"observed_at": time.time(), "read": {"usage_15min": limit, "limit_15min": limit}})
    flush_pending()


def current_usage():
    """Return ``{"short": fraction, "daily": fraction}`` of the limits used, ignoring windows that have rolled over."""
    try:
        stored = cache.get(USAGE_CACHE_KEY)
    except Exception as exc:
        logger.warning(f"Could not read Strava API usage: {exc}")
        stored = None
    usage = {"short": 0.0, "daily": 0.0}
    if not stored:
        return usage
    now = time.time()
    short_current = _window_15min(stored["observed_at"]) == _window_15min(now)
    daily_current = _day(stored["observed_at"]) == _day(now)
    for kind in _HEADERS:
        entry = stored.get(kind)
        if not entry:
            continue
        # The tighter of the read and overall limits decides
        if short_current and entry.get("limit_15min"):
            usage["short"] = max(usage["short"], entry.get("usage_15min", 0) / entry["limit_15min"])
        if daily_current and entry.get("limit_daily"):
            usage["daily"] = max(usage["daily"], entry.get("usage_daily", 0) / entry["limit_daily"])
    return usage


def worker_defer_seconds():
    """Seconds a background Strava task should wait before trying again, or None if usage leaves room."""
    usage = current_usage()
    now = time.time()
    wait = None
    if usage["short"] >= settings.STRAVA_WORKER_SHORT_FRACTION:
        to_boundary = WINDOW_15MIN_SECONDS - now % WINDOW_15MIN_SECONDS
        wait = to_boundary + random.uniform(0, SHORT_JITTER_SECONDS)
    if usage["daily"] >= settings.STRAVA_WORKER_DAILY_FRACTION:
        to_midnight = DAY_SECONDS - now % DAY_SECONDS
        daily_wait = min(MAX_DEFER_SECONDS, to_midnight) + random.uniform(0, DAILY_JITTER_SECONDS)
        wait = daily_wait if wait is None else max(wait, daily_wait)
    if wait is None:
        return None
    return int(max(1, min(MAX_DEFER_SECONDS, wait)))
