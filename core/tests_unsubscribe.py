"""One-click unsubscribe for the activity summary email.

Assertions on secrets (address, token) use ``assertTrue``/``assertFalse`` so a failure never prints them.
"""

from datetime import datetime, timedelta, timezone
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.core import mail, signing
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from activities.activity_parser import ActivityParser
from activities.models import Activity
from core.models import UserProfile
from core.unsubscribe import make_token, read_token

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

    def test_post_again_stays_opted_out(self):
        self.client.post(self.url())
        self.assertEqual(self.client.post(self.url()).status_code, 200)
        self.assertFalse(opted_in(self.user))

    def test_invalid_token_and_unknown_user_are_404_and_not_logged(self):
        for name, token in {"invalid": "garbage", "unknown user": make_token(self.user.id + 1000)}.items():
            for method in (self.client.get, self.client.post):
                with self.subTest(name, method=method.__name__), self.assertNoLogs("django.request"):
                    self.assertTrue(method(self.url(token)).status_code == 404)
        self.assertTrue(opted_in(self.user))

    def test_other_methods_are_rejected_and_not_logged(self):
        with self.assertNoLogs("django.request"):
            self.assertEqual(self.client.put(self.url()).status_code, 405)
        self.assertTrue(opted_in(self.user))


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

        path = reverse("summary_email_unsubscribe", args=[make_token(self.user.id)])
        url = f"{SITE_URL}{path}"
        self.assertTrue(message.extra_headers.get("List-Unsubscribe") == f"<{url}>")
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
