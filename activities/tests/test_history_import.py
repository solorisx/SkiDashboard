"""The history import with a daily allowance (``activities/history_import.py``)."""

import os
from datetime import datetime, timedelta, timezone as dt_timezone
from types import SimpleNamespace
from unittest import mock

import requests
from allauth.socialaccount.models import SocialAccount
from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError, OperationalError
from django.test import TestCase, override_settings
from django.urls import reverse
from stravalib.exc import AccessUnauthorized, Fault, ObjectNotFound

from activities import history_import, strava_quota, tasks
from activities.models import Activity, ActivitySource, IgnoredSource
from activities.tests import test_import_side_effects as side_effects
from activities.tests.helpers import make_activity
from core.models import UserProfile
from core.settings import _positive_int_setting
from core.tasks import clean_up_deleted_user

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=dt_timezone.utc)
STAGGER = 60


def fault(status_code):
    return Fault("secret-text", response=SimpleNamespace(status_code=status_code))


class Killed(BaseException):
    """A worker that dies: nothing gets to handle it."""


@override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=100, STRAVA_FANOUT_STAGGER_SECONDS=STAGGER)
class HistoryBase(TestCase):
    def setUp(self):
        strava_quota.flush_pending()
        cache.clear()
        self.now = NOW
        self.history = {}  # user id -> {strava id: start}
        self.queue = []  # (token, countdown) of the queued steps
        self.imports = []  # (user id, strava id) of the imports that reached the parser
        self.listings = []  # (user id, before)
        self.tokens = {}  # user id -> exception of the token
        self.list_errors = {}  # user id -> exception of the listing
        self.import_errors = {}  # strava id -> exceptions, one per attempt
        self.on_import = None
        self.on_list = None

        self.patch("django.utils.timezone.now", lambda: self.now)
        self.patch("activities.history_import.load_activities", self.fake_listing)
        self.patch("activities.history_import.get_access_token", self.fake_token)
        self.patch("activities.tasks.load_activity", self.fake_detail)
        self.patch("activities.tasks.load_activity_streams", lambda user, pk: {})
        self.patch("activities.tasks.sync_strava_activity", self.fake_import)
        self.patch(
            "activities.tasks.history_import_step_task.apply_async",
            lambda args, countdown=0: self.queue.append((args[0], countdown)),
        )

    def patch(self, target, new):
        patcher = mock.patch(target, new)
        patcher.start()
        self.addCleanup(patcher.stop)

    # --- the fake Strava ---

    def fake_token(self, user):
        if user.id in self.tokens:
            raise self.tokens[user.id]
        return "token"

    def fake_listing(self, user, before=None, after=None):
        self.listings.append((user.id, before))
        if self.on_list:
            self.on_list(user)
        if user.id in self.list_errors:
            raise self.list_errors[user.id]
        items = sorted(self.history.get(user.id, {}).items(), key=lambda item: item[1], reverse=True)
        return iter(SimpleNamespace(id=pk, type="AlpineSki", start_date=start) for pk, start in items if start < before)

    def fake_detail(self, user, activity_id):
        errors = self.import_errors.get(activity_id)
        if errors:
            raise errors.pop(0)
        return SimpleNamespace(type="AlpineSki")

    def fake_import(self, user, activity_id, **kwargs):
        if self.on_import:
            self.on_import(user, activity_id)
        self.imports.append((user.id, activity_id))
        self.import_kwargs = kwargs
        make_activity(user, self.history.get(user.id, {}).get(activity_id, NOW), activity_id)

    # --- helpers ---

    def add_user(self, name, days_ago=(), first_id=1):
        user = User.objects.create_user(username=name, email=f"{name}@example.com", password="x")
        UserProfile.objects.update_or_create(user=user, defaults={"last_strava_sync": NOW})
        SocialAccount.objects.create(user=user, provider="strava", uid=name)
        self.history[user.id] = {first_id + i: NOW - timedelta(days=d) for i, d in enumerate(days_ago)}
        return user

    def step(self):
        token, _ = self.queue.pop(0)
        tasks.history_import_step_task(token)

    def run_chain(self, limit=200):
        """A tick, then every queued step. Returns the countdowns of the steps queued by steps."""
        history_import.kick()
        countdowns = []
        for _ in range(limit):
            if not self.queue:
                return countdowns
            self.step()
            self.assertLessEqual(len(self.queue), 1)
            countdowns.extend(countdown for _, countdown in self.queue)
        self.fail("the chain does not end")

    def steps_until_imports(self, count):
        history_import.kick()
        while len(self.imports) < count and self.queue:
            self.step()

    def state(self, user):
        return cache.get(history_import.user_key(user.id))

    def day(self):
        return cache.get(history_import.GLOBAL_KEY) or {}

    def ids(self, user=None):
        return [pk for owner, pk in self.imports if user is None or owner == user.id]


