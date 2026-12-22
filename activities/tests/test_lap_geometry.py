"""Laps with too few samples for a line are stored without geometry instead of failing the import."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from activities.activity_parser import ActivityParser, _lap_line, process_track
from activities.ingest.track import Track, TrackPoint
from activities.models import Lap
from activities.tests.test_process_track import START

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


class ImportTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        for attribute in ("send_activity_summary_email", "update_strava_description"):
            self._patch(patch.object(ActivityParser, attribute))
        self._patch(patch("activities.activity_parser.assign_badges"))

    def _patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()


class ShortLapImportTests(ImportTestCase):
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
