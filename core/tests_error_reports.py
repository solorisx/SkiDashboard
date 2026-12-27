import json
import logging
import os
import smtplib
import socket
import threading
import time
from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import MagicMock, patch

import redis
from celery import shared_task
from celery.signals import task_failure
from celery.worker.request import Request
from django.apps import apps
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.db import DatabaseError, OperationalError, connection, connections, transaction
from django.http import HttpResponse, UnreadablePostError
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import include, path
from django.utils import timezone
from billiard.exceptions import TimeLimitExceeded, WorkerLostError
from kombu import Connection

from activities.celery import app
from api.tests import support
from core import error_reports
from core.models import UserProfile
from core.tasks import send_error_report

RECIPIENT = "owner@example.com"
# Invented personal data, put into messages, arguments, variables and paths: none of it may leave
EMAIL = "secret.skier@example.org"
TOKEN = "invented-token-value"
COORDINATE = "46.020712"
PERSONAL = (EMAIL, TOKEN, COORDINATE, "secret.skier")
SHA = "0123456789abcdef"


class Boom(Exception):
    pass


def _raise():
    skier, token, position = EMAIL, TOKEN, (COORDINATE, 7.7491)
    raise Boom(f"{skier} {token} {position}")


def broken_view(request, token):
    _raise()


def logging_view(request, token):
    try:
        _raise()
    except Boom:
        logging.getLogger("core.views").error("Failed for %s with %s", EMAIL, TOKEN)
    return HttpResponse("handled", status=500)


def database_view(request, token):
    with connection.cursor() as cursor:
        cursor.execute("SELECT * FROM missing_table WHERE email = %s", [EMAIL])


def status_view(request, token):
    return HttpResponse("unavailable", status=500)


urlpatterns = [
    path("boom/<str:token>/", broken_view),
    path("status/<str:token>/", status_view),
    path("logged/<str:token>/", logging_view),
    path("database/<str:token>/", database_view),
    path("", include("core.urls")),
]


@shared_task(name="core.tests.broken_task")
def broken_task(email, token=None):
    _raise()


def payload(number=0):
    """A queued report, as the handler builds it, for the kind of error ``number``."""
    return {
        "key": f"key-{number}",
        "exception": "Boom",
        "frames": [{"path": "core/views.py", "line": 1, "function": f"view_{number}"}],
        "logger": "core.views",
        "url_pattern": None,
        "task": None,
        "service": None,
        "commit": SHA,
    }


@override_settings(
    ERROR_REPORT_EMAIL=RECIPIENT,
    ROOT_URLCONF=__name__,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class ReportTestCase(TestCase):
    def setUp(self):
        error_reports.reset()
        self.addCleanup(error_reports.reset)
        cache.clear()
        self.client.raise_request_exception = False
        # The errors raised here on purpose would fill the test output
        console = patch.object(logging.StreamHandler, "emit")
        console.start()
        self.addCleanup(console.stop)
        environment = patch.dict(os.environ, {"RAILWAY_GIT_COMMIT_SHA": SHA, "RAILWAY_SERVICE_NAME": "web"})
        environment.start()
        self.addCleanup(environment.stop)

    @contextmanager
    def queue(self):
        """The reports queued inside the block, after the JSON round trip of the broker."""
        queued = []
        with patch.object(error_reports, "_publish", lambda report: queued.append(json.loads(json.dumps(report)))):
            yield queued

    def assertNothingPersonal(self, text):
        for value in PERSONAL:
            self.assertNotIn(value, text)

    def mail_text(self, report):
        mail.outbox.clear()
        send_error_report(report)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, [RECIPIENT])
        return f"{message.subject}\n{message.body}"

    def check_one_mail(self, queued, exception, function, logger_name):
        self.assertEqual(len(queued), 1, queued)
        report = queued[0]
        self.assertEqual(report["logger"], logger_name)
        self.assertEqual(report["commit"], SHA)
        self.assertIn(function, [frame["function"] for frame in report["frames"]])
        self.assertNothingPersonal(json.dumps(report))
        text = self.mail_text(report)
        for part in (exception, function, SHA, "core/tests_error_reports.py"):
            self.assertIn(part, text)
        self.assertNothingPersonal(text)
        return text