class SwitchedOffTests(HistoryBase):
    @override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=None)
    def test_no_chain_starts_and_no_state_is_written(self):
        user = self.add_user("a", days_ago=[400])
        history_import.kick()
        self.assertEqual(self.queue, [])
        self.assertIsNone(self.state(user))
        self.assertIsNone(history_import.status(user.id))

    def test_a_queued_step_stops_the_chain(self):
        self.add_user("a", days_ago=[400])
        history_import.kick()
        with override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=None):
            with self.assertNoLogs("activities.history_import", "ERROR"):
                self.step()
        self.assertEqual((self.queue, self.imports, self.listings), ([], [], []))
        self.assertIsNone(cache.get(history_import.LEASE_KEY))

    @override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=None)
    def test_a_full_listing_keeps_the_365_days(self):
        user = self.add_user("a")
        with (
            mock.patch("activities.tasks.load_activities", return_value=[]) as listing,
            mock.patch("activities.tasks.drain_strava_sync_task.delay"),
        ):
            tasks.parse_strava_activities_task(user.id, all=True)
        after = listing.call_args.kwargs["after"]
        self.assertAlmostEqual((datetime.now() - after).days, 365, delta=1)
        self.assertEqual(self.queue, [])
        self.assertIsNone(self.state(user))

    def test_the_setting_takes_a_positive_number_only(self):
        name = "HISTORY_IMPORT_DAILY_ALLOWANCE"
        for raw, value in (("", None), ("  ", None), ("100", 100)):
            with mock.patch.dict(os.environ, {name: raw}):
                self.assertEqual(_positive_int_setting(name, None), value)
        for raw in ("0", "-1", "many", "1.5"):
            with mock.patch.dict(os.environ, {name: raw}), self.assertRaises(ImproperlyConfigured):
                _positive_int_setting(name, None)


class ImportTests(HistoryBase):
    def test_old_days_of_an_existing_user_arrive_newest_first(self):
        user = self.add_user("a", days_ago=[900, 100, 400, 700])
        self.run_chain()
        self.assertEqual(self.ids(), [2, 3, 4, 1])
        self.assertTrue(self.state(user)["done"])
        self.assertEqual(self.day()["count"], 4)

    def test_the_first_listing_starts_where_a_normal_sync_does(self):
        self.add_user("a")
        self.run_chain()
        self.assertEqual(self.listings[0][1], NOW - timedelta(days=3))

    def test_a_user_who_never_synced_starts_from_now(self):
        user = self.add_user("a", days_ago=[1, 80])
        UserProfile.objects.filter(user=user).update(last_strava_sync=None)
        self.run_chain()
        self.assertEqual(self.listings[0][1], NOW)
        self.assertEqual(self.ids(), [1, 2])

    def test_pages_overlap_by_a_second_and_end(self):
        user = self.add_user("a", days_ago=[100, 200, 200, 300, 400])
        with mock.patch.object(history_import, "PAGE_SIZE", 3):  # the first page ends between the two of day 200
            self.run_chain()
        self.assertEqual(sorted(self.ids()), [1, 2, 3, 4, 5])
        self.assertTrue(self.state(user)["done"])

    def test_a_day_that_started_in_the_same_second_as_the_last_of_a_page_is_not_missed(self):
        self.add_user("a", days_ago=[100, 150, 200, 200, 300])
        with mock.patch.object(history_import, "PAGE_SIZE", 3):
            self.run_chain()
        self.assertEqual(sorted(self.ids()), [1, 2, 3, 4, 5])

    def test_imported_and_deleted_days_are_dropped_uncounted(self):
        user = self.add_user("a", days_ago=[100, 200, 300])
        make_activity(user, self.history[user.id][1], 1)
        IgnoredSource.objects.create(user=user, provider=ActivitySource.Provider.STRAVA, external_id="2")
        self.run_chain()
        self.assertEqual(self.ids(), [3])
        self.assertEqual(self.day()["count"], 1)

    def test_other_sport_types_are_not_imported(self):
        self.add_user("a")
        run = SimpleNamespace(id=9, type="Run", start_date=NOW - timedelta(days=100))
        pages = [[run], []]
        with mock.patch("activities.history_import.load_activities", lambda user, before: iter(pages.pop(0))):
            self.run_chain()
        self.assertEqual(self.imports, [])
        self.assertEqual(pages, [])

    def test_history_import_is_quiet(self):
        self.add_user("a", days_ago=[400])
        self.run_chain()
        self.assertIs(self.import_kwargs["write_back"], False)
        self.assertIs(self.import_kwargs["notify"], False)

    def test_another_import_passes_nothing_new_to_the_parser(self):
        user = self.add_user("a")
        tasks.sync_strava_activity_task(user.id, 5)
        self.assertEqual(sorted(self.import_kwargs), ["force", "prefetched", "update"])
        self.assertEqual(self.day(), {})


class AllowanceTests(HistoryBase):
    @override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=3)
    def test_three_days_two_users_in_turn(self):
        a = self.add_user("a", days_ago=[100, 200, 300, 400])
        b = self.add_user("b", days_ago=[100, 200, 300, 400], first_id=11)

        self.run_chain()
        self.assertEqual(self.ids(), [1, 11, 2])
        self.assertIsNone(cache.get(history_import.LEASE_KEY))
        self.run_chain()  # a later tick of the same day
        self.assertEqual(len(self.imports), 3)

        self.now = NOW.replace(hour=0, minute=1) + timedelta(days=1)
        self.run_chain()
        self.assertEqual(len(self.imports), 6)
        self.now += timedelta(days=1)
        self.run_chain()

        self.assertEqual(self.ids(a), [1, 2, 3, 4])
        self.assertEqual(self.ids(b), [11, 12, 13, 14])
        self.assertTrue(self.state(a)["done"] and self.state(b)["done"])

    def test_a_429_across_midnight_leaves_the_new_days_count_alone(self):
        self.add_user("a", days_ago=[100])
        self.now = NOW.replace(hour=23, minute=59)
        history_import.kick()
        self.step()

        def midnight(user, pk):
            self.now += timedelta(minutes=2)
            cache.set(history_import.GLOBAL_KEY, {"day": "2026-03-11", "count": 5, "last_user": 0})
            raise fault(429)

        self.patch("activities.tasks.load_activity", midnight)
        self.step()
        self.assertEqual(history_import.used_today(), 5)

    @override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=2)
    def test_a_step_queued_before_the_allowance_was_used_up_calls_nothing(self):
        self.add_user("a", days_ago=[100])
        history_import.kick()
        cache.set(history_import.GLOBAL_KEY, {"day": "2026-03-10", "count": 2, "last_user": 0})
        self.step()
        self.assertEqual((self.listings, self.queue), ([], []))
        self.assertIsNone(cache.get(history_import.LEASE_KEY))

    def test_each_step_waits_the_stagger(self):
        self.add_user("a", days_ago=[100, 200])
        countdowns = self.run_chain()
        self.assertEqual(set(countdowns), {STAGGER})


