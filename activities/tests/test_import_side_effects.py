"""Emails and the Strava write-back of an import run after its commit, as tasks."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from activities.activity_parser import ActivityParser, process_track, sync_strava_activity
from activities.ingest.track import track_to_streams
from activities.models import Activity, Lap, LiftRide
from activities.strava_interface import StravaWritePermissionError
from activities.tasks import send_activity_summary_email_task, update_strava_description_task
from activities.tests.test_process_track import START, make_track
from core.models import UserProfile
from osm.models import Aerialway

User = get_user_model()


@override_settings(DEFAULT_FROM_EMAIL="from@example.com")
class ImportSideEffectTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        UserProfile.objects.update_or_create(
            user=self.user, defaults={"opt_in_summary_email": True, "opt_in_strava_write": True}
        )
        account = SocialAccount.objects.create(user=self.user, provider="strava", uid="1")
        app = SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        SocialToken.objects.create(app=app, account=account, token="t", expires_at=timezone.now() + timedelta(days=1))
        strava_activity = SimpleNamespace(
            type="AlpineSki",
            name="Strava day",
            start_date=START,
            start_date_local=START.replace(tzinfo=None),
            timezone=None,
            map=SimpleNamespace(summary_polyline=None),
            elapsed_time=1000,
            moving_time=900,
            distance=2000.0,
            total_elevation_gain=800.0,
            average_speed=2.0,
            max_speed=10.0,
            calories=None,
            average_heartrate=None,
            max_heartrate=None,
            device_name=None,
            description="",
        )
        self._patch("activities.activity_parser.load_activity", return_value=strava_activity)
        self._patch("activities.activity_parser.load_activity_streams", return_value=track_to_streams(make_track()))
        self.put = self._patch("activities.activity_parser.update_activity_description", return_value=True)
        self.write_back = self._patch("activities.tasks.update_strava_description_task.delay")
        self.email = self._patch("activities.tasks.send_activity_summary_email_task.delay")
        self._patch("activities.tasks.refresh_badges_task.delay")

    def _patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def add_lift_ride(self, activity):
        """Without one the description would not change, and nothing is written."""
        lift = Aerialway.objects.create(aerialway="gondola", name="Gondola")
        LiftRide.objects.create(lap=activity.laps.first(), aerialway=lift, uphill=True, timestamp=activity.start_time)

    def assert_nothing_queued(self):
        self.write_back.assert_not_called()
        self.email.assert_not_called()
        self.put.assert_not_called()
        self.assertEqual(mail.outbox, [])

    def reset(self):
        for mock in (self.write_back, self.email):
            mock.reset_mock()

    def test_import_queues_both_only_after_commit(self):
        with self.captureOnCommitCallbacks(execute=True):
            activity = sync_strava_activity(self.user, "42")
            self.assert_nothing_queued()

        self.write_back.assert_called_once_with(activity.id)
        self.email.assert_called_once_with(activity.id)

    def test_failed_import_queues_neither(self):
        finalize = ActivityParser._finalize_activity_processing

        def fail_afterwards(*args, **kwargs):
            finalize(*args, **kwargs)
            raise RuntimeError("boom")

        with (
            self.captureOnCommitCallbacks(execute=True),
            patch.object(ActivityParser, "_finalize_activity_processing", autospec=True, side_effect=fail_afterwards),
            self.assertRaises(RuntimeError),
        ):
            sync_strava_activity(self.user, "42")

        self.assertEqual(Activity.objects.count(), 0)
        self.assert_nothing_queued()

    def test_failing_queue_keeps_the_import(self):
        self.write_back.side_effect = self.email.side_effect = OSError("broker down")

        with self.assertLogs("django.test", "ERROR"), self.captureOnCommitCallbacks(execute=True):
            activity = sync_strava_activity(self.user, "42")

        self.email.assert_called_once_with(activity.id)  # the first failure does not stop the second
        self.assertEqual(Lap.objects.filter(activity=activity).count(), 2)

    def test_failing_task_keeps_the_import(self):
        # As a worker would run them, after the commit
        self.write_back.side_effect = lambda activity_id: update_strava_description_task.apply(args=(activity_id,))
        self.email.side_effect = lambda activity_id: send_activity_summary_email_task.apply(args=(activity_id,))

        with (
            patch.object(ActivityParser, "update_strava_description", side_effect=RuntimeError("boom")) as describe,
            patch.object(ActivityParser, "send_activity_summary_email", side_effect=RuntimeError("boom")) as send,
            self.captureOnCommitCallbacks(execute=True),
        ):
            activity = sync_strava_activity(self.user, "42")

        describe.assert_called_once()
        send.assert_called_once()
        self.assertEqual(Lap.objects.filter(activity=activity).count(), 2)

    def test_tasks_write_and_send(self):
        with self.captureOnCommitCallbacks(execute=True):
            activity = sync_strava_activity(self.user, "42")
        self.add_lift_ride(activity)

        update_strava_description_task(activity.id)
        send_activity_summary_email_task(activity.id)

        self.put.assert_called_once()
        self.assertEqual([m.to for m in mail.outbox], [["a@example.com"]])

    def test_missing_write_scope(self):
        self.put.side_effect = StravaWritePermissionError("missing")
        with self.captureOnCommitCallbacks(execute=True):
            activity = sync_strava_activity(self.user, "42")
        self.add_lift_ride(activity)

        update_strava_description_task(activity.id)

        self.assertFalse(UserProfile.objects.get(user=self.user).opt_in_strava_write)

    def test_reprocessing_queues_only_the_write_back(self):
        with self.captureOnCommitCallbacks(execute=True):
            activity = sync_strava_activity(self.user, "42")
        self.reset()

        with self.captureOnCommitCallbacks(execute=True):
            sync_strava_activity(self.user, "42", update=True)

        self.write_back.assert_called_once_with(activity.id)
        self.email.assert_not_called()

    def test_reprocessing_without_write_back_queues_nothing(self):
        with self.captureOnCommitCallbacks(execute=True):
            sync_strava_activity(self.user, "42")
        self.reset()

        with self.captureOnCommitCallbacks(execute=True):
            ActivityParser().sync_strava_activity(self.user, "42", update=True, write_back=False)

        self.assert_nothing_queued()

    def test_process_track(self):
        with self.captureOnCommitCallbacks(execute=True):
            activity = process_track(self.user, make_track())
        self.email.assert_called_once_with(activity.id)
        self.write_back.assert_not_called()

        self.reset()
        with self.captureOnCommitCallbacks(execute=True):
            process_track(self.user, make_track(), activity=activity)
            process_track(self.user, make_track("def"), notify=False)
            process_track(self.user, make_track("ghi"), final=False, notify=True)
        self.assert_nothing_queued()

    def test_email_task_for_a_deleted_activity(self):
        with patch.object(ActivityParser, "send_activity_summary_email") as send:
            send_activity_summary_email_task(0)
        send.assert_not_called()
