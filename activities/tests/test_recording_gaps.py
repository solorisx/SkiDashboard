"""Runs and lift rides around a long recording gap, on synthetic days over the fictional resort."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase

from activities.activity_parser import ActivityParser, ActivityParserConfig, ProfileManager, process_track
from activities.ingest.track import Track, TrackPoint
from activities.models import Activity, Lap, LiftRide
from osm.models import Aerialway

from .regression.resort import build_resort, lonlat
from .regression.tracks import DAYS, LIFT_SPEED, RUN_SPEED, day, gap, lift, pause, run
from .test_lift_fallbacks import START, FallbackTestCase
from .test_lift_ranking import point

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

    def test_lift_ridden_inside_a_gap_beside_a_part_that_is_a_climb_is_found(self):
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

                self.assertEqual(self.rides(), [["Alpha Gondola"], ["Alpha Gondola"]])

    def test_parts_before_the_first_lap_do_not_take_the_nearest_lift(self):
        self.parse(
            move("foxtrot_bottom", "bravo_bottom"),
            gap(600),
            move("alpha_top", "delta_top", speed=WALK_SPEED),
            run("Delta Nursery"),
            pause(),
        )

        self.assertEqual(self.rides(), [[]])


def interrupted(*parts, gap_seconds=400, per_leg=40):
    """A day through (x, y, altitude) corners, 2 s per sample, with a recording gap before each further part."""
    points, seconds = [], 0
    for number, corners in enumerate(parts):
        seconds += gap_seconds if number else 0
        samples = [
            [p + step / per_leg * (q - p) for p, q in zip(a, b)]
            for a, b in zip(corners, corners[1:])
            for step in range(per_leg)
        ]
        for x, y, altitude in samples + [corners[-1]]:
            lon, lat = lonlat(x, y)
            points.append(TrackPoint(START + timedelta(seconds=seconds), lat, lon, altitude))
            seconds += 2
    return Track(provider="file", external_id="t", points=points, timezone="UTC")


class ClimbTestCase(FallbackTestCase):
    def rides(self, *parts):
        """[lift names] per run of an ``interrupted`` day."""
        return [[ride[0] for ride in rides] for rides in self.lift_rides(interrupted(*parts))]


class PartlyRecordedRideTests(ClimbTestCase):
    BOTTOM_, HALF, HIGHER, TOP_ = (0, 0, 1000), (0, 1250, 1400), (0, 1900, 1608), (0, 2500, 1800)

    def setUp(self):
        super().setUp()
        self.lift("T-bar", bottom=(0, 0), top=(0, 2500), kind="t-bar")
        self.first_ride = (self.BOTTOM_, self.TOP_, self.BOTTOM_)

    def test_ride_resumed_halfway_is_found(self):
        stop_at_the_bottom = (*self.first_ride, self.BOTTOM_)

        laps = self.rides(stop_at_the_bottom, (self.HALF, self.TOP_, self.BOTTOM_))

        self.assertEqual(laps, [["T-bar"], ["T-bar"]])

    def test_ride_recorded_only_to_halfway_is_one_ride(self):
        laps = self.rides((*self.first_ride, self.HALF), (self.TOP_, self.BOTTOM_))

        self.assertEqual(laps, [["T-bar"], ["T-bar"]])

    def test_two_gaps_with_a_stop_on_the_lift_between_them_are_one_ride(self):
        laps = self.rides((*self.first_ride, self.HALF), (self.HIGHER, self.HIGHER), (self.TOP_, self.BOTTOM_))

        self.assertEqual(laps, [["T-bar"], ["T-bar"]])

    def test_a_lift_with_one_station_beside_both_ends_is_not_matched(self):
        # Both ends are within 250 m of its bottom station, and far from the top one
        self.assertEqual(self.direct((0, -100), (0, 150)), (None, True))
        self.assertEqual(self.parser.get_aerialways(point((0, -100)), point((0, 150))), [])


class ClimbOfTwoLiftsTests(ClimbTestCase):
    START_, MIDDLE, END = (0, 0, 1000), (600, 1000, 1400), (0, 2000, 1800)

    def setUp(self):
        super().setUp()
        self.lift("A", bottom=(0, 0), top=(600, 1000))
        self.lift("B", bottom=(600, 1000), top=(0, 2000))

    def test_one_in_the_gap_and_one_recorded_are_both_found_in_order(self):
        laps = self.rides((self.END, self.START_, self.START_), (self.MIDDLE, self.END, self.START_))

        self.assertEqual(laps[1], ["A", "B"])

    def test_the_parts_beat_a_lift_that_the_track_did_not_follow(self):
        # It connects the ends of the climb, 600 m from where the track went
        self.lift("C", bottom=(0, 0), top=(0, 2000))
        half_of_a, half_of_b = (300, 500, 1200), (300, 1500, 1600)

        laps = self.rides(
            (self.END, self.START_, self.START_, half_of_a, self.MIDDLE),
            (self.MIDDLE, half_of_b, self.END, self.START_),
        )

        self.assertEqual(laps[1], ["A", "B"])

    def test_the_whole_stays_if_its_fit_is_unknown(self):
        self.lift("C", bottom=(0, 0), top=(0, 2000))

        # Nothing recorded between the ends
        laps = self.rides((self.END, self.START_, self.START_), (self.END, self.START_))

        self.assertEqual(laps[1], ["C"])


class FitTests(ClimbTestCase):
    """A lift C between the ends of a climb, and A and B that find the two recorded parts, via a mid point."""

    def climb(self, track_x, pieces_x):
        """The rides of a climb recorded ``track_x`` metres beside C, with A and B ``pieces_x`` metres beside it."""
        self.lift("C", bottom=(0, 0), top=(0, 2000))
        self.lift("A", bottom=(0, 0), top=(track_x, 1000), via=[(pieces_x, 250), (pieces_x, 750)])
        self.lift("B", bottom=(track_x, 1000), top=(0, 2000), via=[(pieces_x, 1250), (pieces_x, 1750)])
        bottom, middle, top = (0, 0, 1000), (track_x, 1000, 1400), (0, 2000, 1800)
        first = (top, bottom, bottom, (track_x, 250, 1100), (track_x, 750, 1300), middle)
        second = (middle, (track_x, 1250, 1500), (track_x, 1750, 1700), top, bottom)
        return self.rides(first, second)[1]

    def test_a_whole_that_fits_well_enough_stays_although_the_parts_fit_better(self):
        self.assertEqual(self.climb(track_x=40, pieces_x=40), ["C"])

    def test_a_whole_that_fits_badly_gives_way_to_parts_that_fit_better(self):
        self.assertEqual(self.climb(track_x=80, pieces_x=80), ["A", "B"])

    def test_parts_that_are_not_20_m_nearer_do_not_replace_a_bad_whole(self):
        for pieces_x in (165, 200):
            with self.subTest(pieces_x=pieces_x):
                self.assertEqual(self.climb(track_x=80, pieces_x=pieces_x), ["C"])
                Activity.objects.all().delete()
                Aerialway.objects.all().delete()
                self.parser = ActivityParser()

    def test_a_part_that_climbs_counts_from_its_lowest_sample_others_away_from_the_ends(self):
        # Down to the bottom, up 60 m, or along the flat
        xy = [(0, 300), (0, 100), (0, 0), (0, 200), (0, 400), (0, 2000)]
        for altitude, expected in (([1100, 1040, 1000, 1030, 1060, 1800], 3), ([1000] * 6, 1)):
            with self.subTest(altitude=altitude[:5]):
                streams = {
                    "latlng": SimpleNamespace(data=[lonlat(x, y)[::-1] for x, y in xy]),
                    "altitude": SimpleNamespace(data=altitude),
                }

                self.assertEqual(len(self.parser._part_samples(streams, 0, 5, 0, 4)), expected)

    def test_a_lift_line_is_loaded_once(self):
        lift = self.lift("C", bottom=(0, 0), top=(0, 2000))

        with self.assertNumQueries(1):
            self.assertEqual(len(self.parser._line_of(lift)), 2)
            self.parser._line_of(lift)


class FewSamplesTests(ClimbTestCase):
    """Too little is recorded between the ends of a climb to tell how well a lift fits."""

    BOTTOM_, TOP_ = (0, 0, 1000), (0, 2000, 1800)

    def rides_beside(self, bottom_offset=0, middle_beside=55):
        """A climb with one sample in the middle, on a lift C that starts ``bottom_offset`` metres below it."""
        self.lift("C", bottom=(0, -bottom_offset), top=(0, 2000))
        middle = (middle_beside, 1000, 1400)
        return self.rides((self.TOP_, self.BOTTOM_, self.BOTTOM_), (middle,), (self.TOP_, self.BOTTOM_))[1]

    def test_both_ends_at_the_stations_count_for_more_than_a_sample_beside_the_line(self):
        self.assertEqual(self.rides_beside(bottom_offset=90), ["C"])

    def test_a_sample_over_250_m_beside_the_line_counts_whatever_the_ends(self):
        for metres, expected in ((240, ["C"]), (260, [])):
            with self.subTest(metres=metres):
                self.assertEqual(self.rides_beside(middle_beside=metres), expected)
                Activity.objects.all().delete()
                Aerialway.objects.all().delete()
                self.parser = ActivityParser()

    def test_a_sample_at_a_middle_station_far_off_keeps_the_two_lifts_through_it(self):
        self.lift("A", bottom=(0, 0), top=(700, 1000))
        self.lift("B", bottom=(700, 1000), top=(0, 2000))

        self.assertEqual(self.rides_beside(middle_beside=700), ["A", "B"])

    def test_with_an_end_away_from_the_stations_a_sample_beside_the_line_counts(self):
        self.assertEqual(self.rides_beside(bottom_offset=120), [])

    def test_with_an_end_away_from_the_stations_a_sample_near_the_line_is_enough(self):
        self.assertEqual(self.rides_beside(bottom_offset=120, middle_beside=45), ["C"])

    def test_both_ends_do_not_count_against_a_lift_that_a_recorded_part_found(self):
        self.lift("C", bottom=(0, 0), top=(0, 2000))
        self.lift("D", bottom=(0, 0), top=(400, 800))
        # One sample per corner
        day = interrupted(
            (self.TOP_, self.BOTTOM_, self.BOTTOM_),
            (self.BOTTOM_, (400, 800, 1350)),
            (self.TOP_, self.BOTTOM_),
            per_leg=1,
        )

        laps = [[ride[0] for ride in rides] for rides in self.lift_rides(day)]

        self.assertEqual(laps[1], ["D"])

    def test_the_whole_does_not_drop_a_short_lift_in_front(self):
        # "long" starts near enough to the start of "short" to seem the only one ridden
        self.lift("short", bottom=(0, 0), top=(0, 220))
        self.lift("long", bottom=(60, 200), top=(0, 2000))

        laps = self.rides((self.TOP_, self.BOTTOM_, (0, 220, 1090)), (self.TOP_, self.BOTTOM_))

        self.assertEqual(laps[1], ["short", "long"])


class WayEndTests(ClimbTestCase):
    """Walking to B from the bottom of A is shorter than riding A, but the climb started there."""

    BOTTOM_, TOP_ = (0, 0, 1000), (0, 2000, 1800)

    def rides_via(self, middle):
        return self.rides((self.TOP_, self.BOTTOM_, self.BOTTOM_), (middle,), (self.TOP_, self.BOTTOM_))[1]

    def setUp(self):
        super().setUp()
        self.lift("B", bottom=(0, 450), top=(0, 2000))

    def test_a_whole_that_begins_away_from_the_climb_gives_way_to_the_chain(self):
        self.lift("A", bottom=(0, 0), top=(120, 420))

        self.assertEqual(self.rides_via((0, 600, 1250)), ["A", "B"])

    def test_it_stays_if_the_parts_find_nothing(self):
        # Its station at the bottom is what the walk to B starts from
        self.lift("elsewhere", bottom=(0, 0), top=(900, 0))

        self.assertEqual(self.rides_via((0, 1000, 1400)), ["B"])


class PartFitTests(ClimbTestCase):
    """Each recorded part of a climb is judged by itself."""

    BOTTOM_, TOP_ = (0, 0, 1000), (0, 2000, 1800)

    def test_a_short_first_lift_stays_although_the_rest_fits_the_second_well(self):
        self.lift("short", bottom=(0, 0), top=(0, 240))
        self.lift("long", bottom=(60, 200), top=(60, 2200))
        first = ((60, 2200, 1900), self.BOTTOM_, self.BOTTOM_, (0, 240, 1090))
        half = ((60, 600, 1250), (60, 1000, 1420), (60, 1400, 1580))

        laps = self.rides(first, half, ((60, 2200, 1900), self.BOTTOM_))

        self.assertEqual(laps[1], ["short", "long"])

    def test_a_long_stop_beside_two_other_lifts_does_not_bring_them_in(self):
        self.lift("C", bottom=(0, 0), top=(0, 2000))
        self.lift("A", bottom=(0, 0), top=(80, 1000), via=[(0, 600)])
        self.lift("B", bottom=(80, 1000), top=(0, 2000))
        up = (self.TOP_, self.BOTTOM_, self.BOTTOM_, (0, 600, 1240))
        stop = ((80, 1000, 1400),) * 40

        laps = self.rides(up, stop, (self.TOP_, self.BOTTOM_))

        self.assertEqual(laps[1], ["C"])


class GapBesideAClimbTests(ClimbTestCase):
    """The lift recorded is followed by a gap, after which the skier is at the top of another one."""

    def test_no_way_with_a_ride_down_is_made_up(self):
        self.lift("C", bottom=(0, 0), top=(0, 1000))
        self.lift("Mid", bottom=(60, 0), top=(1000, 0))
        self.lift("B", bottom=(1060, 0), top=(1060, 1000))
        up = ((0, 1000, 1400), (0, 0, 1000), (0, 0, 1000), (0, 1000, 1400))
        there = (1060, 1000, 1500)
        # Time enough for all three
        day = interrupted(up, (there, (1500, 0, 1000)), gap_seconds=900)

        laps = [[ride[0] for ride in rides] for rides in self.lift_rides(day)]

        self.assertEqual(laps[1], ["C"])

    def test_lifts_that_take_longer_than_the_gap_are_not_made_up(self):
        self.lift("C", bottom=(0, 0), top=(0, 1000))
        self.lift("D", bottom=(100, 1000), top=(2100, 1000))
        self.lift("E", bottom=(2200, 1000), top=(4200, 1000))
        up = ((0, 1000, 1400), (0, 0, 1000), (0, 0, 1000), (0, 1000, 1400))
        there = (4200, 1000, 1600)
        for gap_seconds, expected in ((310, ["C"]), (1200, ["C", "D", "E"])):
            with self.subTest(gap_seconds=gap_seconds):
                day = interrupted(up, (there, (4000, 0, 1000)), gap_seconds=gap_seconds)

                laps = [[ride[0] for ride in rides] for rides in self.lift_rides(day)]

                self.assertEqual(laps[1], expected)
                Activity.objects.all().delete()
                self.parser = ActivityParser()


class ClimbCutTests(SimpleTestCase):
    def test_the_highest_point_within_a_part_is_remembered(self):
        altitude = [1000, 1060, 1100, 1300, 1250, 1180, 1350]

        climbs = ActivityParser()._climbs(altitude, [(0, 1), (2, 4), (5, 6)])

        self.assertEqual(climbs, [[(0, 1), (1, 2), (2, 4)], [(5, 6)]])


class UncutTests(ClimbTestCase):
    def test_a_way_whose_climbs_match_nothing_is_matched_as_a_whole(self):
        self.lift("long", bottom=(0, 0), top=(0, 2500))
        top, bottom = (0, 2500, 1800), (0, 0, 1000)

        # It resumes lower than it stopped, so each of the two climbs ends or starts far from every station
        laps = self.rides((top, bottom, bottom, (0, 1300, 1450)), ((0, 900, 1300), top, bottom))

        self.assertEqual(laps[1], ["long"])

    def test_a_break_before_the_first_run_leads_to_no_guess(self):
        self.lift("lift", bottom=(0, 0), top=(0, 1000))
        top, bottom = (0, 1000, 1400), (0, 0, 1000)

        self.assertEqual(self.rides((top, top), (top, bottom, (0, -400, 1060))), [[]])


class SearchBoundTests(ClimbTestCase):
    def test_a_way_of_one_climb_that_finds_nothing_is_searched_once(self):
        parts = [((0, 400 * i, 1000 + 120 * i), (0, 400 * i + 200, 1060 + 120 * i)) for i in range(3)]
        top, valley = parts[-1][-1], (0, 0, 1000)

        with patch.object(self.parser, "get_aerialways", wraps=self.parser.get_aerialways) as search:
            self.rides((valley, (300, *top[1:]), valley, parts[0][0]), parts[1], (*parts[-1], valley))

        searched = [call.args for call in search.call_args_list if call.args[0]]
        self.assertEqual(len(searched), len({(start.coords, end.coords) for start, end in searched}))

    def test_a_way_with_20_gaps_stays_within_the_bound_of_searches(self):
        # No lifts, and every part and gap climbs: everything is searched
        parts = [((0, 400 * i, 1000 + 120 * i), (0, 400 * i + 200, 1060 + 120 * i)) for i in range(21)]
        top, valley = parts[-1][-1], (0, 0, 1000)

        with patch.object(self.parser, "get_aerialways", wraps=self.parser.get_aerialways) as search:
            self.rides((valley, top, valley, parts[0][0]), *parts[1:-1], (*parts[-1], valley))

        self.assertGreater(search.call_count, 21)
        self.assertLessEqual(search.call_count, 2 * 21 + 2)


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
