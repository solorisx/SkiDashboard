"""Error reports by e-mail: one for each new server or worker error, without personal data.

``ErrorReportHandler`` sits in ``LOGGING``. It builds a report from an allow-list (exception class, code locations,
logger, URL pattern, task name, service, commit) and queues ``core.tasks.send_error_report``, which calls ``deliver``.
Log messages, arguments, variables, real paths and users are never read. Nothing happens without
``ERROR_REPORT_EMAIL``.

This module is imported while logging is configured, before the apps are ready: Celery, the tasks and anything that
touches models are imported inside functions.
"""

import hashlib
import logging
import os
import sys
import threading
import time
from contextlib import contextmanager

from django.apps import apps
from django.conf import settings
from django.core.signals import request_started

logger = logging.getLogger(__name__)

TASK_NAME = "core.tasks.send_error_report"
MAX_FRAMES = 30
QUEUE_AGAIN_AFTER = 3600  # seconds, per process and kind of error
PAUSE_AFTER_FAILURE = 60
MAILS_PER_DAY = 20
DAY = 86400
# For the publish of a report only: the request that hit the error must not wait long for the broker
PUBLISH_OPTIONS = {
    "max_retries": 1,
    "interval_start": 0,
    "interval_step": 0,
    "socket_timeout": 1,
    "socket_connect_timeout": 1,
}

_local = threading.local()
_queued = {}  # key -> monotonic time of the last publish
_claims = {}  # cache key -> monotonic expiry, used while the cache does not work
_paused_until = 0.0


def reset():
    """Forget what this process has queued and claimed (for tests)."""
    global _paused_until
    _queued.clear()
    _claims.clear()
    _paused_until = 0.0
    _local.seen = _local.busy = False


def _new_request(**kwargs):
    _local.seen = False


request_started.connect(_new_request, dispatch_uid="core.error_reports")


@contextmanager
def reporting():
    """Errors logged by this thread inside the block are not reported: they come from reporting itself."""
    before = getattr(_local, "busy", False)
    _local.busy = True
    try:
        yield
    finally:
        _local.busy = before


class ErrorReportHandler(logging.Handler):
    def emit(self, record):
        try:
            if not settings.ERROR_REPORT_EMAIL or getattr(_local, "busy", False) or not apps.ready:
                return
            seen = getattr(_local, "seen", False)
            _local.seen = True
            with reporting():
                _queue(record, seen)
        except Exception as exc:
            logger.warning("Error report not queued: %s", type(exc).__name__)


def _queue(record, seen):
    global _paused_until

    if record.name.startswith("django.security."):
        return
    # django.request logs the 500 response of an error that was logged already
    if seen and record.name == "django.request" and not record.exc_info:
        return
    exc_info = record.exc_info or sys.exc_info()
    exc_class = exc_info[0]
    if exc_class is not None:
        from django.http import UnreadablePostError

        if issubclass(exc_class, UnreadablePostError):
            return
    task = _task_name(record)
    if task == TASK_NAME:
        return

    now = time.monotonic()
    if now < _paused_until:
        return
    payload = _payload(record, exc_info, task)
    key = payload["key"]
    if now - _queued.get(key, -QUEUE_AGAIN_AFTER) < QUEUE_AGAIN_AFTER:
        return
    try:
        _publish(payload)
    except Exception:
        _paused_until = time.monotonic() + PAUSE_AFTER_FAILURE
        raise
    _queued[key] = now


def _publish(payload):
    from activities.celery import app
    from core.tasks import send_error_report

    # A connection of its own: these options must not apply to the publishes of other tasks
    with app.connection_for_write(transport_options=PUBLISH_OPTIONS) as connection:
        send_error_report.apply_async(args=[payload], connection=connection, retry=False, ignore_result=True)


def _task_name(record):
    # Celery's records carry the task's arguments too: the name is the only thing read
    if record.name.startswith("celery."):
        data = getattr(record, "data", None)
        if isinstance(data, dict) and data.get("name"):
            return str(data["name"])
    from celery import current_task

    return current_task.name if current_task else None


def _location(filename):
    """Path of a code file without the machine's directories, and whether it is a file of this repository."""
    path = filename.replace(os.sep, "/")
    if "site-packages/" in path:
        return path.split("site-packages/", 1)[1], False
    root = str(settings.BASE_DIR).replace(os.sep, "/") + "/"
    if path.startswith(root):
        return path[len(root) :], True
    return "/".join(path.split("/")[-2:]), False


