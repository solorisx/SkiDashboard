from datetime import datetime, timedelta, timezone
from functools import partialmethod
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.core import mail
from django.test import TestCase, override_settings

from activities.activity_parser import (
    ActivityParser,
    ActivityParserConfig,
    ProfileManager,
    process_track,
    sync_strava_activity,
)
from activities.ingest.track import Track, TrackPoint, track_to_streams
from activities.models import Activity, ActivitySource, Lap
from activities.tasks import send_activity_summary_email_task
from core.models import UserProfile
from osm.models import SkiArea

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


def admin_email_on():
    """Parsers built from here on send the admin's performance email, which is off by default."""
    init = partialmethod(ActivityParserConfig.__init__, NOTIFY_ADMIN=True)
    return patch.object(ActivityParserConfig, "__init__", init)


class ProcessTrackTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        self.email = self._patch("activities.tasks.send_activity_summary_email_task.delay")
        self.write_back = self._patch("activities.tasks.update_strava_description_task.delay")
        self.badges = self._patch("activities.activity_parser.assign_badges")
        self._patch("activities.tasks.refresh_badges_task.delay")  # no broker here

    def _patch(self, target, attribute=None):
        patcher = patch.object(target, attribute) if attribute else patch(target)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def process(self, *args, **kwargs):
        """``process_track``, with what it queues for after the commit."""
        with self.captureOnCommitCallbacks(execute=True):
            return process_track(*args, **kwargs)

    def reset_mocks(self):
        for mock in (self.email, self.write_back, self.badges):
            mock.reset_mock()

    def test_create(self):
        track = make_track()
        activity = self.process(self.user, track)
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
        activity = self.process(self.user, make_track(name="Morning", timezone="Europe/Zurich"))
        self.assertEqual((activity.name, activity.timezone), ("Morning", "Europe/Zurich"))

        # Falls back to the latest activity's timezone, and names by the local date there
        other = self.process(self.user, make_track("def"))
        self.assertEqual((other.name, other.timezone), ("Ski day 2026-01-11", "Europe/Zurich"))

    def test_optional_point_values_absent(self):
        track = make_track()
        track.points = [TrackPoint(time=p.time, lat=p.lat, lon=p.lon, altitude=p.altitude) for p in track.points]
        track.device = {}
        activity = self.process(self.user, track)
        self.assertIsNone(activity.max_speed)
        self.assertIsNone(activity.avg_heart_rate)
        self.assertIsNone(activity.max_heart_rate)
        self.assertIsNone(activity.device_name)

    def test_not_final(self):
        self.process(self.user, make_track(), final=False, notify=True)
        self.email.assert_not_called()
        self.badges.assert_not_called()
        self.write_back.assert_not_called()

    def test_admin_email_only_on_final_runs(self):
        notify_admin = self._patch(ProfileManager, "notify_admin")
        with admin_email_on():
            activity = self.process(self.user, make_track(), final=False)
            notify_admin.assert_not_called()
            with self.captureOnCommitCallbacks(execute=True):
                process_track(self.user, make_track(), activity=activity)
                notify_admin.assert_not_called()  # not before the commit
            notify_admin.assert_called_once()

    def test_no_admin_email_by_default(self):
        notify_admin = self._patch(ProfileManager, "notify_admin")
        self.process(self.user, make_track())
        notify_admin.assert_not_called()

    def test_notify_on_existing_activity(self):
        activity = self.process(self.user, make_track(), final=False)
        self.process(self.user, make_track(), activity=activity, notify=True)
        self.email.assert_called_once()

    def test_notify_false(self):
        self.process(self.user, make_track(), notify=False)
        self.email.assert_not_called()

    def test_reprocess_in_place(self):
        activity = self.process(self.user, make_track())
        activity.name = "Renamed"
        activity.save()
        old_laps = set(Lap.objects.values_list("id", flat=True))
        self.reset_mocks()

        result = self.process(self.user, make_track(), activity=activity)

        self.assertEqual((result.id, result.version, result.name), (activity.id, 2, "Renamed"))
        self.assertEqual(Activity.objects.count(), 1)
        self.assertEqual(ActivitySource.objects.count(), 1)
        self.assertEqual(result.laps.count(), len(old_laps))
        self.assertFalse(old_laps & set(Lap.objects.values_list("id", flat=True)))
        self.email.assert_not_called()
        self.write_back.assert_not_called()
        self.badges.assert_called_once()

    def test_other_users_activity(self):
        activity = self.process(self.user, make_track())
        other = User.objects.create_user("b", "b@example.com")
        with self.assertRaises(ValueError):
            process_track(other, make_track(), activity=activity, force=True)
        activity.refresh_from_db()
        self.assertEqual(activity.version, 1)

    def test_manually_modified(self):
        activity = self.process(self.user, make_track())
        Activity.objects.filter(pk=activity.pk).update(
            manually_modified=True, strava_description_updated=True, name="Mine"
        )
        lap_ids = list(Lap.objects.values_list("id", flat=True))
        self.reset_mocks()

        # the caller's instance is stale: the flag is read from the database
        result = self.process(self.user, make_track(), activity=activity)
        self.assertEqual(result.version, 1)
        self.assertEqual(list(Lap.objects.values_list("id", flat=True)), lap_ids)
        self.badges.assert_not_called()
        result.refresh_from_db()
        self.assertEqual((result.manually_modified, result.strava_description_updated), (True, True))

        result = self.process(self.user, make_track(), activity=activity, force=True)
        result.refresh_from_db()
        self.assertEqual((result.version, result.name), (2, "Mine"))
        self.assertEqual((result.manually_modified, result.strava_description_updated), (False, False))

    def test_invalid_track(self):
        one_point = make_track()
        one_point.points = one_point.points[:1]
        for track in (make_track(external_id=""), make_track(external_id=None), one_point):
            with self.assertRaises(ValueError):
                self.process(self.user, track)
        self.assertEqual(Activity.objects.count(), 0)

    def test_failure_rolls_back(self):
        self.badges.side_effect = RuntimeError("boom")
        with self.assertRaises(RuntimeError):
            self.process(self.user, make_track())
        self.assertEqual(Activity.objects.count(), 0)
        self.assertEqual(ActivitySource.objects.count(), 0)
        self.assertEqual(Lap.objects.count(), 0)


