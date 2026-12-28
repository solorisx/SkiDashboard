"""POST /api/v1/feedback: the mail, what is refused, what a failure says and the limits."""

import logging
import os
import smtplib
import socket
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import requests
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from api import feedback
from core import version
from core.models import UserProfile

URL = "/api/v1/feedback"
ADDRESS = "probe.skier@example.org"
TEXT = "The Sonnenlift is missing"
AGENT = "ProbeBrowser/1.0"
LOCMEM = "django.core.mail.backends.locmem.EmailBackend"
SMTP = "django.core.mail.backends.smtp.EmailBackend"


@override_settings(NEW_CLIENT_ENABLED=True, EMAIL_BACKEND=LOCMEM, DEFAULT_FROM_EMAIL="noreply@example.com")
class FeedbackTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("skier", ADDRESS, "pw")
        UserProfile.objects.create(user=self.user, profile_confirmed=True)
        allowed = override_settings(NEW_CLIENT_USER_IDS={self.user.pk})
        allowed.enable()
        self.addCleanup(allowed.disable)
        environment = patch.dict(os.environ, {"RAILWAY_GIT_COMMIT_SHA": "abc123"})
        environment.start()
        self.addCleanup(environment.stop)
        self.release = Path(self.enterContext(tempfile.TemporaryDirectory())) / "release.txt"
        self.enterContext(patch.object(version, "RELEASE_FILE", self.release))
        self.client.force_login(self.user)

    def post(self, client=None, agent=AGENT, **changes):
        body = {"text": TEXT, "page": "/areas/3", **changes}
        return (client or self.client).post(URL, body, content_type="application/json", HTTP_USER_AGENT=agent)

    def context(self, number=None, page="/areas/3", agent=AGENT):
        return f"User: {number or self.user.pk}\nPage: {page}\nCommit: abc123\nBrowser: {agent}\n{'-' * 40}\n"

    @contextmanager
    def logged(self):
        """Every record of any logger, with all it carries."""
        records = []

        def handle(logger, record):
            records.append(f"{record.levelname} {record.name} {record.getMessage()} {record.__dict__}")

        with patch.object(logging.Logger, "handle", handle):
            yield records


class MailTests(FeedbackTestCase):
    def test_one_mail_then_204(self):
        response = self.post()
        self.assertEqual((response.status_code, response.content), (204, b""))
        [message] = mail.outbox
        self.assertEqual(message.to, ["contact@slopelog.com"])
        self.assertEqual(message.from_email, "noreply@example.com")
        self.assertEqual(message.reply_to, [ADDRESS])
        self.assertEqual(message.subject, f"[Slopelog] Feedback from user {self.user.pk} on /areas/3")
        self.assertEqual(message.body, self.context() + TEXT)
        self.assertEqual((message.content_subtype, message.attachments), ("plain", []))

    def test_the_mail_names_release_and_commit(self):
        self.release.write_text("1.3.2\n")
        with patch.dict(os.environ, {"RAILWAY_GIT_COMMIT_SHA": "d0d24d30" + "a1" * 16}):
            self.assertEqual(self.post().status_code, 204)
        self.assertIn("\nCommit: 1.3.2 (d0d24d30)\n", mail.outbox[0].body)

    def test_a_dash_without_a_commit(self):
        with patch.dict(os.environ, {"RAILWAY_GIT_COMMIT_SHA": ""}):
            self.assertEqual(self.post().status_code, 204)
        self.assertIn("\nCommit: -\n", mail.outbox[0].body)

    def test_no_page(self):
        self.assertEqual(self.post(page=None).status_code, 204)
        [message] = mail.outbox
        self.assertEqual(message.subject, f"[Slopelog] Feedback from user {self.user.pk}")
        self.assertIn("\nPage: -\n", message.body)

    def test_the_text_changes_no_header_and_no_context_line(self):
        text = "a\r\nBcc: x@example.com\n.\n<b>&amp;</b>\x00 \U0001f3bf\nUser: 1\nPage: /x"
        self.assertEqual(self.post(text=f"  \n{text}\n ").status_code, 204)
        [message] = mail.outbox
        self.assertEqual(message.body, self.context() + text)
        self.assertEqual(message.subject, f"[Slopelog] Feedback from user {self.user.pk} on /areas/3")
        self.assertEqual((message.to, message.bcc, message.cc, message.extra_headers), ([feedback.TO], [], [], {}))
        self.assertEqual(message.reply_to, [ADDRESS])
        message.message().as_bytes()  # it can be written out

    def test_the_browser_is_printable_ascii_and_cut(self):
        self.assertEqual(self.post(agent="A\nUser: 1\t\xe9" + "b" * 400).status_code, 204)
        self.assertIn(f"\nBrowser: AUser: 1{'b' * 292}\n", mail.outbox[0].body)

    def test_no_browser(self):
        self.assertEqual(self.post(agent="").status_code, 204)
        self.assertIn("\nBrowser: -\n", mail.outbox[0].body)

    def test_no_reply_to_without_a_usable_address(self):
        for address in ("", "not an address", "a@example.com\nBcc: b@example.com"):
            with self.subTest(address):
                User.objects.filter(pk=self.user.pk).update(email=address)
                mail.outbox.clear()
                self.assertEqual(self.post().status_code, 204)
                self.assertEqual(mail.outbox[0].reply_to, [])

    def test_the_longest_text_is_taken_whole(self):
        text = "\U0001f3bf" * 4000
        self.assertEqual(self.post(text=f" {text} ").status_code, 204)
        self.assertTrue(mail.outbox[0].body.endswith(f"\n{text}"))


