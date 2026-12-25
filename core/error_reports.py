"""Error reports by e-mail: one for each new server or worker error, without personal data.

``ErrorReportHandler`` sits in ``LOGGING``. It builds a report from an allow-list (exception class, code locations,
logger, URL pattern, task name, service, commit) and queues ``core.tasks.send_error_report``, which calls ``deliver``.
Log messages, arguments, variables, real paths and users are never read. Nothing happens without
``ERROR_REPORT_EMAIL``.

This module is imported while logging is configured, before the apps are ready: the Celery app, the tasks and
anything that touches models are imported inside functions.
"""

import hashlib
import logging
import os
import sys
import threading
import time
from contextlib import contextmanager
from functools import cache

from celery.signals import task_failure
from django.apps import apps
from django.conf import settings
from django.core.signals import request_started

logger = logging.getLogger(__name__)

TASK_NAME = "core.tasks.send_error_report"
MAX_FRAMES = 30
QUEUE_AGAIN_AFTER = 3600  # seconds, per process and kind of error
PAUSE_AFTER_FAILURE = 60  # seconds, also after a publish that was slow
SLOW_PUBLISH = 1.0
# No further command is sent to the broker, and no further reply awaited, once a publish has taken this long
PUBLISH_DEADLINE = 1.5
MAILS_PER_DAY = 20
CLIENT_MAILS_PER_DAY = 5  # of those, for errors the browser reported (api/client_errors.py)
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
    _local.timed_out = _local.deadline = None


def _new_request(**kwargs):
    _local.seen = False


request_started.connect(_new_request, dispatch_uid="core.error_reports")


def _task_failed(sender=None, exception=None, **kwargs):
    # For a lost worker or a hard time limit the log record does not name the task. The name goes on the exception,
    # so only the record of this failure gets it: after a hard limit Celery sends the signal again, with no record
    if exception is None:
        return
    try:
        exception._error_report_task = getattr(sender, "name", None)
    except Exception:
        # A class that refuses attributes: Celery would log the receiver's error, which is a mail of its own
        pass


task_failure.connect(_task_failed, weak=False, dispatch_uid="core.error_reports")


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
    # A hard time limit is logged twice by the worker: as the task's error, then as a note with the task's name
    if record.name == "celery.worker.request":
        if _is_time_limit_note(record):
            if task and task == getattr(_local, "timed_out", None):
                _local.timed_out = None
                return
        elif exc_class is not None and exc_class.__name__ == "TimeLimitExceeded":
            _local.timed_out = task

    enqueue(_payload(record, exc_info, task))


def enqueue(payload):
    """Publish a report, unless publishing is paused or this process queued its kind within the hour."""
    global _paused_until

    now = time.monotonic()
    if now < _paused_until:
        return
    key = payload["key"]
    if now - _queued.get(key, -QUEUE_AGAIN_AFTER) < QUEUE_AGAIN_AFTER:
        return
    try:
        _publish(payload)
    except Exception:
        _paused_until = time.monotonic() + PAUSE_AFTER_FAILURE
        raise
    _queued[key] = now
    if time.monotonic() - now > SLOW_PUBLISH:
        _paused_until = time.monotonic() + PAUSE_AFTER_FAILURE


def _publish(payload):
    from activities.celery import app
    from core.tasks import send_error_report

    # A connection of its own: these options must not apply to the publishes of other tasks
    with app.connection_for_write(transport_options=PUBLISH_OPTIONS) as connection:
        if connection.transport_cls in ("redis", "rediss"):
            connection.transport_cls = _deadline_transport()
        _local.deadline = time.monotonic() + PUBLISH_DEADLINE
        try:
            send_error_report.apply_async(args=[payload], connection=connection, retry=False, ignore_result=True)
        finally:
            _local.deadline = None


@cache
def _deadline_transport():
    """Kombu's Redis transport, giving up once the publish deadline has passed.

    The socket timeout only limits each reply, and one publish waits for several: a slow broker would hold the
    request for all of them. Checking the time before each command and reply limits the total.
    """
    import redis
    from kombu.transport import redis as kombu_redis

    def check():
        deadline = getattr(_local, "deadline", None)
        if deadline is not None and time.monotonic() > deadline:
            raise redis.TimeoutError("Error report publish took too long")

    def limited(base):
        class Limited(base):
            def send_packed_command(self, *args, **kwargs):
                check()
                return super().send_packed_command(*args, **kwargs)

            def read_response(self, *args, **kwargs):
                check()
                return super().read_response(*args, **kwargs)

        return Limited

    class Channel(kombu_redis.Channel):
        connection_class = limited(kombu_redis.Channel.connection_class)
        connection_class_ssl = limited(kombu_redis.Channel.connection_class_ssl)

    return type("Transport", (kombu_redis.Transport,), {"Channel": Channel})


