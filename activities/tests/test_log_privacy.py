"""Strava-path log lines identify users by id, never by username or email."""

import logging
from unittest import mock

from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone
from stravalib.exc import ObjectNotFound

from activities import strava_interface
from activities.activity_parser import ActivityParser
from activities.strava_interface import StravaWritePermissionError
from activities.tasks import delete_strava_activity_task, parse_strava_activities_task
from activities.tests.helpers import make_activity
from core.models import UserProfile

USERNAME = "privacy_probe_name"
EMAIL = "privacy_probe@example.com"


class LogPrivacyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username=USERNAME, email=EMAIL, password="x")
        self.profile, _ = UserProfile.objects.get_or_create(user=self.user)

    def assert_id_only(self, logs):
        # logs.output leaves out exception text, so format each record the way a handler would
        formatter = logging.Formatter()
        output = "\n".join(formatter.format(record) for record in logs.records)
        self.assertIn(f"user {self.user.id}", output.lower())
        self.assertNotIn(USERNAME, output)
        self.assertNotIn(EMAIL, output)

    def make_token(self):
        app = SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        account = SocialAccount.objects.create(user=self.user, provider="strava", uid="1")
        return app, SocialToken.objects.create(
            app=app, account=account, token="old", token_secret="refresh", expires_at=timezone.now()
        )

    def test_token_refresh_success(self):
        app, token = self.make_token()
        with mock.patch.object(strava_interface, "_client") as client:
            client.return_value.refresh_access_token.return_value = {
                "access_token": "new",
                "refresh_token": "new-refresh",
                "expires_at": 2000000000,
            }
            with self.assertLogs("activities.strava_interface", "DEBUG") as logs:
                strava_interface.refresh_strava_token(self.user, token, app)
        self.assert_id_only(logs)

    def test_token_refresh_failure_keeps_traceback(self):
        app, token = self.make_token()
        with mock.patch.object(strava_interface, "_client") as client:
            client.return_value.refresh_access_token.side_effect = RuntimeError("boom")
            with self.assertLogs("activities.strava_interface", "DEBUG") as logs:
                with self.assertRaises(RuntimeError):
                    strava_interface.refresh_strava_token(self.user, token, app)
        self.assertIs(logs.records[0].exc_info[0], RuntimeError)
        self.assert_id_only(logs)

    def test_deauthorize_and_description_update(self):
        with mock.patch.object(strava_interface, "get_access_token"), mock.patch.object(strava_interface, "_client"):
            with self.assertLogs("activities.strava_interface", "DEBUG") as logs:
                strava_interface.deauthorize_strava(self.user)
                strava_interface.update_activity_description(self.user, 42, "text")
        self.assertEqual(len(logs.records), 2)
        self.assert_id_only(logs)

    def test_missing_account_and_token_errors(self):
        for create_account in (False, True):
            if create_account:
                SocialAccount.objects.create(user=self.user, provider="strava", uid="1")
            with self.assertRaises(ValueError) as raised:
                strava_interface.get_access_token(self.user)
            self.assertIn(f"user {self.user.id}".lower(), str(raised.exception).lower())
            self.assertNotIn(USERNAME, str(raised.exception))

    def test_delete_task_success(self):
        with mock.patch("activities.tasks.load_activity", side_effect=ObjectNotFound("gone")):
            with self.assertLogs("activities.tasks", "DEBUG") as logs:
                delete_strava_activity_task.apply(args=(self.user.id, 42), throw=True)
        self.assert_id_only(logs)

    def test_sync_skips_manually_modified_activity(self):
        with mock.patch("activities.tasks.load_activities", return_value=[mock.Mock(id=42, type="AlpineSki")]):
            with mock.patch("activities.tasks.find_strava_imports", return_value={"42": True}):
                with self.assertLogs("activities.tasks", "DEBUG") as logs:
                    parse_strava_activities_task.apply(args=(self.user.id,), kwargs={"update": True}, throw=True)
        self.assert_id_only(logs)

    def test_parser_strava_write_paths(self):
        activity = make_activity(self.user, timezone.now(), 42)
        with self.assertLogs("core", "DEBUG") as logs:
            ActivityParser().update_strava_description(activity)  # not opted in
        self.assert_id_only(logs)

        self.profile.opt_in_strava_write = True
        self.profile.save()
        with mock.patch("activities.activity_parser.load_activity", side_effect=StravaWritePermissionError("missing")):
            with self.assertLogs("core", "DEBUG") as logs:
                with self.assertRaises(StravaWritePermissionError):
                    ActivityParser().update_strava_description(activity)
        self.assert_id_only(logs)

        self.profile.delete()
        with self.assertLogs("core", "DEBUG") as logs:
            ActivityParser().update_strava_description(activity)  # no profile
        self.assert_id_only(logs)

    def test_summary_email_without_address(self):
        self.profile.opt_in_summary_email = True
        self.profile.save()
        activity = make_activity(self.user, timezone.now(), 42)
        activity.user.email = ""
        with self.assertLogs("core", "DEBUG") as logs:
            self.assertFalse(ActivityParser().send_activity_summary_email(activity))
        self.assert_id_only(logs)

    @override_settings(DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_summary_email_sent(self):
        self.profile.opt_in_summary_email = True
        self.profile.save()
        activity = make_activity(self.user, timezone.now(), 42)
        with self.assertLogs("core", "DEBUG") as logs:
            self.assertTrue(ActivityParser().send_activity_summary_email(activity))
        self.assertEqual(mail.outbox[0].to, [EMAIL])
        self.assert_id_only(logs)