class FailureTests(HistoryBase):
    def test_a_user_without_a_token_blocks_nobody_and_loses_no_day(self):
        a = self.add_user("a", days_ago=[100])
        self.add_user("b", days_ago=[100], first_id=11)
        self.tokens[a.id] = ValueError("No Strava token found")
        self.list_errors[a.id] = ValueError("No Strava token found")
        self.run_chain()
        self.assertEqual(self.ids(), [11])
        self.assertIsNone(history_import.status(a.id))

        del self.tokens[a.id], self.list_errors[a.id]
        self.now += timedelta(days=1)
        self.run_chain()
        self.assertEqual(self.ids(a), [1])

    def test_a_lost_token_before_an_import_is_not_counted(self):
        a = self.add_user("a", days_ago=[100, 200])
        self.steps_until_imports(1)
        for error in (ValueError("No token"), fault(400), fault(401)):
            with self.subTest(error=error):
                self.now += timedelta(days=1)
                self.tokens[a.id] = error
                self.run_chain()
                self.assertEqual((self.state(a)["ids"], self.state(a)["tries"]), ([2], 0))
                self.assertEqual(self.day()["count"], 0)
                self.assertGreater(self.state(a)["aside_until"], self.now.timestamp())

    def test_a_401_during_an_import_keeps_the_day_uncounted(self):
        a = self.add_user("a", days_ago=[100])
        self.import_errors[1] = [AccessUnauthorized("no"), fault(401)]
        for _ in range(2):
            with self.assertLogs("activities.tasks", "WARNING"):
                self.run_chain()
            self.assertEqual((self.state(a)["ids"], self.state(a)["tries"], self.day()["count"]), ([1], 0, 0))
            self.now += timedelta(days=1)
        self.run_chain()
        self.assertEqual(self.ids(), [1])

    def test_a_429_waits_and_counts_nothing(self):
        a = self.add_user("a", days_ago=[100])
        self.import_errors[1] = [fault(429)]
        history_import.kick()
        self.step()
        self.step()
        self.assertEqual([countdown for _, countdown in self.queue], [900])
        self.assertEqual((self.state(a)["ids"], self.state(a)["tries"], self.day()["count"]), ([1], 0, 0))
        self.assertIsNone(self.state(a)["aside_until"])
        self.assertTrue(history_import.reprocess_campaign.usage_high())  # marked as used up

    def assert_waits(self, user):
        self.assertEqual([countdown for _, countdown in self.queue], [900])
        self.assertIsNone(self.state(user)["aside_until"])

    def test_a_429_from_the_listing_waits(self):
        a = self.add_user("a", days_ago=[100])
        self.list_errors[a.id] = fault(429)
        history_import.kick()
        self.step()
        self.assert_waits(a)

    def test_a_429_from_the_token_waits_and_counts_nothing(self):
        a = self.add_user("a", days_ago=[100])
        history_import.kick()
        self.step()
        self.tokens[a.id] = fault(429)
        self.step()
        self.assert_waits(a)
        self.assertEqual((self.state(a)["ids"], self.day()["count"]), ([1], 0))

    def test_high_usage_calls_nothing(self):
        self.add_user("a", days_ago=[100])
        with mock.patch("activities.reprocess_campaign.usage_high", return_value=True):
            history_import.kick()
            self.step()
        self.assertEqual((self.listings, [countdown for _, countdown in self.queue]), ([], [900]))

    def next_day(self):
        self.now += timedelta(days=1)
        self.run_chain()

    def test_another_strava_error_sets_the_user_aside_and_the_day_is_tried_again_at_the_end(self):
        for error in (fault(503), requests.ConnectionError("secret-text"), fault(403)):
            with self.subTest(error=type(error).__name__):
                Activity.objects.all().delete()
                User.objects.all().delete()
                cache.clear()
                self.imports.clear()
                self.now = NOW
                a = self.add_user("a", days_ago=[100, 200])
                self.import_errors = {1: [error, error]}
                with self.assertLogs("activities.tasks", "WARNING"):
                    self.run_chain()
                self.assertEqual((self.state(a)["ids"], self.state(a)["tries"], self.day()["count"]), ([1, 2], 1, 1))
                self.assertIsNone(history_import.status(a.id))
                with self.assertLogs("activities.tasks", "WARNING"):
                    self.next_day()
                self.assertEqual((self.state(a)["ids"], self.state(a)["late"]), ([2], [1]))
                self.assertFalse(self.state(a)["done"])
                with self.assertNoLogs("activities.history_import", "ERROR"):
                    self.next_day()
                self.assertEqual(self.ids(), [2, 1])
                self.assertTrue(self.state(a)["done"])

    def test_a_database_error_counts_as_a_try_and_drops_nothing_at_once(self):
        a = self.add_user("a", days_ago=[100, 200])
        self.import_errors = {1: [OperationalError("secret-text")]}
        with self.assertLogs("activities.tasks", "WARNING"):
            self.run_chain()
        self.assertEqual(self.ids(), [1, 2])
        self.assertEqual(self.day()["count"], 3)
        self.assertIsNone(self.state(a)["aside_until"])

    def test_a_day_that_fails_again_at_the_end_is_reported_once(self):
        a = self.add_user("a", days_ago=[100, 200, 300])
        self.import_errors = {1: [DatabaseError("secret-text")] * 3, 2: [DatabaseError("secret-text")] * 3}
        with (
            self.assertLogs("activities.tasks", "WARNING"),
            self.assertLogs("activities.history_import", "ERROR") as logs,
        ):
            self.run_chain()
        self.assertEqual(len(logs.output), 1)
        self.assertIn(f"2 activities of user {a.id}", logs.output[0])
        self.assertNotIn("secret-text", logs.output[0])
        self.assertEqual(self.ids(), [3])
        self.assertEqual(self.day()["count"], 7)  # two tries in the walk and one more at the end, for each
        self.assertEqual((self.state(a)["ids"], self.state(a)["late"], self.state(a)["done"]), ([], [], True))

    def test_a_killed_or_hung_day_is_tried_again_at_the_end(self):
        a = self.add_user("a", days_ago=[100, 200])
        self.import_errors[1] = [SoftTimeLimitExceeded(), SoftTimeLimitExceeded()]
        with self.assertLogs("activities.tasks", "WARNING"):
            self.run_chain()
        self.assertEqual(self.ids(), [2, 1])
        self.assertTrue(self.state(a)["done"])

    def test_a_404_in_the_last_round_is_dropped_without_a_report(self):
        a = self.add_user("a", days_ago=[100])
        self.import_errors[1] = [DatabaseError("x"), DatabaseError("x"), ObjectNotFound("gone")]
        with self.assertLogs("activities.tasks", "WARNING"), self.assertNoLogs("activities.history_import", "ERROR"):
            self.run_chain()
        self.assertEqual((self.ids(), self.state(a)["done"]), ([], True))

    def test_late_days_count_against_the_allowance(self):
        self.add_user("a", days_ago=[100])
        self.import_errors[1] = [DatabaseError("x"), DatabaseError("x")]
        with override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=2), self.assertLogs("activities.tasks", "WARNING"):
            self.run_chain()
            self.assertEqual(self.ids(), [])
            self.next_day()
        self.assertEqual(self.ids(), [1])

    def test_a_reset_clears_the_late_days(self):
        a = self.add_user("a", days_ago=[100])
        history_import.reset(a.id, NOW)
        cache.set(history_import.user_key(a.id), {**self.state(a), "late": [5], "lost": 1, "retrying": True})
        history_import.reset(a.id, NOW)
        state = self.state(a)
        self.assertEqual((state["late"], state["lost"], state["retrying"]), ([], 0, False))

    def test_every_day_arrives_exactly_once_over_several_days_of_failures(self):
        a = self.add_user("a", days_ago=[100, 150, 200, 250, 300, 350, 400, 450])
        b = self.add_user("b", days_ago=[100, 200, 300], first_id=11)
        self.import_errors = {
            1: [fault(503), fault(503)],
            3: [DatabaseError("x"), DatabaseError("x")],
            4: [SoftTimeLimitExceeded()],
            6: [fault(429)],
            8: [fault(401)],
            12: [OperationalError("x")],
        }
        with (
            override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=4),
            mock.patch.object(history_import, "PAGE_SIZE", 3),
            self.assertLogs("activities.tasks", "WARNING"),
        ):
            for _ in range(10):
                history_import.kick()
                while self.queue:
                    self.step()
                    cache.delete(strava_quota.USAGE_CACHE_KEY)  # the window after a 429 has passed
                self.now += timedelta(days=1)
        self.assertEqual(sorted(self.ids(a)), list(range(1, 9)))
        self.assertEqual(sorted(self.ids(b)), [11, 12, 13])
        self.assertTrue(self.state(a)["done"] and self.state(b)["done"])

    def test_a_failed_listing_sets_the_user_aside(self):
        a = self.add_user("a", days_ago=[100])
        for error in (fault(500), requests.Timeout(), KeyError("x")):
            with self.subTest(error=type(error).__name__):
                self.list_errors[a.id] = error
                self.run_chain()
                self.assertGreater(self.state(a)["aside_until"], self.now.timestamp())
                self.assertIsNotNone(self.state(a)["before"])
                self.now += timedelta(days=1)

    def test_a_404_or_an_unexpected_error_drops_the_day_and_goes_on(self):
        a = self.add_user("a", days_ago=[100, 200, 300])
        self.import_errors = {1: [ObjectNotFound("gone")], 2: [KeyError("secret-text")]}
        with self.assertLogs("activities.history_import", "ERROR") as logs:
            self.run_chain()
        # The unexpected error only, by its class
        (line,) = logs.output
        self.assertIn(f"activity 2 of user {a.id}: other (KeyError)", line)
        self.assertNotIn("secret-text", line)
        self.assertEqual(self.ids(), [3])
        self.assertIsNone(self.state(a)["aside_until"])
        self.assertTrue(self.state(a)["done"])

    def test_a_timeout_keeps_the_day_for_one_more_try(self):
        a = self.add_user("a", days_ago=[100])
        self.import_errors[1] = [SoftTimeLimitExceeded(), SoftTimeLimitExceeded()]
        history_import.kick()
        self.step()
        with self.assertLogs("activities.tasks", "WARNING"):
            self.step()
        self.assertEqual((self.state(a)["ids"], self.state(a)["tries"]), ([1], 1))
        self.assertIsNone(self.state(a)["aside_until"])
        with self.assertLogs("activities.tasks", "WARNING"):
            self.step()
        self.assertEqual((self.state(a)["ids"], self.state(a)["late"]), ([], [1]))

    def test_a_listing_that_hangs_puts_the_user_aside(self):
        a = self.add_user("a", days_ago=[100])
        self.list_errors[a.id] = SoftTimeLimitExceeded()
        self.run_chain()
        self.assertEqual(len(self.listings), 1)
        self.assertEqual(self.state(a)["aside_until"], NOW.replace(day=11, hour=0).timestamp())


