import re
import time
from datetime import timedelta
from functools import partial
from html import unescape
from itertools import count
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
from stravalib.exc import Fault, ObjectNotFound

from activities import first_import, strava_link, strava_quota, sync_status
from activities.models import StravaSyncSettings
from activities.tasks import (
    drain_strava_sync_task,
    handle_strava_deauthorization_task,
    parse_strava_activities_task,
    run_scheduled_strava_sync,
    sync_strava_activity_task,
)
from activities.tests.test_strava_link import ANOTHER, ATHLETE, READ, FakedStrava
from core.models import UserProfile
from core.ratelimit import hit
from core.tests_sign_up_code import PAGE, code_in

DELAY = "activities.first_import.sync_user_activities_task.delay"
SECRET_TEXT = "amqp://user:s3cret@broker"


def ski(strava_id):
    return SimpleNamespace(id=strava_id, type="AlpineSki")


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

    def send(self, provider="strava", link=1):
        with self.captureOnCommitCallbacks(execute=True):
            social_account_added.send(sender=User, request=self.request, sociallogin=self.login(provider, link))

    def state(self):
        return sync_status.get(self.user.id)["state"]

    def test_connecting_strava_queues_the_full_import(self):
        with mock.patch(DELAY) as delay:
            self.send()
        delay.assert_called_once_with(self.user.id, all=True, update=False)
        self.assertEqual(self.state(), "queued")
        self.assertTrue(UserProfile.objects.filter(user=self.user).exists())

    def test_a_signup_alone_queues_nothing(self):
        """The import comes with the confirmed address (core/tests_sign_up_code.py)."""
        with mock.patch(DELAY) as delay, self.captureOnCommitCallbacks(execute=True):
            user_signed_up.send(sender=User, request=self.request, user=self.user)
            user_signed_up.send(sender=User, request=self.request, user=self.user, sociallogin=self.login())
        delay.assert_not_called()
        self.assertEqual(self.state(), "idle")

    def test_other_providers_queue_nothing(self):
        with mock.patch(DELAY) as delay:
            self.send(provider="google")
        delay.assert_not_called()

    def test_a_duplicate_signal_queues_once(self):
        with mock.patch(DELAY) as delay:
            self.send()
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
        sync_status.start(self.user.id, sync_status.IDLE)  # nothing is running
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
                self.send(link=link)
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
        patcher = mock.patch("core.account_adapter.queue_first_import", self.queue)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.delay = self.patch(DELAY)
        self.mail = self.patch("core.tasks.send_email_async.delay")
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

    def test_a_refused_connect_leaves_a_running_import_its_progress(self):
        self.client.force_login(self.user)
        for _ in range(5):
            self.connect()
            self.disconnect()
        for state in sync_status.ACTIVE_STATES:
            with self.subTest(state):
                sync_status.start(self.user.id, state)
                before = sync_status.get(self.user.id)
                with self.assertLogs("activities.first_import", "WARNING"):
                    self.assertEqual(self.connect(), state)
                self.assertEqual(sync_status.get(self.user.id), before)
                with mock.patch("requests.Session.request", return_value=self.reply({})):
                    strava_link.disconnect(self.user)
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
        self.delay.assert_not_called()
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse(PAGE), {"code": code_in(self.mail)})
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
        drain.assert_called_once_with(self.user.id, [1], False, track=sync_status.get(self.user.id)["run"])
        self.assertEqual(sync_status.get(self.user.id)["state"], "importing")

    def test_a_deferred_sweep_leaves_no_waiting_state_behind(self):
        with mock.patch("activities.tasks.strava_quota.worker_defer_seconds", return_value=60):
            with mock.patch.object(parse_strava_activities_task, "retry") as retry:
                parse_strava_activities_task.apply(args=(self.user.id,), kwargs={"scheduled": True})
        self.assertTrue(retry.call_args.kwargs["kwargs"]["scheduled"])
        self.assertEqual(sync_status.get(self.user.id)["state"], "idle")


