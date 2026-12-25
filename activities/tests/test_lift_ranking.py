"""Which lift is chosen when several connect the stations near a ride's ends."""

import random
from itertools import count
from types import SimpleNamespace
from unittest import mock

from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.test import TestCase

from activities.activity_parser import MAX_RIDE_SAMPLES, ActivityParser, _ride_samples
from osm.models import Aerialway, LiftFilterConfig, Node, Station, Way, WayNode

from .regression.resort import lonlat

BOTTOM, TOP = (0, 0), (0, 1000)  # metres east and north of the resort origin


def point(xy):
    return Point(*lonlat(*xy), srid=4326)


def ride_along(*corners, per_leg=15, sigma=4.0):
    """Noisy (lon, lat) samples along the line through ``corners``."""
    noise = random.Random(161)
    samples = []
    for (x0, y0), (x1, y1) in zip(corners, corners[1:]):
        for step in range(per_leg):
            t = step / (per_leg - 1)
            x, y = x0 + t * (x1 - x0), y0 + t * (y1 - y0)
            samples.append(lonlat(x + noise.gauss(0, sigma), y + noise.gauss(0, sigma)))
    return samples


class LiftRankingTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.osm_ids = count(1)
        self.stations = {}
        self.parser = ActivityParser()

    def node(self, xy):
        return Node.objects.create(osm_id=next(self.osm_ids), geom=point(xy))

    def station(self, xy, kind):
        if xy not in self.stations:
            self.stations[xy] = Station.objects.create(node=self.node(xy), name=f"{kind} {xy}", station=kind)
        return self.stations[xy]

    def lift(self, name, bottom=BOTTOM, top=TOP, via=(), kind="chair_lift", with_line=True):
        """A lift between two stations; lifts with the same ``bottom`` or ``top`` share that station."""
        ends = self.station(bottom, "bottom"), self.station(top, "top")
        way = Way.objects.create(osm_id=next(self.osm_ids))
        if with_line:
            nodes = [ends[0].node, *(self.node(xy) for xy in via), ends[1].node]
            for sequence, node in enumerate(nodes):
                WayNode.objects.create(way=way, node=node, sequence=sequence)
        lift = Aerialway.objects.create(way=way, aerialway=kind, name=name)
        lift.station_nodes.set(ends)
        return lift

    def direct(self, start=BOTTOM, end=TOP, ride=None):
        lift, uphill = self.parser.find_direct_lift(point(start), point(end), ride=ride)
        return lift and lift.name, uphill