class ChainTests(HistoryBase):
    def die(self, user=None, pk=None):
        raise Killed()

    def lose_lease(self):
        cache.delete(history_import.LEASE_KEY)  # what its expiry does

    def test_two_ticks_start_one_chain(self):
        self.add_user("a", days_ago=[100])
        history_import.kick()
        history_import.kick()
        self.assertEqual(len(self.queue), 1)

    def test_a_message_of_an_old_chain_does_nothing(self):
        self.add_user("a", days_ago=[100])
        history_import.kick()
        old = self.queue.pop()[0]
        self.lose_lease()
        history_import.kick()
        tasks.history_import_step_task(old)
        self.assertEqual((self.listings, len(self.queue)), ([], 1))

    def test_a_late_message_claims_an_expired_lease(self):
        self.add_user("a", days_ago=[100])
        history_import.kick()
        self.lose_lease()
        self.step()
        history_import.kick()
        self.assertEqual(len(self.queue), 1)

    def test_a_killed_worker_is_resumed_and_its_day_waits_for_the_end(self):
        a = self.add_user("a", days_ago=[100, 200])
        history_import.kick()
        self.step()
        self.on_import = self.die
        for attempt in (1, 2):
            with self.assertRaises(Killed):
                self.step()
            self.assertEqual((self.state(a)["tries"], self.day()["count"]), (attempt, attempt))
            history_import.kick()
            self.assertEqual(self.queue, [])  # the lease still holds
            self.lose_lease()
            history_import.kick()
        self.on_import = None
        while self.queue:
            self.step()
        self.assertEqual(self.ids(), [2, 1])

    def test_a_worker_killed_after_the_import_leaves_no_duplicate(self):
        self.add_user("a", days_ago=[100, 200])
        history_import.kick()
        self.step()

        real = tasks.sync_strava_activity_task

        def commit_then_die(*args, **kwargs):
            real(*args, **kwargs)
            raise Killed()

        with mock.patch("activities.tasks.sync_strava_activity_task", commit_then_die), self.assertRaises(Killed):
            self.step()
        self.lose_lease()
        self.queue.clear()
        self.run_chain()
        self.assertEqual(self.ids(), [1, 2])
        self.assertEqual(self.day()["count"], 2)

    def test_an_unexpected_error_releases_the_lease(self):
        self.add_user("a", days_ago=[100])
        history_import.kick()
        with (
            mock.patch("activities.history_import.find_strava_imports", side_effect=RuntimeError("secret-text")),
            self.assertLogs("activities.history_import", "ERROR") as logs,
        ):
            self.step()
        self.assertNotIn("secret-text", "".join(logs.output))
        self.assertEqual(self.queue, [])
        self.assertIsNone(cache.get(history_import.LEASE_KEY))

    def test_a_cleared_cache_repeats_nothing_and_deleted_days_stay_deleted(self):
        user = self.add_user("a", days_ago=[100, 200, 300])
        self.steps_until_imports(1)
        Activity.objects.filter(strava_id=1).delete()
        IgnoredSource.objects.create(user=user, provider=ActivitySource.Provider.STRAVA, external_id="1")
        cache.clear()
        self.queue.clear()
        self.run_chain()
        self.assertEqual(self.ids(), [1, 2, 3])
        self.assertFalse(Activity.objects.filter(strava_id=1).exists())

    def take_over(self, *_):
        cache.set(history_import.LEASE_KEY, "another chain")

    def test_a_chain_taken_over_during_an_import_writes_neither_state_nor_count(self):
        a = self.add_user("a", days_ago=[100, 200])
        history_import.kick()
        self.step()
        self.on_import = self.take_over
        self.step()
        self.assertEqual((self.state(a)["ids"], self.state(a)["tries"], self.day()["count"]), ([1, 2], 1, 1))
        self.assertEqual(self.queue, [])
        self.assertEqual(cache.get(history_import.LEASE_KEY), "another chain")

    def test_a_chain_taken_over_restores_no_count_after_a_429(self):
        self.add_user("a", days_ago=[100])
        history_import.kick()
        self.step()

        def take_over_and_fail(user, pk):
            self.take_over()
            raise fault(429)

        self.patch("activities.tasks.load_activity", take_over_and_fail)
        self.step()
        self.assertEqual((self.day()["count"], self.queue), (1, []))

    def test_a_reset_during_an_import_holds(self):
        a = self.add_user("a", days_ago=[100, 200])
        history_import.kick()
        self.step()
        self.on_import = lambda user, pk: history_import.reset(user.id, NOW)
        self.step()
        state = self.state(a)
        self.assertEqual((state["ids"], state["tries"], state["before"]), ([], 0, int(NOW.timestamp())))

    def test_a_reset_during_a_listing_holds(self):
        a = self.add_user("a", days_ago=[100])
        self.on_list = lambda user: history_import.reset(user.id, NOW - timedelta(days=1))
        history_import.kick()
        self.step()
        self.assertEqual(self.state(a)["ids"], [])
        self.assertEqual(self.state(a)["before"], int((NOW - timedelta(days=1)).timestamp()))

    def delete_account(self, user, *_):
        User.objects.filter(pk=user.pk).delete()
        clean_up_deleted_user(user.pk)

    def test_an_account_deleted_during_an_import_leaves_no_state(self):
        a = self.add_user("a", days_ago=[100, 200])
        history_import.kick()
        self.step()
        with mock.patch("activities.tasks.sync_strava_activity", lambda user, pk, **kw: self.delete_account(user)):
            self.step()
        self.assertIsNone(self.state(a))
        self.assertIsNone(history_import.status(a.id))
        self.step()
        self.assertEqual(self.queue, [])

    def test_nothing_is_written_for_a_deleted_account_whose_clean_up_has_not_run(self):
        a = self.add_user("a", days_ago=[100, 200])
        history_import.kick()
        self.step()
        before = self.state(a)
        pk = a.pk
        with mock.patch(
            "activities.tasks.sync_strava_activity", lambda user, _, **kw: User.objects.filter(pk=pk).delete()
        ):
            self.step()
        self.assertEqual(cache.get(history_import.user_key(pk)), {**before, "tries": 1})

    def test_an_account_deleted_during_a_listing_leaves_no_state(self):
        a = self.add_user("a", days_ago=[100])
        self.on_list = self.delete_account
        history_import.kick()
        self.step()
        self.assertIsNone(self.state(a))

    def test_the_clean_up_of_a_deleted_account_removes_the_state(self):
        a = self.add_user("a")
        history_import.reset(a.id, NOW)
        clean_up_deleted_user(a.id)
        self.assertIsNotNone(self.state(a))  # the user still exists
        pk = a.pk
        a.delete()
        clean_up_deleted_user(pk)
        self.assertIsNone(cache.get(history_import.user_key(pk)))

    def test_the_scheduled_tick_starts_the_chain_with_scheduled_sync_off(self):
        self.add_user("a", days_ago=[100])
        tasks.scheduled_strava_sync()
        self.assertEqual(len(self.queue), 1)

    def test_the_step_has_time_limits(self):
        task = tasks.history_import_step_task
        self.assertEqual((task.soft_time_limit, task.time_limit), (600, 660))