class RefusedTests(FeedbackTestCase):
    def assert_422(self, response):
        self.assertEqual(response.status_code, 422)
        self.assertEqual(mail.outbox, [])

    def test_text(self):
        for name, text in (("blank", " \n\t "), ("long", "x" * 4001), ("surrogate", "a\ud800b"), ("number", 1)):
            with self.subTest(name):
                self.assert_422(self.post(text=text))

    def test_page(self):
        for page in ("", "areas", "/Areas", "/a b", "/a?q=1", "/areas\n", "/" + "a" * 101, 1):
            with self.subTest(page=page):
                self.assert_422(self.post(page=page))

    def test_missing_and_extra_fields(self):
        for body in ({}, {"text": TEXT}, {"page": "/"}, {"text": TEXT, "page": "/", "user": 1}):
            with self.subTest(body=body):
                self.assert_422(self.client.post(URL, body, content_type="application/json"))

    def test_who_may_send(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        self.assertEqual(self.post(client=strict).status_code, 403)
        self.assertEqual(self.post(client=Client()).status_code, 401)
        with override_settings(NEW_CLIENT_USER_IDS=set()):
            self.assertEqual(self.post().status_code, 404)
        self.assertEqual(mail.outbox, [])

    def test_the_sender_is_the_signed_in_user(self):
        other = User.objects.create_user("other", "other@example.com", "pw")
        UserProfile.objects.create(user=other, profile_confirmed=True)
        client = Client()
        client.force_login(other)
        with override_settings(NEW_CLIENT_USER_IDS={self.user.pk, other.pk}):
            self.assertEqual(self.post(client=client).status_code, 204)
        [message] = mail.outbox
        self.assertEqual(message.reply_to, ["other@example.com"])
        self.assertTrue(message.body.startswith(self.context(number=other.pk)))


class MailServer:
    """A local SMTP server. ``step`` names the reply that is late: held back or dripping byte by byte.

    It stays late until ``release`` is set, far longer than any limit that a test expects to end the send.
    """

    HELD = 30  # seconds at most, if nobody sets ``release``
    STEPS = ("greeting", "ehlo", "mail", "rcpt", "data", "message", "quit")

    def __init__(self, step=None, held=False, drip=0.0, close=False, refuse=False, each=0.0):
        self.step, self.held, self.drip, self.close_there, self.refuse = step, held, drip, close, refuse
        self.release = threading.Event()
        self.each = each  # seconds before every reply
        self.answered = []  # the steps whose reply was begun
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.received = threading.Event()  # the whole message arrived
        self.finished = threading.Event()
        threading.Thread(target=self.serve, daemon=True).start()

    def say(self, connection, step, line):
        if step == self.step:
            if self.close_there:
                raise ConnectionAbortedError
            if self.held:
                self.release.wait(self.HELD)
        time.sleep(self.each)
        self.answered.append(step)
        reply = f"{line}\r\n".encode()
        if step == self.step and self.drip:
            # Padded, so that the whole reply takes several seconds
            for byte in f"{line}{' ' * 60}\r\n".encode():
                connection.sendall(bytes([byte]))
                self.release.wait(self.drip)
        else:
            connection.sendall(reply)

    def serve(self):
        try:
            connection = self.listener.accept()[0]
            with connection, connection.makefile("rb") as lines:
                self.say(connection, "greeting", "220 local")
                for step, answer in (("ehlo", "250 local"), ("mail", "250 ok"), ("rcpt", "250 ok"), ("data", "354 go")):
                    if not lines.readline():
                        return
                    self.say(connection, step, answer)
                while (line := lines.readline()) != b".\r\n":
                    if not line:
                        return
                self.received.set()
                self.say(connection, "message", "554 no" if self.refuse else "250 taken")
                lines.readline()
                self.say(connection, "quit", "221 bye")
        except OSError:
            pass
        finally:
            self.finished.set()


class FailureTests(FeedbackTestCase):
    def assert_503(self, response, code="mail_failed"):
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], code)

    @contextmanager
    def mailgun(self, **request):
        with (
            override_settings(
                EMAIL_BACKEND="anymail.backends.mailgun.EmailBackend",
                ANYMAIL={"MAILGUN_API_KEY": "key", "MAILGUN_SENDER_DOMAIN": "example.com"},
            ),
            patch("requests.Session.request", **request) as sent,
        ):
            yield sent

    @contextmanager
    def smtp(self, timeout=10, deadline=10, **server):
        server = MailServer(**server)
        self.addCleanup(server.listener.close)
        self.addCleanup(server.release.set)
        cache.clear()  # each step is a send of its own
        settings = {
            "EMAIL_BACKEND": SMTP,
            "EMAIL_HOST": "127.0.0.1",
            "EMAIL_PORT": server.port,
            "EMAIL_HOST_USER": "",
            "EMAIL_HOST_PASSWORD": "",
            "EMAIL_USE_TLS": False,
            "EMAIL_USE_SSL": False,
        }
        with (
            override_settings(**settings),
            patch.object(feedback, "TIMEOUT", timeout),
            patch.object(feedback, "DEADLINE", deadline),
        ):
            yield server

    def timed(self, seconds):
        """The answer, where the send took less than ``seconds``.

        Only the send is timed: the rest of the request can take long on a busy machine, above all the first one.
        """
        real, took = feedback._send, []

        def send(*args):
            start = time.monotonic()
            try:
                return real(*args)
            finally:
                took.append(time.monotonic() - start)

        with patch.object(feedback, "_send", send):
            response = self.post()
        self.assertLess(took[0], seconds)
        return response

    def test_the_bounds(self):
        self.assertEqual((feedback.TIMEOUT, feedback.DEADLINE), (5, 10))

    def test_a_server_that_takes_it(self):
        with self.smtp() as server:
            self.assertEqual(self.post().status_code, 204)
        self.assertTrue(server.received.is_set())

    def test_a_server_that_refuses_the_message(self):
        with self.smtp(refuse=True):
            self.assert_503(self.post())

    # A reply that is waited for on purpose costs that time on every run, hence the short limits.
    # In these three the upper bound is far above the limit that should end the send, for a slow machine, and far
    # below what the server takes without that limit

    def test_a_silent_step(self):
        for step in MailServer.STEPS:
            with self.subTest(step), self.smtp(step=step, held=True, timeout=0.6, deadline=20) as server:
                response = self.timed(10)
                if step == "quit":
                    self.assertEqual(response.status_code, 204)
                else:
                    self.assert_503(response, "mail_unclear" if step == "message" else "mail_failed")
                self.assertEqual(server.received.is_set(), step in ("message", "quit"))

    def test_a_dripping_step_ends_at_the_deadline(self):
        # Each byte is within the step's timeout, the whole reply is not within the deadline
        for step in MailServer.STEPS:
            with self.subTest(step), self.smtp(step=step, drip=0.15, timeout=5, deadline=0.6) as server:
                response = self.timed(8)
                server.release.set()  # the rest of the reply at once
                if step == "quit":
                    self.assertEqual(response.status_code, 204)
                else:
                    self.assert_503(response, "mail_unclear" if step == "message" else "mail_failed")
                # Given up before the message means that it never goes
                self.assertTrue(server.finished.wait(30))
                self.assertEqual(server.received.is_set(), step in ("message", "quit"))

    def test_a_late_step_ends_at_the_deadline(self):
        for step in ("greeting", "rcpt", "message"):
            with self.subTest(step), self.smtp(step=step, held=True, timeout=30, deadline=0.6) as server:
                response = self.timed(10)
                server.release.set()
                self.assert_503(response, "mail_unclear" if step == "message" else "mail_failed")
                self.assertTrue(server.finished.wait(30))
                self.assertEqual(server.received.is_set(), step == "message")

    def test_late_steps_add_up_to_the_deadline(self):
        # Each reply is well within both limits, the five before the message together are not within the deadline
        with self.smtp(each=0.5, timeout=10, deadline=1.5) as server:
            self.assert_503(self.post())
            self.assertTrue(server.finished.wait(30))
        self.assertLess(len(server.answered), 5)
        self.assertFalse(server.received.is_set())

    def test_a_dropped_connection(self):
        for step in MailServer.STEPS:
            with self.subTest(step), self.smtp(step=step, close=True):
                response = self.post()
                if step == "quit":
                    self.assertEqual(response.status_code, 204)
                else:
                    self.assert_503(response, "mail_unclear" if step == "message" else "mail_failed")

    def test_a_mail_error_logs_its_type_only(self):
        error = smtplib.SMTPRecipientsRefused({ADDRESS: (550, TEXT.encode())})
        with patch("django.core.mail.EmailMessage.send", side_effect=error), self.logged() as records:
            self.assert_503(self.post())
        everything = "\n".join(records)
        self.assertIn("Feedback not mailed: SMTPRecipientsRefused", everything)
        for secret in (TEXT, ADDRESS, AGENT):
            self.assertNotIn(secret, everything)

    def test_success_logs_nothing_of_the_user(self):
        with self.logged() as records:
            self.assertEqual(self.post().status_code, 204)
        for secret in (TEXT, ADDRESS, AGENT):
            self.assertNotIn(secret, "\n".join(records))

    def test_a_backend_that_takes_no_mail(self):
        with patch("django.core.mail.EmailMessage.send", return_value=0):
            self.assert_503(self.post())

    def test_a_mail_service_that_gives_no_clear_answer(self):
        for error, code in (
            (requests.ConnectTimeout(), "mail_failed"),
            (requests.ReadTimeout(), "mail_unclear"),
            (requests.ConnectionError(), "mail_unclear"),
        ):
            with self.subTest(type(error).__name__), self.mailgun(side_effect=error):
                self.assert_503(self.post(), code)

    def test_what_a_mail_service_answers(self):
        for status, code in ((400, "mail_failed"), (502, "mail_unclear")):
            response = requests.Response()
            response.status_code, response._content, response.reason = status, b"{}", "x"
            with self.subTest(status), self.mailgun(return_value=response):
                self.assert_503(self.post(), code)

    def test_a_mail_service_past_the_deadline(self):
        release = threading.Event()
        self.addCleanup(release.set)
        with self.mailgun(side_effect=lambda *a, **k: release.wait(30)), patch.object(feedback, "DEADLINE", 0.2):
            self.assert_503(self.timed(10), "mail_unclear")

    def test_the_mail_service_gets_the_timeout_too(self):
        with (
            override_settings(
                EMAIL_BACKEND="anymail.backends.mailgun.EmailBackend",
                ANYMAIL={"MAILGUN_API_KEY": "key", "MAILGUN_SENDER_DOMAIN": "example.com"},
            ),
            patch("requests.Session.request", side_effect=OSError) as request,
        ):
            self.assert_503(self.post())
        self.assertEqual(request.call_args.kwargs["timeout"], 5)


class LimitTests(FeedbackTestCase):
    def setUp(self):
        super().setUp()
        clock = patch("core.ratelimit.time")
        self.clock = clock.start().time
        self.addCleanup(clock.stop)
        self.clock.return_value = 1_773_136_980.0  # 10:03 UTC

    def test_five_an_hour_failures_too_refused_ones_not(self):
        for _ in range(3):
            self.assertEqual(self.post(text=" ").status_code, 422)
        with patch("django.core.mail.EmailMessage.send", side_effect=OSError):
            for _ in range(2):
                self.assertEqual(self.post().status_code, 503)
        for _ in range(3):
            self.assertEqual(self.post().status_code, 204)
        response = self.post()
        self.assertEqual((response.status_code, response["Retry-After"]), (429, str(57 * 60)))
        self.assertEqual(len(mail.outbox), 3)

    def test_twenty_a_day(self):
        for hour in range(4):
            self.clock.return_value = 1_773_136_980.0 + hour * 3600
            for _ in range(5):
                self.assertEqual(self.post().status_code, 204)
        self.clock.return_value += 3600
        response = self.post()
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response["Retry-After"]), 3600)