class DirectLiftTests(LiftRankingTestCase):
    WEST, EAST = (-60, 500), (60, 500)

    def test_the_lift_the_ride_follows_wins_in_any_row_order(self):
        for order in (("west", "east"), ("east", "west")):
            for name in order:
                self.lift(name, via=[self.WEST if name == "west" else self.EAST])
            with self.subTest(order=order):
                self.assertEqual(self.direct(ride=ride_along(BOTTOM, self.WEST, TOP)), ("west", True))
                self.assertEqual(self.direct(ride=ride_along(BOTTOM, self.EAST, TOP)), ("east", True))
            Aerialway.objects.all().delete()

    def test_lift_without_a_line_is_measured_between_its_stations(self):
        self.lift("bowed", via=[(200, 500)])
        self.lift("no line", with_line=False)

        self.assertEqual(self.direct(ride=ride_along(BOTTOM, TOP))[0], "no line")
        self.assertEqual(self.direct(ride=ride_along(BOTTOM, (200, 500), TOP))[0], "bowed")

    def test_closed_way_is_measured_to_its_line_not_its_area(self):
        loop = self.lift("loop", via=[(-150, 500)])
        for sequence, node in enumerate((self.node((150, 500)), self.stations[BOTTOM].node), start=3):
            WayNode.objects.create(way=loop.way, node=node, sequence=sequence)
        self.lift("straight")

        self.assertEqual(self.direct(ride=ride_along(BOTTOM, TOP))[0], "straight")

    def test_without_samples_the_nearest_stations_win(self):
        self.lift("far", bottom=(100, 0), top=(100, 1000))
        self.lift("near", bottom=(10, 0), top=(10, 1000))

        for ride in (None, [], [lonlat(100, 500)]):
            with self.subTest(ride=ride):
                self.assertEqual(self.direct(ride=ride), ("near", True))

    def test_ties_go_to_the_lowest_id(self):
        first = self.lift("first")
        self.lift("second")
        Aerialway.objects.filter(pk=first.pk).update(name="first")  # moves the row behind the second one

        self.assertEqual(self.direct()[0], "first")
        self.assertEqual(self.direct(ride=ride_along(BOTTOM, TOP))[0], "first")

    def test_uphill_uses_the_chosen_lifts_own_stations(self):
        start, end = (0, 1060), (0, -60)
        self.lift("ridden")
        self.lift("other", bottom=(0, 1070), top=(0, 2000))  # its bottom station is the nearest to the start

        self.assertEqual(self.direct(start, end, ride_along(start, end)), ("ridden", False))
        self.assertEqual(self.direct(start, end), ("ridden", False))
        self.assertEqual(self.direct(end, start, ride_along(end, start)), ("ridden", True))

    def test_queries_do_not_grow_with_the_candidates(self):
        for x in (0, 60, 120):
            self.lift(f"lift {x}", via=[(x, 500)])
        start, end, ride = point(BOTTOM), point(TOP), ride_along(BOTTOM, (120, 500), TOP)

        # Stations at each end, the lifts, their stations, their way nodes
        with self.assertNumQueries(5):
            found = self.parser.get_aerialways(start, end, ride=ride)

        self.assertEqual([(lift.name, uphill) for lift, uphill in found], [("lift 120", True)])


class ExcludedLiftTests(LiftRankingTestCase):
    def test_excluded_types_never_win(self):
        for kind in sorted(LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES):
            self.lift(kind, kind=kind)
        ride = ride_along(BOTTOM, TOP)

        self.assertIsNone(self.direct(ride=ride)[0])
        self.assertEqual(self.parser.get_aerialways(point(BOTTOM), point(TOP), ride=ride), [])
        self.assertEqual(self.parser.get_aerialways(None, point(TOP)), [])

        self.lift("chair", via=[(200, 500)])
        self.assertEqual(self.direct(ride=ride)[0], "chair")
        self.assertEqual([lift.name for lift, _ in self.parser.get_aerialways(None, point(TOP))], ["chair"])

    def test_excluded_types_are_not_a_fallback(self):
        self.lift("disused", kind="disused")
        nowhere = (0, 1600)

        self.assertEqual(self.parser.get_aerialways(point(BOTTOM), point(nowhere)), [])
        self.assertEqual(self.parser.get_aerialways(point(nowhere), point(BOTTOM)), [])

    def test_excluded_types_have_no_graph_edge(self):
        self.lift("disused", kind="disused")
        chair = self.lift("chair")

        graph = self.parser.build_lift_graph(point(BOTTOM))

        self.assertEqual({lift.id for edges in graph.values() for _, _, lift in edges if lift}, {chair.id})

    def test_types_users_can_choose_are_kept(self):
        self.lift("carpet", kind="magic_carpet")

        self.assertEqual(self.direct()[0], "carpet")


class GraphPathTests(LiftRankingTestCase):
    def test_parallel_lifts_on_the_path_are_ranked_by_the_ride(self):
        summit = (0, 2000)
        self.lift("west", via=[(-60, 500)])
        self.lift("east", via=[(60, 500)])
        self.lift("upper", bottom=TOP, top=summit)

        for name, via in (("west", (-60, 500)), ("east", (60, 500))):
            ride = ride_along(BOTTOM, via, TOP, summit)
            for source in ("built", "cached"):
                with self.subTest(ride=name, graph=source):
                    found = self.parser.get_aerialways(point(BOTTOM), point(summit), ride=ride)
                    self.assertEqual([lift.name for lift, _ in found], [name, "upper"])

        found = self.parser.get_aerialways(point(BOTTOM), point(summit))
        self.assertEqual([lift.name for lift, _ in found], ["west", "upper"])


