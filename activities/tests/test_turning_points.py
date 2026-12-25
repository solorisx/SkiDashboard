"""Turning points of the altitude stream and the laps split from them."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from activities.activity_parser import ActivityParser, ActivityParserConfig, ProfileManager, process_track
from activities.ingest.track import Track, TrackPoint
from activities.models import Activity, Lap, PisteRide
from activities.utils import get_turning_points

from .regression.resort import build_resort, lonlat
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


def descending(drop, *, bumps=0, pause=0):
    """Two pistes skied without a lift, the altitude falling evenly by ``drop`` metres.

    ``bumps``: rises of that height on the way. ``pause``: seconds without samples half way down.
    """
    track = make_track(run("Alpha Upper"), run("Alpha Valley"))
    last = len(track.points) - 1
    points = []
    for i, point in enumerate(track.points):
        rise = bumps if i % 40 in range(20, 24) and i < last - 40 else 0
        shift = timedelta(seconds=pause if i > last // 2 else 0)
        points.append(replace(point, time=point.time + shift, altitude=1500 + drop * (last - i) / last + rise))
    return replace(track, points=points)


class SingleDescentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        build_resort()

    setUp = SplitActivityTests.setUp
    laps = SplitActivityTests.laps

    def assert_one_run(self, track):
        self.assertEqual(self.laps(track), [(0, len(track.points) - 1)])
        names = set(PisteRide.objects.values_list("piste__name", flat=True))
        self.assertLessEqual({"Alpha Upper", "Alpha Valley"}, names)

    def test_only_down_is_one_run_with_its_pistes(self):
        self.assert_one_run(descending(1000))

    def test_small_rises_on_the_way_change_nothing(self):
        track = descending(1000, bumps=45)
        altitudes = [point.altitude for point in track.points]
        self.assertTrue(any(b - a > 30 for a, b in zip(altitudes, altitudes[1:])))
        self.assert_one_run(track)

    def test_the_drop_must_reach_the_prominence(self):
        self.assertEqual(self.laps(descending(49)), [])
        Activity.objects.all().delete()
        track = descending(50)
        self.assertEqual(self.laps(track), [(0, len(track.points) - 1)])

    def split(self, **data):
        """The number of runs ``split_activity`` finds in bare streams; uploads always have altitude."""
        activity = process_track(self.user, descending(49))
        streams = {name: SimpleNamespace(data=values) for name, values in data.items()}
        ActivityParser().split_activity(activity, streams)
        return Lap.objects.filter(activity=activity).count()

    def test_no_altitude_is_no_run(self):
        self.assertEqual(self.split(time=[0, 10], latlng=[[46.0, 7.0]] * 2, distance=[0, 100]), 0)

    def test_an_empty_altitude_stream_is_no_run(self):
        self.assertEqual(self.split(altitude=[], time=[0, 10], latlng=[[46.0, 7.0]] * 2, distance=[0, 100]), 0)

    def test_a_recording_gap_makes_two_runs(self):
        track = descending(1000, pause=3600)
        half = (len(track.points) - 1) // 2
        self.assertEqual(self.laps(track), [(0, half), (half + 1, len(track.points) - 1)])

    def test_with_a_turning_point_the_runs_are_as_before(self):
        # Ends far below where it starts, but has a climb in between: two runs, not one from start to end
        altitudes = ramp(2000, 1800, 1900, 1600)
        track = descending(0)
        points = [replace(point, altitude=float(a)) for point, a in zip(track.points, altitudes)]
        self.assertEqual(self.laps(replace(track, points=points)), [(0, 20), (30, len(altitudes) - 1)])
