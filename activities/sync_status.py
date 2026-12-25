"""Per-user state of the current Strava sync, for display only.

One cache entry per user. The database cache may cull it, so the state is best effort;
``UserProfile.last_strava_sync`` is the persistent part.
An active state that nothing has written to for ``SYNC_STALE_SECONDS`` was left behind by a lost run and reads as idle. Writes never raise: showing progress must not break a sync.
Exception text is never stored.

A listing that reports its progress has a number, its start in milliseconds. The entry keeps two of them: ``run``, the
listing whose progress it shows, and ``full``, the newest listing of the whole history that has queued its imports.
Import chains older than ``full`` stop. A chain carries its number as the value of ``track``; ``True`` comes from a message without one.
"""

import logging
import time
from datetime import timedelta

from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .sources import lock_user_imports

logger = logging.getLogger(__name__)

# "zz-" keys sort last, so the database cache culls them last (see core/ratelimit.py)
KEY_PREFIX = "zz-sync"
TIMEOUT = 7 * 24 * 3600
SYNC_STALE_SECONDS = 3600

IDLE = "idle"
QUEUED = "queued"
LISTING = "listing"
IMPORTING = "importing"
WAITING = "waiting"
DONE = "done"
FAILED = "failed"
ACTIVE_STATES = (QUEUED, LISTING, IMPORTING, WAITING)

NOT_CONNECTED = "not_connected"
RECONNECT = "reconnect"
STRAVA_ERROR = "strava_error"


def key(user_id):
    return f"{KEY_PREFIX}:{user_id}"


def _entry(state=IDLE):
    return {
        "state": state,
        "total": 0,
        "ok": 0,
        "failed": 0,
        "skipped": {"not_ski": 0, "deleted": 0, "already_imported": 0},
        "reason": None,
        "resume_at": None,
    }


def _is_stale(entry):
    if entry["state"] not in ACTIVE_STATES:
        return False
    since = entry.get("updated_at", 0)
    # Nothing is written while a sync waits, so measure from when it is due to resume
    if entry["state"] == WAITING and entry["resume_at"]:
        since = parse_datetime(entry["resume_at"]).timestamp()
    return time.time() - since > SYNC_STALE_SECONDS


def get(user_id):
    try:
        entry = cache.get(key(user_id))
    except Exception as exc:
        logger.warning(f"Could not read the sync state of user {user_id}: {type(exc).__name__}")
        entry = None
    if not entry or _is_stale(entry):
        return _entry()
    return entry


def _peek(user_id):
    """The stored entry, stale or not, as the numbers in it stay valid. Empty if there is none."""
    try:
        return cache.get(key(user_id)) or {}
    except Exception as exc:
        logger.warning(f"Could not read the sync state of user {user_id}: {type(exc).__name__}")
        return {}


def superseded(user_id, run):
    """Whether a newer listing of the whole history than ``run`` has queued its imports. Never for a chain without one."""
    if isinstance(run, bool) or not run:
        return False
    return _peek(user_id).get("full", 0) > run


def _counts(entry, run):
    """Whether ``run`` may write to ``entry``. ``None`` is a writer that is no import, such as a web request."""
    if run is None or not entry:
        return True
    if run is True:
        return "run" not in entry
    return entry.get("run") == run


def _numbers(entry):
    return {name: entry[name] for name in ("run", "full") if name in entry}


def _store(user_id, entry):
    cache.set(key(user_id), {**entry, "updated_at": time.time()}, TIMEOUT)


def _write(user_id, change):
    """Apply ``change(entry or None)`` under the user's import lock and store the entry it returns, if any."""
    try:
        with transaction.atomic():
            lock_user_imports(user_id)
            entry = change(cache.get(key(user_id)))
            if entry is not None:
                _store(user_id, entry)
    except Exception as exc:
        logger.warning(f"Could not store the sync state of user {user_id}: {type(exc).__name__}")


def _replace(user_id, entry):
    """Store ``entry`` without the import lock, so that a web request never waits for a running import."""
    try:
        _store(user_id, entry)
    except Exception as exc:
        logger.warning(f"Could not store the sync state of user {user_id}: {type(exc).__name__}")


def start(user_id, state, run=None):
    """Begin a new sync in ``state``, dropping the previous one. A listing passes its number as ``run``."""
    previous = _peek(user_id)
    entry = _entry(state)
    if "full" in previous:
        entry["full"] = previous["full"]
    if run is not None:
        entry["run"] = run
    _replace(user_id, entry)


def listed(user_id, total, skipped, run=None):
    """The listing found ``total`` activities to import. Ignored if a newer listing has taken over."""
    previous = _peek(user_id)
    # An older number is an entry that a late write of its chain brought back: this listing takes over again
    if run is not None and previous.get("run", 0) > run:
        return
    entry = _entry(IMPORTING if total else DONE)
    entry.update(_numbers(previous), total=total, skipped=dict(skipped))
    if run is not None:
        entry["run"] = run
    _replace(user_id, entry)


def listed_in_full(user_id, run):
    """The listing ``run`` of the whole history has queued its imports, or had none: older chains can stop.

    Not before, so that a listing that fails leaves the running import alone.
    """

    def change(entry):
        entry = entry or _entry()
        entry["full"] = max(entry.get("full", 0), run)
        return entry

    _write(user_id, change)


def advance(user_id, ok=0, failed=0, run=None):
    """Count finished imports. Ignored unless a listed sync is running, e.g. for leftovers of an earlier one."""

    def change(entry):
        if not entry or entry["state"] not in (IMPORTING, WAITING) or not entry["total"] or not _counts(entry, run):
            return None
        entry["ok"] += ok
        entry["failed"] += failed
        entry["state"] = DONE if entry["ok"] + entry["failed"] >= entry["total"] else IMPORTING
        entry["resume_at"] = None
        return entry

    _write(user_id, change)


def waiting(user_id, seconds, run=None):
    """The sync is deferred for ``seconds`` because Strava API usage is high."""
    resume_at = (timezone.now() + timedelta(seconds=seconds)).isoformat()

    def change(entry):
        if not _counts(entry, run):
            return None
        if not entry or entry["state"] in (DONE, FAILED):
            entry = {**_entry(), **_numbers(entry or {})}
        entry.update(state=WAITING, resume_at=resume_at)
        return entry

    _write(user_id, change)


def fail(user_id, reason, run=None):
    def change(entry):
        if not _counts(entry, run):
            return None
        entry = entry or _entry()
        entry.update(state=FAILED, reason=reason, resume_at=None)
        return entry

    _write(user_id, change)