class RideSamplesTests(TestCase):
    def samples(self, start, end, size=500):
        streams = {"latlng": SimpleNamespace(data=[[46 + i / 1000, 7 + i / 1000] for i in range(size)])}
        previous, lap = SimpleNamespace(end_index_stream=start), SimpleNamespace(start_index_stream=end)
        return _ride_samples(streams, previous, lap)

    def test_long_ride_is_thinned_evenly_and_keeps_both_ends(self):
        samples = self.samples(100, 400)

        self.assertEqual(len(samples), MAX_RIDE_SAMPLES)
        self.assertEqual((samples[0], samples[-1]), ((7.1, 46.1), (7.4, 46.4)))
        steps = [b[0] - a[0] for a, b in zip(samples, samples[1:])]
        self.assertLess(max(steps) - min(steps), 0.0011)

    def test_short_ride_keeps_every_sample(self):
        self.assertEqual(len(self.samples(100, 104)), 5)

    def test_unusable_indices_give_no_samples(self):
        for start, end in ((10, 5), (None, 5), (5, None)):
            with self.subTest(start=start, end=end):
                self.assertEqual(self.samples(start, end), [])


class TrackDecidesTests(LiftRankingTestCase):
    """Two ways of lifts lead from the start to the end of a climb: the recorded one is stored."""

    LOW, HIGH = (0, 0), (0, 2000)
    EAST = ((0, 0), (300, 1000), (0, 2000))
    STRAIGHT = ((0, 0), (0, 1000), (0, 2000))

    def two_chains(self):
        self.lift("Long One", bottom=self.LOW, top=(300, 1000))
        self.lift("Long Two", bottom=(300, 1000), top=self.HIGH)
        self.lift("Short One", bottom=self.LOW, top=(0, 1000))
        self.lift("Short Two", bottom=(0, 1000), top=self.HIGH)

    def direct_and_chain(self):
        self.lift("Direct", bottom=self.LOW, top=self.HIGH)
        self.lift("Chair One", bottom=self.LOW, top=(300, 1000))
        self.lift("Chair Two", bottom=(300, 1000), top=self.HIGH)

    def matched(self, corners, seconds=600, samples=None, pause_at=None):
        """The names of the lifts matched to a climb along ``corners``, and the number of searches."""
        track = samples or ride_along(*corners, per_leg=30, sigma=2.0)
        times = [seconds * i / (len(track) - 1) for i in range(len(track))]
        if pause_at:
            times = [time + 400 * (i >= pause_at) for i, time in enumerate(times)]
        streams = {
            "time": SimpleNamespace(data=times),
            "latlng": SimpleNamespace(data=[(lat, lon) for lon, lat in track]),
            "altitude": SimpleNamespace(data=[1000 + 800 * i / (len(track) - 1) for i in range(len(track))]),
        }
        parser = self.parser
        with mock.patch.object(parser, "get_aerialways", wraps=parser.get_aerialways) as searches:
            rides = parser._aerialways_by_track(
                streams, 0, len(track) - 1, point(self.LOW), point(self.HIGH), ride=track[1:-1]
            )
        return [lift.name for lift, _ in rides], searches.call_count

    def test_either_of_two_chains_is_stored_as_ridden(self):
        self.two_chains()

        self.assertEqual(self.matched(self.EAST)[0], ["Long One", "Long Two"])
        self.assertEqual(self.matched(self.STRAIGHT), (["Short One", "Short Two"], 1))

    def test_a_direct_lift_and_a_chain_are_each_stored_as_ridden(self):
        self.direct_and_chain()

        self.assertEqual(self.matched(self.EAST)[0], ["Chair One", "Chair Two"])
        self.assertEqual(self.matched(self.STRAIGHT), (["Direct"], 1))

    def test_the_chain_is_found_behind_a_gap(self):
        self.direct_and_chain()

        self.assertEqual(self.matched(self.EAST, pause_at=20)[0], ["Chair One", "Chair Two"])

    def test_with_hardly_any_samples_the_first_result_stays(self):
        self.direct_and_chain()
        samples = [lonlat(0, 0), lonlat(300, 1000), lonlat(300, 1100), lonlat(0, 2000)]

        self.assertEqual(self.matched(None, samples=samples), (["Direct"], 1))

    def test_a_track_far_from_every_lift_keeps_the_first_result(self):
        self.two_chains()
        self.lift("Direct", bottom=self.LOW, top=self.HIGH)

        names, searches = self.matched(((0, 0), (-200, 200), (-200, 1800), (0, 2000)))

        self.assertEqual(names, ["Direct"])
        self.assertLessEqual(searches, 4)

    def test_a_way_fitting_only_a_little_better_does_not_replace_the_first(self):
        self.lift("Direct", bottom=self.LOW, top=self.HIGH)
        self.lift("Chair One", bottom=self.LOW, top=(20, 1000))
        self.lift("Chair Two", bottom=(20, 1000), top=self.HIGH)

        self.assertEqual(self.matched(((0, 0), (65, 100), (65, 1900), (0, 2000))), (["Direct"], 3))

    def test_no_more_than_three_other_ways_are_searched(self):
        for name, x in (("a", 0), ("b", -100), ("c", -200), ("d", -300), ("e", -400)):
            self.lift(name, bottom=self.LOW, top=self.HIGH, via=[(x, 1000)])

        names, searches = self.matched(((0, 0), (600, 1000), (0, 2000)))

        self.assertEqual(searches, 4)

    def test_a_better_way_with_a_ride_down_is_not_taken(self):
        self.lift("Direct", bottom=self.LOW, top=self.HIGH)
        self.lift("Up and over", bottom=self.LOW, top=(300, 2400))
        self.lift("Back down", bottom=self.HIGH, top=(300, 2400))
        for xy, altitude in ((self.HIGH, 2000), ((300, 2400), 2500)):
            self.stations[xy].altitude = altitude
            self.stations[xy].save()

        names, _ = self.matched(((0, 0), (300, 2400), (0, 2000)))

        self.assertEqual(names, ["Direct"])

    def test_a_better_way_without_time_for_it_is_not_taken(self):
        self.direct_and_chain()

        self.assertEqual(self.matched(self.EAST, seconds=60)[0], ["Direct"])

    def test_the_lifts_left_out_stay_in_the_graph_and_for_the_next_climb(self):
        self.direct_and_chain()
        self.matched(self.EAST)
        self.assertEqual(self.matched(self.EAST)[0], ["Chair One", "Chair Two"])

        def edges():
            graph = self.parser.build_lift_graph(point(self.LOW))
            return {s.pk: [(e[1].pk, e[2] and e[2].pk) for e in graph[s]] for s in graph}

        before = edges()
        left_out = frozenset(Aerialway.objects.filter(name__in=["Direct", "Chair One"]).values_list("pk", flat=True))

        found = self.parser.get_aerialways(point(self.LOW), point(self.HIGH), without=left_out)
        again = self.parser.get_aerialways(point(self.LOW), point(self.HIGH))

        self.assertEqual(found, [])
        self.assertEqual([lift.name for lift, _ in again], ["Direct"])
        self.assertEqual(edges(), before)

    def test_a_repeated_search_does_without_the_fallback(self):
        self.lift("Direct", bottom=self.LOW, top=self.HIGH)

        with mock.patch.object(ActivityParser, "_find_aerialway_fallback") as fallback:
            names, searches = self.matched(self.EAST)

        self.assertEqual((names, searches), (["Direct"], 2))
        fallback.assert_not_called()

        with mock.patch.object(ActivityParser, "_find_aerialway_fallback", return_value=None) as fallback:
            # No station near either end
            self.parser.get_aerialways(point((3000, 0)), point((3000, 2000)), without=frozenset([0]))

        fallback.assert_not_called()