def _is_time_limit_note(record):
    return str(record.msg).startswith("Hard time limit")


def _task_name(record):
    if record.name == "celery.worker.request":
        if _is_time_limit_note(record):
            # "Hard time limit (%ss) exceeded for %s[%s]": the limit, the task's name, its id
            return str(record.args[1])
        # "Task handler raised error: %r", (the exception,)
        args = record.args
        failed = getattr(args[0], "_error_report_task", None) if isinstance(args, tuple) and args else None
        if failed:
            return failed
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
    innermost = innermost_own = None
    for filename, line, function in _frames(record, exc_info[2]):
        path, own = _location(filename)
        frames.append({"path": path, "line": line, "function": function})
        innermost = (path, function)
        if own:
            innermost_own = (path, function)
    url_pattern = _url_pattern(record)

    # No line number: an edit elsewhere in the file must not make an old error new
    if innermost_own is None:
        # Nothing of this repository says where: the logger and the library's place keep errors apart
        parts = [exception, record.name, *innermost, url_pattern or task]
    else:
        parts = [exception, *innermost_own]
        if innermost_own[0].endswith("middleware.py"):
            parts.append(url_pattern or task)
    # Set by a caller whose errors are one each, not one per place. Only hashed: it is never in the report
    report_key = getattr(record, "report_key", None)
    if report_key is not None:
        parts.append(report_key)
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


def client_payload(name, route, asset, line, column):
    """A report of an error in the browser, from values that ``api.client_errors`` has checked."""
    parts = ["client", name, asset, line, column]
    return {
        "key": hashlib.sha256("|".join(str(part) for part in parts).encode()).hexdigest()[:32],
        "client": True,
        "exception": name,
        "frames": [{"path": f"static/app/assets/{asset}", "line": line, "column": column, "function": None}],
        "logger": None,
        "url_pattern": route,
        "task": None,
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


def _claim_slot(prefix, limit):
    """(key, number) of the first of ``limit`` slots that was free, else (None, None)."""
    for number in range(1, limit + 1):
        key = f"{prefix}:{number}"
        if _claim(key):
            return key, number
    return None, None


def deliver(payload):
    """Mail one report: once a day for each kind of error, and at most ``MAILS_PER_DAY`` a day.

    Reports from the browser take at most ``CLIENT_MAILS_PER_DAY`` of them, the rest stays for the server.
    """
    from django.core.mail import send_mail
    from django.utils import timezone

    if not settings.ERROR_REPORT_EMAIL:
        return
    # "zz-": the database cache culls in key order, so these outlive the other entries
    error_key = f"zz-error-report:{payload['key']}"
    if not _claim(error_key):
        return
    today = timezone.now().strftime("%Y-%m-%d")
    claimed = [error_key]
    client_number = None
    if payload.get("client"):
        client_key, client_number = _claim_slot(f"zz-error-report-client-slot:{today}", CLIENT_MAILS_PER_DAY)
        if client_key is None:
            _release(error_key)
            return
        claimed.append(client_key)
    slot_key, slot = _claim_slot(f"zz-error-report-slot:{today}", MAILS_PER_DAY)
    if slot_key is None:
        for key in claimed:
            _release(key)
        return
    claimed.append(slot_key)
    try:
        subject, body = _mail(payload, last=slot == MAILS_PER_DAY, last_client=client_number == CLIENT_MAILS_PER_DAY)
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [settings.ERROR_REPORT_EMAIL])
    except Exception:
        for key in claimed:
            _release(key)
        raise


def _mail(payload, last, last_client):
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
    client = payload.get("client")
    if client:
        lines += [f"  {frame['path']}:{frame['line']}:{frame['column']}" for frame in payload["frames"]]
        lines += [
            "",
            "Reported by the browser, without the message of the error. The position is in the built file:",
            "build this commit with source maps to find the line.",
        ]
    else:
        lines += [f"  {frame['path']}:{frame['line']} in {frame['function']}" for frame in payload["frames"]]
        lines += ["", "The messages and data of the error are only in the server logs."]
    if last_client:
        count = f"{CLIENT_MAILS_PER_DAY} of {CLIENT_MAILS_PER_DAY}"
        lines += ["", f"This is client report {count}: the last client report today (UTC)."]
    if last:
        lines += ["", f"This is report {MAILS_PER_DAY} of {MAILS_PER_DAY}: the last one today (UTC)."]
    return subject, "\n".join(lines)
