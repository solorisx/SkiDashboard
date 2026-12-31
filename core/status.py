"""The status address (ADR-0022) and what the services record for it.

``GET /manage/status.json`` answers, with a key, from a fixed list of facts. Every text in it comes from our code or a
fixed list; a fact that is unknown or can't be read is ``null``. The records are kept in the cache without expiry, best
effort: reading an expired entry would delete it, and the view only reads.
"""

import hashlib
import hmac
import logging
import time
from contextlib import contextmanager
from datetime import timedelta

import redis
from celery.signals import beat_init, task_postrun, task_prerun, worker_ready
from django.conf import settings
from django.core.cache import cache
from django.db import InterfaceError, OperationalError, connection, transaction
from django.http import Http404, HttpResponseNotAllowed, JsonResponse
from django.utils import timezone
from redis.backoff import NoBackoff
from redis.retry import Retry

from activities.models import StravaSyncSettings
from core.error_pages import page_not_found
from core.version import version
from osm import import_status

logger = logging.getLogger(__name__)

# The tasks that are recorded, each with the counts it returns that the answer may show. A new nightly task goes here
TASKS = {
    "activities.tasks.scheduled_strava_sync": (),
    "osm.tasks.osm_import_followups_task": (),
    "osm.tasks.update_piste_segments_task": (),
    "core.tasks.clear_expired_sessions_and_admin_log": (),
    "core.tasks.check_database": ("findings",),
    "core.tasks.purge_unverified_users": ("accounts", "strava_sign_ups", "strava_sign_ups_found"),
}
STOPPED_AFTER = timedelta(hours=2)
STARTS_KEPT = 5
ANSWER_SECONDS = 15

# "zz-": the database cache culls in key order, so these outlive the other entries
NETWORK_FILES_KEY = "zz-status:network_files"

TASK_FIELDS = ("outcome", "started_at", "finished_at", "last_ok_at", "numbers")
IMPORT_FIELDS = ("state", "started_at", "finished_at", "counts", "reason", "note")
# Answer field: model field. ``last_error`` is free text and stays out
SYNC_FIELDS = {
    "enabled": "enable_scheduled_sync",
    "last_run_at": "last_run_at",
    "last_success_at": "last_success_at",
    "users_queued": "last_users_queued",
    "consecutive_failures": "consecutive_failures",
}

# This process's own release: the web service answers, so this is what it runs
LOADED = {"version": version() or None, "at": timezone.now()}

_kept = (0.0, None)  # (monotonic expiry, answer)
_started = {}  # task id -> when this process saw it start


def _task_key(name):
    return f"zz-status:task:{name}"


def _start_key(service):
    return f"zz-status:start:{service}"


@contextmanager
def _recording():
    """Recording must not break a task, a start or an import. The class only: the text could name an address."""
    try:
        yield
    except Exception as exc:
        logger.warning("Status not recorded: %s", type(exc).__name__)


def _service_started(service):
    with _recording():
        key = _start_key(service)
        start = {"version": version() or None, "at": timezone.now()}
        cache.set(key, [start, *(cache.get(key) or [])][:STARTS_KEPT], None)


@worker_ready.connect(weak=False)
def _worker_started(**kwargs):
    _service_started("worker")


@beat_init.connect(weak=False)
def _beat_started(**kwargs):
    _service_started("beat")


@task_prerun.connect(weak=False)
def _task_started(sender=None, task_id=None, **kwargs):
    name = getattr(sender, "name", None)
    if name not in TASKS:
        return
    with _recording():
        _started[task_id] = started_at = timezone.now()
        before = cache.get(_task_key(name)) or {}
        run = dict.fromkeys(TASK_FIELDS)
        run.update(outcome="running", started_at=started_at, last_ok_at=before.get("last_ok_at"))
        cache.set(_task_key(name), run, None)


@task_postrun.connect(weak=False)
def _task_finished(sender=None, task_id=None, retval=None, state=None, **kwargs):
    name = getattr(sender, "name", None)
    if name not in TASKS:
        return
    with _recording():
        started_at = _started.pop(task_id, None)
        run = cache.get(_task_key(name)) or dict.fromkeys(TASK_FIELDS)
        # The record may be of an earlier run, if the start of this one couldn't be written
        if run["started_at"] != started_at:
            run["started_at"] = None
        outcome = {"SUCCESS": "ok", "RETRY": "retry"}.get(state, "failed")
        run.update(outcome=outcome, finished_at=timezone.now(), numbers=None)
        if outcome == "ok":
            run["last_ok_at"] = run["finished_at"]
            if isinstance(retval, dict):
                run["numbers"] = {key: retval[key] for key in TASKS[name] if type(retval.get(key)) is int} or None
        cache.set(_task_key(name), run, None)


def keep_network_files(counts):
    """What ``osm.network_files.load`` returned."""
    if not isinstance(counts, dict):
        return
    with _recording():
        cache.set(NETWORK_FILES_KEY, {"at": timezone.now(), **counts}, None)


