"""Runs and lift rides around a long recording gap, on synthetic days over the fictional resort."""

from datetime import timedelta
from unittest.mock import patch

import numpy as np
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase

from activities.activity_parser import ActivityParser, ActivityParserConfig, ProfileManager, process_track
from activities.models import Activity, Lap, LiftRide

from .regression.resort import build_resort
from .regression.tracks import DAYS, LIFT_SPEED, RUN_SPEED, day, gap, lift, pause, run

THRESHOLD = ActivityParserConfig.RECORDING_GAP_SECONDS
WALK_SPEED = 1.5
ALPHA_DOWN = [pause(), run("Alpha Upper"), run("Alpha Valley"), pause()]


def move(*points, speed=RUN_SPEED):
    return ("move", list(points), speed)


def stop(place):
    """A short stop at a named place."""
    return [move(place, place), pause(20)]


class RecordingGapTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        build_resort()
        cls.user = get_user_model().objects.create_user("skier", "skier@example.com")

    def setUp(self):
        cache.clear()  # lift graphs are cached across parser instances
        for target in (
            patch.object(ActivityParser, "send_activity_summary_email"),
            patch.object(ProfileManager, "notify_admin"),
            patch("activities.activity_parser.assign_badges"),
        ):
            target.start()
            self.addCleanup(target.stop)

    def parse(self, *legs):
        """Parse a day; sets ``seconds`` (per sample), ``after_gap`` (first sample after each gap) and ``laps``."""
        with patch.dict(DAYS, {"gap_day": legs}):
            track = day("gap_day")
        self.start = track.start_time
        self.seconds = [(point.time - track.start_time).total_seconds() for point in track.points]
        self.after_gap = [i for i, (a, b) in enumerate(zip(self.seconds, self.seconds[1:]), 1) if b - a > THRESHOLD]
        self.laps = list(process_track(self.user, track).laps.order_by("lap_index"))

    def rides(self):
        """Lift names per lap, in time order."""
        rides = LiftRide.objects.select_related("aerialway").order_by("timestamp", "id")
        return [[ride.aerialway.name for ride in rides.filter(lap=lap)] for lap in self.laps]


class LapTests(RecordingGapTestCase):
    def parse_run_with_gap(self, seconds):
        self.parse(
            pause(), lift("Alpha Gondola"), pause(), run("Alpha Upper"), gap(seconds), run("Alpha Valley"), pause()
        )

    def test_gap_between_two_long_descents_gives_two_laps(self):
        self.parse_run_with_gap(600)

        [resumed] = self.after_gap
        first, second = self.laps
        self.assertEqual((first.end_index_stream, second.start_index_stream), (resumed - 1, resumed))
        self.assertEqual([lap.lap_index for lap in self.laps], [1, 2])
        for lap in self.laps:
            ridden = self.seconds[lap.end_index_stream] - self.seconds[lap.start_index_stream]
            self.assertLess(ridden, THRESHOLD)
            self.assertEqual(lap.total_elapsed_time, timedelta(seconds=ridden))
            self.assertAlmostEqual(lap.avg_speed, lap.total_distance / ridden)
        self.assertEqual(second.start_time, self.start + timedelta(seconds=self.seconds[resumed]))
        # No lift ride between the halves of the run
        self.assertEqual(self.rides(), [["Alpha Gondola"], []])

    def test_short_gap_does_not_end_the_lap(self):
        self.parse_run_with_gap(240)

        self.assertEqual(len(self.laps), 1)

    def test_only_steps_over_the_threshold_are_gaps(self):
        # The sample interval of 2 s adds to the gap
        for seconds, laps in ((THRESHOLD - 2, 1), (THRESHOLD, 2)):
            with self.subTest(step=seconds + 2):
                self.parse_run_with_gap(seconds)
                self.assertEqual(len(self.laps), laps)
                Activity.objects.all().delete()

    def test_short_descent_after_the_gap_is_not_a_lap(self):
        # 150 m down, then 40 m after the gap
        self.parse(
            pause(),
            lift("Echo Chair"),
            pause(),
            move("echo_top", "alpha_top"),
            gap(600),
            move("delta_bottom", "charlie_top"),
        )

        [resumed] = self.after_gap
        [lap] = self.laps
        self.assertEqual(lap.end_index_stream, resumed - 1)

    def test_gap_during_a_stop_at_the_summit_gives_one_lap(self):
        # The highest sample may be before or after the gap
        for before, after in ((60, 0), (240, 10), (10, 240)):
            with self.subTest(before=before, after=after):
                self.parse(pause(), lift("Alpha Gondola"), pause(before), gap(1800), pause(after), *ALPHA_DOWN)
                self.assertEqual(self.rides(), [["Alpha Gondola"]])
                self.assertGreaterEqual(self.laps[0].start_index_stream, self.after_gap[0])
                Activity.objects.all().delete()


