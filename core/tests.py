import importlib
import json
import logging
import smtplib
from datetime import timedelta
from unittest import mock

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.apps import apps as django_apps
from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.db import OperationalError
from django.test import RequestFactory, TestCase
from django.utils import timezone
from django.utils.crypto import get_random_string

from activities.models import Activity
from core.account_adapter import AsyncEmailAccountAdapter
from core.account_deletion import delete_account
from core.formatters import JSONFormatter
from core.forms import UserProfileForm
from core.models import UserProfile
from core.tasks import purge_unverified_users


def make_activity(user):
    now = timezone.now()
    return Activity.objects.create(
        user=user,
        name="Ski day",
        strava_id=user.pk,
        timestamp=now,
        start_time=now,
        total_elapsed_time=timedelta(hours=1),
        total_timer_time=timedelta(hours=1),
        total_distance=1000,
        start_position=Point(7.1, 46.5, srid=4326),
        sport_profile_name="AlpineSki",
    )


class SignupHoneypotTests(TestCase):
    def signup(self, **extra):
        data = {"email": "user@example.com", "password1": "S3cure-pass-123", "password2": "S3cure-pass-123"}
        return self.client.post("/accounts/signup/", {**data, **extra})

    @mock.patch("core.tasks.send_email_async.delay")
    def test_valid_signup_creates_user(self, _send_email):
        # Control: the same payload without the honeypot is a valid signup
        self.signup()
        self.assertTrue(User.objects.filter(email="user@example.com").exists())

    def test_honeypot_submission_creates_no_user(self):
        resp = self.signup(website="http://spam.example")
        self.assertIn(resp.status_code, (200, 302))
        self.assertFalse(User.objects.filter(email="user@example.com").exists())

    def test_signup_form_renders_honeypot_field(self):
        resp = self.client.get("/accounts/signup/")
        self.assertContains(resp, 'name="website"')


class ClientIpTests(TestCase):
    def test_uses_proxy_appended_forwarded_for_entry(self):
        request = RequestFactory().get("/", HTTP_X_FORWARDED_FOR="1.2.3.4, 203.0.113.7", REMOTE_ADDR="10.0.0.1")
        self.assertEqual(AsyncEmailAccountAdapter(request).get_client_ip(request), "203.0.113.7")

    def test_trusts_exactly_one_proxy_hop(self):
        # Newer allauth versions read X-Forwarded-For only when this is set; without it every
        # signup behind the Railway proxy shares one rate-limit bucket.
        self.assertEqual(settings.ALLAUTH_TRUSTED_PROXY_COUNT, 1)

    def test_falls_back_to_remote_addr(self):
        request = RequestFactory().get("/", REMOTE_ADDR="198.51.100.2")
        self.assertEqual(AsyncEmailAccountAdapter(request).get_client_ip(request), "198.51.100.2")


class PurgeUnverifiedUsersTests(TestCase):
    def make_user(self, name, days_old=30, **kwargs):
        user = User.objects.create_user(name, f"{name}@example.com", **kwargs)
        User.objects.filter(pk=user.pk).update(date_joined=timezone.now() - timedelta(days=days_old))
        return user

    def test_purges_only_stale_unverified_inactive_accounts(self):
        spam = self.make_user("spam")
        EmailAddress.objects.create(user=spam, email=spam.email, verified=False, primary=True)
        recent = self.make_user("recent", days_old=1)
        verified = self.make_user("verified")
        EmailAddress.objects.create(user=verified, email=verified.email, verified=True, primary=True)
        strava = self.make_user("strava")
        SocialAccount.objects.create(user=strava, provider="strava", uid="1")
        active = self.make_user("active")
        make_activity(active)
        staff = self.make_user("staff", is_staff=True)

        purge_unverified_users()

        remaining = set(User.objects.values_list("username", flat=True))
        self.assertEqual(
            remaining, {recent.username, verified.username, strava.username, active.username, staff.username}
        )