class ReportedErrorsTests(ReportTestCase):
    def test_view_error(self):
        with self.queue() as queued:
            response = self.client.get(f"/boom/{TOKEN}/?email={EMAIL}")
        self.assertEqual(response.status_code, 500)
        text = self.check_one_mail(queued, "core.tests_error_reports.Boom", "_raise", "django.request")
        self.assertIn("Page: boom/<str:token>/", text)

    def test_logger_error_in_except_is_one_report_with_the_500(self):
        with self.queue() as queued:
            response = self.client.get(f"/logged/{TOKEN}/")
        self.assertEqual(response.status_code, 500)
        self.check_one_mail(queued, "core.tests_error_reports.Boom", "_raise", "core.views")

    def test_the_next_request_reports_again(self):
        with self.queue() as queued:
            self.client.get(f"/logged/{TOKEN}/")
            self.client.get(f"/boom/{TOKEN}/")
        # Same place raised the error both times, so only the logger.error one is queued in the hour
        self.assertEqual(len(queued), 1)
        error_reports.reset()
        with self.queue() as queued:
            self.client.get(f"/boom/{TOKEN}/")
        self.assertEqual([report["logger"] for report in queued], ["django.request"])

    def test_database_error(self):
        with self.queue() as queued:
            response = self.client.get(f"/database/{TOKEN}/")
        self.assertEqual(response.status_code, 500)
        self.check_one_mail(queued, "django.db.utils.ProgrammingError", "database_view", "django.request")

    def test_task_error(self):
        with self.queue() as queued:
            broken_task.apply(args=[EMAIL], kwargs={"token": TOKEN})
        text = self.check_one_mail(queued, "core.tests_error_reports.Boom", "broken_task", "celery.app.trace")
        self.assertIn("Task: core.tests.broken_task", text)

    def test_logger_error_without_exception_reports_the_call_site(self):
        with self.queue() as queued:
            logging.getLogger("activities.something").error("no user %s at %s", EMAIL, COORDINATE)
        report = queued[0]
        self.assertIsNone(report["exception"])
        self.assertEqual(report["frames"][0]["path"], "core/tests_error_reports.py")
        self.assertNothingPersonal(self.mail_text(report))

    def test_every_configured_logger_has_the_handler_before_console(self):
        from django.conf import settings

        configured = {"": settings.LOGGING["root"], **settings.LOGGING["loggers"]}
        for name, config in configured.items():
            with self.subTest(name):
                self.assertEqual(config["handlers"], ["error_reports", "console"])

    def test_inside_a_broken_transaction_nothing_is_queried(self):
        with self.queue() as queued:
            with self.assertRaises(DatabaseError), transaction.atomic():
                try:
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT * FROM missing_table")
                except DatabaseError:
                    with self.assertNumQueries(0):
                        logging.getLogger("core").exception("broken")
                    # The transaction is still broken: reporting neither queried nor repaired it
                    with self.assertRaisesMessage(DatabaseError, "aborted"), connection.cursor() as cursor:
                        cursor.execute("SELECT 1")
                    raise
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0]["exception"], "django.db.utils.ProgrammingError")

    def test_not_reported(self):
        with self.queue() as queued:
            logging.getLogger("django.security.DisallowedHost").error("bad host %s", EMAIL)
            try:
                raise UnreadablePostError("connection reset")
            except UnreadablePostError:
                logging.getLogger("core").error("could not read")
            with error_reports.reporting():
                logging.getLogger("core").error("while reporting")
            logging.getLogger("celery.app.trace").error("failed", extra={"data": {"name": error_reports.TASK_NAME}})
            logging.getLogger("core").warning("only a warning")
        self.assertEqual(queued, [])

    def test_off_by_default(self):
        with override_settings(ERROR_REPORT_EMAIL=""), self.queue() as queued:
            self.client.get(f"/boom/{TOKEN}/")
            logging.getLogger("core").error("test")
            send_error_report(payload())
        self.assertEqual(queued, [])
        self.assertEqual(mail.outbox, [])

    def test_keys(self):
        def report(function_file, function, pattern):
            record = logging.LogRecord("core", logging.ERROR, function_file, 1, "m", None, None, func=function)
            record.url_pattern = pattern
            return error_reports._payload(record, (None, None, None), None)["key"]

        view = os.path.abspath("core/views.py")
        middleware = os.path.abspath("core/middleware.py")
        self.assertEqual(report(view, "a", "x/"), report(view, "a", "y/"))
        self.assertNotEqual(report(view, "a", "x/"), report(view, "b", "x/"))
        self.assertNotEqual(report(middleware, "a", "x/"), report(middleware, "a", "y/"))
        self.assertNotEqual(report("/usr/lib/x.py", "a", "x/"), report("/usr/lib/x.py", "a", "y/"))

    def test_report_key_makes_errors_at_one_place_different_and_stays_out_of_the_report(self):
        def report(**extra):
            record = logging.LogRecord(
                "core", logging.ERROR, os.path.abspath("core/views.py"), 1, "m", None, None, func="a"
            )
            record.__dict__.update(extra)
            return error_reports._payload(record, (None, None, None), None)

        # A record without one keeps the key it always had: sha256 of "None|core/views.py|a"
        self.assertEqual(report()["key"], "7a98a336ef2ef4b99733db55d5c7cbf2")
        first, second = report(report_key="unmatched:41414141"), report(report_key="unmatched:42424242")
        self.assertEqual(len({report()["key"], first["key"], second["key"]}), 3)
        self.assertEqual(first["key"], report(report_key="unmatched:41414141")["key"])
        self.assertNotIn("41414141", json.dumps(first))
        self.assertNotIn("41414141", self.mail_text(first))

    def test_at_most_thirty_frames(self):
        def recurse(depth):
            if not depth:
                raise Boom
            recurse(depth - 1)

        with self.queue() as queued:
            try:
                recurse(50)
            except Boom:
                logging.getLogger("core").exception("deep")
        self.assertEqual(len(queued[0]["frames"]), 30)


