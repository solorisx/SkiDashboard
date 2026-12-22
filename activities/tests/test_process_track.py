from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings

from activities.activity_parser import ActivityParser, ProfileManager, process_track, sync_strava_activity
from activities.ingest.track import Track, TrackPoint, track_to_streams
from activities.models import Activity, ActivitySource, Lap
from core.models import UserProfile

User = get_user_model()

# 23:30 UTC is already the next day in Zurich
START = datetime(2026, 1, 10, 23, 30, tzinfo=timezone.utc)


def make_track(external_id="abc", **kwargs):
    """Two runs: up and down twice, 1200-1600 m, one point every 5 s."""
    ramp = [1200 + i * 8 for i in range(51)]
    altitudes = ramp + ramp[-2::-1] + ramp[1:] + ramp[-2::-1]
    points = [
        TrackPoint(
            time=START + timedelta(seconds=5 * i),
            lat=46.0 + i * 0.0001,
            lon=8.0,
            altitude=float(altitude),
            speed=float(i % 10),
            heart_rate=100 + (i % 2) * 20,
        )
        for i, altitude in enumerate(altitudes)
    ]
    defaults = dict(provider="file", external_id=external_id, points=points, device={"creator": "Watch"})
    defaults.update(kwargs)
    return Track(**defaults)


class ProcessTrackTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        self.email = self._patch(ActivityParser, "send_activity_summary_email")
        self.write_back = self._patch(ActivityParser, "update_strava_description")
        self.badges = self._patch("activities.activity_parser.assign_badges")

    def _patch(self, target, attribute=None):
        patcher = patch.object(target, attribute) if attribute else patch(target)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def reset_mocks(self):
        for mock in (self.email, self.write_back, self.badges):
            mock.reset_mock()

    def test_create(self):
        track = make_track()
        activity = process_track(self.user, track)
        activity.refresh_from_db()

        self.assertEqual(activity.name, "Ski day 2026-01-10")  # no timezone known: UTC date
        self.assertEqual(activity.type, "AlpineSki")
        self.assertEqual(activity.start_time, START)
        self.assertEqual(activity.timestamp, START)
        self.assertIsNone(activity.timezone)
        self.assertIsNone(activity.strava_id)
        self.assertIsNone(activity.summary_polyline)
        self.assertIsNone(activity.polyline)
        self.assertEqual(activity.total_elapsed_time, track.duration)
        self.assertEqual(activity.total_timer_time, track.duration)
        # Two runs of 50 steps of 0.0001 degrees latitude, 5 s each; the lifts don't count
        self.assertAlmostEqual(activity.total_distance, 1112, delta=1)
        self.assertAlmostEqual(activity.avg_speed, activity.total_distance / 500)
        self.assertEqual(activity.max_speed, 9.0)
        self.assertEqual(activity.avg_heart_rate, 110)
        self.assertEqual(activity.max_heart_rate, 120)
        self.assertEqual(activity.device_name, "Watch")
        self.assertEqual((activity.start_position.x, activity.start_position.y), (8.0, 46.0))
        self.assertEqual(activity.version, 1)
        self.assertEqual(activity.laps.count(), 2)
        self.assertEqual(activity.num_laps, activity.laps.count())
        self.assertIsNotNone(activity.processed_on)

        source = ActivitySource.objects.get()
        self.assertEqual((source.activity, source.provider, source.external_id), (activity, "file", "abc"))
        self.assertTrue(source.canonical)
        self.email.assert_called_once()
        self.badges.assert_called_once()
        self.write_back.assert_not_called()

    def test_track_name_and_timezone(self):
        activity = process_track(self.user, make_track(name="Morning", timezone="Europe/Zurich"))
        self.assertEqual((activity.name, activity.timezone), ("Morning", "Europe/Zurich"))

        # Falls back to the latest activity's timezone, and names by the local date there
        other = process_track(self.user, make_track("def"))
        self.assertEqual((other.name, other.timezone), ("Ski day 2026-01-11", "Europe/Zurich"))

    def test_optional_point_values_absent(self):
        track = make_track()
        track.points = [TrackPoint(time=p.time, lat=p.lat, lon=p.lon, altitude=p.altitude) for p in track.points]
        track.device = {}
        activity = process_track(self.user, track)
        self.assertIsNone(activity.max_speed)
        self.assertIsNone(activity.avg_heart_rate)
        self.assertIsNone(activity.max_heart_rate)
        self.assertIsNone(activity.device_name)

    def test_not_final(self):
        process_track(self.user, make_track(), final=False, notify=True)
        self.email.assert_not_called()
        self.badges.assert_not_called()
        self.write_back.assert_not_called()

    def test_admin_email_only_on_final_runs(self):
        notify_admin = self._patch(ProfileManager, "notify_admin")
        activity = process_track(self.user, make_track(), final=False)
        notify_admin.assert_not_called()
        process_track(self.user, make_track(), activity=activity)
        notify_admin.assert_called_once()

    def test_notify_on_existing_activity(self):
        activity = process_track(self.user, make_track(), final=False)
        process_track(self.user, make_track(), activity=activity, notify=True)
        self.email.assert_called_once()

    def test_notify_false(self):
        process_track(self.user, make_track(), notify=False)
        self.email.assert_not_called()

    def test_reprocess_in_place(self):
        activity = process_track(self.user, make_track())
        activity.name = "Renamed"
        activity.save()
        old_laps = set(Lap.objects.values_list("id", flat=True))
        self.reset_mocks()

        result = process_track(self.user, make_track(), activity=activity)

        self.assertEqual((result.id, result.version, result.name), (activity.id, 2, "Renamed"))
        self.assertEqual(Activity.objects.count(), 1)
        self.assertEqual(ActivitySource.objects.count(), 1)
        self.assertEqual(result.laps.count(), len(old_laps))
        self.assertFalse(old_laps & set(Lap.objects.values_list("id", flat=True)))
        self.email.assert_not_called()
        self.write_back.assert_not_called()
        self.badges.assert_called_once()

    def test_other_users_activity(self):
        activity = process_track(self.user, make_track())
        other = User.objects.create_user("b", "b@example.com")
        with self.assertRaises(ValueError):
            process_track(other, make_track(), activity=activity, force=True)
        activity.refresh_from_db()
        self.assertEqual(activity.version, 1)

    def test_manually_modified(self):
        activity = process_track(self.user, make_track())
        Activity.objects.filter(pk=activity.pk).update(
            manually_modified=True, strava_description_updated=True, name="Mine"
        )
        lap_ids = list(Lap.objects.values_list("id", flat=True))
        self.reset_mocks()

        # the caller's instance is stale: the flag is read from the database
        result = process_track(self.user, make_track(), activity=activity)
        self.assertEqual(result.version, 1)
        self.assertEqual(list(Lap.objects.values_list("id", flat=True)), lap_ids)
        self.badges.assert_not_called()
        result.refresh_from_db()
        self.assertEqual((result.manually_modified, result.strava_description_updated), (True, True))

        result = process_track(self.user, make_track(), activity=activity, force=True)
        result.refresh_from_db()
        self.assertEqual((result.version, result.name), (2, "Mine"))
        self.assertEqual((result.manually_modified, result.strava_description_updated), (False, False))

    def test_invalid_track(self):
        one_point = make_track()
        one_point.points = one_point.points[:1]
        for track in (make_track(external_id=""), make_track(external_id=None), one_point):
            with self.assertRaises(ValueError):
                process_track(self.user, track)
        self.assertEqual(Activity.objects.count(), 0)

    def test_failure_rolls_back(self):
        self.badges.side_effect = RuntimeError("boom")
        with self.assertRaises(RuntimeError):
            process_track(self.user, make_track())
        self.assertEqual(Activity.objects.count(), 0)
        self.assertEqual(ActivitySource.objects.count(), 0)
        self.assertEqual(Lap.objects.count(), 0)


