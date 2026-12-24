import calendar
import os
from contextlib import contextmanager
from types import SimpleNamespace
from unittest import mock

from celery.exceptions import Retry
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.db import connection, transaction
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.utils import timezone
from requests.structures import CaseInsensitiveDict
from stravalib import Client
from stravalib.exc import Fault

from activities import strava_quota
from activities.models import StravaSyncSettings
from activities.tests.helpers import make_activity
from activities.strava_quota import USAGE_CACHE_KEY, RecordingRateLimiter
from core.models import UserProfile
from activities.tasks import (
    MAX_STRAVA_DEFERRALS,
    delete_strava_activity_task,
    drain_strava_sync_task,
    parse_strava_activities_task,
    run_scheduled_strava_sync,
    sync_strava_activity_task,
    update_strava_description_task,
)

READ_LIMIT = {"X-ReadRateLimit-Limit": "100,1000"}
OVERALL_LIMIT = {"X-RateLimit-Limit": "200,2000"}


def utc(hour, minute, second, day=10):
    return calendar.timegm((2026, 1, day, hour, minute, second))


def usage_headers(read=None, overall=None):
    headers = {}
    if read:
        headers.update(READ_LIMIT)
        headers["X-ReadRateLimit-Usage"] = "%d,%d" % read
    if overall:
        headers.update(OVERALL_LIMIT)
        headers["X-RateLimit-Usage"] = "%d,%d" % overall
    return headers


def fake_response(status=200, headers=None, body=None):
    return SimpleNamespace(
        status_code=status,
        reason="OK" if status == 200 else "Too Many Requests",
        headers=CaseInsensitiveDict(headers or {}),
        json=lambda: body if body is not None else {"id": 1},
    )


def fake_client(response):
    client = Client(access_token="x", rate_limiter=RecordingRateLimiter())
    client.protocol.rsession = mock.Mock(get=mock.Mock(return_value=response))
    return client


class QuotaTestMixin:
    """Fixed clock (12:05:00 UTC), and a clean cache entry and thread-local buffer around every test."""

    now = utc(12, 5, 0)

    def setUp(self):
        super().setUp()
        self._reset()
        patcher = mock.patch("activities.strava_quota.time", SimpleNamespace(time=lambda: self.now))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._reset)

    def _reset(self):
        cache.delete(USAGE_CACHE_KEY)
        strava_quota._local.pending = None

    def observe(self, read=None, overall=None):
        strava_quota.record_headers(usage_headers(read, overall))
        strava_quota.flush_pending()

    def stored(self):
        return cache.get(USAGE_CACHE_KEY)


class HeaderParsingTests(SimpleTestCase):
    def test_overall_only(self):
        parsed = strava_quota.parse_headers({"x-ratelimit-limit": "200,2000", "x-ratelimit-usage": "20,30"})
        self.assertEqual(
            parsed, {"overall": {"usage_15min": 20, "usage_daily": 30, "limit_15min": 200, "limit_daily": 2000}}
        )

    def test_read_only_and_case_insensitive(self):
        parsed = strava_quota.parse_headers({"X-READRATELIMIT-LIMIT": "100,1000", "X-ReadRateLimit-USAGE": "5, 6"})
        self.assertEqual(list(parsed), ["read"])
        self.assertEqual(parsed["read"]["usage_daily"], 6)

    def test_case_insensitive_dict_input(self):
        parsed = strava_quota.parse_headers(CaseInsensitiveDict(usage_headers(read=(1, 2), overall=(3, 4))))
        self.assertEqual(set(parsed), {"read", "overall"})

    def test_malformed_and_missing_are_ignored(self):
        for headers in (
            {},
            {"X-ReadRateLimit-Usage": "abc"},
            {"X-ReadRateLimit-Usage": "1,2,3"},
            {"X-ReadRateLimit-Usage": "-1,2"},
            {"X-ReadRateLimit-Usage": None},
            {"X-RateLimit-Usage": "5,5", "X-RateLimit-Limit": "x,y"},
        ):
            with self.subTest(headers=headers):
                parsed = strava_quota.parse_headers(headers)
                self.assertTrue(all("limit_15min" not in v for v in parsed.values()))
        self.assertEqual(strava_quota.parse_headers(None), {})

    def test_limiter_never_raises(self):
        RecordingRateLimiter()(None, "GET")
        RecordingRateLimiter()(object(), "GET")


