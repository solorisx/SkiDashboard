"""Runs and lift rides around a long recording gap, on synthetic days over the fictional resort."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase

from activities.activity_parser import (
    ActivityParser,
    ActivityParserConfig,
    ProfileManager,
    _without_stale_positions,
    process_track,
    sync_strava_activity,
)
from activities.ingest.track import Track, TrackPoint, track_to_streams
from activities.models import Activity, Lap, LiftRide
from osm.models import Aerialway, Node, Station, Way, WayNode

from .regression.resort import build_resort, lonlat
from .regression.tracks import DAYS, LIFT_SPEED, RUN_SPEED, day, gap, lift, pause, run
from .test_lift_fallbacks import START, FallbackTestCase
from .test_lift_ranking import point
from .test_strava_split import strava_summary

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
        self.legs = legs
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


# 350 m and 600 m beyond the top of the gondola, the first 10 m below it
BEYOND = (1174, 1904, 1990)
FAR_BEYOND = (1298, 2121, 1990)
# On the way down, 350 m before the bottom station
SHORT_OF_BOTTOM = (380, 505, 1620)
BOTTOM_XY, TOP_XY = (200, 200, 1500), (1000, 1600, 2000)
DOWN_FROM_TOP = move(TOP_XY, (700, 1350, 1875), (600, 900, 1750), (300, 600, 1620), BOTTOM_XY)


class OffEndTests(RecordingGapTestCase):
    """A lift ridden while nothing was recorded, one end of the gap off the lift."""

    def resume_at(self, place):
        """A ride, a run, and after a gap the recording is at ``place``, from where a run goes past the top."""
        self.parse(
            pause(),
            lift("Alpha Gondola"),
            *ALPHA_DOWN,
            gap(600),
            move(place, (1400, 1300, place[2] - 100), (900, 600, place[2] - 180), BOTTOM_XY),
            pause(),
        )

    def assert_second_ride(self):
        self.assertEqual(self.rides(), [["Alpha Gondola"], ["Alpha Gondola"]])
        second = LiftRide.objects.order_by("timestamp").last()
        self.assertEqual((second.timestamp, second.uphill), (self.at(self.after_gap[0] - 1), True))

    def at(self, index):
        return self.start + timedelta(seconds=self.seconds[index])

    def test_resumed_beyond_the_top(self):
        self.resume_at(BEYOND)

        self.assert_second_ride()

    def test_stopped_before_the_bottom(self):
        self.parse(
            pause(),
            lift("Alpha Gondola"),
            pause(),
            move(TOP_XY, (600, 900, 1750), SHORT_OF_BOTTOM),
            gap(600),
            DOWN_FROM_TOP,
            pause(),
        )

        self.assert_second_ride()

    def test_resumed_600_m_beyond_the_top(self):
        self.resume_at(FAR_BEYOND)

        self.assertEqual(self.rides()[1], [])

    def test_off_both_ends(self):
        self.parse(
            pause(),
            lift("Alpha Gondola"),
            pause(),
            move(TOP_XY, (600, 900, 1750), SHORT_OF_BOTTOM),
            gap(600),
            move(BEYOND, (1400, 1300, 1890), (900, 600, 1810), BOTTOM_XY),
            pause(),
        )

        self.assertEqual(self.rides()[1], [])

    def test_a_climb_that_does_not_fit_the_height_of_the_lift(self):
        # From the bottom at 1500 m: the lift climbs 500 m
        for altitude, expected in ((1740, []), (1760, ["Alpha Gondola"]), (2040, ["Alpha Gondola"]), (2060, [])):
            with self.subTest(altitude=altitude):
                Activity.objects.all().delete()
                cache.clear()

                self.resume_at((*BEYOND[:2], altitude))

                self.assertEqual(self.rides()[1], expected)

    def test_without_station_altitudes_the_height_is_not_asked(self):
        Station.objects.update(altitude=None)

        self.resume_at((*BEYOND[:2], 1700))

        self.assertEqual(self.rides()[1], ["Alpha Gondola"])

    def add_lift(self, name, bottom, top):
        way = Way.objects.create(osm_id=1 + Way.objects.order_by("osm_id").last().osm_id)
        other = Aerialway.objects.create(way=way, aerialway="chair_lift", name=name)
        for order, station in enumerate((bottom, top)):
            WayNode.objects.create(way=way, node=station.node, sequence=order)
            other.station_nodes.add(station)

    def station(self, xy, kind):
        lon, lat = lonlat(*xy)
        osm_id = 1 + Node.objects.order_by("osm_id").last().osm_id
        node = Node.objects.create(osm_id=osm_id, geom=f"SRID=4326;POINT({lon} {lat})")
        return Station.objects.create(node=node, name=f"{kind} {xy}", station=kind)

    def test_two_lifts_that_fit(self):
        self.add_lift("Beside", self.station((260, 170), "bottom"), self.station((1060, 1570), "top"))

        self.resume_at(BEYOND)

        self.assertEqual(self.rides()[1], [])

    def test_twins_between_the_same_stations(self):
        stations = Aerialway.objects.get(name="Alpha Gondola").station_nodes
        self.add_lift("Twin", stations.get(station="bottom"), stations.get(station="top"))

        self.resume_at(BEYOND)

        self.assertEqual(len(self.rides()[1]), 1)

    def test_a_place_in_another_area(self):
        self.parse(
            pause(),
            lift("Alpha Gondola"),
            *ALPHA_DOWN,
            gap(3000),
            move((5000, 3000, 2000), (5000, 2000, 1700)),
            pause(),
        )

        self.assertEqual(self.rides()[1], [])

    def test_one_search_per_gap(self):
        with patch.object(ActivityParser, "_lift_off_end", autospec=True, return_value=None) as search:
            self.resume_at(FAR_BEYOND)

        self.assertEqual(search.call_count, 1)

    def across(self, a, b):
        """Streams of a gap from ``a`` to ``b`` that climbs 500 m."""
        return {
            "time": SimpleNamespace(data=[0, 600]),
            "latlng": SimpleNamespace(data=[lonlat(*xy[:2])[::-1] for xy in (a, b)]),
            "altitude": SimpleNamespace(data=[1500, 2000]),
        }

    def test_a_lift_is_not_ridden_down_across_a_gap(self):
        parser = ActivityParser()

        self.assertEqual(parser._lift_off_end(self.across(BOTTOM_XY, BEYOND), 0, 1).name, "Alpha Gondola")
        self.assertIsNone(parser._lift_off_end(self.across(BEYOND, BOTTOM_XY), 0, 1))

    def test_a_gap_is_searched_once_however_often_it_is_asked_for(self):
        parser, streams = ActivityParser(), self.across(BOTTOM_XY, FAR_BEYOND)
        activity = SimpleNamespace(start_position=None)

        with patch.object(parser, "_lift_off_end", return_value=None) as search:
            for _ in range(2):
                parser._match_gap(activity, streams, 0, 1)

        self.assertEqual(search.call_count, 1)


class StalePositionTests(RecordingGapTestCase):
    """The recording resumes at the new altitude and still at the old position."""

    def resume_at_the_old_place(self, altitude):
        self.parse(
            pause(),
            lift("Alpha Gondola"),
            *ALPHA_DOWN,
            gap(600),
            move((200, 200, altitude), (210, 200, altitude), speed=2.5),
            DOWN_FROM_TOP,
            pause(),
        )

    def test_the_old_position_is_replaced_by_the_first_new_one(self):
        for altitude in (2000, 2012):
            with self.subTest(altitude=altitude):
                Activity.objects.all().delete()
                cache.clear()

                self.resume_at_the_old_place(altitude)

                self.assertEqual(self.rides(), [["Alpha Gondola"], ["Alpha Gondola"]])
                top = lonlat(1000, 1600)
                self.assertAlmostEqual(self.laps[1].start_position.x, top[0], delta=0.0005)
                self.assertAlmostEqual(self.laps[1].start_position.y, top[1], delta=0.0005)

    def test_a_strava_import_gives_the_same(self):
        self.resume_at_the_old_place(2000)
        uploaded = self.rides()
        with patch.dict(DAYS, {"gap_day": self.legs}):
            track = day("gap_day")
        streams = track_to_streams(track)
        positions = list(streams["latlng"].data)
        Activity.objects.all().delete()

        with (
            patch("activities.activity_parser.load_activity", return_value=strava_summary(track)),
            patch("activities.activity_parser.load_activity_streams", return_value=streams),
            patch.object(ActivityParser, "update_strava_description"),
        ):
            activity = sync_strava_activity(self.user, "42")

        self.laps = list(activity.laps.order_by("lap_index"))
        self.assertEqual(self.rides(), uploaded)
        self.assertEqual(streams["latlng"].data, positions)  # what was loaded stays as it was

    def streams(self, *corners, altitudes, seconds):
        return {
            "time": SimpleNamespace(data=list(seconds)),
            "latlng": SimpleNamespace(data=[lonlat(x, y)[::-1] for x, y in corners]),
            "altitude": SimpleNamespace(data=list(altitudes)),
        }

    def test_which_positions_are_replaced(self):
        old, moved = (0, 0), (0, 1000)
        cases = {
            "stale until a step": ([old, old, (30, 0), moved], [1500, 2000, 2000, 2000], [0, 600, 602, 604], 2),
            "no step: the altitude was corrected": (
                [old, old, (0, 60), (0, 120)],
                [1500, 1560, 1560, 1560],
                [0, 600, 602, 604],
                0,
            ),
            "a step under 200 m": ([old, old, (0, 190)], [1500, 2000, 2000], [0, 600, 602], 0),
            "no change of altitude": ([old, old, moved], [1500, 1540, 1540], [0, 600, 602], 0),
            "no gap": ([old, old, moved], [1500, 2000, 2000], [0, 300, 302], 0),
            "moved across the gap": ([old, (0, 60), moved], [1500, 2000, 2000], [0, 600, 602], 0),
            "stale to the end": ([old, old, old], [1500, 2000, 2000], [0, 600, 602], 0),
        }
        for name, (corners, altitudes, seconds, replaced) in cases.items():
            with self.subTest(name):
                streams = self.streams(*corners, altitudes=altitudes, seconds=seconds)
                before = list(streams["latlng"].data)

                fixed = _without_stale_positions(streams, 300)["latlng"].data

                self.assertEqual(sum(a != b for a, b in zip(before, fixed)), replaced)
                self.assertEqual(streams["latlng"].data, before)


class StaleDistanceTests(RecordingGapTestCase):
    """The jump from a stale position is not distance skied on the run."""

    UP = ((0, 0, 1500), (0, 800, 2000))
    DOWN = ((2000, 2000, 2400), (2000, 1000, 2000))  # 1 km, from the top of another lift

    def day(self):
        """Up, a gap, two samples at the old place with the new altitude, then down from where the skier is."""
        track = interrupted(self.UP, self.DOWN, gap_seconds=900)
        first = next(i for i, point in enumerate(track.points) if point.altitude == 2400)
        lon, lat = lonlat(0, 800)
        track.points[first:first] = [
            TrackPoint(track.points[first].time - timedelta(seconds=back), lat, lon, 2400) for back in (4, 2)
        ]
        return track

    def test_a_run_from_a_stale_position_has_the_distance_of_the_way_down(self):
        activity = process_track(self.user, self.day())

        run_ = activity.laps.get()
        self.assertAlmostEqual(run_.total_distance, 1000, delta=20)
        seconds = run_.total_elapsed_time.total_seconds()
        self.assertAlmostEqual(run_.avg_speed, run_.total_distance / seconds, delta=0.1)
        activity.refresh_from_db()
        self.assertAlmostEqual(activity.total_distance, run_.total_distance)

    def test_a_recorded_distance_with_the_jump_gives_the_same(self):
        streams = track_to_streams(self.day())  # its distance is added up from the positions

        fixed = _without_stale_positions(streams, 300)["distance"].data

        real = next(i for i, altitude in enumerate(streams["altitude"].data) if altitude == 2400) + 2
        self.assertEqual(fixed[real - 2 : real], [streams["distance"].data[real]] * 2)
        self.assertEqual(fixed[real:], streams["distance"].data[real:])

    def stale_twice(self, distance):
        corners = [(0, 0), (0, 0), (0, 1000), (0, 1100), (0, 1100), (0, 2000)]
        return {
            "time": SimpleNamespace(data=[0, 600, 602, 604, 1600, 1602]),
            "latlng": SimpleNamespace(data=[lonlat(x, y)[::-1] for x, y in corners]),
            "altitude": SimpleNamespace(data=[1500, 2000, 2000, 2000, 2500, 2500]),
            "distance": SimpleNamespace(data=distance),
        }

    def test_two_stale_places_are_both_corrected(self):
        streams = self.stale_twice([0, 0, 1000, 1100, 1100, 2000])

        fixed = _without_stale_positions(streams, 300)["distance"].data

        self.assertEqual(fixed, [0, 1000, 1000, 1100, 2000, 2000])
        self.assertEqual(streams["distance"].data, [0, 0, 1000, 1100, 1100, 2000])

    def test_a_small_step_of_the_recorded_distance_is_left_alone(self):
        streams = self.stale_twice([0, 0, 86, 186, 186, 272])

        fixed = _without_stale_positions(streams, 300)

        self.assertIs(fixed["distance"], streams["distance"])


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


class SameTopTests(ClimbTestCase):
    """A lift and a chain of two lead to the same top: the parser asks the track."""

    AROUND = ((0, 2000, 1800), (0, 0, 1000), (0, 0, 1000), (300, 1000, 1400), (0, 2000, 1800), (0, 0, 1000))

    def setUp(self):
        super().setUp()
        self.lift("Direct", bottom=(0, 0), top=(0, 2000))
        self.lift("Chair One", bottom=(0, 0), top=(300, 1000))
        self.lift("Chair Two", bottom=(300, 1000), top=(0, 2000))

    def rides(self, *parts):
        # Time enough for two chairs
        return [[ride[0] for ride in rides] for rides in self.lift_rides(interrupted(*parts, per_leg=150))]

    def test_a_way_without_a_gap(self):
        laps = self.rides(self.AROUND)

        self.assertEqual(laps[1], ["Chair One", "Chair Two"])

    def test_a_way_behind_a_gap(self):
        laps = self.rides(self.AROUND[:3], self.AROUND[2:])

        self.assertEqual(laps[1], ["Chair One", "Chair Two"])
