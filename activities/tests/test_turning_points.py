"""Turning points of the altitude stream and the laps split from them."""

from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from activities.activity_parser import ActivityParser, ActivityParserConfig, ProfileManager, process_track
from activities.ingest.track import Track, TrackPoint
from activities.utils import get_turning_points

from .regression.resort import lonlat
from .regression.tracks import START, _samples, lift, run


def ramp(*altitudes, step=10):
    """Altitudes joined by straight ramps of ``step`` metres per sample."""
    result = [altitudes[0]]
    for target in altitudes[1:]:
        sign = 1 if target > result[-1] else -1
        result += list(range(result[-1] + sign * step, target + sign, sign * step))
    return result


class TurningPointTests(SimpleTestCase):
    def test_prominence_is_used(self):
        data = ramp(1000, 1060, 1000)
        self.assertEqual(get_turning_points(data, prominence=50), [(6, "peak")])
        self.assertEqual(get_turning_points(data, prominence=100), [])

    def test_valleys_of_negative_altitudes(self):
        self.assertEqual(get_turning_points(ramp(0, -100, 0), prominence=50), [(10, "valley")])

    def test_flat_and_monotonic(self):
        for data in ([], [1000] * 20, ramp(1000, 1500), ramp(1500, 1000)):
            self.assertEqual(get_turning_points(data, prominence=50), [])

    def test_plateau_is_one_turning_point(self):
        data = ramp(1000, 1200) + [1200] * 4 + ramp(1200, 1000)[1:]
        self.assertEqual([kind for _, kind in get_turning_points(data, prominence=50)], ["peak"])

    def test_equal_maxima_are_one_peak(self):
        # the later one: the run starts there
        data = ramp(1000, 1200, 1190, 1200, 1000)
        self.assertEqual(get_turning_points(data, prominence=50), [(22, "peak")])

    def test_equal_minima_are_one_valley(self):
        # the earlier one: the run ends there
        data = ramp(1200, 1000, 1010, 1000, 1200)
        self.assertEqual(get_turning_points(data, prominence=50), [(20, "valley")])

    def test_higher_of_two_peaks_wins(self):
        data = ramp(1000, 1210, 1190, 1200, 1000)
        self.assertEqual(get_turning_points(data, prominence=50), [(21, "peak")])


def make_track(*legs):
    """A noise-free track of regression legs."""
    points = []
    for seconds, x, y, altitude in _samples(list(legs)):
        lon, lat = lonlat(x, y)
        points.append(TrackPoint(time=START + timedelta(seconds=seconds), lat=lat, lon=lon, altitude=altitude))
    return Track(provider="file", external_id="turning-points", points=points)


class SplitActivityTests(TestCase):
    def setUp(self):
        for target, attribute in (
            (ActivityParser, "send_activity_summary_email"),
            (ActivityParser, "update_strava_description"),
            (ProfileManager, "notify_admin"),
        ):
            patcher = patch.object(target, attribute)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.user = get_user_model().objects.create_user("skier", "skier@example.com")

    def laps(self, track):
        activity = process_track(self.user, track)
        return list(activity.laps.order_by("lap_index").values_list("start_index_stream", "end_index_stream"))

    def test_default_prominence(self):
        self.assertEqual(ActivityParserConfig.TURNING_POINT_PROMINENCE, 50)

    def test_short_run_is_found(self):
        # 60 m vertical
        track = make_track(lift("Delta Platter"), run("Delta Nursery"), lift("Delta Platter"), run("Delta Nursery"))
        self.assertEqual(len(self.laps(track)), 2)

    def test_start_at_top(self):
        track = make_track(run("Alpha Upper"), run("Alpha Valley"), lift("Alpha Gondola"), run("Alpha Upper"))
        laps = self.laps(track)
        self.assertEqual(len(laps), 2)
        self.assertEqual(laps[0][0], 0)

    def test_end_after_lift_ride(self):
        track = make_track(lift("Alpha Gondola"), run("Alpha Upper"), run("Alpha Valley"), lift("Alpha Gondola"))
        altitudes = [p.altitude for p in track.points]
        [(start, end)] = self.laps(track)
        self.assertEqual(altitudes[start], 2000)
        self.assertAlmostEqual(altitudes[end], 1500, delta=10)
        self.assertLess(end, len(altitudes) - 50)

    def test_end_at_bottom(self):
        track = make_track(lift("Alpha Gondola"), run("Alpha Upper"), run("Alpha Valley"))
        [(start, end)] = self.laps(track)
        self.assertEqual(end, len(track.points) - 1)

    def test_flat_profile(self):
        track = make_track(lift("Alpha Gondola"))
        track.points = [replace(point, altitude=1500.0) for point in track.points]
        self.assertEqual(self.laps(track), [])

    def test_monotonic_profile(self):
        self.assertEqual(self.laps(make_track(lift("Alpha Gondola"))), [])