@override_settings(ROOT_URLCONF="api.tests.support", NEW_CLIENT_ENABLED=True)
class ApiErrorTests(ReportTestCase):
    def setUp(self):
        super().setUp()
        user = User.objects.create_user("skier", EMAIL, "pw")
        UserProfile.objects.create(user=user, profile_confirmed=True)
        self.client.force_login(user)
        allowed = override_settings(NEW_CLIENT_USER_IDS={user.id})
        allowed.enable()
        self.addCleanup(allowed.disable)

    def check(self, endpoint, exception):
        support.build(("get", "broken", support.Num, endpoint))
        with self.queue() as queued:
            response = self.client.get(f"/api/v1/broken?email={EMAIL}")
        self.assertEqual(response.status_code, 500)
        text = self.check_one_mail(queued, exception, endpoint.__name__, "api.errors")
        self.assertIn("Page: api/v1/broken", text)

    def test_unhandled(self):
        def unhandled(request):
            raise Boom(EMAIL)

        self.check(unhandled, "core.tests_error_reports.Boom")

    def test_database(self):
        def database(request):
            raise DatabaseError(f"Key (email)=({EMAIL}) already exists")

        self.check(database, "django.db.utils.DatabaseError")

    def test_response_that_does_not_match_the_schema(self):
        def mismatch(request):
            return {"n": EMAIL}

        support.build(("get", "broken", support.Num, mismatch))
        with self.queue() as queued:
            self.client.get("/api/v1/broken")
        self.assertEqual(len(queued), 1, queued)
        self.assertEqual(queued[0]["url_pattern"], "api/v1/broken")
        self.assertNothingPersonal(self.mail_text(queued[0]))