class UnconfirmedStravaSignUpPurgeTests(TestCase):
    """Strava is faked: only the last call of the revoke is replaced."""

    def setUp(self):
        self.revoke = self.start_patch("core.account_deletion.Client.deauthorize")
        self.clean_up = self.start_patch("core.tasks.clean_up_deleted_user.delay")
        self.app = SocialApp.objects.create(
            provider="strava", name="Strava", client_id="1", secret=get_random_string(20)
        )

    def start_patch(self, target, **kwargs):
        patcher = mock.patch(target, **kwargs)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def sign_up(self, days_old=30, address=True, **fields):
        name = get_random_string(12)
        user = User.objects.create_user(name, f"{name}@example.com")
        User.objects.filter(pk=user.pk).update(date_joined=timezone.now() - timedelta(days=days_old), **fields)
        if address:
            EmailAddress.objects.create(user=user, email=user.email, verified=False, primary=True)
        account = SocialAccount.objects.create(user=user, provider="strava", uid=name)
        SocialToken.objects.create(
            app=self.app,
            account=account,
            token=get_random_string(30),
            token_secret=get_random_string(30),
            expires_at=timezone.now() + timedelta(hours=5),
        )
        return user

    def exists(self, user):
        return User.objects.filter(pk=user.pk).exists()

    def assert_stays(self, user):
        control = self.sign_up()
        purge_unverified_users()
        self.assertTrue(self.exists(user))
        self.assertFalse(self.exists(control))
        self.assertEqual(self.revoke.call_count, 1)

    def test_unconfirmed_sign_up_goes(self):
        user = self.sign_up()
        purge_unverified_users()
        self.assertFalse(self.exists(user))
        self.assertFalse(SocialToken.objects.exists())
        self.revoke.assert_called_once_with()
        self.clean_up.assert_called_once_with(user.pk)

    def test_recent_stays(self):
        self.assert_stays(self.sign_up(days_old=6))

    def test_confirmed_address_stays(self):
        user = self.sign_up()
        EmailAddress.objects.create(user=user, email=f"other-{user.email}", verified=True)
        self.assert_stays(user)

    def test_no_address_stays(self):
        self.assert_stays(self.sign_up(address=False))

    def test_signed_in_once_stays(self):
        self.assert_stays(self.sign_up(last_login=timezone.now() - timedelta(days=20)))

    def test_with_days_stays(self):
        user = self.sign_up()
        make_activity(user)
        self.assert_stays(user)
        self.assertTrue(SocialToken.objects.filter(account__user=user).exists())

    def test_staff_stays(self):
        self.assert_stays(self.sign_up(is_staff=True))

    def test_superuser_stays(self):
        self.assert_stays(self.sign_up(is_superuser=True))

    def test_premium_stays(self):
        user = self.sign_up()
        UserProfile.objects.update_or_create(user=user, defaults={"is_premium": True})
        self.assert_stays(user)

    def test_another_service_stays(self):
        user = self.sign_up()
        SocialAccount.objects.filter(user=user).update(provider="other")
        self.assert_stays(user)

    def test_confirmed_or_signed_in_after_the_list_was_made_stays(self):
        first, confirmed, signed_in = self.sign_up(days_old=40), self.sign_up(), self.sign_up()

        def meanwhile():
            EmailAddress.objects.filter(user=confirmed).update(verified=True)
            User.objects.filter(pk=signed_in.pk).update(last_login=timezone.now())

        self.revoke.side_effect = meanwhile
        purge_unverified_users()

        self.assertFalse(self.exists(first))
        self.assertTrue(self.exists(confirmed))
        self.assertTrue(self.exists(signed_in))
        self.revoke.assert_called_once_with()

    def test_failed_revoke_still_deletes_and_cleans_up(self):
        users = [self.sign_up(), self.sign_up()]
        self.revoke.side_effect = ConnectionError

        with self.assertLogs("core.account_deletion", "WARNING"):
            purge_unverified_users()

        self.assertFalse(any(self.exists(user) for user in users))
        self.assertEqual(self.revoke.call_count, 2)
        self.assertCountEqual(self.clean_up.call_args_list, [mock.call(user.pk) for user in users])

    def test_busy_or_failing_account_does_not_stop_the_others(self):
        busy, failing, other = self.sign_up(days_old=50), self.sign_up(days_old=40), self.sign_up()
        locked = OperationalError("busy")
        locked.__cause__ = Exception()
        locked.__cause__.sqlstate = "55P03"
        errors = {busy.pk: locked, failing.pk: RuntimeError(failing.email)}

        def delete(user_id):
            if user_id in errors:
                raise errors[user_id]
            return delete_account(user_id)

        with mock.patch("core.account_deletion.delete_account", delete):
            with self.assertLogs("core.tasks", "INFO") as logs:
                purge_unverified_users()

        self.assertTrue(self.exists(busy))
        self.assertTrue(self.exists(failing))
        self.assertFalse(self.exists(other))
        self.assertEqual(
            logs.output[1:],
            [
                f"WARNING:core.tasks:Purge of the Strava sign-up of user {busy.pk} failed: OperationalError",
                f"ERROR:core.tasks:Purge of the Strava sign-up of user {failing.pk} failed: RuntimeError",
                "INFO:core.tasks:Purged 1 of 3 unconfirmed Strava sign-ups",
            ],
        )

    def test_clean_up_that_cannot_be_queued_does_not_stop_the_others(self):
        users = [self.sign_up(), self.sign_up()]
        self.clean_up.side_effect = ConnectionError

        with self.assertLogs("core.tasks", "WARNING"):
            purge_unverified_users()

        self.assertFalse(any(self.exists(user) for user in users))
        self.assertEqual(self.revoke.call_count, 2)

    def test_twenty_a_run_oldest_first(self):
        newest = self.sign_up(days_old=10)
        others = [self.sign_up() for _ in range(20)]

        purge_unverified_users()

        self.assertTrue(self.exists(newest))
        self.assertFalse(any(self.exists(user) for user in others))
        self.assertEqual(self.revoke.call_count, 20)

        purge_unverified_users()

        self.assertFalse(self.exists(newest))
        self.assertEqual(self.revoke.call_count, 21)

    def test_logs_hold_no_names_addresses_or_tokens(self):
        user = self.sign_up()
        secrets = [user.username, user.email, *SocialToken.objects.values_list("token", "token_secret").get()]

        with self.assertLogs(level="DEBUG") as logs:
            purge_unverified_users()

        self.assertFalse(self.exists(user))
        for secret in secrets:
            self.assertNotIn(secret, "\n".join(logs.output))