def _frames(record, traceback):
    """(filename, line, function) from the outermost to the innermost frame; the call site without a traceback."""
    frames = []
    while traceback is not None:
        code = traceback.tb_frame.f_code
        frames.append((code.co_filename, traceback.tb_lineno, code.co_name))
        traceback = traceback.tb_next
    return frames or [(record.pathname, record.lineno, record.funcName)]


def _url_pattern(record):
    if record.name == "django.request":
        match = getattr(getattr(record, "request", None), "resolver_match", None)
        return getattr(match, "route", None)
    return getattr(record, "url_pattern", None)


def _payload(record, exc_info, task):
    exc_class = exc_info[0]
    exception = None
    if exc_class is not None:
        exception = f"{exc_class.__module__}.{exc_class.__qualname__}".removeprefix("builtins.")
    frames = []
    innermost_own = None
    for filename, line, function in _frames(record, exc_info[2]):
        path, own = _location(filename)
        frames.append({"path": path, "line": line, "function": function})
        if own:
            innermost_own = (path, function)
    url_pattern = _url_pattern(record)

    # No line number: an edit elsewhere in the file must not make an old error new
    parts = [exception, *(innermost_own or (None, None))]
    if innermost_own is None or innermost_own[0].endswith("middleware.py"):
        parts.append(url_pattern or task)
    return {
        "key": hashlib.sha256("|".join(str(part) for part in parts).encode()).hexdigest()[:32],
        "exception": exception,
        "frames": frames[-MAX_FRAMES:],
        "logger": record.name,
        "url_pattern": url_pattern,
        "task": task,
        "service": os.getenv("RAILWAY_SERVICE_NAME"),
        "commit": os.getenv("RAILWAY_GIT_COMMIT_SHA"),
    }


def _claim(key):
    """Take ``key`` for a day; False if it is taken. Falls back to this process's memory without a cache."""
    from django.core.cache import cache

    try:
        if cache.add(key, 1, DAY):
            return True
        # The database cache answers False for a database error too
        if cache.get(key) is not None:
            return False
    except Exception:
        pass
    now = time.monotonic()
    if _claims.get(key, 0) > now:
        return False
    _claims[key] = now + DAY
    return True


def _release(key):
    from django.core.cache import cache

    _claims.pop(key, None)
    try:
        cache.delete(key)
    except Exception:
        pass


def deliver(payload):
    """Mail one report: once a day for each kind of error, and at most ``MAILS_PER_DAY`` a day."""
    from django.core.mail import send_mail
    from django.utils import timezone

    if not settings.ERROR_REPORT_EMAIL:
        return
    # "zz-": the database cache culls in key order, so these outlive the other entries
    error_key = f"zz-error-report:{payload['key']}"
    if not _claim(error_key):
        return
    today = timezone.now().strftime("%Y-%m-%d")
    for slot in range(1, MAILS_PER_DAY + 1):
        slot_key = f"zz-error-report-slot:{today}:{slot}"
        if _claim(slot_key):
            break
    else:
        _release(error_key)
        return
    try:
        subject, body = _mail(payload, last=slot == MAILS_PER_DAY)
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [settings.ERROR_REPORT_EMAIL])
    except Exception:
        _release(slot_key)
        _release(error_key)
        raise


def _mail(payload, last):
    innermost = payload["frames"][-1]
    subject = f"[SlopeLog] {payload['exception'] or 'Error'} in {innermost['path']}"
    lines = [
        f"{label}: {payload[field]}"
        for label, field in (
            ("Exception", "exception"),
            ("Logger", "logger"),
            ("Page", "url_pattern"),
            ("Task", "task"),
            ("Service", "service"),
            ("Commit", "commit"),
        )
        if payload[field]
    ]
    lines += ["", "Code location, innermost last:"]
    lines += [f"  {frame['path']}:{frame['line']} in {frame['function']}" for frame in payload["frames"]]
    lines += ["", "The messages and data of the error are only in the server logs."]
    if last:
        lines += ["", f"This is report {MAILS_PER_DAY} of {MAILS_PER_DAY}: the last one today (UTC)."]
    return subject, "\n".join(lines)