class UsageStateTests(QuotaTestMixin, TestCase):
    def test_tighter_of_read_and_overall_decides_per_window(self):
        # 15-min: read 50/100 vs overall 150/200 -> overall tighter (0.75); daily: read 900/1000 vs overall 200/2000
        self.observe(read=(50, 900), overall=(150, 200))
        usage = strava_quota.current_usage()
        self.assertAlmostEqual(usage["short"], 0.75)
        self.assertAlmostEqual(usage["daily"], 0.9)

    def test_no_usage_seen(self):
        self.assertEqual(strava_quota.current_usage(), {"short": 0.0, "daily": 0.0})
        self.assertIsNone(strava_quota.worker_defer_seconds())

    def test_max_kept_within_window(self):
        self.observe(read=(80, 500))
        self.observe(read=(60, 400))  # an older response written late must not lower it
        self.assertEqual(self.stored()["read"]["usage_15min"], 80)
        self.assertEqual(self.stored()["read"]["usage_daily"], 500)

    def test_rollover_at_quarter_hour(self):
        self.now = utc(12, 14, 59)
        self.observe(read=(95, 500))
        self.assertAlmostEqual(strava_quota.current_usage()["short"], 0.95)
        self.now = utc(12, 15, 0)
        usage = strava_quota.current_usage()
        self.assertEqual(usage["short"], 0.0)
        self.assertAlmostEqual(usage["daily"], 0.5)  # same UTC day
        self.observe(read=(3, 501))  # lower in the new window: replaces, doesn't max with the old window
        self.assertEqual(self.stored()["read"]["usage_15min"], 3)

    def test_rollover_at_utc_midnight(self):
        self.now = utc(23, 59, 59)
        self.observe(read=(10, 990))
        self.assertAlmostEqual(strava_quota.current_usage()["daily"], 0.99)
        self.now = utc(0, 0, 0, day=11)
        self.assertEqual(strava_quota.current_usage(), {"short": 0.0, "daily": 0.0})
        self.observe(read=(1, 1))
        self.assertEqual(self.stored()["read"]["usage_daily"], 1)

    def test_entry_expires_in_about_25_hours(self):
        self.observe(read=(1, 1))
        with connection.cursor() as cursor:
            cursor.execute("SELECT expires FROM django_cache_table WHERE cache_key LIKE %s", ["%" + USAGE_CACHE_KEY])
            (expires,) = cursor.fetchone()
        seconds = (expires - timezone.now()).total_seconds()
        self.assertAlmostEqual(seconds, 25 * 3600, delta=120)

    def test_mark_exhausted_fills_the_15_minute_window(self):
        strava_quota.mark_exhausted()
        self.assertEqual(strava_quota.current_usage()["short"], 1.0)
        self.assertIsNotNone(strava_quota.worker_defer_seconds())

    def test_defer_seconds_bounds(self):
        self.observe(read=(90, 10))  # exactly at the 90 % backstop; 12:05:00 is 600 s before the boundary
        with mock.patch("activities.strava_quota.random.uniform", return_value=0):
            self.assertEqual(strava_quota.worker_defer_seconds(), 600)
        with mock.patch("activities.strava_quota.random.uniform", side_effect=lambda low, high: high):
            self.assertEqual(strava_quota.worker_defer_seconds(), 1200)
        self.now = utc(12, 14, 59)
        with mock.patch("activities.strava_quota.random.uniform", return_value=0):
            self.observe(read=(95, 10))
            self.assertEqual(strava_quota.worker_defer_seconds(), 1)

    def test_daily_defer_is_capped(self):
        self.observe(read=(1, 960))
        with mock.patch("activities.strava_quota.random.uniform", side_effect=lambda low, high: high):
            self.assertEqual(strava_quota.worker_defer_seconds(), 1500)
        self.now = utc(23, 59, 30)
        self.observe(read=(1, 960))
        with mock.patch("activities.strava_quota.random.uniform", return_value=0):
            self.assertEqual(strava_quota.worker_defer_seconds(), 30)