class DeleteUsersWithoutActivitiesMigrationTests(TestCase):
    def test_deletes_users_without_activities_but_keeps_protected_accounts(self):
        migration = importlib.import_module("core.migrations.0014_delete_users_without_activities")
        active = User.objects.create_user("active")
        make_activity(active)
        User.objects.create_user("spam1")
        User.objects.create_user("spam2")
        User.objects.create_user("admin", is_staff=True, is_superuser=True)
        premium = User.objects.create_user("premium")
        UserProfile.objects.update_or_create(user=premium, defaults={"is_premium": True})

        migration.delete_users_without_activities(django_apps, None)

        self.assertEqual(set(User.objects.values_list("username", flat=True)), {"active", "admin", "premium"})


class SendEmailAsyncRetryTests(TestCase):
    """Permanent rejections must not be retried; transient failures still are."""

    def _run(self, exc):
        from core.tasks import send_email_async

        with mock.patch("core.tasks.EmailMultiAlternatives") as msg_cls:
            msg_cls.return_value.send.side_effect = exc
            return send_email_async.apply(args=("s", "b", "from@example.com", ["to@example.com"]))

    def test_permanent_smtp_rejection_is_not_retried(self):
        with mock.patch("core.tasks.send_email_async.retry") as retry:
            result = self._run(smtplib.SMTPDataError(554, b"5.7.1 to@example.com is rbl blacklisted"))
        retry.assert_not_called()
        self.assertIs(result.get(), False)

    def test_refused_recipient_with_permanent_code_is_not_retried(self):
        exc = smtplib.SMTPRecipientsRefused({"to@example.com": (550, b"5.1.1 mailbox unavailable")})
        with mock.patch("core.tasks.send_email_async.retry") as retry:
            result = self._run(exc)
        retry.assert_not_called()
        self.assertIs(result.get(), False)

    def test_refused_recipient_with_temporary_code_is_retried(self):
        exc = smtplib.SMTPRecipientsRefused({"to@example.com": (450, b"4.2.1 mailbox busy")})
        with mock.patch("core.tasks.send_email_async.retry", side_effect=RuntimeError("retry")) as retry:
            self._run(exc)
        retry.assert_called_once()

    def test_refused_recipients_with_mixed_codes_are_retried(self):
        exc = smtplib.SMTPRecipientsRefused({"a@example.com": (550, b"no"), "b@example.com": (450, b"later")})
        with mock.patch("core.tasks.send_email_async.retry", side_effect=RuntimeError("retry")) as retry:
            self._run(exc)
        retry.assert_called_once()

    def test_transient_smtp_failure_is_retried(self):
        with mock.patch("core.tasks.send_email_async.retry", side_effect=RuntimeError("retry")) as retry:
            self._run(smtplib.SMTPDataError(451, b"try again later"))
        retry.assert_called_once()

    address = "recipient.test@example.invalid"

    def _trace(self, exc, retries=0):
        """Run the task; return the result, the trace records and their text (plain and JSON)."""
        from core.tasks import send_email_async

        with mock.patch("core.tasks.EmailMultiAlternatives") as msg_cls:
            msg_cls.return_value.send.side_effect = exc
            with self.assertLogs("celery.app.trace", "INFO") as logs:
                result = send_email_async.apply(args=("s", "b", "from@example.com", [self.address]), retries=retries)
        formatter = JSONFormatter()
        formatted = [json.loads(formatter.format(record)) for record in logs.records]
        text = "\n".join(logs.output + [f"{line['message']}\n{line['exc_info']}" for line in formatted])
        return result, logs.records, text

    def test_retry_trace_line_is_log_safe(self):
        _, records, text = self._trace(smtplib.SMTPRecipientsRefused({self.address: (450, b"busy")}))
        self.assertTrue(any(r.levelno == logging.INFO and "retry:" in r.getMessage() for r in records))
        self.assertIn("SMTPRecipientsRefused", text)
        self.assertNotIn(self.address, text)

    def test_final_failure_trace_is_log_safe(self):
        result, records, text = self._trace(RuntimeError(f"bad {self.address}"), retries=3)
        self.assertTrue(any(r.levelno == logging.ERROR and r.exc_info for r in records))
        self.assertIn("Traceback", text)
        self.assertNotIn(self.address, text)
        self.assertNotIn(self.address, str(result.result))
        self.assertIsNone(result.result.__cause__)
        self.assertIsNone(result.result.__context__)

    def test_successful_send_trace_is_log_safe(self):
        result, records, text = self._trace(None)
        self.assertIs(result.get(), True)
        self.assertTrue(records)
        self.assertNotIn(self.address, text)


