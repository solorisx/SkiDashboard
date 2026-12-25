"""The job monitor's login rules (flowerconfig.py) and what the mail task tells monitoring about its arguments."""

import base64
import http.client
import os
import smtplib
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from unittest import mock

from celery import current_app
from django.conf import settings
from django.core import mail
from django.test import SimpleTestCase

from core.tasks import send_email_async

NAME = "monitor"
PASSWORD = "invented-password-0123"
LOGIN = f"{NAME}:{PASSWORD}"


def _environment(basic_auth):
    """The variables of a Flower of our own: no inherited Flower settings, no .env file, a broker nobody answers."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("FLOWER_")}
    env.update(
        PYTHON_DOTENV_DISABLED="1",
        DJANGO_SETTINGS_MODULE="core.settings",
        CELERY_BROKER_URL="redis://127.0.0.1:1/0",
    )
    if basic_auth is not None:
        env["FLOWER_BASIC_AUTH"] = basic_auth
    return env


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _command(port):
    return [sys.executable, "-m", "celery", "-A", "activities", "flower", "--address=127.0.0.1", f"--port={port}"]


def _get(port, path, login=None):
    headers = {"Authorization": "Basic " + base64.b64encode(login.encode()).decode()} if login else {}
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)  # http.client ignores proxy variables
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


@contextmanager
def _running_flower(basic_auth):
    port = _free_port()
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(
            _command(port), cwd=settings.BASE_DIR, env=_environment(basic_auth), stdout=output, stderr=output
        )
        try:
            deadline = time.monotonic() + 30
            while True:
                if process.poll() is not None or time.monotonic() > deadline:
                    output.seek(0)
                    raise AssertionError("Flower did not come up:\n" + output.read().decode(errors="replace")[-3000:])
                try:
                    if _get(port, "/healthcheck") == 200:
                        break
                except OSError:
                    time.sleep(0.1)
            yield port
        finally:
            process.kill()
            process.wait()


class FlowerLoginTests(SimpleTestCase):
    def test_does_not_start_without_a_proper_login(self):
        secret = "not-to-be-printed"
        cases = {
            "no variable": None,
            "empty": "",
            "short password": f"{NAME}:{secret[:15]}",
            "comma in the password": f"{NAME}:{secret},and-the-rest-of-it",
            "second login too short": f"{LOGIN},{NAME}:{secret[:15]}",
            "trailing comma": f"{LOGIN},",
            "no name": f":{secret}",
            "no colon": secret,
            "not ASCII": f"{NAME}:{secret}-ü",
        }
        for case, value in cases.items():
            with self.subTest(case):
                result = subprocess.run(
                    _command(_free_port()),
                    cwd=settings.BASE_DIR,
                    env=_environment(value),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                printed = result.stdout + result.stderr
                self.assertEqual(result.returncode, 1, printed[-2000:])
                self.assertIn("Flower not started", printed)
                for part in (secret[:15], PASSWORD):
                    self.assertNotIn(part, printed)

    def test_pages_need_the_login(self):
        with _running_flower(LOGIN) as port:
            for path in ("/", "/workers", "/tasks", "/metrics", "/api/workers"):
                with self.subTest(path):
                    self.assertEqual(_get(port, path), 401)
                    self.assertEqual(_get(port, path, f"{NAME}:wrong-password-0123"), 401)
                    self.assertEqual(_get(port, path, LOGIN), 200)
            self.assertEqual(_get(port, "/healthcheck"), 200)

    def test_each_of_several_logins_works(self):
        with _running_flower(f"{LOGIN},second:another:password-456789") as port:
            self.assertEqual(_get(port, "/tasks", LOGIN), 200)
            self.assertEqual(_get(port, "/tasks", "second:another:password-456789"), 200)

    def test_workers_are_not_asked_for_settings_or_waiting_tasks(self):
        script = (
            "from tornado.options import options\n"
            "import flower.command\n"
            f"options.basic_auth = [{LOGIN!r}]\n"
            "options.parse_config_file('flowerconfig.py', final=False)\n"
            "from flower.inspector import Inspector\n"
            "inspector = Inspector(None, None, 1)\n"
            "print(Inspector.inspect_methods)\n"
            "print(inspector.methods_to_inspect('worker@host'))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=settings.BASE_DIR,
            env=_environment(None),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        left = "('stats', 'active_queues', 'registered', 'active', 'revoked')"
        self.assertEqual(result.stdout.split("\n")[:2], [left, left])


ADDRESS = "skier@example.com"
LINK = "https://example.com/accounts/password/reset/key/invented-key/"
MAIL = ("Reset", f"Follow {LINK}", "from@example.com", [ADDRESS])
HTML = f'<a href="{LINK}">Reset</a>'


class MailTaskMessageTests(SimpleTestCase):
    """What is published for the mail task: monitoring reads argsrepr and kwargsrepr, the worker the body."""

    @contextmanager
    def published(self):
        with mock.patch.object(current_app, "producer_or_acquire"):
            with mock.patch.object(current_app.amqp, "send_task_message") as send:
                yield lambda: [call.args[2] for call in send.call_args_list]

    def assert_hidden(self, message):
        self.assertEqual(message.headers["argsrepr"], "(hidden)")
        self.assertEqual(message.headers["kwargsrepr"], "(hidden)")
        for described in (message.headers, message.sent_event or {}):
            for part in (ADDRESS, LINK, "invented-key"):
                self.assertNotIn(part, str(described))

    def test_first_publish_hides_the_arguments_and_keeps_the_mail(self):
        with self.published() as messages:
            send_email_async.delay(*MAIL, html_body=HTML)
        [message] = messages()
        self.assert_hidden(message)
        args, kwargs, _ = message.body
        self.assertEqual((list(args), kwargs), (list(MAIL), {"html_body": HTML}))

    def test_retry_hides_the_arguments_and_the_mail_arrives_unchanged(self):
        with self.published() as messages:
            send_email_async.delay(*MAIL, html_body=HTML)
            [first] = messages()
            args, kwargs, _ = first.body
            send_email_async.push_request(
                id=first.headers["id"], args=args, kwargs=kwargs, retries=0, called_directly=False
            )
            try:
                with mock.patch("django.core.mail.EmailMessage.send", side_effect=smtplib.SMTPServerDisconnected()):
                    with self.assertLogs("core.tasks", "WARNING"), self.assertRaises(Exception) as raised:
                        send_email_async.run(*args, **kwargs)
            finally:
                send_email_async.pop_request()
        self.assertEqual(type(raised.exception).__name__, "Retry")
        _, retried = messages()
        self.assert_hidden(retried)
        self.assertEqual(retried.headers["retries"], 1)

        args, kwargs, _ = retried.body
        send_email_async.apply(args=args, kwargs=kwargs)
        [sent] = mail.outbox
        self.assertEqual((sent.subject, sent.body, sent.from_email, sent.to), MAIL)
        self.assertEqual(sent.alternatives[0][0], HTML)