class CapTests(ReportTestCase):
    def test_the_same_error_is_queued_once_an_hour(self):
        with self.queue() as queued:
            for _ in range(100):
                self.client.get(f"/boom/{TOKEN}/")
        self.assertEqual(len(queued), 1)
        with patch.object(error_reports.time, "monotonic", return_value=time.monotonic() + 3601):
            with self.queue() as later:
                self.client.get(f"/boom/{TOKEN}/")
        self.assertEqual(len(later), 1)

    def test_hundred_equal_errors_are_one_mail(self):
        for _ in range(100):
            send_error_report(payload())
        self.assertEqual(len(mail.outbox), 1)

    def test_thirty_errors_are_twenty_mails_and_the_last_says_so(self):
        for number in range(30):
            send_error_report(payload(number))
        self.assertEqual(len(mail.outbox), 20)
        said = [message for message in mail.outbox if "the last one today" in message.body]
        self.assertEqual(said, [mail.outbox[-1]])
        # An error that found no slot keeps none of its own: it is mailed on the next day
        self.assertIsNone(cache.get("zz-error-report:key-29"))

    def test_mail_failure(self):
        refused = smtplib.SMTPException(f"550 {EMAIL} refused")
        with self.queue() as queued, patch("django.core.mail.send_mail", side_effect=refused):
            with self.assertLogs("core.tasks", "WARNING") as logs:
                send_error_report(payload())
        self.assertEqual(queued, [])  # no report about the failed report
        self.assertEqual(logs.output, ["WARNING:core.tasks:Error report not sent: SMTPException"])
        self.assertIsNone(cache.get("zz-error-report:key-0"))
        self.assertEqual([key for key in range(1, 21) if self.slot(key)], [])
        send_error_report(payload())
        self.assertEqual(len(mail.outbox), 1)

    def slot(self, number):
        return cache.get(f"zz-error-report-slot:{timezone.now():%Y-%m-%d}:{number}")

    def test_task_never_raises_or_retries(self):
        with patch.object(error_reports, "deliver", side_effect=RuntimeError(EMAIL)):
            with self.assertLogs("core.tasks", "WARNING"):
                result = send_error_report.apply(args=[payload()])
        self.assertTrue(result.successful())

    def test_errors_logged_while_sending_are_not_reported(self):
        def failing(*args, **kwargs):
            logging.getLogger("anymail").error("rejected %s", EMAIL)

        with self.queue() as queued, patch("django.core.mail.send_mail", failing):
            send_error_report(payload())
        self.assertEqual(queued, [])


class CacheDownTests(ReportTestCase):
    """Without a working cache each process limits itself."""

    def check_limits(self):
        for _ in range(100):
            send_error_report(payload())
        self.assertEqual(len(mail.outbox), 1)
        for number in range(1, 30):
            send_error_report(payload(number))
        self.assertEqual(len(mail.outbox), 20)

    def test_cache_raises(self):
        with patch.object(cache, "add", side_effect=OperationalError), patch.object(cache, "get", side_effect=OSError):
            self.check_limits()

    def test_cache_answers_false_and_finds_nothing(self):
        with patch.object(cache, "add", return_value=False), patch.object(cache, "get", return_value=None):
            self.check_limits()

    def test_database_down(self):
        with patch.object(connections["default"], "cursor", side_effect=OperationalError("down")):
            self.check_limits()


