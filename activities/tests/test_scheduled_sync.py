from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from allauth.socialaccount.models import SocialAccount
from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from activities.models import StravaSyncSettings
from activities.tasks import (
    SCHEDULED_SYNC_LOCK_KEY,
    SYNC_RECONCILE_OVERLAP,
    parse_strava_activities_task,
    run_scheduled_strava_sync,
)
from core.models import UserProfile


class ScheduledStravaSyncTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="skier", email="s@example.com", password="x")
        SocialAccount.objects.create(user=self.user, provider="strava", uid="123")
        self.row = StravaSyncSettings.objects.create(enable_scheduled_sync=True, schedule_every_minutes=15)

    def run_sync(self, **kwargs):
        with mock.patch("activities.tasks.sync_user_activities_task.apply_async") as queue:
            result = run_scheduled_strava_sync(**kwargs)
        self.row.refresh_from_db()
        return result, queue

    def test_beat_ticks_every_five_minutes_without_storing_results(self):
        from activities.tasks import scheduled_strava_sync

        entry = next(
            e for e in settings.CELERY_BEAT_SCHEDULE.values() if e["task"] == "activities.tasks.scheduled_strava_sync"
        )
        self.assertEqual(entry["schedule"], 300.0)
        self.assertTrue(scheduled_strava_sync.ignore_result)

    def test_due_on_the_tick_just_before_the_interval_ends(self):
        # Previous sweep finished a few seconds after its tick: the tick 15 minutes later must still run it
        self.row.last_run_at = timezone.now() - timedelta(minutes=14, seconds=50)
        self.row.save()
        _, queue = self.run_sync()
        queue.assert_called_once()

    def test_not_due_a_full_tick_early(self):
        self.row.last_run_at = timezone.now() - timedelta(minutes=10)
        self.row.save()
        result, queue = self.run_sync()
        self.assertEqual(result, "Scheduled sync not due.")
        queue.assert_not_called()

    def test_interval_rounds_up_to_whole_ticks(self):
        # 7 minutes rounds up to 10: not due at the 5-minute tick, due at the 10-minute one
        self.row.schedule_every_minutes = 7
        self.row.last_run_at = timezone.now() - timedelta(minutes=5)
        self.row.save()
        result, queue = self.run_sync()
        self.assertEqual(result, "Scheduled sync not due.")
        queue.assert_not_called()

        self.row.last_run_at = timezone.now() - timedelta(minutes=9, seconds=50)
        self.row.save()
        _, queue = self.run_sync()
        queue.assert_called_once()

    def test_second_invocation_reads_fresh_settings_and_does_not_requeue(self):
        _, first = self.run_sync()
        first.assert_called_once()
        result, second = self.run_sync()
        self.assertEqual(result, "Scheduled sync not due.")
        second.assert_not_called()

    def test_lock_released_after_early_return(self):
        self.row.enable_scheduled_sync = False
        self.row.save()
        self.run_sync()
        self.assertFalse(cache.get(SCHEDULED_SYNC_LOCK_KEY))

    def test_interval_below_five_minutes_is_rejected(self):
        from django.core.exceptions import ValidationError

        self.row.schedule_every_minutes = 1
        with self.assertRaises(ValidationError):
            self.row.full_clean()

    def test_disabled_does_nothing(self):
        self.row.enable_scheduled_sync = False
        self.row.save()
        result, queue = self.run_sync()
        self.assertEqual(result, "Scheduled sync disabled.")
        queue.assert_not_called()

    def test_enabled_queues_users_and_records_status(self):
        result, queue = self.run_sync()
        queue.assert_called_once_with(args=(self.user.id,), countdown=0)
        self.assertIsNotNone(self.row.last_run_at)
        self.assertIsNotNone(self.row.last_success_at)
        self.assertEqual(self.row.last_users_queued, 1)
        self.assertEqual(self.row.consecutive_failures, 0)

    def test_not_due_until_interval_elapsed(self):
        self.row.last_run_at = timezone.now() - timedelta(minutes=5)
        self.row.save()
        result, queue = self.run_sync()
        self.assertEqual(result, "Scheduled sync not due.")
        queue.assert_not_called()

        self.row.last_run_at = timezone.now() - timedelta(minutes=16)
        self.row.save()
        _, queue = self.run_sync()
        queue.assert_called_once()

    def test_interval_change_applies_without_restart(self):
        self.row.last_run_at = timezone.now() - timedelta(minutes=6)
        self.row.schedule_every_minutes = 5
        self.row.save()
        _, queue = self.run_sync()
        queue.assert_called_once()

    def test_manual_run_ignores_toggle_and_interval(self):
        self.row.enable_scheduled_sync = False
        self.row.last_run_at = timezone.now()
        self.row.save()
        _, queue = self.run_sync(manual=True)
        queue.assert_called_once()

    def test_overlapping_run_is_skipped(self):
        cache.add(SCHEDULED_SYNC_LOCK_KEY, True)
        result, queue = self.run_sync()
        self.assertEqual(result, "Scheduled sync already running.")
        queue.assert_not_called()

    def test_failure_is_recorded(self):
        with (
            mock.patch("activities.tasks.iter_strava_users", side_effect=RuntimeError("db down")),
            self.assertRaises(RuntimeError),
        ):
            run_scheduled_strava_sync()
        self.row.refresh_from_db()
        self.assertEqual(self.row.consecutive_failures, 1)
        self.assertIn("db down", self.row.last_error)
        self.assertIsNone(self.row.last_success_at)
        self.assertFalse(cache.get(SCHEDULED_SYNC_LOCK_KEY))

    def test_users_are_staggered(self):
        other = User.objects.create_user(username="other", email="o@example.com", password="x")
        SocialAccount.objects.create(user=other, provider="strava", uid="456")
        _, queue = self.run_sync()
        self.assertEqual(sorted(c.kwargs["countdown"] for c in queue.call_args_list), [0, 10])


class ParseStravaActivitiesReconcileTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="skier", email="s@example.com", password="x")
        self.profile, _ = UserProfile.objects.get_or_create(user=self.user)
        self.last_sync = timezone.now() - timedelta(hours=1)
        self.profile.last_strava_sync = self.last_sync
        self.profile.save()

    def test_rescans_overlap_and_skips_already_imported(self):
        from activities.models import Activity

        existing = SimpleNamespace(id=111, type="AlpineSki")
        new = SimpleNamespace(id=222, type="AlpineSki")
        with (
            mock.patch("activities.tasks.load_activities", return_value=[existing, new]) as load,
            mock.patch("activities.tasks.sync_strava_activity_task.delay") as sync_one,
            mock.patch.object(
                Activity.objects, "filter", side_effect=lambda **kw: mock.Mock(exists=lambda: kw["strava_id"] == 111)
            ),
        ):
            parse_strava_activities_task(self.user.id)

        self.assertEqual(load.call_args.kwargs["after"], self.last_sync - SYNC_RECONCILE_OVERLAP)
        sync_one.assert_called_once_with(self.user.id, 222, False)
        self.profile.refresh_from_db()
        self.assertGreater(self.profile.last_strava_sync, self.last_sync)
