"""Whether a lift was ridden up or down, and when the first climb of a day is not a lift ride."""

from itertools import product

from django.core.cache import cache
from django.test import SimpleTestCase

from activities.activity_parser import _leg_uphill
from osm.models import Aerialway, Station

from .test_lift_fallbacks import START, FallbackTestCase, track
from .test_lift_ranking import BOTTOM, TOP, point


class LegUphillTests(SimpleTestCase):
    TAGS = ("bottom", "mid", "top", None)
    UPHILL = {("bottom", "mid"), ("bottom", "top"), ("bottom", None), ("mid", "top"), (None, "top")}
    DOWNHILL = {(b, a) for a, b in UPHILL}  # every other pair conflicts or gives no direction

    def check(self, altitudes, unclear):
        """``unclear`` is the expected result for the tag pairs that give no direction."""
        for tags in product(self.TAGS, repeat=2):
            with self.subTest(tags=tags, altitudes=altitudes):
                a, b = (Station(station=tag, altitude=altitude) for tag, altitude in zip(tags, altitudes))
                expected = tags in self.UPHILL or (unclear and tags not in self.DOWNHILL)
                self.assertIs(_leg_uphill(a, b), expected)

    def test_altitudes_decide_only_when_the_tags_do_not(self):
        self.check((1500, 1900), True)
        self.check((1900, 1500), False)
        self.check((0, 100), True)

    def test_without_two_different_altitudes_an_unclear_leg_is_uphill(self):
        for altitudes in ((None, None), (1500, None), (None, 1500), (1500, 1500)):
            self.check(altitudes, True)


class SharedStationTests(FallbackTestCase):
    """Lift B starts at the station where lift A ends, which is tagged as the top of A."""

    SUMMIT = (0, 2500)

    def found(self, start, end):
        return [(lift.name, uphill) for lift, uphill in self.parser.get_aerialways(point(start), point(end))]

    def lifts(self, *altitudes):
        self.lift("A")
        self.lift("B", bottom=TOP, top=self.SUMMIT)
        for xy, altitude in zip((BOTTOM, TOP, self.SUMMIT), altitudes):
            Station.objects.filter(pk=self.stations[xy].pk).update(altitude=altitude)

    def test_both_lifts_go_up_without_altitudes(self):
        self.lifts()

        self.assertEqual(self.found(BOTTOM, self.SUMMIT), [("A", True), ("B", True)])

    def test_altitudes_give_both_directions(self):
        self.lifts(1500, 1900, 2500)

        self.assertEqual(self.found(BOTTOM, self.SUMMIT), [("A", True), ("B", True)])
        self.assertEqual(self.found(self.SUMMIT, BOTTOM), [("B", False), ("A", False)])

    def test_lift_over_a_ridge_is_one_ride(self):
        bottom, mid, top = (0, 1060), (0, 1800), (0, 2500)
        self.lift("A")
        self.lift("L", bottom=bottom, via=[mid], top=top).station_nodes.add(self.station(mid, "mid"))
        for xy, altitude in ((BOTTOM, 1500), (TOP, 1900), (bottom, 1900), (mid, 2300), (top, 2200)):
            Station.objects.filter(pk=self.stations[xy].pk).update(altitude=altitude)

        self.assertEqual(self.found(BOTTOM, top), [("A", True), ("L", True)])

    def test_second_lift_with_a_mid_station_is_one_ride(self):
        mid = (0, 1800)
        self.lifts()
        Aerialway.objects.get(name="B").station_nodes.add(self.station(mid, "mid"))

        # Without altitudes, on a plain lift and on one over a ridge
        for altitudes in ((None,) * 4, (1500, 1900, 2300, 2600), (1500, 1900, 2300, 2200)):
            for xy, altitude in zip((BOTTOM, TOP, mid, self.SUMMIT), altitudes):
                Station.objects.filter(pk=self.stations[xy].pk).update(altitude=altitude)
            cache.clear()  # the graph holds the altitudes
            with self.subTest(altitudes=altitudes):
                self.assertEqual(self.found(BOTTOM, self.SUMMIT), [("A", True), ("B", True)])

    def test_down_through_a_mid_station_is_one_ride(self):
        bottom, mid = (0, 1060), (0, 1800)
        self.lift("A")
        self.lift("L", bottom=bottom, top=self.SUMMIT).station_nodes.add(self.station(mid, "mid"))

        self.assertEqual(self.found(self.SUMMIT, bottom), [("L", False)])
        self.assertEqual(self.found(self.SUMMIT, BOTTOM), [("L", False), ("A", False)])


class DirectLiftDirectionTests(FallbackTestCase):
    MID = (0, 500)

    def test_direction_from_tags(self):
        self.lift("gondola", via=[self.MID]).station_nodes.add(self.station(self.MID, "mid"))

        for start, end, uphill in (
            (TOP, BOTTOM, False),
            (TOP, self.MID, False),
            (self.MID, BOTTOM, False),
            (BOTTOM, self.MID, True),
            (self.MID, TOP, True),
        ):
            with self.subTest(start=start, end=end):
                self.assertEqual(self.direct(start, end), ("gondola", uphill))


class FirstClimbTests(FallbackTestCase):
    WALK_UP = track((2000, 1000, 1500), (100, 1000, 1900), (2000, 1000, 1500))
    # 400 m from the bottom station
    CAR_PARK = track((400, 0, 1500), (0, 0, 1500), (0, 1000, 1900), (0, 0, 1500))

    def test_climb_on_foot_to_a_top_station_has_no_lift(self):
        self.lift("lift")

        self.assertEqual(self.lift_rides(self.WALK_UP), [[]])

    def test_start_at_a_car_park_gives_the_lift(self):
        self.lift("lift")

        self.assertEqual(self.lift_rides(self.CAR_PARK), [[("lift", True, START)]])

    def test_the_line_may_run_downhill(self):
        self.lift("lift", bottom=TOP, top=BOTTOM)

        self.assertEqual(self.lift_rides(self.CAR_PARK), [[("lift", True, START)]])

    def test_recording_that_starts_on_a_lift_without_towers(self):
        self.lift("lift", top=(0, 1200))  # the start is 600 m from both stations

        laps = self.lift_rides(track((0, 600, 1700), (0, 1200, 1900), (0, 0, 1500)))

        self.assertEqual(laps, [[("lift", True, START)]])

    def test_lift_without_a_line_is_not_taken(self):
        self.lift("lift", with_line=False)

        self.assertEqual(self.lift_rides(self.CAR_PARK), [[]])

    def test_far_end_check_takes_one_query(self):
        lift = self.lift("lift", via=[(0, 500)])
        track_points = [[p.lat, p.lon] for p in self.CAR_PARK.points]

        with self.assertNumQueries(1):
            self.assertTrue(self.parser._passed_far_end(lift, point(TOP), track_points))
        lift.way = None
        with self.assertNumQueries(0):
            self.assertFalse(self.parser._passed_far_end(lift, point(TOP), track_points))