def _fact(read, *args):
    """``read(*args)`` in a savepoint of its own, so that one that fails leaves the others readable; None then.

    A timeout or a connection error is raised: nothing more is to be read then.
    """
    try:
        with transaction.atomic():
            return read(*args)
    except (InterfaceError, OperationalError):
        raise
    except Exception as exc:
        logger.warning("Status not read: %s", type(exc).__name__)
        return None


def _read_only():
    """First thing in the transaction: from here on the database refuses writes, and no query runs long."""
    with connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION READ ONLY")
        cursor.execute("SET LOCAL statement_timeout = '2s'")


def _database_bytes():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_database_size(current_database())")
        return cursor.fetchone()[0]


def _task(run, worker_started):
    if not run:
        return None
    run = {field: run.get(field) for field in TASK_FIELDS}
    started = run["started_at"]
    if run["outcome"] == "running" and (
        timezone.now() - started > STOPPED_AFTER or (worker_started and started < worker_started)
    ):
        run["outcome"] = "stopped"
    return run


def _import_run(run):
    """As ``import_status.last_run`` reads it, from an entry that is read already."""
    if not run:
        return None
    run = {field: run.get(field) for field in IMPORT_FIELDS}
    limit = timedelta(seconds=import_status.TIME_LIMIT)
    if run["state"] == import_status.RUNNING and timezone.now() - run["started_at"] > limit:
        run["state"] = import_status.STOPPED
    return run


def _strava_sync():
    row = StravaSyncSettings.objects.order_by("pk").values(*SYNC_FIELDS.values()).first()
    return {name: row[field] for name, field in SYNC_FIELDS.items()} if row else None


def _database_facts():
    short = {name: name.rsplit(".", 1)[1] for name in TASKS}
    facts = {
        "database": "unreachable",
        "database_bytes": None,
        "worker": None,
        "beat": None,
        "tasks": dict.fromkeys(short.values()),
        "network_files": None,
        "osm_import": {"last": None, "last_success": None},
        "strava_sync": dict.fromkeys(SYNC_FIELDS),
    }
    imports = {"last": import_status.LAST_RUN_KEY, "last_success": import_status.LAST_SUCCESS_KEY}
    keys = [_start_key("worker"), _start_key("beat"), *map(_task_key, TASKS), NETWORK_FILES_KEY, *imports.values()]
    try:
        with transaction.atomic():
            _read_only()
            facts["database"] = "ok"
            facts["database_bytes"] = _fact(_database_bytes)
            # One query for all of them, so that a locked or slow cache table costs one timeout
            entries = _fact(cache.get_many, keys) or {}
            for service in ("worker", "beat"):
                facts[service] = entries.get(_start_key(service))
            worker_started = facts["worker"][0]["at"] if facts["worker"] else None
            for name, key in short.items():
                facts["tasks"][key] = _fact(_task, entries.get(_task_key(name)), worker_started)
            facts["network_files"] = entries.get(NETWORK_FILES_KEY)
            facts["osm_import"] = {name: _fact(_import_run, entries.get(key)) for name, key in imports.items()}
            facts["strava_sync"] = _fact(_strava_sync) or facts["strava_sync"]
    except Exception as exc:
        # A timeout or a lost connection ends the reading: every further query could wait as long
        facts["database"] = "unreachable"
        logger.warning("Status: database not read: %s", type(exc).__name__)
    return facts


def _queue():
    """(state of the broker, waiting and taken messages), asked directly: Celery's own connection would retry."""
    try:
        with redis.Redis.from_url(
            settings.CELERY_BROKER_URL, socket_timeout=1, socket_connect_timeout=1, retry=Retry(NoBackoff(), 0)
        ) as client:
            # "unacked": what a worker has taken, running or waiting for its time
            return "ok", {"waiting": client.llen("celery"), "taken": client.hlen("unacked")}
    except Exception as exc:
        # No exception text: it can contain the broker URL
        logger.warning("Status: broker not read: %s", type(exc).__name__)
        return "unreachable", {"waiting": None, "taken": None}


def _answer():
    global _kept
    expires, answer = _kept
    if time.monotonic() < expires:
        return answer
    facts = _database_facts()
    broker, queue = _queue()
    answer = {
        "generated_at": timezone.now(),
        "database": facts.pop("database"),
        "database_bytes": facts.pop("database_bytes"),
        "broker": broker,
        "queue": queue,
        "web": LOADED,
        **facts,
    }
    _kept = (time.monotonic() + ANSWER_SECONDS, answer)
    return answer


def _has_key(request):
    scheme, _, key = request.META.get("HTTP_AUTHORIZATION", "").partition(" ")
    if not settings.STATUS_KEY_SHA256 or scheme != "Bearer" or not key:
        return False
    return hmac.compare_digest(hashlib.sha256(key.encode()).hexdigest(), settings.STATUS_KEY_SHA256)


def status(request):
    if not _has_key(request):
        response = page_not_found(request, Http404())
    elif request.method not in ("GET", "HEAD"):
        response = HttpResponseNotAllowed(["GET", "HEAD"])
    else:
        response = JsonResponse(_answer())
    response["Cache-Control"] = "no-store"
    return response