class FirstListingTests(HistoryBase):
    def listing(self, user, activities=(), **kwargs):
        with (
            mock.patch("activities.tasks.load_activities", return_value=list(activities)) as listing,
            mock.patch("activities.tasks.drain_strava_sync_task.delay"),
        ):
            tasks.parse_strava_activities_task(user.id, **kwargs)
        return listing.call_args.kwargs["after"]

    def test_a_full_import_lists_as_a_normal_sync_and_resets_the_history(self):
        user = self.add_user("a", days_ago=[400])
        history_import.reset(user.id, NOW)
        cache.set(history_import.user_key(user.id), {**self.state(user), "done": True})
        old_pass = self.state(user)["pass"]

        after = self.listing(user, all=True)

        self.assertEqual(after, NOW - timedelta(days=3))
        state = self.state(user)
        self.assertNotEqual(state["pass"], old_pass)
        self.assertEqual((state["before"], state["done"]), (int(after.timestamp()), False))
        self.assertEqual(len(self.queue), 1)

    def test_premium_users_are_no_exception(self):
        user = self.add_user("a")
        with mock.patch.object(UserProfile, "is_premium_active", return_value=True):
            self.assertIsNotNone(self.listing(user, all=True))

    def test_an_update_and_a_normal_sync_leave_the_history_alone(self):
        user = self.add_user("a")
        self.assertAlmostEqual((datetime.now() - self.listing(user, all=True, update=True)).days, 365, delta=1)
        self.listing(user)
        self.assertIsNone(self.state(user))
        self.assertEqual(self.queue, [])

    def test_a_failing_history_start_does_not_fail_the_sync(self):
        user = self.add_user("a")
        with (
            mock.patch("activities.history_import.kick", side_effect=OSError("secret-text")),
            self.assertLogs("activities.tasks", "ERROR") as logs,
        ):
            self.listing(user, all=True)
        self.assertNotIn("secret-text", "".join(logs.output))