@override_settings(
    ERROR_REPORT_EMAIL=RECIPIENT,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class SharedCacheTests(TransactionTestCase):
    def setUp(self):
        error_reports.reset()
        self.addCleanup(error_reports.reset)
        cache.clear()

    @override_settings(
        CACHES={"default": {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "no_such_table"}}
    )
    def test_cache_table_missing(self):
        for _ in range(3):
            send_error_report(payload())
        for number in range(1, 30):
            send_error_report(payload(number))
        self.assertEqual(len(mail.outbox), 20)

    def in_new_process(self, numbers):
        """Mails sent by a forked process, with its own memory and database connection."""
        connections.close_all()
        read, write = os.pipe()
        child = os.fork()
        if not child:
            try:
                mail.outbox = []
                for number in numbers:
                    send_error_report(payload(number))
                os.write(write, str(len(mail.outbox)).encode())
            finally:
                os._exit(0)
        os.close(write)
        with os.fdopen(read) as pipe:
            sent = int(pipe.read())
        os.waitpid(child, 0)
        return sent

    def test_two_processes_share_the_caps(self):
        self.assertEqual(self.in_new_process(range(12)), 12)
        self.assertEqual(self.in_new_process(range(30)), 8)
        self.assertEqual(self.in_new_process(range(30)), 0)


class WorkerRecordTests(ReportTestCase):
    """The records of Celery's main worker process, which carry no task data."""

    def task_broke(self, name, exception):
        """What the worker does for a lost child or a hard time limit: the signal, then the log record."""
        task_failure.send(sender=type("Task", (), {"name": name})(), task_id="1", exception=exception)
        logger = logging.getLogger("celery.worker.request")
        record = logger.makeRecord(
            logger.name,
            logging.ERROR,
            "/lib/site-packages/celery/worker/request.py",  # the worker's code, not the task's
            1,
            "Task handler raised error: %r",
            (exception,),
            (type(exception), exception, None),
            func="on_failure",
        )
        logger.handle(record)

    def time_limit_note(self, name):
        """Celery's own record of the limit, after which it sends the signal once more."""
        request = MagicMock()
        request.name, request.id, request.task.name = name, "1", name
        Request.on_timeout(request, False, 1)

    def time_limit(self, name):
        self.task_broke(name, TimeLimitExceeded(1))
        self.time_limit_note(name)

    def test_hard_time_limit_is_one_report_for_each_task(self):
        with self.queue() as queued:
            self.time_limit("core.tests.first")
            self.time_limit("core.tests.second")
        self.assertEqual([report["task"] for report in queued], ["core.tests.first", "core.tests.second"])
        self.assertEqual(len({report["key"] for report in queued}), 2)
        self.assertEqual({report["exception"].rsplit(".", 1)[1] for report in queued}, {"TimeLimitExceeded"})

    def test_the_name_stays_with_the_failure_it_belongs_to(self):
        with self.queue() as queued:
            self.time_limit("core.tests.first")
            # A lost worker whose task is requeued: an error with no signal of its own
            logger = logging.getLogger("celery.worker.request")
            logger.error("Task handler raised error: %r", WorkerLostError("signal 9"))
        self.assertEqual([report["task"] for report in queued], ["core.tests.first", None])

    def test_a_time_limit_note_without_the_task_error_is_reported(self):
        with self.queue() as queued:
            self.time_limit_note("core.tests.first")
        self.assertEqual([report["task"] for report in queued], ["core.tests.first"])

    def test_lost_worker_names_the_task(self):
        with self.queue() as queued:
            self.task_broke("core.tests.first", WorkerLostError(f"signal 9 {EMAIL}"))
            self.task_broke("core.tests.second", WorkerLostError("signal 9"))
        self.assertEqual([report["task"] for report in queued], ["core.tests.first", "core.tests.second"])
        self.assertEqual(len({report["key"] for report in queued}), 2)
        self.assertNothingPersonal(json.dumps(queued))

    def test_an_exception_that_refuses_attributes_is_no_second_error(self):
        class Sealed(Exception):
            def __setattr__(self, name, value):
                raise TypeError("sealed")

        with self.queue() as queued:
            task_failure.send(sender=type("Task", (), {"name": "core.tests.first"})(), task_id="1", exception=Sealed())
        # Celery logs what a receiver raises, which would be a mail
        self.assertEqual(queued, [])

    def test_time_limit_of_the_report_task_is_not_reported(self):
        with self.queue() as queued:
            self.time_limit(error_reports.TASK_NAME)
        self.assertEqual(queued, [])

    def test_records_without_a_place_of_their_own_are_told_apart(self):
        def log(name, filename, function):
            logger = logging.getLogger(name)
            logger.handle(logger.makeRecord(name, logging.ERROR, filename, 1, "x", None, None, func=function))

        with self.queue() as queued:
            log("celery.worker.request", "/lib/site-packages/celery/worker/request.py", "on_failure")
            log("celery.worker.consumer.consumer", "/lib/site-packages/celery/worker/consumer/consumer.py", "receive")
            log("celery.beat", "/lib/site-packages/celery/beat.py", "apply_entry")
            log("core", "<string>", "<module>")  # the owner's test in the shell
        self.assertEqual(len(queued), 4)
        self.assertEqual(len({report["key"] for report in queued}), 4)


class HandlerTests(ReportTestCase):
    def test_the_logger_and_the_innermost_frame_each_keep_library_errors_apart(self):
        def key(logger, filename, function):
            record = logging.LogRecord(logger, logging.ERROR, filename, 1, "m", None, None, func=function)
            return error_reports._payload(record, (None, None, None), None)["key"]

        first = key("a", "/lib/site-packages/x.py", "f")
        self.assertNotEqual(first, key("b", "/lib/site-packages/x.py", "f"))
        self.assertNotEqual(first, key("a", "/lib/site-packages/y.py", "f"))
        self.assertNotEqual(first, key("a", "/lib/site-packages/x.py", "g"))

    def test_a_publish_that_was_slow_but_worked_pauses(self):
        published = []

        def slow(report):
            published.append(report)
            time.sleep(0.02)

        def first():
            logging.getLogger("core.first").error("x")

        def second():  # a place of its own: it is not held back as the same error
            logging.getLogger("core.second").error("x")

        with patch.object(error_reports, "_publish", slow), patch.object(error_reports, "SLOW_PUBLISH", 0.01):
            first()
            second()
        self.assertEqual([report["logger"] for report in published], ["core.first"])

    def test_a_new_request_forgets_the_earlier_error(self):
        with self.queue() as queued:
            logging.getLogger("core").error("before")
            self.client.get(f"/status/{TOKEN}/")
        self.assertEqual([report["logger"] for report in queued], ["core", "django.request"])

    def test_paths_say_nothing_about_the_machine(self):
        from django.conf import settings

        for filename, expected in (
            (f"{settings.BASE_DIR}/core/views.py", ("core/views.py", True)),
            (f"{settings.BASE_DIR}/venv/lib/site-packages/django/http/x.py", ("django/http/x.py", False)),
            ("/home/someone/python3.11/json/decoder.py", ("json/decoder.py", False)),
        ):
            self.assertEqual(error_reports._location(filename), expected)

    def test_the_innermost_frames_are_kept(self):
        def bottom():
            raise Boom

        def recurse(depth):
            recurse(depth - 1) if depth else bottom()

        with self.queue() as queued:
            try:
                recurse(50)
            except Boom:
                logging.getLogger("core").exception("deep")
        frames = queued[0]["frames"]
        self.assertEqual((len(frames), frames[-1]["function"]), (30, "bottom"))

    def test_the_line_number_does_not_make_an_error_new(self):
        def key(line):
            view = os.path.abspath("core/views.py")
            record = logging.LogRecord("core", logging.ERROR, view, line, "m", None, None, func="a")
            return error_reports._payload(record, (None, None, None), None)["key"]

        self.assertEqual(key(1), key(2))

    def test_the_slots_are_free_again_the_next_day(self):
        for number in range(20):
            send_error_report(payload(number))
        tomorrow = timezone.now() + timedelta(days=1)
        with patch.object(timezone, "now", return_value=tomorrow):
            send_error_report(payload(20))
        self.assertEqual(len(mail.outbox), 21)

    def test_nothing_is_queued_before_the_apps_are_ready(self):
        with self.queue() as queued, patch.object(apps, "ready", False):
            logging.getLogger("core").error("starting")
        self.assertEqual(queued, [])


class SlowBroker:
    """Enough of Redis to take a publish, answering each command after ``delay`` seconds."""

    REPLIES = {
        "HELLO": b"%1\r\n$5\r\nproto\r\n:3\r\n",  # redis-py 8 asks for the newer protocol first
        "PING": b"+PONG\r\n",
        "LLEN": b":0\r\n",
        "SMEMBERS": b"*0\r\n",
        "LPUSH": b":1\r\n",
        "SADD": b":1\r\n",
    }

    def __init__(self, delay):
        self.delay, self.commands = delay, []
        self.server = socket.create_server(("127.0.0.1", 0))
        self.url = f"redis://127.0.0.1:{self.server.getsockname()[1]}/0"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client):
        queued = None  # replies held back by MULTI
        with client, client.makefile("rb") as stream:
            try:
                while header := stream.readline():
                    words = []
                    for _ in range(int(header[1:])):
                        length = int(stream.readline()[1:])
                        words.append(stream.read(length + 2)[:-2])
                    command = words[0].decode().upper()
                    self.commands.append(command)
                    time.sleep(self.delay)
                    reply = self.REPLIES.get(command, b"+OK\r\n")
                    if command == "MULTI":
                        queued = []
                    elif command == "EXEC":
                        reply, queued = b"*%d\r\n" % len(queued) + b"".join(queued), None
                    elif queued is not None:
                        queued.append(reply)
                        reply = b"+QUEUED\r\n"
                    client.sendall(reply)
            except OSError:
                pass

    def close(self):
        self.server.close()


