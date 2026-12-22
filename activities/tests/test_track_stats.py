"""Distance, vertical and average speed helpers, and the same figures from every import path."""

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
from django.test import SimpleTestCase

from activities.activity_parser import process_track
from activities.ingest.track import Track, track_to_streams
from activities.tests.regression.tracks import day
from activities.tests.test_strava_split import StravaSplitTestCase
from activities.utils.track_stats import day_figures, lap_figures, smooth_altitude, vertical

FIGURES = ("total_distance", "total_ascent", "total_descent", "avg_speed")


def noisy(profile, seed=1, sigma=3.0):
    return np.asarray(profile, dtype=float) + np.random.default_rng(seed).normal(0, sigma, len(profile))


def make_streams(altitude, metres_per_sample=10.0, seconds_per_sample=2.0):
    samples = len(altitude)
    return {
        "time": SimpleNamespace(data=[i * seconds_per_sample for i in range(samples)]),
        "distance": SimpleNamespace(data=[i * metres_per_sample for i in range(samples)]),
        "altitude": SimpleNamespace(data=list(altitude)),
    }


class SmoothAltitudeTests(SimpleTestCase):
    def test_centred_mean_with_padded_edges(self):
        self.assertEqual(smooth_altitude([0, 0, 5, 0, 0, 10]).tolist(), [1, 1, 1, 3, 5, 6])

    def test_shorter_than_the_window(self):
        self.assertAlmostEqual(smooth_altitude([7])[0], 7)
        self.assertEqual(len(smooth_altitude([7])), 1)
        self.assertEqual(len(smooth_altitude([1, 2])), 2)


class VerticalTests(SimpleTestCase):
    def test_noisy_run(self):
        run = np.linspace(2000, 1400, 600)
        for seed in range(1, 21):
            with self.subTest(seed=seed):
                ascent, descent = vertical(noisy(run, seed))
                self.assertAlmostEqual(descent, 600, delta=10)
                self.assertLess(ascent, 10)

    def test_flat_noisy_hour(self):
        ascent, descent = vertical(noisy(np.full(3600, 2000.0)))
        self.assertLess(ascent, 10)
        self.assertLess(descent, 10)

    def test_flat_noisy_hours_stay_small_for_any_noise(self):
        # Raw differences add up to about 6000 m each way
        for seed in range(1, 21):
            with self.subTest(seed=seed):
                self.assertLess(max(vertical(noisy(np.full(3600, 2000.0), seed))), 25)

    def test_short_laps_lose_no_height(self):
        lap = np.concatenate([np.linspace(0, 60, 40), np.full(30, 60.0), np.linspace(60, 0, 20), np.zeros(30)])
        ascent, descent = vertical(np.tile(lap, 5))
        self.assertAlmostEqual(ascent, 300, delta=1)
        self.assertAlmostEqual(descent, 300, delta=1)

    def test_constant_and_single_sample(self):
        self.assertEqual(vertical([1500.0] * 10), (0.0, 0.0))
        self.assertEqual(vertical([1500.0]), (0.0, 0.0))

    def test_no_altitude(self):
        self.assertEqual(vertical(None), (None, None))
        self.assertEqual(vertical([]), (None, None))