class LimiterWithClientTests(QuotaTestMixin, TransactionTestCase):
    """Real commits: without an open transaction the write is immediate."""

    available_apps = ["django.contrib.contenttypes"]  # keep the flush from touching the other apps' tables

    def test_nothing_sleeps_at_100_percent(self):
        client = fake_client(fake_response(headers=usage_headers(read=(100, 1000))))
        with mock.patch("time.sleep", side_effect=AssertionError("slept")):
            self.assertEqual(client.protocol.get("/activities/1"), {"id": 1})
        self.assertEqual(self.stored()["read"]["usage_15min"], 100)
        self.assertEqual(strava_quota.current_usage()["short"], 1.0)

    def test_429_is_a_fault_and_is_recorded(self):
        body = {"message": "Rate Limit Exceeded", "errors": []}
        client = fake_client(fake_response(429, usage_headers(read=(101, 1001)), body))
        with mock.patch("time.sleep", side_effect=AssertionError("slept")):
            with self.assertRaises(Fault) as ctx:
                client.protocol.get("/activities/1")
        self.assertTrue(strava_quota.is_rate_limited(ctx.exception))
        self.assertFalse(strava_quota.is_rate_limited(ValueError("x")))
        self.assertEqual(self.stored()["read"]["usage_15min"], 101)

    def test_write_is_immediate_outside_atomic(self):
        strava_quota.record_headers(usage_headers(read=(7, 8)))
        self.assertEqual(self.stored()["read"]["usage_15min"], 7)

    def test_write_waits_for_commit_inside_atomic(self):
        with transaction.atomic():
            strava_quota.record_headers(usage_headers(read=(7, 8)))
            self.assertIsNone(self.stored())
        self.assertEqual(self.stored()["read"]["usage_15min"], 7)
        self.assertIsNone(strava_quota._local.pending)

    def test_rollback_drops_the_hook_but_flush_stores_it(self):
        with self.assertRaises(ValueError):
            with transaction.atomic():
                strava_quota.record_headers(usage_headers(read=(9, 9)))
                raise ValueError
        self.assertIsNone(self.stored())
        strava_quota.flush_pending()  # what the covered tasks do in `finally`
        self.assertEqual(self.stored()["read"]["usage_15min"], 9)


class OnCommitRegistrationTests(QuotaTestMixin, TestCase):
    def test_flush_registered_once_per_transaction(self):
        with self.captureOnCommitCallbacks() as callbacks:
            strava_quota.record_headers(usage_headers(read=(1, 1)))
            strava_quota.record_headers(usage_headers(read=(2, 2)))
        self.assertEqual(callbacks, [strava_quota.flush_pending])

    def test_observation_survives_rolled_back_import_via_task_finally(self):
        user = User.objects.create_user(username="skier", email="s@example.com", password="x")

        def failing_import(*args, **kwargs):
            with transaction.atomic():
                strava_quota.record_headers(usage_headers(read=(12, 34)))
                raise ValueError("import failed")

        with (
            mock.patch("activities.tasks.load_activity", return_value=SimpleNamespace(type="AlpineSki")),
            mock.patch("activities.tasks.load_activity_streams"),
            mock.patch("activities.tasks.sync_strava_activity", side_effect=failing_import),
        ):
            with self.assertRaises(ValueError):
                sync_strava_activity_task(user.id, 1)  # called directly: no deferral
        self.assertEqual(self.stored()["read"]["usage_15min"], 12)


class StravaClientTests(TestCase):
    def test_every_client_uses_the_recording_limiter(self):
        from activities import strava_interface

        client = strava_interface._client("token")
        self.assertIsInstance(client.protocol.rate_limiter, RecordingRateLimiter)
        self.assertIsInstance(strava_interface._client().protocol.rate_limiter, RecordingRateLimiter)


BACKSTOP_USER_ID = 1_000_001  # the delete check only runs for a user who holds the activity

COVERED = [
    (sync_strava_activity_task, (1, 2), {"user_id": 1, "activity_id": 2, "update": False}),
    (delete_strava_activity_task, (BACKSTOP_USER_ID, 3), {"user_id": BACKSTOP_USER_ID, "activity_id": 3}),
    (parse_strava_activities_task, (1,), {"user_id": 1, "all": False, "update": False}),
    (drain_strava_sync_task, (1, [5, 6]), {"user_id": 1, "activity_ids": [5, 6], "update": False}),
    (update_strava_description_task, (7,), {"activity_id": 7}),
]


@contextmanager
def worker_request(task, retries=0):
    task.push_request(called_directly=False, retries=retries)
    try:
        yield
    finally:
        task.pop_request()


