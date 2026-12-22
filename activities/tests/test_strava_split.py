"""Strava days are split into laps by elevation, like uploads; device laps are not read."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from activities.activity_parser import ActivityParser, ProfileManager, process_track, sync_strava_activity
from activities.ingest.track import Track, track_to_streams
from activities.models import LiftRide
from activities.tests.regression.resort import build_resort
from activities.tests.regression.tracks import day

User = get_user_model()

SUMMARY_DISTANCE = 12345.0


def strava_summary(track):
    seconds = track.duration.total_seconds()
    return SimpleNamespace(
        type="AlpineSki",
        name="Synthetic day",
        start_date=track.start_time,
        start_date_local=(track.start_time + timedelta(hours=1)).replace(tzinfo=None),
        timezone="(GMT+01:00) Europe/Zurich",
        map=SimpleNamespace(summary_polyline=None),
        elapsed_time=seconds,
        moving_time=seconds,
        distance=SUMMARY_DISTANCE,
        total_elevation_gain=0.0,
        average_speed=5.0,
        max_speed=None,
        calories=None,
        average_heartrate=None,
        max_heartrate=None,
        device_name=None,
    )


def with_sensors(track):
    """Speed 1..20 m/s and heart rate 100..139, cycling by sample."""
    points = [replace(p, speed=float(1 + i % 20), heart_rate=100 + i % 40) for i, p in enumerate(track.points)]
    return Track(provider=track.provider, external_id=track.external_id, points=points)


def kilometre_laps(streams):
    """Device laps of 1 km, as Strava reports them."""
    distance, time = streams["distance"].data, streams["time"].data
    starts = [0]
    for i, metres in enumerate(distance):
        if metres - distance[starts[-1]] >= 1000:
            starts.append(i)
    starts.append(len(distance) - 1)
    return [
        SimpleNamespace(
            lap_index=index,
            start_index=start,
            end_index=end,
            elapsed_time=time[end] - time[start],
            moving_time=time[end] - time[start],
            distance=distance[end] - distance[start],
            total_elevation_gain=0.0,
            average_speed=5.0,
            max_speed=None,
            average_heartrate=None,
            max_heartrate=None,
        )
        for index, (start, end) in enumerate(zip(starts, starts[1:]), 1)
    ]


class StravaSplitTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        build_resort()

    def setUp(self):
        cache.clear()  # lift graphs are cached across parser instances
        for target, attribute in (
            (ActivityParser, "send_activity_summary_email"),
            (ActivityParser, "update_strava_description"),
            (ProfileManager, "notify_admin"),
        ):
            self._patch(patch.object(target, attribute))
        self._patch(patch("activities.activity_parser.assign_badges"))
        self.user = User.objects.create_user("skier", "skier@example.com")

    def _patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def import_day(self, track, streams=None, update=False):
        streams = streams or track_to_streams(track)
        with (
            patch("activities.activity_parser.load_activity", return_value=strava_summary(track)),
            patch("activities.activity_parser.load_activity_streams", return_value=streams),
            # create=True: the parser no longer imports the loader
            patch(
                "activities.activity_parser.load_activity_laps", create=True, return_value=kilometre_laps(streams)
            ) as load_laps,
        ):
            activity = sync_strava_activity(self.user, "1", update=update)
        load_laps.assert_not_called()
        activity.refresh_from_db()
        return activity

    def laps(self, activity):
        return list(activity.laps.order_by("lap_index"))

    def lifts(self, activity):
        rides = LiftRide.objects.filter(lap__activity=activity, uphill=True).order_by("timestamp", "id")
        return [ride.aerialway.name for ride in rides]


class StravaSplitTests(StravaSplitTestCase):
    def test_one_kilometre_device_laps_do_not_decide_the_laps(self):
        track = day("device_laps")
        self.assertGreater(len(kilometre_laps(track_to_streams(track))), 2)

        activity = self.import_day(track)

        self.assertEqual(len(self.laps(activity)), 2)
        self.assertEqual(self.lifts(activity), ["Alpha Gondola", "Alpha Gondola"])

    def test_day_with_one_lap_per_run_keeps_its_counts(self):
        activity = self.import_day(day("gondola_and_chair"))

        self.assertEqual(len(self.laps(activity)), 2)
        self.assertEqual(self.lifts(activity), ["Alpha Gondola", "Bravo East"])

    def test_total_distance_is_the_sum_of_the_laps(self):
        activity = self.import_day(day("device_laps"))

        self.assertAlmostEqual(activity.total_distance, sum(lap.total_distance for lap in self.laps(activity)))
        self.assertNotAlmostEqual(activity.total_distance, SUMMARY_DISTANCE, delta=100)

    def test_lap_stats_without_sensor_streams(self):
        activity = self.import_day(day("device_laps"))

        for lap in self.laps(activity):
            self.assertAlmostEqual(lap.avg_speed, lap.total_distance / lap.total_elapsed_time.total_seconds())
            self.assertEqual((lap.max_speed, lap.avg_heart_rate, lap.max_heart_rate), (None, None, None))

    def test_lap_stats_from_sensor_streams(self):
        track = day("device_laps")
        streams = track_to_streams(with_sensors(track))

        activity = self.import_day(track, streams)

        for lap in self.laps(activity):
            window = slice(lap.start_index_stream, lap.end_index_stream + 1)
            speeds, rates = streams["velocity_smooth"].data[window], streams["heartrate"].data[window]
            self.assertEqual(lap.max_speed, max(speeds))
            self.assertEqual(lap.avg_heart_rate, round(sum(rates) / len(rates)))
            self.assertEqual(lap.max_heart_rate, max(rates))

    def test_reimport_replaces_laps_and_bumps_version(self):
        track = day("device_laps")
        first = self.import_day(track)
        old_ids = {lap.pk for lap in self.laps(first)}

        again = self.import_day(track, update=True)

        self.assertEqual(again.pk, first.pk)
        self.assertEqual(again.version, first.version + 1)
        self.assertEqual(len(self.laps(again)), 2)
        self.assertFalse(old_ids & {lap.pk for lap in self.laps(again)})


class FileSplitTests(StravaSplitTestCase):
    def test_upload_with_speed_and_heart_rate_fills_lap_stats(self):
        activity = process_track(self.user, with_sensors(day("device_laps")))

        laps = self.laps(activity)
        self.assertEqual(len(laps), 2)
        for lap in laps:
            self.assertIsNotNone(lap.avg_speed)
            self.assertEqual((lap.max_speed, lap.max_heart_rate), (20.0, 139))
            self.assertTrue(100 <= lap.avg_heart_rate <= 139)

    def test_sensor_streams_need_every_point(self):
        track = with_sensors(day("device_laps"))
        self.assertLessEqual({"velocity_smooth", "heartrate"}, set(track_to_streams(track)))

        track.points[3] = replace(track.points[3], speed=None, heart_rate=None)

        self.assertFalse({"velocity_smooth", "heartrate"} & set(track_to_streams(track)))