@override_settings(DEFAULT_FROM_EMAIL="from@example.com")
class NoSkiAreaTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        UserProfile.objects.update_or_create(user=self.user, defaults={"opt_in_summary_email": True})
        patcher = patch.object(ProfileManager, "notify_admin")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_summary_email_is_sent(self):
        activity = process_track(self.user, make_track())

        self.assertIsNone(activity.ski_area)
        self.assertEqual([m.to for m in mail.outbox], [["a@example.com"]])
        message = mail.outbox[0]
        self.assertIn("Your ski activity on 10 January 2026", message.body)
        html = message.alternatives[0][0]
        for text in (message.body, html):
            self.assertNotIn("📍", text)
            self.assertNotIn("Covered by Season Pass", text)
            self.assertNotIn("lifts used", text)

    def test_strava_import(self):
        streams = track_to_streams(make_track())
        strava_activity = SimpleNamespace(
            type="AlpineSki",
            name="Strava day",
            start_date_local=START.replace(tzinfo=None),
            start_date=START,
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
        )
        with (
            patch("activities.activity_parser.load_activity", return_value=strava_activity),
            patch("activities.activity_parser.load_activity_streams", return_value=streams),
        ):
            activity = sync_strava_activity(self.user, "42")

        self.assertIsNone(activity.ski_area)
        self.assertEqual(Activity.objects.get(pk=activity.pk).strava_id, 42)
        # From the streams, not the summary: two runs of 556 m in 250 s
        self.assertAlmostEqual(activity.total_distance, 1112, delta=1)
        self.assertAlmostEqual(activity.avg_speed, activity.total_distance / 500)
        self.assertEqual(len(mail.outbox), 1)