class BrokerTests(ReportTestCase):
    @contextmanager
    def broker(self, url):
        original = app.connection_for_write
        with patch.object(app, "connection_for_write", lambda *args, **kwargs: original(url, **kwargs)):
            yield

    def check_broker_down(self, port):
        before = dict(app.conf.broker_transport_options)
        url = f"redis://127.0.0.1:{port}/0"
        with self.broker(url), self.assertLogs("core.error_reports", "WARNING") as logs:
            started = time.monotonic()
            response = self.client.get(f"/boom/{TOKEN}/")
            elapsed = time.monotonic() - started
        self.assertEqual(response.status_code, 500)
        self.assertLess(elapsed, 3)
        self.assertEqual(len(logs.output), 1)
        self.assertNothingPersonal(logs.output[0])
        self.assertEqual(app.conf.broker_transport_options, before)
        # Paused: the next error does not try, then it does again
        with self.queue() as queued:
            self.client.get(f"/database/{TOKEN}/")
        self.assertEqual(queued, [])
        with patch.object(error_reports.time, "monotonic", return_value=time.monotonic() + 61):
            with self.queue() as queued:
                self.client.get(f"/boom/{TOKEN}/")
        self.assertEqual(len(queued), 1)  # the failed publish did not count as queued
        return elapsed

    def test_broker_refuses(self):
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            # Bound but not listening: the connection is refused
            self.check_broker_down(unused.getsockname()[1])

    def test_broker_is_silent(self):
        with socket.socket() as silent:
            silent.bind(("127.0.0.1", 0))
            silent.listen(8)  # connects, never answers
            elapsed = self.check_broker_down(silent.getsockname()[1])
        self.assertGreaterEqual(elapsed, 1)

    def publish_to(self, delay):
        """Seconds that one error costs, and what the broker was asked to do."""
        error_reports.reset()
        broker = SlowBroker(delay)
        self.addCleanup(broker.close)
        with self.broker(broker.url):
            started = time.monotonic()
            logging.getLogger("core").error("slow")
            return time.monotonic() - started, broker.commands

    def test_the_deadline_limits_plain_and_tls_connections(self):
        channel = error_reports._deadline_transport().Channel
        self.addCleanup(setattr, error_reports._local, "deadline", None)
        error_reports._local.deadline = time.monotonic() - 1
        # What an unlimited class would call: nothing may wait for a real server
        for method in ("send_packed_command", "read_response"):
            unlimited = patch.object(redis.connection.AbstractConnection, method)
            unlimited.start()
            self.addCleanup(unlimited.stop)
        for connection_class in (channel.connection_class, channel.connection_class_ssl):
            for method, args in (("send_packed_command", (b"PING",)), ("read_response", ())):
                with self.subTest(connection_class.__mro__[1].__name__, method=method):
                    with self.assertRaisesMessage(redis.TimeoutError, "took too long"):
                        getattr(connection_class(), method)(*args)

    def test_quick_broker_takes_the_report(self):
        elapsed, commands = self.publish_to(0)
        self.assertIn("LPUSH", commands)
        self.assertLess(elapsed, 1)
        self.assertEqual(error_reports._paused_until, 0)

    def test_slow_broker_is_limited_in_total_and_pauses(self):
        for delay in (0.3, 0.6, 0.9):
            with self.subTest(delay=delay):
                elapsed, _commands = self.publish_to(delay)
                self.assertLess(elapsed, 3)
                self.assertGreater(error_reports._paused_until, time.monotonic() + 50)

    def test_nothing_personal_in_the_queued_message(self):
        with Connection("memory://") as broker:
            queue = broker.SimpleQueue("celery")
            queue.clear()
            with self.broker("memory://"):
                self.client.get(f"/boom/{TOKEN}/?email={EMAIL}")
            message = queue.get(timeout=1)
            queue.close()
        self.assertEqual(message.headers["task"], error_reports.TASK_NAME)
        self.assertTrue(message.headers["ignore_result"])
        sent = f"{message.body}{message.headers}{message.properties}"
        self.assertIn("boom/<str:token>/", sent)
        self.assertNothingPersonal(sent)