class TaskBackstopTests(QuotaTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        patches = {
            "sync": mock.patch("activities.tasks.sync_strava_activity"),
            "load_activity": mock.patch("activities.tasks.load_activity"),
            "load_activity_streams": mock.patch("activities.tasks.load_activity_streams"),
            "load_activities": mock.patch("activities.tasks.load_activities"),
            "parser": mock.patch("activities.activity_parser.ActivityParser"),
        }
        self.api = {name: patch.start() for name, patch in patches.items()}
        for patch in patches.values():
            self.addCleanup(patch.stop)
        self.api["load_activity"].return_value = SimpleNamespace(type="AlpineSki")
        # A task of a deleted user ends before it could defer
        User.objects.create_user(id=1, username="one", password="x")
        self.holder = User.objects.create_user(id=BACKSTOP_USER_ID, username="holder", password="x")
        make_activity(self.holder, timezone.now(), 3)

    def assert_no_strava_calls(self):
        for name, mocked in self.api.items():
            mocked.assert_not_called()

    def test_covered_tasks_have_unlimited_retries(self):
        for task, _, _ in COVERED:
            with self.subTest(task=task.name):
                self.assertIsNone(task.max_retries)

    def test_defers_above_threshold_without_calling_strava(self):
        self.observe(read=(95, 10))
        for task, args, retry_kwargs in COVERED:
            with self.subTest(task=task.name):
                with (
                    mock.patch.object(task, "retry", side_effect=Retry()) as retry,
                    worker_request(task),
                    mock.patch("activities.strava_quota.random.uniform", return_value=100),
                ):
                    with self.assertRaises(Retry):
                        task.run(*args)
                kwargs = retry.call_args.kwargs
                self.assertNotIn("max_retries", kwargs)
                self.assertTrue(1 <= kwargs["countdown"] <= 1500)
                self.assertEqual(kwargs["kwargs"], {**retry_kwargs, "_deferrals": 1})
                self.assert_no_strava_calls()

    def test_real_retry_semantics_with_five_prior_retries(self):
        self.observe(read=(95, 10))
        for task, args, _ in COVERED:
            with self.subTest(task=task.name):
                with mock.patch.object(task, "apply_async") as publish, worker_request(task, retries=5):
                    with self.assertRaises(Retry):  # not MaxRetriesExceededError
                        task.run(*args)
                publish.assert_called_once()
                self.assert_no_strava_calls()

    def test_429_from_strava_marks_exhausted_and_defers(self):
        fault = Fault("429 Client Error", response=SimpleNamespace(status_code=429))
        self.api["sync"].side_effect = fault
        self.api["load_activity"].side_effect = fault
        self.api["load_activities"].side_effect = fault
        user = self.holder
        UserProfile.objects.get_or_create(user=user)
        for task, args in (
            (sync_strava_activity_task, (user.id, 2)),
            (delete_strava_activity_task, (user.id, 3)),
            (parse_strava_activities_task, (user.id,)),
        ):
            with self.subTest(task=task.name):
                self._reset()
                with mock.patch.object(task, "retry", side_effect=Retry()) as retry, worker_request(task):
                    with self.assertRaises(Retry):
                        task.run(*args)
                self.assertEqual(retry.call_args.kwargs["kwargs"]["_deferrals"], 1)
                self.assertTrue(1 <= retry.call_args.kwargs["countdown"] <= 1500)
                self.assertEqual(strava_quota.current_usage()["short"], 1.0)

    def test_other_errors_are_not_deferred(self):
        self.api["sync"].side_effect = ValueError("boom")
        user = User.objects.create_user(username="skier", email="s@example.com", password="x")
        with mock.patch.object(sync_strava_activity_task, "retry") as retry, worker_request(sync_strava_activity_task):
            with self.assertRaises(ValueError), self.assertLogs("activities.tasks", "WARNING"):
                sync_strava_activity_task.run(user.id, 2)
        retry.assert_not_called()

    def test_gives_up_after_120_deferrals(self):
        self.observe(read=(95, 10))
        for task, args, retry_kwargs in COVERED:
            with self.subTest(task=task.name):
                with mock.patch.object(task, "retry") as retry, worker_request(task):
                    with self.assertLogs("activities.tasks", "WARNING"):
                        result = task.run(*args, _deferrals=MAX_STRAVA_DEFERRALS)
                self.assertIsNone(result)
                retry.assert_not_called()
                self.assert_no_strava_calls()

    def test_direct_call_does_not_defer(self):
        self.observe(read=(95, 10))
        user = User.objects.create_user(username="skier", email="s@example.com", password="x")
        with mock.patch.object(sync_strava_activity_task, "retry") as retry:
            sync_strava_activity_task(user.id, 2)
        retry.assert_not_called()
        self.api["sync"].assert_called_once()

    def test_below_threshold_runs_normally(self):
        self.observe(read=(40, 10))
        user = User.objects.create_user(username="skier", email="s@example.com", password="x")
        with mock.patch.object(sync_strava_activity_task, "retry") as retry, worker_request(sync_strava_activity_task):
            sync_strava_activity_task.run(user.id, 2)
        retry.assert_not_called()
        self.api["sync"].assert_called_once()


class DrainTests(QuotaTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        User.objects.create_user(id=1, username="one", password="x")

    def run_drain(self, ids, update=False, existing=(), delay_side_effect=None):
        with (
            mock.patch("activities.tasks.sync_strava_activity_task.delay", side_effect=delay_side_effect) as delay,
            mock.patch("activities.tasks.drain_strava_sync_task.apply_async") as requeue,
            mock.patch(
                "activities.tasks.find_strava_import",
                side_effect=lambda user, strava_id: object() if strava_id in existing else None,
            ) as lookup,
        ):
            drain_strava_sync_task(1, ids, update)
        return delay, requeue, lookup

    def test_one_import_per_run_and_requeue_with_countdown(self):
        delay, requeue, _ = self.run_drain([10, 11, 12])
        delay.assert_called_once_with(1, 10, False, track=True)
        requeue.assert_called_once_with(args=(1, [11, 12], False), countdown=60)
        self.assertLess(requeue.call_args.kwargs["countdown"], 3600)

    def test_last_id_does_not_requeue(self):
        delay, requeue, _ = self.run_drain([10])
        delay.assert_called_once_with(1, 10, False, track=True)
        requeue.assert_not_called()

    def test_skips_leading_existing_ids_unless_updating(self):
        delay, requeue, _ = self.run_drain([10, 11, 12], existing={10})
        delay.assert_called_once_with(1, 11, False, track=True)
        requeue.assert_called_once_with(args=(1, [12], False), countdown=60)

        delay, requeue, lookup = self.run_drain([10, 11], update=True, existing={10})
        delay.assert_called_once_with(1, 10, True, track=True)
        lookup.assert_not_called()

    def test_all_existing_ids_end_the_chain(self):
        delay, requeue, _ = self.run_drain([10, 11], existing={10, 11})
        delay.assert_not_called()
        requeue.assert_not_called()

    def test_failed_dispatch_still_requeues_the_rest(self):
        with self.assertLogs("activities.tasks", "WARNING") as logs:
            delay, requeue, _ = self.run_drain([10, 11, 12], delay_side_effect=RuntimeError("broker down"))
        delay.assert_called_once()
        requeue.assert_called_once_with(args=(1, [11, 12], False), countdown=60)
        self.assertTrue(any("broker down" in line for line in logs.output))


class SweepSkipTests(QuotaTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.row = StravaSyncSettings.objects.create(enable_scheduled_sync=True, schedule_every_minutes=15)

    def sweep(self, **kwargs):
        with mock.patch("activities.tasks.sync_user_activities_task.apply_async") as queue:
            result = run_scheduled_strava_sync(**kwargs)
        self.row.refresh_from_db()
        return result, queue

    def test_scheduled_sweep_skipped_when_usage_high(self):
        self.observe(read=(95, 10))
        result, queue = self.sweep()
        self.assertEqual(result, "Strava API usage high; sweep skipped.")
        queue.assert_not_called()
        self.assertIsNone(self.row.last_run_at)

    def test_manual_sweep_unaffected(self):
        self.observe(read=(95, 10))
        result, _ = self.sweep(manual=True)
        self.assertEqual(result, "Triggered per-user sync for 0 users.")
        self.assertIsNotNone(self.row.last_run_at)

    def test_sweep_runs_below_threshold(self):
        self.observe(read=(10, 10))
        result, _ = self.sweep()
        self.assertEqual(result, "Triggered per-user sync for 0 users.")


class CacheKeyAndSettingsTests(SimpleTestCase):
    def test_zz_prefixes(self):
        from activities.tasks import SCHEDULED_SYNC_LOCK_KEY
        from activities.views.webhook import _dedupe_key

        self.assertTrue(SCHEDULED_SYNC_LOCK_KEY.startswith("zz-"))
        event = dict.fromkeys(
            ("subscription_id", "object_type", "aspect_type", "object_id", "owner_id", "event_time"), 1
        )
        self.assertTrue(_dedupe_key(event).startswith("zz-strava-webhook:"))

    def test_fraction_settings_validated(self):
        from core.settings import _fraction_setting

        for bad in ("0", "-0.1", "1.01", "abc"):
            with self.subTest(value=bad), mock.patch.dict(os.environ, {"X_FRACTION": bad}):
                with self.assertRaises(ImproperlyConfigured):
                    _fraction_setting("X_FRACTION", 0.5)
        with mock.patch.dict(os.environ, {"X_FRACTION": "1"}):
            self.assertEqual(_fraction_setting("X_FRACTION", 0.5), 1.0)
        self.assertEqual(_fraction_setting("X_FRACTION_UNSET", 0.5), 0.5)