class PutFirstTests(HistoryBase):
    def marked(self, user):
        return cache.get(history_import.first_key(user.id)) is not None

    def list_all(self, user):
        while self.state(user) is None or self.state(user)["before"] is not None:
            self.step()

    def next_day(self):
        self.now += timedelta(days=1)
        self.run_chain()

    def test_all_days_of_a_first_person_come_before_the_others_newest_first_and_none_twice(self):
        a = self.add_user("a", days_ago=[100, 200])
        b = self.add_user("b", days_ago=[100, 200, 200, 300, 400, 500, 600], first_id=11)
        history_import.put_first(b.id)
        with mock.patch.object(history_import, "PAGE_SIZE", 3):  # the pages overlap
            self.run_chain()
        ids = self.ids()
        self.assertEqual(sorted(ids[:7]), list(range(11, 18)))
        self.assertEqual([self.history[b.id][i] for i in ids[:7]], sorted(self.history[b.id].values(), reverse=True))
        self.assertEqual(ids[7:], [1, 2])
        self.assertTrue(self.state(a)["done"] and self.state(b)["done"])

    def test_everything_is_listed_before_the_first_import(self):
        a = self.add_user("a", days_ago=[100, 150, 200, 250, 300])
        history_import.put_first(a.id)
        with mock.patch.object(history_import, "PAGE_SIZE", 3):
            while self.state(a) is None or self.state(a)["before"] is not None:
                row = history_import.overview([a.id])[a.id]
                self.assertTrue(self.state(a) is None or row["at_least"])
                self.step()
        self.assertEqual(self.imports, [])
        self.assertEqual(self.state(a)["ids"], [1, 2, 3, 4, 5])
        row = history_import.overview([a.id])[a.id]
        self.assertEqual((row["left"], row["at_least"], row["listed"]), (5, False, True))

    def test_put_first_part_way_through_the_walk_appends_the_older_pages(self):
        a = self.add_user("a", days_ago=[100, 150, 200, 250, 300, 350])
        with mock.patch.object(history_import, "PAGE_SIZE", 3):
            self.steps_until_imports(1)
            history_import.put_first(a.id)
            while self.state(a)["before"] is not None:
                self.step()
            self.assertEqual(self.imports, [(a.id, 1)])
            self.assertEqual(self.state(a)["ids"], [2, 3, 4, 5, 6])
            while self.queue:
                self.step()
        self.assertEqual(self.ids(), [1, 2, 3, 4, 5, 6])

    @override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=2)
    def test_the_days_are_not_counted_and_the_others_still_get_at_most_the_allowance(self):
        a = self.add_user("a", days_ago=[100, 200, 300])
        b = self.add_user("b", days_ago=[100, 200, 300, 400], first_id=11)
        history_import.put_first(b.id)
        self.run_chain()
        self.assertEqual(self.ids(), [11, 12, 13, 14, 1, 2])
        self.assertEqual(self.day()["count"], 2)
        self.assertIsNone(cache.get(history_import.LEASE_KEY))
        self.next_day()
        self.assertEqual(self.ids(a), [1, 2, 3])

    @override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=1)
    def test_put_first_after_the_allowance_was_used_up_starts_at_once(self):
        a = self.add_user("a", days_ago=[100, 200])
        b = self.add_user("b", days_ago=[100, 200], first_id=11)
        self.run_chain()
        self.assertEqual((self.ids(), self.queue), ([1], []))

        self.assertTrue(history_import.put_first(b.id))
        self.assertEqual(len(self.queue), 1)
        while self.queue:
            self.step()
        self.assertEqual(self.ids(), [1, 11, 12])
        self.assertEqual(self.day()["count"], 1)
        self.assertEqual(self.state(a)["ids"], [2])

    def test_two_first_people_take_turns(self):
        self.add_user("a", days_ago=[100])
        b = self.add_user("b", days_ago=[100, 200], first_id=11)
        c = self.add_user("c", days_ago=[100, 200], first_id=21)
        history_import.put_first(b.id)
        history_import.put_first(c.id)
        self.run_chain()
        self.assertEqual(self.ids(), [11, 21, 12, 22, 1])

    def test_high_usage_and_a_429_wait_and_the_count_stays(self):
        a = self.add_user("a", days_ago=[100])
        cache.set(history_import.GLOBAL_KEY, {"day": "2026-03-10", "count": 7, "last_user": 0})
        history_import.put_first(a.id)
        with mock.patch("activities.reprocess_campaign.usage_high", return_value=True):
            self.step()
        self.assertEqual((self.listings, [c for _, c in self.queue]), ([], [900]))
        self.list_all(a)
        self.import_errors[1] = [fault(429)]
        self.step()
        self.assertEqual([c for _, c in self.queue], [900])
        self.assertEqual((self.state(a)["ids"], self.state(a)["tries"], self.day()["count"]), ([1], 0, 7))
        self.assertTrue(self.marked(a))

    @override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=1)
    def test_a_429_after_the_allowance_was_used_up_waits_and_goes_on(self):
        a = self.add_user("a", days_ago=[100])
        cache.set(history_import.GLOBAL_KEY, {"day": "2026-03-10", "count": 1, "last_user": 0})
        history_import.put_first(a.id)
        self.list_all(a)
        self.import_errors[1] = [fault(429)]
        self.step()
        self.assertEqual([c for _, c in self.queue], [900])
        cache.delete(strava_quota.USAGE_CACHE_KEY)
        self.step()
        self.assertEqual((self.ids(), self.day()["count"]), ([1], 1))

    def test_the_mark_is_read_once_per_import(self):
        a = self.add_user("a", days_ago=[100, 200])
        history_import.put_first(a.id)
        self.list_all(a)

        def fail_after_back_in_turn(user, pk):
            history_import.back_in_turn(a.id)
            raise fault(429)

        cache.set(history_import.GLOBAL_KEY, {"day": "2026-03-10", "count": 7, "last_user": 0})
        self.patch("activities.tasks.load_activity", fail_after_back_in_turn)
        self.step()
        self.assertEqual(self.day()["count"], 7)

    def test_the_mark_is_gone_when_all_days_are_in(self):
        a = self.add_user("a", days_ago=[100])
        history_import.put_first(a.id)
        self.run_chain()
        self.assertFalse(self.marked(a))
        self.assertTrue(self.state(a)["done"])

    def test_the_mark_stays_while_a_late_day_waits(self):
        a = self.add_user("a", days_ago=[100])
        history_import.put_first(a.id)
        self.import_errors[1] = [DatabaseError("x"), DatabaseError("x")]
        self.list_all(a)
        with self.assertLogs("activities.tasks", "WARNING"):
            self.step()
            self.step()
        self.assertEqual((self.state(a)["ids"], self.state(a)["retrying"]), ([1], True))
        self.assertTrue(self.marked(a))
        while self.queue:
            self.step()
        self.assertEqual(self.ids(), [1])
        self.assertFalse(self.marked(a))

    def test_put_first_is_refused_for_someone_whose_days_are_all_in(self):
        a = self.add_user("a")
        self.run_chain()
        self.assertFalse(history_import.put_first(a.id))
        self.assertFalse(self.marked(a))
        self.assertEqual(self.queue, [])

    def test_a_walk_that_ends_while_the_mark_is_being_set_leaves_none(self):
        a = self.add_user("a", days_ago=[100])
        self.steps_until_imports(1)
        real = cache.set

        def set_then_finish(key, *args, **kwargs):
            real(key, *args, **kwargs)
            if key == history_import.first_key(a.id):
                while self.queue:
                    self.step()

        with mock.patch.object(history_import.cache, "set", set_then_finish):
            history_import.put_first(a.id)
        self.assertTrue(self.state(a)["done"])
        self.assertFalse(self.marked(a))

    def test_a_first_person_with_a_broken_link_is_left_alone_until_midnight(self):
        a = self.add_user("a", days_ago=[100])
        self.add_user("b", days_ago=[100], first_id=11)
        self.tokens[a.id] = self.list_errors[a.id] = ValueError("No Strava token found")
        history_import.put_first(a.id)
        self.run_chain()
        self.assertEqual(self.ids(), [11])
        self.assertTrue(self.marked(a))
        del self.tokens[a.id], self.list_errors[a.id]
        self.next_day()
        self.assertEqual(self.ids(a), [1])

    @override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=1)
    def test_a_broken_link_ends_the_chain_once_the_allowance_is_used_up(self):
        a = self.add_user("a", days_ago=[100])
        self.add_user("b", days_ago=[100], first_id=11)
        cache.set(history_import.GLOBAL_KEY, {"day": "2026-03-10", "count": 1, "last_user": 0})
        self.list_errors[a.id] = ValueError("No Strava token found")
        history_import.put_first(a.id)
        self.run_chain()
        self.assertEqual((self.imports, len(self.listings), self.queue), ([], 1, []))

    def test_a_disconnected_person_blocks_nobody(self):
        a = self.add_user("a", days_ago=[100])
        self.add_user("b", days_ago=[100], first_id=11)
        history_import.put_first(a.id)
        SocialAccount.objects.filter(user=a).delete()
        while self.queue:
            self.step()
        self.assertEqual(self.ids(), [11])

    def test_back_in_turn_during_the_walk_loses_and_doubles_no_day(self):
        a = self.add_user("a", days_ago=[100, 150, 200, 250, 300])
        self.add_user("b", days_ago=[100, 200], first_id=11)
        history_import.put_first(a.id)
        with mock.patch.object(history_import, "PAGE_SIZE", 3):
            for _ in range(2):
                self.step()
            history_import.back_in_turn(a.id)
            while self.queue:
                self.step()
        self.assertEqual(sorted(self.ids()), [1, 2, 3, 4, 5, 11, 12])
        self.assertEqual(self.day()["count"], 7)

    def test_a_full_import_keeps_the_mark_and_loses_no_day(self):
        a = self.add_user("a", days_ago=[100, 200, 300])
        history_import.put_first(a.id)
        while len(self.imports) < 1:
            self.step()
        history_import.reset(a.id, NOW)
        self.assertTrue(self.marked(a))
        while self.queue:
            self.step()
        self.assertEqual(sorted(self.ids()), [1, 2, 3])

    def test_a_lost_cache_puts_the_person_back_in_turn_and_loses_no_day(self):
        a = self.add_user("a", days_ago=[100, 200, 300])
        history_import.put_first(a.id)
        while len(self.imports) < 1:
            self.step()
        cache.clear()
        self.queue.clear()
        self.assertFalse(history_import.overview([a.id])[a.id]["first"])
        self.run_chain()
        self.assertEqual(sorted(self.ids()), [1, 2, 3])

    def test_a_deleted_account_leaves_no_mark(self):
        a = self.add_user("a", days_ago=[100])
        history_import.put_first(a.id)
        pk = a.pk
        a.delete()
        clean_up_deleted_user(pk)
        self.assertIsNone(cache.get(history_import.first_key(pk)))
        while self.queue:
            self.step()
        self.assertEqual(self.imports, [])

    @override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=1)
    def test_a_first_person_is_running_when_the_allowance_is_used_up(self):
        a = self.add_user("a", days_ago=[100])
        b = self.add_user("b", days_ago=[100], first_id=11)
        cache.set(history_import.GLOBAL_KEY, {"day": "2026-03-10", "count": 1, "last_user": 0})
        history_import.put_first(a.id)
        self.assertEqual(history_import.status(a.id), {"state": "running"})
        self.assertEqual(history_import.status(b.id)["state"], "waiting")