class OneFullImportTests(TestCase):
    """Import chains run side by side. The queue is a list, run in order; every request to Strava is faked."""

    def setUp(self):
        cache.clear()
        strava_quota.flush_pending()
        cache.clear()
        self.user = User.objects.create_user(username="skier", email="s@example.com", password="x")
        UserProfile.objects.get_or_create(user=self.user)
        SocialAccount.objects.create(user=self.user, provider="strava", uid="123")
        self.queue = []
        self.stored = set()
        self.fetched = []  # one per Strava call for a day
        self.days = list(range(1, 41))  # what Strava lists
        self.gone = set()  # ids the linked account can't read
        clock = self.patch("activities.tasks.time", create=True)
        clock.time.side_effect = count(1000).__next__
        self.patch("activities.tasks.load_activities", side_effect=lambda user, after: [ski(i) for i in self.days])
        self.patch("activities.tasks.load_activity", side_effect=self.load)
        self.patch("activities.tasks.load_activity_streams", return_value={})
        self.patch("activities.tasks.sync_strava_activity", side_effect=lambda u, pk, **kw: self.stored.add(pk))
        self.patch("activities.tasks.find_strava_import", side_effect=lambda u, pk: pk if pk in self.stored else None)
        self.patch(
            "activities.tasks.find_strava_imports",
            side_effect=lambda u, ids: {str(pk): False for pk in ids if pk in self.stored},
        )
        for task, name in ((drain_strava_sync_task, "drain"), (sync_strava_activity_task, "day")):
            self.patch_object(task, "delay", side_effect=partial(self.put, task, name))
        self.patch_object(
            drain_strava_sync_task,
            "apply_async",
            side_effect=lambda args, countdown, kwargs=None: self.put(
                drain_strava_sync_task, "drain", *args, **(kwargs or {})
            ),
        )

    def patch(self, target, **kwargs):
        patcher = mock.patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def patch_object(self, target, name, **kwargs):
        patcher = mock.patch.object(target, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def put(self, task, name, *args, **kwargs):
        self.queue.append((name, task, args, kwargs))

    def load(self, user, activity_id):
        self.fetched.append(activity_id)
        if activity_id in self.gone:
            raise ObjectNotFound("gone", response=SimpleNamespace(status_code=404))
        return ski(activity_id)

    def listing(self, all=True, **kwargs):
        parse_strava_activities_task(self.user.id, all=all, **kwargs)

    def step(self, check=lambda: None):
        name, task, args, kwargs = self.queue.pop(0)
        task.apply(args=args, kwargs=kwargs).get()  # as a worker runs it
        check()
        return name, args, kwargs

    def run_queue(self, check=lambda: None):
        ran = []
        while self.queue:
            ran.append(self.step(check))
        return ran

    def status(self):
        entry = sync_status.get(self.user.id)
        return entry["state"], entry["total"], entry["ok"], entry["failed"]

    def done_only_when_all_are_in(self):
        if sync_status.get(self.user.id)["state"] == "done":
            self.assertEqual(sorted(self.stored), self.days)

    def test_the_second_full_import_wins(self):
        self.listing()
        for _ in range(20):
            self.step()
        first = self.queue[-1][3].get("track")  # the number the chain carries
        with self.assertNoLogs("activities.tasks", "WARNING"):
            self.listing()
        total = 40 - len(self.stored)
        ran = self.run_queue(self.done_only_when_all_are_in)

        self.assertEqual(self.status(), ("done", total, total, 0))
        self.assertEqual(sorted(self.fetched), self.days)
        # A day the first one had queued already may still run; it queues no other
        self.assertLessEqual(sum(name == "day" and kwargs.get("track") == first for name, _, kwargs in ran), 1)

    def test_two_imports_started_together_fetch_each_day_once(self):
        self.listing()
        self.listing()
        self.run_queue(self.done_only_when_all_are_in)

        self.assertEqual(self.status(), ("done", 40, 40, 0))
        self.assertEqual(sorted(self.fetched), self.days)

    def test_a_listing_overtaken_while_it_lists_queues_nothing(self):
        seen = []

        def overtaken(user, after):
            if not seen:
                seen.append(None)
                self.listing()
                seen.append((sync_status.get(self.user.id), list(self.queue)))
            return [ski(i) for i in self.days]

        synced = UserProfile.objects.filter(user=self.user).values_list("last_strava_sync", flat=True)
        with mock.patch("activities.tasks.load_activities", side_effect=overtaken):
            with self.assertLogs("activities.tasks", "INFO"):
                self.listing()

        entry, queue = seen[1]
        self.assertEqual(sync_status.get(self.user.id), entry)
        self.assertEqual(self.queue, queue)
        self.assertEqual(len(queue), 1)
        self.assertIsNotNone(synced.get())

    def test_a_full_listing_that_fails_leaves_the_running_import_alone(self):
        class Killed(BaseException):
            """Nothing handles it, as when the worker is killed."""

        for error, card in (
            (ConnectionError("timed out"), ("failed", "strava_error")),
            (Fault("500", response=SimpleNamespace(status_code=500)), ("failed", "strava_error")),
            (Killed(), ("listing", None)),  # reads as idle once stale
        ):
            with self.subTest(error=type(error).__name__):
                cache.clear()
                self.queue.clear()
                self.stored.clear()
                self.fetched.clear()
                self.listing()
                while len(self.stored) < 10:
                    self.step()

                def part_way(user, after):
                    def days():
                        yield from (ski(i) for i in self.days[:10])
                        for _ in range(4):
                            self.step()  # the first import runs on while the second lists
                        raise error

                    return days()

                with mock.patch("activities.tasks.load_activities", side_effect=part_way):
                    with self.assertRaises(type(error)):
                        self.listing()
                self.run_queue()

                self.assertEqual(sorted(self.fetched), self.days)
                self.assertEqual(sorted(self.stored), self.days)
                entry = sync_status.get(self.user.id)
                self.assertEqual((entry["state"], entry["reason"]), card)

    def test_a_listing_whose_imports_cannot_be_queued_stops_nothing(self):
        self.listing()
        with mock.patch.object(drain_strava_sync_task, "delay", side_effect=ConnectionError):
            with self.assertRaises(ConnectionError):
                self.listing()
        self.run_queue()

        self.assertEqual(sorted(self.stored), self.days)

    def test_a_full_listing_with_nothing_to_queue_stops_the_older_import(self):
        self.listing()
        self.step()
        self.days = []
        self.listing()
        self.run_queue()

        self.assertEqual(self.fetched, [1])

    def test_days_of_another_strava_account_do_not_count_as_failed(self):
        self.listing()
        self.step()  # a day of the old account is queued
        self.gone = set(self.days)
        sync_status.start(self.user.id, sync_status.QUEUED)  # connected again
        self.days = [101, 102, 103]
        self.listing()
        self.run_queue()

        self.assertEqual(self.status(), ("done", 3, 3, 0))
        self.assertEqual(self.fetched, [1, 101, 102, 103])

    def test_sync_now_does_not_stop_a_full_import(self):
        self.listing()
        for _ in range(10):
            self.step()
        sync_status.start(self.user.id, sync_status.QUEUED)
        with mock.patch("activities.tasks.load_activities", return_value=[ski(40)]):
            self.listing(all=False)
        self.run_queue()

        self.assertEqual(sorted(self.stored), self.days)
        self.assertEqual(sorted(set(self.fetched)), self.days)
        self.assertEqual(self.status(), ("done", 1, 1, 0))

    def test_a_scheduled_sweep_neither_stops_nor_takes_over(self):
        self.listing()
        before = sync_status.get(self.user.id)
        with mock.patch("activities.tasks.load_activities", return_value=[ski(40)]):
            self.listing(all=False, scheduled=True)
        self.assertEqual(sync_status.get(self.user.id), before)
        self.run_queue()

        self.assertEqual(self.status(), ("done", 40, 40, 0))

    def test_the_import_goes_on_without_its_entry(self):
        self.listing()
        for _ in range(10):
            self.step()
        cache.delete(sync_status.key(self.user.id))
        self.run_queue()

        self.assertEqual(sorted(self.fetched), self.days)
        self.assertEqual(sorted(self.stored), self.days)

    def test_a_chain_from_before_the_numbers_is_finished_and_counted(self):
        sync_status.listed(self.user.id, 3, {})
        drain_strava_sync_task(self.user.id, [1, 2, 3])
        self.run_queue()

        self.assertEqual(self.status(), ("done", 3, 3, 0))