class FiguresTests(SimpleTestCase):
    def setUp(self):
        # 100 samples up, 50 down: one lift, one run
        self.streams = make_streams(np.concatenate([np.linspace(1000, 1500, 100), np.linspace(1500, 1000, 50)]))
        self.run = (100, 149)

    def test_lap(self):
        figures = lap_figures(self.streams, *self.run)
        self.assertEqual((figures["total_distance"], figures["avg_speed"]), (490, 5))
        self.assertAlmostEqual(figures["total_descent"], 500, delta=25)
        self.assertEqual(figures["total_ascent"], 0)

    def test_day_with_one_lift_and_one_run(self):
        figures = day_figures(self.streams, [self.run])
        lap = lap_figures(self.streams, *self.run)
        for key in ("total_distance", "total_descent", "avg_speed"):
            self.assertEqual(figures[key], lap[key])
        self.assertAlmostEqual(figures["total_ascent"], 500, delta=25)

    def test_average_speed_is_weighted_by_time(self):
        self.streams["time"].data = [i if i < 75 else 75 + (i - 75) * 3 for i in range(150)]
        figures = day_figures(self.streams, [(0, 50), (100, 149)])
        self.assertAlmostEqual(figures["avg_speed"], (500 + 490) / (50 + 147))

    def test_no_laps(self):
        figures = day_figures(self.streams, [])
        self.assertEqual((figures["total_distance"], figures["avg_speed"]), (1490, 5))
        self.assertAlmostEqual(figures["total_ascent"], 500, delta=25)
        self.assertAlmostEqual(figures["total_descent"], 500, delta=25)

    def test_no_elapsed_time(self):
        self.streams["time"].data = [0] * 150
        self.assertIsNone(day_figures(self.streams, [])["avg_speed"])
        self.assertIsNone(day_figures(self.streams, [self.run])["avg_speed"])
        self.assertIsNone(lap_figures(self.streams, *self.run)["avg_speed"])

    def test_no_altitude_stream(self):
        del self.streams["altitude"]
        for figures in (lap_figures(self.streams, *self.run), day_figures(self.streams, [])):
            self.assertIsNone(figures["total_ascent"])
            self.assertIsNone(figures["total_descent"])
            self.assertGreater(figures["total_distance"], 0)


class ImportPathTests(StravaSplitTestCase):
    """The stored figures; the Strava summary in these tests holds different ones."""

    def test_file_and_strava_store_the_same_figures(self):
        for name in ("gondola_and_chair", "start_at_top", "short_vertical_laps"):
            with self.subTest(day=name):
                track = day(name)
                uploaded = process_track(self.user, track)
                uploaded.refresh_from_db()
                expected = {key: getattr(uploaded, key) for key in FIGURES}
                laps = list(uploaded.laps.order_by("lap_index").values(*FIGURES))
                # Otherwise the Strava import attaches to this activity instead of parsing
                uploaded.delete()

                imported = self.import_day(track, update=True)

                self.assertEqual({key: getattr(imported, key) for key in FIGURES}, expected)
                self.assertEqual(list(imported.laps.order_by("lap_index").values(*FIGURES)), laps)
                imported.delete()

    def test_stored_day_adds_up_from_its_laps(self):
        activity = process_track(self.user, day("gondola_and_chair"))
        activity.refresh_from_db()
        laps = self.laps(activity)

        self.assertAlmostEqual(activity.total_distance, sum(lap.total_distance for lap in laps))
        self.assertAlmostEqual(activity.total_descent, sum(lap.total_descent for lap in laps))
        seconds = sum(lap.total_elapsed_time.total_seconds() for lap in laps)
        self.assertAlmostEqual(activity.avg_speed, activity.total_distance / seconds)
        # Climbed on lifts, outside the laps
        self.assertGreater(activity.total_ascent, 100 + sum(lap.total_ascent for lap in laps))

    def test_day_without_laps_uses_the_whole_track(self):
        full = day("gondola_and_chair")
        flat = Track(
            provider="file", external_id="flat", points=[replace(p, altitude=1500.0) for p in full.points[:200]]
        )
        activity = process_track(self.user, flat)
        activity.refresh_from_db()

        self.assertEqual(activity.laps.count(), 0)
        distance = track_to_streams(flat)["distance"].data[-1]
        self.assertAlmostEqual(activity.total_distance, distance)
        self.assertAlmostEqual(activity.avg_speed, distance / flat.duration.total_seconds())
        self.assertEqual((activity.total_ascent, activity.total_descent), (0, 0))

    def test_strava_day_without_altitude(self):
        track = day("gondola_and_chair")
        streams = track_to_streams(track)
        del streams["altitude"]

        activity = self.import_day(track, streams)

        self.assertEqual(activity.laps.count(), 0)
        self.assertEqual((activity.total_ascent, activity.total_descent), (None, None))
        self.assertAlmostEqual(activity.total_distance, streams["distance"].data[-1])