@override_settings(DEFAULT_FROM_EMAIL="from@example.com")
class NoSkiAreaTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        UserProfile.objects.update_or_create(user=self.user, defaults={"opt_in_summary_email": True})
        # Run the queued email task here: there is no worker
        patcher = patch.object(send_activity_summary_email_task, "delay", send_activity_summary_email_task)
        patcher.start()
        self.addCleanup(patcher.stop)
        for task in ("refresh_badges_task", "update_strava_description_task"):  # no broker here
            patcher = patch(f"activities.tasks.{task}.delay")
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_summary_email_is_sent(self):
        with self.captureOnCommitCallbacks(execute=True):
            activity = process_track(self.user, make_track())

        self.assertIsNone(activity.ski_area)
        self.assertEqual([m.to for m in mail.outbox], [["a@example.com"]])
        message = mail.outbox[0]
        self.assertEqual(message.subject, "Your ski day on 10 January 2026")
        self.assertIn("10 January 2026", message.body)
        html = message.alternatives[0][0]
        for text in (message.body, html):
            self.assertNotIn("📍", text)
            self.assertNotIn("Covered by Season Pass", text)
            self.assertNotIn("lifts used", text)

    def test_summary_email_names_the_ski_area(self):
        with self.captureOnCommitCallbacks(execute=True):
            activity = process_track(self.user, make_track())
        activity.ski_area = SkiArea.objects.create(osm_id=1, name="Test Area")
        mail.outbox.clear()

        ActivityParser().send_activity_summary_email(activity)

        self.assertEqual(mail.outbox[0].subject, "Your ski day at Test Area")
        self.assertIn("\nYour ski day at Test Area\n10 January 2026\n", mail.outbox[0].body)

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
            self.captureOnCommitCallbacks(execute=True),
        ):
            activity = sync_strava_activity(self.user, "42")

        self.assertIsNone(activity.ski_area)
        self.assertEqual(Activity.objects.get(pk=activity.pk).strava_id, 42)
        # From the streams, not the summary: two runs of 556 m in 250 s
        self.assertAlmostEqual(activity.total_distance, 1112, delta=1)
        self.assertAlmostEqual(activity.avg_speed, activity.total_distance / 500)
        self.assertEqual(len(mail.outbox), 1)


def square(lat, lon, half=0.05):
    ring = [(lon - half, lat - half), (lon + half, lat - half), (lon + half, lat + half), (lon - half, lat + half)]
    return MultiPolygon(Polygon(ring + ring[:1]), srid=4326)


