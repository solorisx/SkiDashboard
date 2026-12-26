"""One-click unsubscribe for the activity summary email.

Assertions on secrets (address, token) use ``assertTrue``/``assertFalse`` so a failure never prints them.
"""

import logging
from datetime import datetime, timedelta, timezone
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.core import mail, signing
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from activities.activity_parser import ActivityParser
from activities.models import Activity
from core.logging_filters import RedactSecretsFilter
from core.models import UserProfile
from core.tests_languages import live_languages
from core.unsubscribe import SALT, make_token, read_token

ADDR = "summary-recipient@example.test"
SITE_URL = "https://site.example.test"


def opted_in(user):
    return UserProfile.objects.get(user=user).opt_in_summary_email


class TokenTests(TestCase):
    def test_round_trip(self):
        self.assertTrue(read_token(make_token(42)) == 42)

    def test_bad_tokens(self):
        token = make_token(42)
        bad = {
            "tampered": ("A" if token[0] != "A" else "B") + token[1:],
            "truncated": token[:-1],
            "other salt": signing.dumps(42, salt="other"),
            "malformed payload": signing.dumps("42", salt="slopelog.unsubscribe.summary"),
            "boolean payload": signing.dumps(True, salt="slopelog.unsubscribe.summary"),
            "garbage": "garbage",
        }
        for name, value in bad.items():
            with self.subTest(name):
                self.assertTrue(read_token(value) is None)


class UnsubscribeViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="unsub", email=ADDR, password="x")
        UserProfile.objects.update_or_create(user=self.user, defaults={"opt_in_summary_email": True})
        self.client = Client(enforce_csrf_checks=True)

    def url(self, token=None):
        return reverse("summary_email_unsubscribe", args=[token or make_token(self.user.id)])

    def test_get_changes_nothing(self):
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<form method="post"')
        self.assertContains(response, ">Unsubscribe</button>")
        self.assertTrue(opted_in(self.user))

    def test_post_opts_out_without_login_or_csrf_token(self):
        response = self.client.post(self.url(), {"List-Unsubscribe": "One-Click"})
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "emails/unsubscribe_done.html")
        self.assertContains(response, reverse("profile_management"))
        self.assertFalse(opted_in(self.user))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_in_the_language_of_who_got_the_mail(self):
        UserProfile.objects.filter(user=self.user).update(language="de")
        other = User.objects.create_user("other", "other@example.test", "x")
        UserProfile.objects.update_or_create(user=other, defaults={"language": "fr", "profile_confirmed": True})
        for reader in (None, other):
            with self.subTest(signed_in=bool(reader)), live_languages("de,fr"):
                UserProfile.objects.filter(user=self.user).update(opt_in_summary_email=True)
                if reader:
                    self.client.force_login(reader)
                question = self.client.get(self.url(), headers={"accept-language": "fr"})
                self.assertContains(question, ">Abbestellen</button>")
                self.assertTrue(opted_in(self.user))
                answer = self.client.post(self.url(), headers={"accept-language": "fr"})
                self.assertContains(answer, "Du bekommst nach einem Skitag keine E-Mail mehr.")
                self.assertFalse(opted_in(self.user))
                for page in (question, answer):
                    self.assertContains(page, '<html lang="de"')
                    self.assertEqual(page["Content-Language"], "de")
                # A link that is no good belongs to nobody
                broken = self.client.get(self.url("garbage"), headers={"accept-language": "fr"})
                self.assertContains(broken, "Page introuvable", status_code=404)

    def test_post_again_stays_opted_out(self):
        self.client.post(self.url())
        self.assertEqual(self.client.post(self.url()).status_code, 200)
        self.assertFalse(opted_in(self.user))

    def assertRedacted(self, logs, tokens):
        """The records, as the console handler writes them, show the placeholder and none of the tokens."""
        handler = next(h for h in logging.getLogger("django").handlers if type(h) is logging.StreamHandler)
        for record in logs.records:
            handler.filter(record)
            output = handler.format(record)
            self.assertTrue("/email/unsubscribe/[redacted]" in output, "path not redacted")
            self.assertFalse(any(token in output for token in tokens), "token in log output")

    def test_invalid_token_and_unknown_user_are_404_and_logged_redacted(self):
        for name, token in {"invalid": "garbage", "unknown user": make_token(self.user.id + 1000)}.items():
            for method in (self.client.get, self.client.post):
                with self.subTest(name, method=method.__name__), self.assertLogs("django.request") as logs:
                    self.assertTrue(method(self.url(token)).status_code == 404)
                self.assertRedacted(logs, [token])
        self.assertTrue(opted_in(self.user))

    def test_other_methods_are_rejected_and_logged_redacted(self):
        with self.assertLogs("django.request") as logs:
            self.assertTrue(self.client.put(self.url()).status_code == 405)
        self.assertRedacted(logs, [make_token(self.user.id)])
        self.assertTrue(opted_in(self.user))

    @override_settings(REQUEST_BODY_MAX_BYTES=10)
    def test_oversized_body_is_logged_redacted(self):
        with self.assertLogs("core.middleware") as logs:
            response = self.client.post(self.url(), "x" * 11, content_type="text/plain")
        self.assertTrue(response.status_code == 413)
        self.assertRedacted(logs, [make_token(self.user.id)])


