import json
import logging
import os
import smtplib
import socket
import time
from contextlib import contextmanager
from unittest.mock import patch

from celery import shared_task
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.db import DatabaseError, OperationalError, connection, connections, transaction
from django.http import HttpResponse, UnreadablePostError
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import include, path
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


urlpatterns = [
    path("boom/<str:token>/", broken_view),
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
        from django.utils import timezone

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