def strava_day():
    return SimpleNamespace(
        type="AlpineSki",
        name="Strava day",
        start_date_local=START.replace(tzinfo=None),
        start_date=START,
        timezone=None,
        map=SimpleNamespace(summary_polyline=None),
        elapsed_time=1000,
        moving_time=900,
        max_speed=10.0,
        calories=None,
        average_heartrate=None,
        max_heartrate=None,
        device_name=None,
    )


class KeptSkiAreaTests(TestCase):
    """A day parsed again keeps its ski area, unless the parse is forced."""

    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        # Its own user: the same times would attach a Strava day to the file's day
        self.strava_user = User.objects.create_user("s", "s@example.com")
        self._patch("osm.models.get_country_code").return_value = None  # no lookup online
        self.completeness = self._patch("activities.activity_parser.completeness")
        self.completeness.calculate_ski_area_completeness.return_value = None
        self.badges = self._patch("activities.activity_parser.assign_badges")
        for task in ("send_activity_summary_email_task", "update_strava_description_task", "refresh_badges_task"):
            self._patch(f"activities.tasks.{task}.delay")  # no broker here
        self.load = self._patch("activities.activity_parser.load_activity")
        self.load.return_value = strava_day()
        self._patch("activities.activity_parser.load_activity_streams").return_value = track_to_streams(make_track())
        self.old = SkiArea.objects.create(osm_id=1, name="Old", geom=square(46.0, 8.0))

    def _patch(self, target):
        patcher = patch(target)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def move_area(self):
        """The map now draws another area around the start, and the old one elsewhere."""
        self.old.geom = square(47.0, 9.0)
        self.old.save()
        return SkiArea.objects.create(osm_id=2, name="New", geom=square(46.0, 8.0))

    def from_file(self, activity=None, **kwargs):
        with self.captureOnCommitCallbacks(execute=True):
            return process_track(self.user, make_track(), activity=activity, **kwargs)

    def from_strava(self, activity=None, **kwargs):
        with self.captureOnCommitCallbacks(execute=True):
            return sync_strava_activity(self.strava_user, "42", update=activity is not None, **kwargs)

    def assert_area(self, activity, area):
        activity.refresh_from_db()
        self.assertEqual(activity.ski_area, area)

    def test_kept(self):
        days = [(parse, parse()) for parse in (self.from_file, self.from_strava)]
        self.move_area()
        for parse, activity in days:
            with self.subTest(parse.__name__):
                self.assert_area(activity, self.old)
                self.completeness.reset_mock()
                self.badges.reset_mock()

                with patch.object(ActivityParser, "_find_ski_area") as find:
                    result = parse(activity)

                find.assert_not_called()
                self.assertEqual(result.version, activity.version + 1)
                self.assert_area(activity, self.old)
                # Completeness and badges see the kept area; cost reads the same stored field
                calls = self.completeness.calculate_ski_area_completeness.call_args_list
                self.assertTrue(calls)
                self.assertEqual({call.kwargs["ski_area"] for call in calls}, {self.old})
                self.assertEqual(self.badges.call_args.args[0].ski_area, self.old)

    def test_forced(self):
        days = [(parse, parse()) for parse in (self.from_file, self.from_strava)]
        new = self.move_area()
        for parse, activity in days:
            with self.subTest(parse.__name__):
                parse(activity, force=True)
                self.assert_area(activity, new)

    def test_a_stored_day_without_an_area_gets_one(self):
        days = [(parse, parse()) for parse in (self.from_file, self.from_strava)]
        Activity.objects.update(ski_area=None)
        new = self.move_area()
        for parse, activity in days:
            with self.subTest(parse.__name__):
                parse(activity)
                self.assert_area(activity, new)

    def test_a_new_day_gets_the_found_area(self):
        new = self.move_area()
        for parse in (self.from_file, self.from_strava):
            with self.subTest(parse.__name__):
                self.assert_area(parse(), new)
                Activity.objects.all().delete()

    def test_an_update_of_a_day_not_stored_yet(self):
        new = self.move_area()
        with self.captureOnCommitCallbacks(execute=True):
            activity = sync_strava_activity(self.strava_user, "42", update=True)
        self.assert_area(activity, new)

    def test_without_a_row_from_the_caller(self):
        # What compare_parse does
        self.from_strava()
        self.move_area()
        streams = track_to_streams(make_track())

        result, created = ActivityParser()._process_strava_activity(
            strava_day(), streams, self.strava_user, 42, update=True
        )

        self.assertFalse(created)
        self.assert_area(result, self.old)