class SignupTurnstileTests(TestCase):
    data = {"email": "user@example.com", "password1": "S3cure-pass-123", "password2": "S3cure-pass-123"}

    def signup(self, **extra):
        return self.client.post("/accounts/signup/", {**self.data, **extra})

    def test_disabled_without_keys(self):
        with mock.patch("core.signup_forms.requests.post") as post, mock.patch("core.tasks.send_email_async.delay"):
            self.signup()
        post.assert_not_called()
        self.assertTrue(User.objects.filter(email="user@example.com").exists())
        self.client.cookies.clear()  # the form, not the way on to the code
        self.assertNotContains(self.client.get("/accounts/signup/"), "cf-turnstile")

    def _enabled(self):
        return self.settings(TURNSTILE_SITE_KEY="site", TURNSTILE_SECRET_KEY="secret")

    def test_widget_rendered_when_enabled(self):
        with self._enabled():
            self.assertContains(self.client.get("/accounts/signup/"), 'data-sitekey="site"')

    def test_missing_token_blocks_signup(self):
        with self._enabled(), mock.patch("core.signup_forms.requests.post") as post:
            self.signup()
        post.assert_not_called()
        self.assertFalse(User.objects.filter(email="user@example.com").exists())

    def test_rejected_token_blocks_signup(self):
        with self._enabled(), mock.patch("core.signup_forms.requests.post") as post:
            post.return_value.json.return_value = {"success": False, "error-codes": ["invalid-input-response"]}
            self.signup(**{"cf-turnstile-response": "bad"})
        self.assertEqual(post.call_args.kwargs["data"]["secret"], "secret")
        self.assertFalse(User.objects.filter(email="user@example.com").exists())

    def test_valid_token_allows_signup(self):
        with (
            self._enabled(),
            mock.patch("core.signup_forms.requests.post") as post,
            mock.patch("core.tasks.send_email_async.delay"),
        ):
            post.return_value.json.return_value = {"success": True}
            self.signup(**{"cf-turnstile-response": "good"})
        self.assertTrue(User.objects.filter(email="user@example.com").exists())

    def test_cloudflare_outage_fails_open(self):
        import requests

        with (
            self._enabled(),
            mock.patch("core.signup_forms.requests.post", side_effect=requests.ConnectionError("down")),
            mock.patch("core.tasks.send_email_async.delay"),
        ):
            self.signup(**{"cf-turnstile-response": "tok"})
        self.assertTrue(User.objects.filter(email="user@example.com").exists())


class SeasonStartFormTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("formuser", "formuser@example.com", "pw")
        cls.profile = UserProfile.objects.create(user=cls.user, profile_confirmed=True)

    def form(self, month, day):
        data = {"username": "formuser", "season_start_month": month, "season_start_day": day}
        return UserProfileForm(data=data, instance=self.profile)

    def test_rejects_dates_that_do_not_exist_every_year(self):
        for month, day in ((2, 29), (2, 30), (4, 31), (6, 31), (9, 31), (11, 31), (13, 1), (1, 0)):
            with self.subTest(month=month, day=day):
                form = self.form(month, day)
                self.assertFalse(form.is_valid())
                self.assertIn("season_start_day", form.errors)

    def test_accepts_dates_that_exist_every_year(self):
        for month, day in ((2, 28), (4, 30), (7, 1), (7, 31)):
            with self.subTest(month=month, day=day):
                form = self.form(month, day)
                form.is_valid()
                self.assertNotIn("season_start_day", form.errors)
                self.assertNotIn("season_start_month", form.errors)

    def test_missing_fields_do_not_raise(self):
        form = UserProfileForm(data={"username": "formuser"}, instance=self.profile)
        self.assertFalse(form.is_valid())
        self.assertIn("season_start_month", form.errors)
