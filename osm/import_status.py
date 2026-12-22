"""The last run and the last successful run of the OSM import, for the staff page only.

Two cache entries without expiry. The database cache may still cull them, so the state is best effort.
Nothing here raises: recording a run must not break it. Exception text is never stored.
"""

import logging
import resource
import time
from datetime import timedelta

from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

# A full planet import takes about 24 min end to end locally, with a peak of 517 MiB
# (measured for solorisx/slopelog-planning#240).
SOFT_TIME_LIMIT = 2 * 3600
TIME_LIMIT = SOFT_TIME_LIMIT + 10 * 60
LOCK_SECONDS = TIME_LIMIT + 10 * 60

# "zz-" keys sort last, so the database cache culls them last (see core/ratelimit.py)
LAST_RUN_KEY = "zz-osm-import:last"
LAST_SUCCESS_KEY = "zz-osm-import:success"
PROGRESS_SECONDS = 60

RUNNING = "running"
DONE = "done"
FAILED = "failed"
SKIPPED = "skipped"
STOPPED = "stopped"  # never stored: a run that is still marked running after the hard limit


def _write(key, run):
    try:
        cache.set(key, run, None)
    except Exception as exc:
        logger.warning(f"Could not store the OSM import state: {type(exc).__name__}")


def _read(key):
    try:
        return cache.get(key)
    except Exception as exc:
        logger.warning(f"Could not read the OSM import state: {type(exc).__name__}")
        return None


def start():
    """Record a new run and return it, to be handed to ``progress`` and ``finish``."""
    run = {
        "state": RUNNING,
        "started_at": timezone.now(),
        "finished_at": None,
        "duration": None,
        "counts": None,
        "peak_rss": None,
        "reason": None,
        "phase": None,
        "progress": 0,
        "progress_at": None,
        "note": None,
    }
    _write(LAST_RUN_KEY, run)
    return run


def progress(run, phase, count):
    """Keep the current phase and the items done in it; stored at most once per minute."""
    run.update(phase=phase, progress=count)
    now = time.monotonic()
    if run["progress_at"] is None or now - run["progress_at"] >= PROGRESS_SECONDS:
        run["progress_at"] = now
        _write(LAST_RUN_KEY, run)


def finish(run, state, counts=None, reason=None):
    finished = timezone.now()
    run.update(
        state=state,
        finished_at=finished,
        duration=timedelta(seconds=round((finished - run["started_at"]).total_seconds())),
        counts=counts,
        # Worker peak in MiB (KiB on Linux): the maximum since the worker process started, not of this run alone
        peak_rss=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
        reason=reason,
    )
    _write(LAST_RUN_KEY, run)
    if state == DONE:
        _write(LAST_SUCCESS_KEY, run)


def note(text):
    """Add a remark to the last successful run, and to the last run if it is the same one."""
    success = _read(LAST_SUCCESS_KEY)
    if not success:
        return
    success["note"] = text
    _write(LAST_SUCCESS_KEY, success)
    last = _read(LAST_RUN_KEY)
    if last and last["started_at"] == success["started_at"]:
        _write(LAST_RUN_KEY, success)


def last_run():
    run = _read(LAST_RUN_KEY)
    if run and run["state"] == RUNNING and timezone.now() - run["started_at"] > timedelta(seconds=TIME_LIMIT):
        return {**run, "state": STOPPED}
    return run


def last_success():
    return _read(LAST_SUCCESS_KEY)