class LiftRideTests(RecordingGapTestCase):
    def test_gap_at_a_mid_station_gives_one_ride(self):
        self.parse(
            pause(),
            lift("Alpha Gondola", leave="alpha_mid"),
            gap(600),
            lift("Alpha Gondola", board="alpha_mid"),
            *ALPHA_DOWN,
        )

        self.assertEqual(self.rides(), [["Alpha Gondola"]])
        self.assertEqual(LiftRide.objects.get().timestamp, self.start)

    def test_gap_between_two_stations_gives_one_ride(self):
        between = (420, 585)  # over 250 m from both stations
        self.parse(
            pause(),
            move("alpha_bottom", between, speed=LIFT_SPEED),
            gap(600),
            move(between, "alpha_mid", "alpha_top", speed=LIFT_SPEED),
            *ALPHA_DOWN,
        )

        self.assertEqual(self.rides(), [["Alpha Gondola"]])
        self.assertEqual(LiftRide.objects.get().timestamp, self.start)

    def test_short_stop_between_two_gaps_does_not_split_the_ride(self):
        self.parse(
            pause(),
            lift("Alpha Gondola", leave="alpha_mid"),
            gap(600),
            pause(20),
            gap(600),
            lift("Alpha Gondola", board="alpha_mid"),
            *ALPHA_DOWN,
        )

        self.assertEqual(len(self.after_gap), 2)
        self.assertEqual(self.rides(), [["Alpha Gondola"]])
        self.assertEqual(LiftRide.objects.get().timestamp, self.start)

    def test_lift_ridden_again_after_a_stop_between_two_gaps_gives_two_rides(self):
        self.parse(pause(), lift("Alpha Gondola"), gap(600), pause(20), gap(600), lift("Alpha Gondola"), *ALPHA_DOWN)

        self.assertEqual(self.rides(), [["Alpha Gondola", "Alpha Gondola"]])

    def test_lift_ridden_again_after_the_gap_gives_two_rides(self):
        self.parse(pause(), lift("Alpha Gondola"), gap(600), lift("Alpha Gondola"), *ALPHA_DOWN)

        self.assertEqual(self.rides(), [["Alpha Gondola", "Alpha Gondola"]])

    def test_gap_in_a_lift_queue_gives_the_lift_once(self):
        up = [pause(), gap(600), pause(), lift("Alpha Gondola"), pause()]
        down = [run("Alpha Upper"), run("Alpha Valley")]
        self.parse(lift("Foxtrot Chair"), run("Foxtrot Run"), *up, *down, *up, *down, pause())

        self.assertEqual(self.rides(), [["Foxtrot Chair"], ["Alpha Gondola"], ["Alpha Gondola"]])

    def test_gap_between_two_lifts_gives_both(self):
        self.parse(
            pause(),
            lift("Bravo East"),
            gap(600),
            lift("Delta Platter"),
            pause(),
            run("Delta Nursery"),
            pause(),
        )

        self.assertEqual(self.rides(), [["Bravo East", "Delta Platter"]])
        [resumed] = self.after_gap
        times = LiftRide.objects.order_by("timestamp").values_list("timestamp", flat=True)
        self.assertEqual(list(times), [self.start, self.start + timedelta(seconds=self.seconds[resumed])])

    def assert_gondola_in_gap(self, index=0):
        """The second ride is the gondola, starting where the gap ``index`` does."""
        self.assertEqual([name for names in self.rides() for name in names], ["Alpha Gondola", "Alpha Gondola"])
        before_gap = self.seconds[self.after_gap[index] - 1]
        ride = LiftRide.objects.order_by("timestamp").last()
        self.assertEqual(ride.timestamp, self.start + timedelta(seconds=before_gap))

    def test_lift_ridden_inside_a_gap_is_found(self):
        self.parse(pause(), lift("Alpha Gondola"), *ALPHA_DOWN, gap(600), *ALPHA_DOWN)

        self.assert_gondola_in_gap()

    def test_lift_ridden_inside_one_of_two_gaps_is_found(self):
        # The stop between them is at the bottom station, so only the second gap holds a climb
        self.parse(pause(), lift("Alpha Gondola"), *ALPHA_DOWN, gap(600), *stop("alpha_bottom"), gap(600), *ALPHA_DOWN)

        self.assertEqual(len(self.after_gap), 2)
        self.assert_gondola_in_gap(1)

    def test_lift_continued_inside_a_second_gap_gives_one_ride(self):
        to_mid = lift("Alpha Gondola", leave="alpha_mid")
        self.parse(pause(), to_mid, gap(600), *stop("alpha_mid"), gap(600), *ALPHA_DOWN)

        self.assertEqual(self.rides(), [["Alpha Gondola"]])
        self.assertEqual(LiftRide.objects.get().timestamp, self.start)

    def test_gap_across_no_lift_does_not_split_a_ride(self):
        to_mid = lift("Alpha Gondola", leave="alpha_mid")
        from_mid = lift("Alpha Gondola", board="alpha_mid")
        off_the_lifts = stop((4000, 3000))
        self.parse(
            pause(), to_mid, gap(600), *stop("alpha_mid"), gap(600), *off_the_lifts, gap(600), from_mid, *ALPHA_DOWN
        )

        self.assertEqual(self.rides(), [["Alpha Gondola"]])

    def test_gap_up_to_a_place_no_lift_reaches_gives_no_lift(self):
        off_the_lifts = move((4000, 3000), (5500, 3000))  # up there by some other means, then down
        self.parse(pause(), lift("Alpha Gondola"), *ALPHA_DOWN, gap(600), off_the_lifts, pause())

        self.assertEqual(self.rides(), [["Alpha Gondola"], []])

    def test_lift_ridden_inside_a_gap_before_a_walk_is_found(self):
        self.parse(
            pause(),
            lift("Alpha Gondola"),
            pause(),
            run("Alpha Upper"),
            run("Alpha Valley"),
            pause(),
            gap(600),
            move("alpha_top", "delta_top", speed=WALK_SPEED),
            run("Delta Nursery"),
            pause(),
        )

        self.assertEqual(self.rides(), [["Alpha Gondola"], ["Alpha Gondola"]])

    def test_gap_beside_a_part_that_is_a_climb_is_not_matched_across(self):
        away = move("alpha_bottom", "foxtrot_bottom")
        back = move("foxtrot_bottom", "alpha_bottom", speed=WALK_SPEED)
        cases = {
            # The part before the gap is a climb
            "climb before": (*ALPHA_DOWN, away, pause(), back, gap(600), *ALPHA_DOWN),
            # The part after the gap is a climb
            "climb after": (*ALPHA_DOWN, gap(600), move("alpha_top", "echo_top"), pause(), run("Echo Run")),
        }
        for name, legs in cases.items():
            with self.subTest(name):
                Activity.objects.all().delete()
                self.parse(lift("Alpha Gondola"), *legs)

                self.assertEqual(self.rides(), [["Alpha Gondola"], []])

    def test_parts_before_the_first_lap_do_not_take_the_nearest_lift(self):
        self.parse(
            move("foxtrot_bottom", "bravo_bottom"),
            gap(600),
            move("alpha_top", "delta_top", speed=WALK_SPEED),
            run("Delta Nursery"),
            pause(),
        )

        self.assertEqual(self.rides(), [[]])


class VerticalLapTests(SimpleTestCase):
    def test_altitude_may_be_a_numpy_array(self):
        altitude = np.linspace(2000, 1500, 100)
        by_type = []
        for stream in (altitude, altitude.tolist()):
            lap = Lap(start_index_stream=10, end_index_stream=90)
            ActivityParser().calc_vertical_lap(lap, stream, update=False)
            by_type.append((lap.total_ascent, lap.total_descent))

        self.assertEqual(by_type[0], by_type[1])
        self.assertGreater(by_type[0][1], 390)

    def test_no_altitude(self):
        lap = Lap(start_index_stream=0, end_index_stream=1)
        ActivityParser().calc_vertical_lap(lap, None, update=False)
        self.assertEqual((lap.total_ascent, lap.total_descent), (None, None))