class StatusTests(HistoryBase):
    def history_of(self, user):
        self.client.force_login(user)
        return self.client.get(reverse("sync_status")).json()["history"]

    @override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=1)
    def test_running_waiting_and_done(self):
        user = self.add_user("a", days_ago=[100, 200])
        self.assertEqual(self.history_of(user), {"state": "running"})
        self.run_chain()
        self.assertEqual(self.history_of(user), {"state": "waiting", "resume_at": "2026-03-11T00:00:00+00:00"})
        for _ in range(2):
            self.now += timedelta(days=1)
            self.run_chain()
        self.assertIsNone(self.history_of(user))

    def test_nothing_without_a_link_or_when_switched_off(self):
        user = self.add_user("a")
        with override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=None):
            self.assertIsNone(self.history_of(user))
        SocialAccount.objects.all().delete()
        self.assertIsNone(self.history_of(user))

    def test_the_profile_names_the_365_days_only_without_an_allowance(self):
        self.client.force_login(self.add_user("a"))
        line = "Strava history import covers the last 365 days."
        self.assertNotContains(self.client.get("/accounts/profile/"), line)
        with override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=None):
            self.assertContains(self.client.get("/accounts/profile/"), line)


class QuietImportTests(side_effects.ImportSideEffectTests):
    """The real parser: a history import sends no mail and queues no write-back."""

    def test_a_quiet_import_queues_nothing(self):
        from activities.activity_parser import load_activity, load_activity_streams

        with (
            mock.patch("activities.tasks.load_activity", load_activity),
            mock.patch("activities.tasks.load_activity_streams", load_activity_streams),
            self.captureOnCommitCallbacks(execute=True),
        ):
            tasks.sync_strava_activity_task(self.user.id, 42, quiet=True)
        self.assertEqual(Activity.objects.count(), 1)
        self.assert_nothing_queued()

    # The tests of the parent run in their own module
    test_import_queues_both_only_after_commit = None
    test_failed_import_queues_neither = None
    test_failing_queue_keeps_the_import = None
    test_failing_task_keeps_the_import = None
    test_tasks_write_and_send = None
