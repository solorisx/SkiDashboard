"""POST /api/v1/client-errors: what is accepted, what is mailed, and the limits."""

import hashlib
import json
import logging
import os
import smtplib
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from api.client_errors import ClientErrorIn
from core import error_reports
from core.models import UserProfile
from core.tasks import send_error_report

URL = "/api/v1/client-errors"
ASSET = "index-Ab_1.x.js"
PROBE = "probe.skier@example.org"  # stands for text from a browser that must not travel


@override_settings(
    ERROR_REPORT_EMAIL="owner@example.com",
    NEW_CLIENT_ENABLED=True,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class ClientErrorTestCase(TestCase):
    def setUp(self):
        error_reports.reset()
        self.addCleanup(error_reports.reset)
        cache.clear()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.assets = self.base / "static" / "app" / "assets"
        self.assets.mkdir(parents=True)
        for name in (ASSET, "other.mjs", "style.css", f"{'a' * 98}.js", "x.jsx"):
            (self.assets / name).touch()
        (self.assets / "folder.js").mkdir()
        (self.assets.parent / "outside.js").touch()
        for language in ("de", "xx"):
            (self.assets / language).mkdir()
            (self.assets / language / ASSET).touch()
        (self.assets / "de" / "folder").mkdir()
        (self.assets / "de" / "folder" / ASSET).touch()
        self.user = User.objects.create_user("skier", PROBE, "pw")
        UserProfile.objects.create(user=self.user, profile_confirmed=True)
        overrides = override_settings(BASE_DIR=self.base, NEW_CLIENT_USER_IDS={self.user.pk})
        overrides.enable()
        self.addCleanup(overrides.disable)
        environment = patch.dict(os.environ, {"RAILWAY_GIT_COMMIT_SHA": "abc123", "RAILWAY_SERVICE_NAME": "web"})
        environment.start()
        self.addCleanup(environment.stop)
        self.client.force_login(self.user)

    def body(self, **changes):
        return {"name": "TypeError", "route": "/days/:id", "asset": ASSET, "line": 3, "column": 14, **changes}

    def post(self, body=None, client=None, **kwargs):
        data = body if isinstance(body, str) else json.dumps(self.body() if body is None else body)
        return (client or self.client).post(URL, data, content_type="application/json", **kwargs)

    @contextmanager
    def queue(self):
        queued = []
        with patch.object(error_reports, "_publish", lambda report: queued.append(json.loads(json.dumps(report)))):
            yield queued

    @contextmanager
    def logged(self):
        """Every record of any logger, formatted. Without Python's warnings: the first request of a process has one if
        there are no collected static files."""
        records = []

        def handle(logger, record):
            if record.name != "py.warnings":
                records.append(f"{record.levelname} {record.name} {record.getMessage()} {record.__dict__}")

        with patch.object(logging.Logger, "handle", handle):
            yield records

    def payload(self, number=1):
        return error_reports.client_payload("Error", "/", ASSET, number, 1)


class AcceptedTests(ClientErrorTestCase):
    def test_a_report_is_one_mail(self):
        with self.queue() as queued:
            response = self.post()
        self.assertEqual((response.status_code, response.content), (204, b""))
        self.assertEqual(len(queued), 1)
        send_error_report(queued[0])
        message = mail.outbox[0]
        self.assertEqual(message.subject, f"[Slopelog] TypeError in static/app/assets/{ASSET}")
        for line in (
            "Exception: TypeError",
            "Page: /days/:id",
            "Service: web",
            "Commit: abc123",
            f"  static/app/assets/{ASSET}:3:14\n",
            "Reported by the browser, without the message of the error.",
        ):
            self.assertIn(line, message.body)
        for absent in ("only in the server logs", "Logger:", "Task:", "None", PROBE, "last client report"):
            self.assertNotIn(absent, message.body)

    def test_a_script_of_another_language(self):
        with self.queue() as queued:
            self.assertEqual(self.post(self.body(asset=f"de/{ASSET}")).status_code, 204)
        send_error_report(queued[0])
        self.assertEqual(mail.outbox[0].subject, f"[Slopelog] TypeError in static/app/assets/de/{ASSET}")
        self.assertIn(f"  static/app/assets/de/{ASSET}:3:14\n", mail.outbox[0].body)

    def test_a_script_that_is_not_stored(self):
        for folder in ("", "de/"):
            name = f"{folder}online/{ASSET}"
            with self.subTest(name=name):
                (self.assets / folder / "online").mkdir()
                (self.assets / name).write_text("x")
                with self.queue() as queued:
                    self.assertEqual(self.post(self.body(asset=name)).status_code, 204)
                send_error_report(queued[0])
                self.assertEqual(mail.outbox[-1].subject, f"[Slopelog] TypeError in static/app/assets/{name}")

    def test_every_name_route_and_script(self):
        fields = ClientErrorIn.model_json_schema()["properties"]
        with override_settings(ERROR_REPORT_EMAIL=""):
            self.user.is_staff = True  # no limit
            self.user.save()
            for field in ("name", "route"):
                for value in fields[field]["enum"]:
                    with self.subTest(value):
                        self.assertEqual(self.post(self.body(**{field: value})).status_code, 204)
            self.assertEqual(self.post(self.body(asset="other.mjs")).status_code, 204)

    def test_the_key(self):
        key = self.payload(3)["key"]
        self.assertEqual(key, hashlib.sha256(f"client|Error|{ASSET}|3|1".encode()).hexdigest()[:32])

    def test_the_same_position_is_queued_once_an_hour(self):
        with self.queue() as queued:
            self.post()
            self.post(self.body(route="/more"))
        self.assertEqual(len(queued), 1)

    def test_without_a_recipient_nothing_is_queued(self):
        with override_settings(ERROR_REPORT_EMAIL=""), self.queue() as queued:
            self.assertEqual(self.post().status_code, 204)
        self.assertEqual(queued, [])

    def test_a_failing_publish_answers_204_and_logs_the_type_only(self):
        with self.logged() as records, patch.object(error_reports, "_publish", side_effect=OSError(PROBE)):
            self.assertEqual(self.post().status_code, 204)
        self.assertEqual(len(records), 1, records)
        self.assertIn("WARNING api.client_errors Client error report not queued: OSError", records[0])
        self.assertNotIn(PROBE, records[0])

    def test_errors_logged_while_publishing_are_not_reported(self):
        published = []

        def publish(report):
            published.append(report)
            logging.getLogger("core").error("broker")

        with patch.object(logging.StreamHandler, "emit"), patch.object(error_reports, "_publish", publish):
            self.post()
        self.assertEqual(len(published), 1)


class RefusedTests(ClientErrorTestCase):
    def assertRefused(self, body, status=422):
        with self.queue() as queued, self.logged() as records:
            response = self.post(body)
        self.assertEqual(response.status_code, status, response.content)
        self.assertEqual(queued, [])
        for text in (response.content.decode(), "".join(records)):
            self.assertNotIn("probe", text)
        self.assertEqual(mail.outbox, [])

    def test_text_from_the_browser_in_any_field(self):
        for field in self.body():
            with self.subTest(field):
                self.assertRefused(self.body(**{field: PROBE}))
        self.assertRefused(self.body(message=PROBE))
        self.assertRefused(self.body(**{PROBE: 1}))
        self.assertRefused(PROBE, status=400)
        self.assertRefused(json.dumps([PROBE]))

    def test_values(self):
        cases = {
            "name": ["DOMException", ""],
            "route": ["/days/7", "/days", "/more/"],
            "asset": [
                "missing.js",
                "../outside.js",
                "folder.js",
                "style.css",
                "x.jsx",
                f"{ASSET}\n",
                f"{'a' * 98}.js",
                f"/{ASSET}",
                f"xx/{ASSET}",
                f"fr/{ASSET}",
                f"de//{ASSET}",
                f"de/de/{ASSET}",
                f"de/folder/{ASSET}",
                f"de/../{ASSET}",
                f"de/../de/{ASSET}",
                f"online/../{ASSET}",
                f"online/de/{ASSET}",
                f"online/online/{ASSET}",
                f"online/{ASSET}",
                f"../assets/{ASSET}",
                f"de\\{ASSET}",
                "de/missing.js",
                "de/",
                "de",
            ],
            "line": [0, 1_000_001, "3", 3.5, True, None],
            "column": [0, 10_000_001, "14", False],
        }
        for field, values in cases.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    self.assertRefused(self.body(**{field: value}))

    def test_a_missing_field(self):
        for field in self.body():
            body = self.body()
            del body[field]
            with self.subTest(field):
                self.assertRefused(body)

    def test_two_a_day_for_a_user(self):
        for line in (0, 0, 0):
            self.assertEqual(self.post(self.body(line=line)).status_code, 422)  # takes no allowance
        with self.queue() as queued:
            statuses = [self.post(self.body(line=line)).status_code for line in (1, 2)]
            refused = self.post(self.body(line=3))
        self.assertEqual(statuses + [refused.status_code], [204, 204, 429])
        self.assertGreater(int(refused["Retry-After"]), 0)
        self.assertEqual(len(queued), 2)

    def test_who_may_report(self):
        with self.queue() as queued:
            self.assertEqual(self.post(client=Client()).status_code, 401)
            with override_settings(NEW_CLIENT_USER_IDS=frozenset()):
                self.assertEqual(self.post().status_code, 404)
            strict = Client(enforce_csrf_checks=True)
            strict.force_login(self.user)
            self.assertEqual(self.post(client=strict).status_code, 403)
            self.assertEqual(queued, [])
            strict.get("/api/v1/me")
            token = strict.cookies["csrftoken"].value
            self.assertEqual(self.post(client=strict, HTTP_X_CSRFTOKEN=token).status_code, 204)


class CapTests(ClientErrorTestCase):
    def slot(self, prefix, number):
        return cache.get(f"zz-error-report-{prefix}:{timezone.now():%Y-%m-%d}:{number}")

    def test_five_client_mails_leave_fifteen_for_the_server(self):
        for number in range(1, 11):
            send_error_report(self.payload(number))
        self.assertEqual(len(mail.outbox), 5)
        said = [
            message for message in mail.outbox if "client report 5 of 5: the last client report today" in message.body
        ]
        self.assertEqual(said, [mail.outbox[-1]])
        # A report that found no slot keeps none of its own: it is mailed on the next day
        self.assertIsNone(cache.get(f"zz-error-report:{self.payload(10)['key']}"))
        for number in range(30):
            send_error_report({**self.payload(), "client": False, "key": f"server-{number}", "frames": [FRAME]})
        self.assertEqual(len(mail.outbox), 20)

    def test_the_cap_counts_all_users_staff_included(self):
        self.user.is_staff = True
        self.user.save()
        with self.queue() as queued:
            for line in range(1, 11):
                self.assertEqual(self.post(self.body(line=line)).status_code, 204)
        for report in queued:
            send_error_report(report)
        self.assertEqual((len(queued), len(mail.outbox)), (10, 5))

    def test_no_slot_left_takes_no_client_slot(self):
        for number in range(1, 21):
            cache.add(f"zz-error-report-slot:{timezone.now():%Y-%m-%d}:{number}", 1)
        send_error_report(self.payload())
        self.assertEqual(mail.outbox, [])
        self.assertIsNone(self.slot("client-slot", 1))
        self.assertIsNone(cache.get(f"zz-error-report:{self.payload()['key']}"))

    def test_a_failed_mail_releases_both_slots(self):
        with patch("django.core.mail.send_mail", side_effect=smtplib.SMTPException), self.assertLogs("core.tasks"):
            send_error_report(self.payload())
        self.assertIsNone(self.slot("client-slot", 1))
        self.assertIsNone(self.slot("slot", 1))
        send_error_report(self.payload())
        self.assertEqual(len(mail.outbox), 1)


FRAME = {"path": "core/views.py", "line": 1, "function": "view"}