class LogRedactionTests(SimpleTestCase):
    def redact(self, msg, *args):
        record = logging.LogRecord("django.request", logging.WARNING, __file__, 1, msg, args, None)
        RedactSecretsFilter().filter(record)
        return record.getMessage()

    @override_settings(
        STRAVA_WEBHOOK_PATH_TOKEN="",
        STRAVA_VERIFY_TOKEN="",
        STRAVA_WEBHOOK_SIGNING_SECRET="",
        BUYMEACOFFEE_WEBHOOK_SECRET="",
    )
    def test_token_segment_is_redacted_without_any_configured_secret(self):
        # Made-up values, so a failure may print them
        for path in (
            "/email/unsubscribe/abc:def-_1/",
            "/email/unsubscribe/abc:def-_1",
            "/email/unsubscribe//abc:def-_1/",
            "/email/unsubscribe/abc def'ghi/",
            "/Email/Unsubscribe/abc:def-_1/",
        ):
            with self.subTest(path):
                output = self.redact("Not Found: %s", path)
                self.assertIn("[redacted]", output)
                for piece in ("abc", "def", "ghi"):
                    self.assertNotIn(piece, output)

    def test_surrounding_text_is_kept(self):
        # A truncated %r has no closing slash or quote
        self.assertEqual(
            self.redact("path=%s content_length=%r", "'/email/unsubscribe/abc", "11"),
            "path='/email/unsubscribe/[redacted] content_length='11'",
        )

    def test_every_console_logger_has_the_filter(self):
        for name in ("", "django", "core"):
            with self.subTest(name):
                handlers = logging.getLogger(name).handlers
                self.assertTrue(handlers)
                for handler in handlers:
                    if type(handler) is logging.StreamHandler:
                        self.assertTrue(any(isinstance(f, RedactSecretsFilter) for f in handler.filters))


@override_settings(SITE_URL=SITE_URL, DEFAULT_FROM_EMAIL="from@example.test")
class SummaryEmailTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username=ADDR, email=ADDR, password="x")
        UserProfile.objects.update_or_create(user=self.user, defaults={"opt_in_summary_email": True})
        self.activity = Activity.objects.create(
            user=self.user,
            name="Night run",
            type="AlpineSki",
            timestamp=datetime(2026, 1, 9, 23, 30, tzinfo=timezone.utc),
            start_time=datetime(2026, 1, 9, 23, 30, tzinfo=timezone.utc),
            timezone="Asia/Tokyo",
            total_elapsed_time=timedelta(hours=1),
            total_timer_time=timedelta(hours=1),
            total_distance=1000,
            start_position=Point(139.7, 35.7),
            sport_profile_name="Ski",
        )

    def send(self):
        with self.assertLogs("core", level="DEBUG") as logs:
            result = ActivityParser().send_activity_summary_email(self.activity)
        return result, "\n".join(logs.output)

    def assertNoSecrets(self, output):
        self.assertFalse(ADDR in output, "address in log output")
        self.assertFalse(make_token(self.user.id) in output, "token in log output")

    def test_headers_links_and_local_date(self):
        result, output = self.send()
        self.assertTrue(result)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]

        # Compare decoded payloads, not token strings: signing.dumps embeds a timestamp,
        # so two tokens made in different seconds differ even for the same user.
        # Secret-bearing values use assertTrue so a failure never prints the token.
        header = message.extra_headers.get("List-Unsubscribe") or ""
        self.assertTrue(header.startswith(f"<{SITE_URL}") and header.endswith(">"), "bad List-Unsubscribe shape")
        url = header[1:-1]
        token = url[len(SITE_URL) :].rstrip("/").rsplit("/", 1)[-1]
        self.assertEqual(signing.loads(token, salt=SALT), self.user.id)
        self.assertTrue(
            url == f"{SITE_URL}{reverse('summary_email_unsubscribe', args=[token])}", "unsubscribe URL differs"
        )
        self.assertEqual(message.extra_headers.get("List-Unsubscribe-Post"), "List-Unsubscribe=One-Click")

        html, mimetype = message.alternatives[0]
        self.assertEqual(mimetype, "text/html")
        for part in (message.body, html):
            self.assertTrue(url in part, "unsubscribe link missing")
            self.assertIn(f"{SITE_URL}/accounts/profile/", part)
        self.assertIn("10 January 2026", message.body)
        self.assertNoSecrets(output)

    def test_send_failure_is_logged_without_address_or_token(self):
        error = RuntimeError(f"rejected {ADDR} {make_token(self.user.id)}")
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=error):
            result, output = self.send()
        self.assertFalse(result)
        self.assertIn("RuntimeError", output)
        self.assertNoSecrets(output)

    def test_skip_paths_log_no_address(self):
        UserProfile.objects.filter(user=self.user).update(opt_in_summary_email=False)
        result, output = self.send()
        self.assertFalse(result)
        self.assertNoSecrets(output)

        UserProfile.objects.filter(user=self.user).delete()
        self.user.refresh_from_db()
        self.activity = Activity.objects.get(pk=self.activity.pk)
        result, output = self.send()
        self.assertFalse(result)
        self.assertNoSecrets(output)
