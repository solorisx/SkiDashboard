import re
import time
from datetime import timedelta
from html import unescape
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from allauth.account.models import EmailAddress
from allauth.account.signals import user_signed_up
from allauth.socialaccount.models import SocialAccount, SocialApp
from allauth.socialaccount.signals import social_account_added
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from activities import first_import, strava_link, sync_status
from activities.models import StravaSyncSettings
from activities.tasks import (
    drain_strava_sync_task,
    handle_strava_deauthorization_task,
    parse_strava_activities_task,
    run_scheduled_strava_sync,
)
from activities.tests.test_strava_link import ANOTHER, ATHLETE, READ, FakedStrava
from core.models import UserProfile
from core.ratelimit import hit

DELAY = "activities.first_import.sync_user_activities_task.delay"
SECRET_TEXT = "amqp://user:s3cret@broker"


class FirstImportTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="skier", email="s@example.com", password="x")
        self.request = RequestFactory().get("/")
        # Read by the receiver that notes what Strava granted
        self.request.user = self.user
        self.request.session = {}

    def login(self, provider="strava", link=1):
        account = SimpleNamespace(pk=link, provider=provider, user=self.user)
        return SimpleNamespace(account=account, user=self.user)

    def send(self, signal=social_account_added, provider="strava", link=1):
        kwargs = {"request": self.request, "sociallogin": self.login(provider, link)}
        if signal is user_signed_up:
            kwargs["user"] = self.user
        with self.captureOnCommitCallbacks(execute=True):
            signal.send(sender=User, **kwargs)

    def state(self):
        return sync_status.get(self.user.id)["state"]

    def test_connecting_strava_queues_the_full_import(self):
        with mock.patch(DELAY) as delay:
            self.send()
        delay.assert_called_once_with(self.user.id, all=True, update=False)
        self.assertEqual(self.state(), "queued")
        self.assertTrue(UserProfile.objects.filter(user=self.user).exists())

    def test_strava_signup_queues_the_full_import(self):
        with mock.patch(DELAY) as delay:
            self.send(user_signed_up)
        delay.assert_called_once_with(self.user.id, all=True, update=False)

    def test_email_signup_queues_nothing(self):
        with mock.patch(DELAY) as delay, self.captureOnCommitCallbacks(execute=True):
            user_signed_up.send(sender=User, request=self.request, user=self.user)
        delay.assert_not_called()
        self.assertEqual(self.state(), "idle")

    def test_other_providers_queue_nothing(self):
        with mock.patch(DELAY) as delay:
            self.send(provider="google")
            self.send(user_signed_up, provider="google")
        delay.assert_not_called()

    def test_a_duplicate_signal_queues_once(self):
        with mock.patch(DELAY) as delay:
            self.send(user_signed_up)
            self.send()
        delay.assert_called_once()

    def test_queued_only_after_commit(self):
        with mock.patch(DELAY) as delay:
            with self.captureOnCommitCallbacks() as callbacks:
                social_account_added.send(sender=User, request=self.request, sociallogin=self.login())
            delay.assert_not_called()
            self.assertEqual(self.state(), "queued")
        self.assertEqual(len(callbacks), 1)

    def test_broker_error_is_recorded_without_its_text_and_can_be_retried(self):
        with (
            mock.patch(DELAY, side_effect=ConnectionError(SECRET_TEXT)),
            self.assertLogs("activities.first_import", "ERROR") as logs,
        ):
            self.send()
        self.assertNotIn("s3cret", "\n".join(logs.output))
        self.assertIn("ConnectionError", logs.output[0])
        status = sync_status.get(self.user.id)
        self.assertEqual((status["state"], status["reason"]), ("failed", "strava_error"))
        with mock.patch(DELAY) as delay:
            self.send()
        delay.assert_called_once()

    def test_no_error_reaches_the_signup_flow(self):
        with (
            mock.patch("activities.first_import.hit", side_effect=RuntimeError(SECRET_TEXT)),
            mock.patch(DELAY) as delay,
            self.assertLogs("activities.first_import", "ERROR") as logs,
        ):
            self.send()
        delay.assert_not_called()
        self.assertNotIn("s3cret", "\n".join(logs.output))

    def assert_refused(self, delay, link):
        """A new link whose import the daily limit holds back."""
        queued = delay.call_count
        with self.assertLogs("activities.first_import", "WARNING") as logs:
            self.send(link=link)
        self.assertEqual(delay.call_count, queued)
        status = sync_status.get(self.user.id)
        self.assertEqual((status["state"], status["reason"]), ("failed", None))
        self.assertEqual(
            logs.output,
            ["WARNING:activities.first_import:A first Strava import was not queued: the daily limit is reached"],
        )

    def test_five_imports_a_day_and_not_a_sixth(self):
        with mock.patch(DELAY) as delay:
            for link in range(1, 6):
                self.send(link=link)
                self.assertEqual((delay.call_count, self.state()), (link, "queued"))
            self.assert_refused(delay, 6)

    def test_the_limit_is_per_user(self):
        other = User.objects.create_user(username="other", email="o@example.com", password="x")
        with mock.patch(DELAY) as delay:
            for link in range(1, 6):
                self.send(link=link)
            self.assert_refused(delay, 6)
            self.user = self.request.user = other
            self.send(link=7)
        self.assertEqual(delay.call_args, mock.call(other.id, all=True, update=False))
        self.assertEqual(self.state(), "queued")

    def test_the_limit_ends_after_a_day(self):
        # Early in a window, and ahead of now, so that the cache keeps what is written
        start = (int(time.time()) // 86400 + 2) * 86400 + 100
        with mock.patch(DELAY) as delay, mock.patch("core.ratelimit.time") as clock:
            clock.time.return_value = start
            for link in range(1, 6):
                self.send(link=link)
            clock.time.return_value = start + 3600
            self.assert_refused(delay, 6)
            clock.time.return_value = start + 86400
            self.send(link=7)
        self.assertEqual((delay.call_count, self.state()), (6, "queued"))

    def test_a_broker_error_does_not_count_towards_the_limit(self):
        with mock.patch(DELAY, side_effect=ConnectionError), self.assertLogs("activities.first_import", "ERROR"):
            for _ in range(6):
                self.send()
        with mock.patch(DELAY) as delay:
            for link in range(1, 6):
                self.send(link=link)
            self.assertEqual(delay.call_count, 5)
            self.assert_refused(delay, 6)

    def test_a_duplicate_signal_does_not_count_towards_the_limit(self):
        with mock.patch(DELAY) as delay:
            for link in range(1, 6):
                self.send(user_signed_up, link=link)
                self.send(link=link)
            self.assertEqual(delay.call_count, 5)
            self.assert_refused(delay, 6)

    def test_sync_now_is_throttled_right_after(self):
        with mock.patch(DELAY):
            self.send()
        self.assertFalse(hit("strava_sync", self.user).allowed)


class ConnectLinkTests(TestCase):
    def test_connect_link_returns_to_the_dashboard(self):
        SocialApp.objects.create(provider="strava", name="Strava", client_id="id", secret="secret")
        self.client.force_login(User.objects.create_user(username="skier", password="x"))
        response = self.client.get(reverse("strava-connection"))
        link = re.search(r'href="([^"]*process=connect[^"]*)"', response.content.decode()).group(1)
        self.assertEqual(parse_qs(urlsplit(unescape(link)).query)["next"], [reverse("home")])


@override_settings(NEW_CLIENT_ENABLED=True, HISTORY_IMPORT_DAILY_ALLOWANCE=None)
class ConnectAgainTests(FakedStrava, TestCase):
    """Links made and removed through the real views; every request to Strava is faked."""

    def setUp(self):
        super().setUp()
        # The receivers' own function behind the mock, so that only the task is faked
        self.queue.side_effect = first_import.queue_first_import
        self.delay = self.patch(DELAY)
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True, primary=True)

    def connect(self, athlete=ATHLETE):
        """To Strava and back. Returns the import's state."""
        with self.captureOnCommitCallbacks(execute=True):
            self.back(READ, athlete=athlete)
        self.assertTrue(SocialAccount.objects.filter(user=self.user, uid=str(athlete)).exists())
        return sync_status.get(self.user.id)["state"]

    def disconnect(self):
        with mock.patch("requests.Session.request", return_value=self.reply({})):
            self.assertTrue(strava_link.disconnect(self.user))
        # What the import was at is over, so that "queued" afterwards is new
        sync_status.start(self.user.id, sync_status.IDLE)

    def deauthorized(self):
        """Strava says that the access was revoked there."""
        with mock.patch("requests.Session.request", return_value=self.reply({"message": "Unauthorized"}, 401)):
            handle_strava_deauthorization_task(self.user.id, ATHLETE)
        self.assertFalse(SocialAccount.objects.filter(user=self.user).exists())
        sync_status.start(self.user.id, sync_status.IDLE)

    def assert_full_imports(self, count):
        self.assertEqual(self.delay.call_args_list, [mock.call(self.user.id, all=True, update=False)] * count)

    def test_connecting_again_after_disconnecting(self):
        for athlete in (ATHLETE, ANOTHER):
            with self.subTest(another_strava_account=athlete != ATHLETE):
                cache.clear()
                self.delay.reset_mock()
                self.client.force_login(self.user)
                self.assertEqual(self.connect(), "queued")
                self.disconnect()
                self.assertEqual(self.connect(athlete), "queued")
                self.assert_full_imports(2)
                self.disconnect()

    def test_connecting_again_after_revoking_at_strava(self):
        self.client.force_login(self.user)
        self.connect()
        self.deauthorized()
        self.assertEqual(self.connect(), "queued")
        self.assert_full_imports(2)

    def test_connecting_over_and_over_stops_at_five(self):
        self.client.force_login(self.user)
        for _ in range(5):
            self.assertEqual(self.connect(), "queued")
            self.disconnect()
        with self.assertLogs("activities.first_import", "WARNING"):
            self.assertEqual(self.connect(), "failed")
        self.assert_full_imports(5)

    def test_signing_in_with_a_linked_account_queues_nothing(self):
        self.client.force_login(self.user)
        self.connect()
        cache.clear()  # no key is left to hold anything back
        for process in ("login", "connect"):
            with self.subTest(process=process), self.captureOnCommitCallbacks(execute=True):
                self.client.force_login(self.user)
                self.back(READ, process=process)
        self.assert_full_imports(1)

    def test_a_sign_up_queues_once_for_its_link(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.back(READ, process="login", athlete=ANOTHER)
            response = self.client.post(reverse("socialaccount_signup"), {"email": "new@example.test"})
        self.assertEqual(response.status_code, 302)
        account = SocialAccount.objects.get(uid=str(ANOTHER))
        self.queue.assert_called_once_with(account.user, account.pk)
        self.delay.assert_called_once_with(account.user_id, all=True, update=False)
        # Allauth's other signal for the same link
        login = SimpleNamespace(account=account, user=account.user)
        request = RequestFactory().get("/")
        request.user, request.session = account.user, {}
        with self.captureOnCommitCallbacks(execute=True):
            social_account_added.send(sender=User, request=request, sociallogin=login)
        self.delay.assert_called_once()


class ScheduledSweepDuringImportTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="skier", email="s@example.com", password="x")
        UserProfile.objects.get_or_create(user=self.user)
        SocialAccount.objects.create(user=self.user, provider="strava", uid="123")

    def running_import(self, state):
        sync_status.start(self.user.id, state)
        entry = sync_status.get(self.user.id)
        entry.update(total=50, ok=7)
        cache.set(sync_status.key(self.user.id), entry)
        return dict(entry)

    def sweep(self, activities=(), **load_kwargs):
        load_kwargs.setdefault("return_value", list(activities))
        with (
            mock.patch("activities.tasks.load_activities", **load_kwargs),
            mock.patch("activities.tasks.drain_strava_sync_task.delay") as drain,
        ):
            parse_strava_activities_task(self.user.id, scheduled=True)
        return drain

    def test_the_sweep_marks_its_syncs_as_scheduled(self):
        StravaSyncSettings.objects.create(enable_scheduled_sync=True, last_run_at=timezone.now() - timedelta(days=1))
        with mock.patch("activities.tasks.sync_user_activities_task.apply_async") as queue:
            run_scheduled_strava_sync()
        queue.assert_called_once_with(args=(self.user.id,), kwargs={"scheduled": True}, countdown=0)

    def test_visible_progress_is_not_replaced(self):
        for state in ("queued", "listing", "importing", "waiting"):
            for activities in ([], [SimpleNamespace(id=1, type="AlpineSki")]):
                with self.subTest(state=state, new=len(activities)):
                    before = self.running_import(state)
                    drain = self.sweep(activities)
                    self.assertEqual(sync_status.get(self.user.id), before)
                    if activities:
                        drain.assert_called_once_with(self.user.id, [1], False, track=False)

    def test_a_failing_sweep_leaves_the_progress_alone(self):
        before = self.running_import("importing")
        with self.assertRaises(RuntimeError):
            self.sweep(side_effect=RuntimeError("x"))
        self.assertEqual(sync_status.get(self.user.id), before)

    def test_an_untracked_drain_does_not_count_into_the_progress(self):
        before = self.running_import("importing")
        with (
            mock.patch("activities.tasks.is_ignored", side_effect=lambda user, provider, pk: pk == 1),
            mock.patch("activities.tasks.sync_strava_activity_task.delay") as delay,
            mock.patch("activities.tasks.drain_strava_sync_task.apply_async") as next_drain,
        ):
            drain_strava_sync_task(self.user.id, [1, 2, 3], track=False)
        delay.assert_called_once_with(self.user.id, 2, False, track=False)
        self.assertEqual(next_drain.call_args.kwargs["kwargs"], {"track": False})
        self.assertEqual(sync_status.get(self.user.id), before)

    def test_without_a_running_import_the_sweep_reports_its_progress(self):
        drain = self.sweep([SimpleNamespace(id=1, type="AlpineSki")])
        drain.assert_called_once_with(self.user.id, [1], False)
        self.assertEqual(sync_status.get(self.user.id)["state"], "importing")

    def test_a_deferred_sweep_leaves_no_waiting_state_behind(self):
        with mock.patch("activities.tasks.strava_quota.worker_defer_seconds", return_value=60):
            with mock.patch.object(parse_strava_activities_task, "retry") as retry:
                parse_strava_activities_task.apply(args=(self.user.id,), kwargs={"scheduled": True})
        self.assertTrue(retry.call_args.kwargs["kwargs"]["scheduled"])
        self.assertEqual(sync_status.get(self.user.id)["state"], "idle")
