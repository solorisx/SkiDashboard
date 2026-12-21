"""Laps with too few samples for a line are stored without geometry instead of failing the import."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from activities.activity_parser import ActivityParser, _lap_line, process_track, sync_strava_activity
from activities.ingest.track import Track, TrackPoint, track_to_streams
from activities.models import Activity, Lap
from activities.tests.test_process_track import START, make_track

User = get_user_model()


def make_profile_track(altitudes, positions=None):
    """One point every 5 s; ``positions`` gives each point's step north (default: its index)."""
    positions = positions or range(len(altitudes))
    return Track(
        provider="file",
        external_id="short",
        points=[
            TrackPoint(time=START + timedelta(seconds=5 * i), lat=46.0 + step * 0.0001, lon=8.0, altitude=float(alt))
            for i, (step, alt) in enumerate(zip(positions, altitudes))
        ],
    )


def ramp(start, stop, step):
    return list(range(start, stop + step, step))


class LapLineTests(SimpleTestCase):
    streams = {"latlng": SimpleNamespace(data=[[46.0, 8.0], [46.0, 8.0], [46.1, 8.1], [46.1, 8.1], [46.2, 8.2]])}

    def test_fewer_than_two_distinct_points(self):
        # the line stops 5 samples before the lap's end
        for start, end in ((0, 0), (0, 5), (0, 6), (0, 7), (3, 4)):
            self.assertIsNone(_lap_line(self.streams, start, end), (start, end))

    def test_two_points(self):
        line = _lap_line(self.streams, 1, 8)
        self.assertEqual((line.coords, line.srid), (((8.0, 46.0), (8.1, 46.1)), 4326))

    def test_consecutive_duplicates_are_dropped(self):
        line = _lap_line(self.streams, 0, 10)
        self.assertEqual(line.coords, ((8.0, 46.0), (8.1, 46.1), (8.2, 46.2)))


class StravaImportTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        for attribute in ("send_activity_summary_email", "update_strava_description"):
            self._patch(patch.object(ActivityParser, attribute))
        self._patch(patch("activities.activity_parser.assign_badges"))

    def _patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def import_strava_laps(self, streams, bounds):
        """Import a mocked Strava activity with one lap per ``(start_index, end_index)`` pair."""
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
        laps = [
            SimpleNamespace(
                lap_index=lap_index,
                start_index=start,
                end_index=end,
                elapsed_time=5 * (end - start),
                moving_time=5 * (end - start),
                distance=100.0,
                total_elevation_gain=0.0,
                average_speed=2.0,
                max_speed=10.0,
                average_heartrate=None,
                max_heartrate=None,
            )
            for lap_index, (start, end) in enumerate(bounds, start=1)
        ]
        with (
            patch("activities.activity_parser.load_activity", return_value=strava_activity),
            patch("activities.activity_parser.load_activity_streams", return_value=streams),
            patch("activities.activity_parser.load_activity_laps", return_value=laps),
        ):
            return sync_strava_activity(self.user, "42")


class ShortLapImportTests(StravaImportTestCase):
    def assert_only_short_lap_has_no_geometry(self, activity, short_index):
        laps = list(Lap.objects.filter(activity=activity).order_by("lap_index"))
        self.assertGreater(len(laps), 1)
        for lap in laps:
            if lap.lap_index == short_index:
                self.assertIsNone(lap.geom)
            else:
                self.assertEqual(lap.geom.geom_type, "LineString")

    def test_track_with_short_last_lap(self):
        # a full run, the lift back up, and a recording that stops 5 samples into the second run
        altitudes = ramp(1200, 1600, 20) + ramp(1580, 1200, -20) + ramp(1220, 1600, 20) + ramp(1520, 1200, -80)
        activity = process_track(self.user, make_profile_track(altitudes))

        short = Lap.objects.get(activity=activity, lap_index=2)
        self.assertLessEqual(short.end_index_stream - short.start_index_stream, 5)
        self.assert_only_short_lap_has_no_geometry(activity, 2)

    def test_track_with_stationary_lap(self):
        altitudes = ramp(1200, 1600, 20) + ramp(1580, 1200, -20) + ramp(1220, 1600, 20) + ramp(1580, 1200, -20)
        # no movement during the first run (samples 20-40)
        positions = [min(i, 20) if i <= 40 else i for i in range(len(altitudes))]
        activity = process_track(self.user, make_profile_track(altitudes, positions))

        stationary = Lap.objects.get(activity=activity, lap_index=1)
        self.assertGreaterEqual(stationary.end_index_stream - stationary.start_index_stream, 7)
        self.assert_only_short_lap_has_no_geometry(activity, 1)

    def test_strava_import_with_short_laps(self):
        streams = track_to_streams(make_track())
        last = len(streams["time"].data) - 1
        # a short lap between two normal ones, and one at the very end of the streams
        activity = self.import_strava_laps(streams, [(0, 100), (100, 104), (104, 197), (197, last)])

        self.assertEqual(Activity.objects.get(pk=activity.pk).strava_id, 42)
        geometries = dict(Lap.objects.filter(activity=activity).values_list("lap_index", "geom"))
        self.assertEqual([index for index, geom in sorted(geometries.items()) if geom is None], [2, 4])
        self.assertEqual(len(geometries), 4)


class StravaLapEndPositionTests(StravaImportTestCase):
    def assert_end_samples(self, bounds, expected_samples):
        # every sample has its own latlng, so a stored position identifies the sample it came from
        streams = track_to_streams(make_profile_track([1500] * 60))
        activity = self.import_strava_laps(streams, bounds)

        laps = Lap.objects.filter(activity=activity).order_by("lap_index")
        self.assertEqual(
            [lap.end_position.coords for lap in laps],
            [tuple(reversed(streams["latlng"].data[sample])) for sample in expected_samples],
        )

    def test_end_position_does_not_precede_lap_start(self):
        # end_index < 5 must not wrap around to the end of the activity
        self.assert_end_samples([(0, 3), (3, 10), (10, 12), (12, 59)], [0, 5, 10, 54])

    def test_end_position_of_long_lap_is_offset_from_its_end(self):
        self.assert_end_samples([(0, 20), (20, 26), (26, 59)], [15, 21, 54])
