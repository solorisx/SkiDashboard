"""Whether a lift was ridden up or down, and when the first climb of a day is not a lift ride."""

from itertools import product

from django.test import SimpleTestCase

from activities.activity_parser import _leg_uphill
from osm.models import Station

from .test_lift_fallbacks import START, FallbackTestCase, track
from .test_lift_ranking import BOTTOM, TOP, point


class LegUphillTests(SimpleTestCase):
    TAGS = ("bottom", "mid", "top", None)
    # Without usable altitudes; every other pair is uphill
    DOWNHILL = {("top", "bottom"), ("top", "mid"), ("top", None), ("mid", "bottom"), (None, "bottom")}

    def check(self, altitudes, expected):
        for tags in product(self.TAGS, repeat=2):
            with self.subTest(tags=tags, altitudes=altitudes):
                a, b = (Station(station=tag, altitude=altitude) for tag, altitude in zip(tags, altitudes))
                self.assertIs(_leg_uphill(a, b), expected(tags))

    def test_altitudes_decide_when_they_differ(self):
        self.check((1500, 1900), lambda tags: True)
        self.check((1900, 1500), lambda tags: False)
        self.check((0, 100), lambda tags: True)

    def test_tags_decide_without_two_different_altitudes(self):
        for altitudes in ((None, None), (1500, None), (None, 1500), (1500, 1500)):
            self.check(altitudes, lambda tags: tags not in self.DOWNHILL)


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
