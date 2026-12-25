"""Lift matching where the plain station-to-station match is not enough: first lap, fallbacks, graph, exceptions."""

from datetime import datetime, timedelta, timezone
from math import hypot
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext

from activities.activity_parser import ActivityParser, _ride_samples
from activities.ingest.track import Track, TrackPoint, track_to_streams
from activities.models import Activity, LiftRide
from osm.models import Aerialway, Station, Way, WayNode

from .regression.resort import build_resort, lonlat
from .regression.tracks import DAYS, day, lift, pause, run
from .test_lift_ranking import BOTTOM, TOP, LiftRankingTestCase, point, ride_along

START = datetime(2026, 1, 15, 8, 0, tzinfo=timezone.utc)
REPLACED_OSM_ID, REPLACEMENT_OSM_ID = 29258980, 20011874


def names(lifts):
    return [lift.name for lift in lifts]


class FallbackTestCase(LiftRankingTestCase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user("skier", "skier@example.com")

    def bare_lift(self, name, *corners, kind="chair_lift"):
        """A lift without stations along ``corners``."""
        way = Way.objects.create(osm_id=next(self.osm_ids))
        for sequence, xy in enumerate(corners):
            WayNode.objects.create(way=way, node=self.node(xy), sequence=sequence)
        return Aerialway.objects.create(way=way, aerialway=kind, name=name)

    def lift_rides(self, track):
        """(lift name, uphill, timestamp) per lap of a day, without the steps that follow the lift matching."""
        streams = track_to_streams(track)
        lon, lat = track.points[0].lon, track.points[0].lat
        activity = Activity.objects.create(
            user=self.user,
            name="Day",
            timestamp=track.start_time,
            start_time=track.start_time,
            total_elapsed_time=track.duration,
            total_timer_time=track.duration,
            total_distance=0,
            start_position=f"SRID=4326;POINT({lon} {lat})",
            sport_profile_name="AlpineSki",
        )
        self.parser.split_activity(activity, streams)
        self.parser._process_lift_rides(activity, streams)
        rides = LiftRide.objects.order_by("timestamp", "id")
        return [
            [(ride.aerialway.name, ride.uphill, ride.timestamp) for ride in rides.filter(lap=lap)]
            for lap in activity.laps.order_by("lap_index")
        ]


def track(*corners, per_leg=60):
    """A day through (x, y, altitude) corners, one sample every 2 s."""
    points = []
    for a, b in zip(corners, corners[1:]):
        for step in range(per_leg):
            x, y, altitude = (p + step / per_leg * (q - p) for p, q in zip(a, b))
            lon, lat = lonlat(x, y)
            points.append(TrackPoint(START + timedelta(seconds=2 * len(points)), lat, lon, altitude))
    return Track(provider="file", external_id="t", points=points, timezone="UTC")


class FirstLapTests(FallbackTestCase):
    def test_day_starting_in_the_valley_follows_the_track(self):
        # The other lift's top is nearer to the start of the first run
        self.lift("other", bottom=(1500, 0), top=(20, 1040))
        self.lift("ridden")

        laps = self.lift_rides(track((0, 0, 1500), (0, 1000, 1900), (20, 1035, 1905), (0, 0, 1500)))

        self.assertEqual(laps, [[("ridden", True, START)]])

    def test_parallel_first_lifts_are_ranked_by_the_ride(self):
        self.lift("west", via=[(-60, 500)])
        self.lift("east", via=[(60, 500)])

        laps = self.lift_rides(track((0, 0, 1500), (60, 500, 1700), (0, 1000, 1900), (0, 0, 1500)))

        self.assertEqual([[ride[:2] for ride in rides] for rides in laps], [[("east", True)]])

    def test_day_starting_at_the_top_has_the_first_lift(self):
        self.lift("lift")

        laps = self.lift_rides(track((0, 1000, 1900), (0, 0, 1500), (0, 1000, 1900), (0, 0, 1500)))

        self.assertEqual([[ride[:2] for ride in rides] for rides in laps], [[("lift", True)], [("lift", True)]])

    def test_recording_that_starts_on_the_lift(self):
        # 500 m from both stations, with a tower nearby
        self.lift("ridden", via=[(0, 500)])

        laps = self.lift_rides(track((0, 480, 1700), (0, 1000, 1900), (0, 0, 1500)))

        self.assertEqual(laps, [[("ridden", True, START)]])

    def test_recording_that_starts_away_from_the_lift(self):
        # 600 m from the bottom station: nothing connects the start with the top
        self.lift("ridden")

        laps = self.lift_rides(track((600, 0, 1500), (0, 0, 1500), (0, 1000, 1900), (0, 0, 1500)))

        self.assertEqual(laps, [[("ridden", True, START)]])

    def test_samples_before_the_first_lap(self):
        streams = track_to_streams(track((0, 0, 1500), (0, 1000, 1900), per_leg=20))
        lap = type("Lap", (), {"start_index_stream": 10})

        samples = _ride_samples(streams, None, lap)

        self.assertEqual(len(samples), 11)
        self.assertAlmostEqual(samples[0][1], lonlat(0, 0)[1])


class NodeFallbackTests(FallbackTestCase):
    def closest(self, xy, **kwargs):
        return self.parser.get_closest_aerialways(point(xy), use_nodes=True, **kwargs)

    def test_lifts_within_the_distance_nearest_first(self):
        self.bare_lift("far", (90, 0), (90, 1000))
        self.bare_lift("near", (30, 0), (30, 1000))
        self.bare_lift("beyond", (110, 0), (110, 1000))

        self.assertEqual(names(self.closest((0, 0), max_distance=100)), ["near", "far"])
        self.assertEqual(
            self.parser.get_closest_aerialway(point((0, 0)), max_distance=100, use_nodes=True).name, "near"
        )

    def test_nothing_beyond_the_distance(self):
        self.bare_lift("beyond", (110, 0), (110, 1000))

        self.assertEqual(names(self.closest((0, 0), max_distance=100)), [])
        self.assertIsNone(self.parser.get_closest_aerialway(point((0, 0)), max_distance=100, use_nodes=True))

    def test_equal_distances_go_to_the_lowest_id(self):
        for use_nodes in (True, False):
            first = self.lift("first")
            self.lift("second")
            Aerialway.objects.filter(pk=first.pk).update(name="first")  # moves the row behind the second one
            with self.subTest(use_nodes=use_nodes):
                found = self.parser.get_closest_aerialways(point(BOTTOM), use_nodes=use_nodes)
                self.assertEqual(names(found), ["first", "second"])
            Aerialway.objects.all().delete()

    def test_the_search_along_the_lines_is_one_indexed_query(self):
        self.bare_lift("bare", BOTTOM, TOP)

        with CaptureQueriesContext(connection) as context:
            lift = self.parser._find_aerialway_fallback(point(BOTTOM), point(TOP), [], [])

        self.assertEqual(lift.name, "bare")
        [query] = context.captured_queries
        self.assertIn("ST_DWithin", query["sql"])

    def test_excluded_types_are_left_out(self):
        self.bare_lift("goods", (0, 0), (0, 1000), kind="goods")

        self.assertEqual(names(self.closest((0, 0))), [])

    def test_the_operation_always_ends(self):
        self.bare_lift("lift", (0, 0), (0, 1000))
        for xy in ((0, 0), (5000, 0)):
            for use_nodes in (True, False):
                with self.subTest(xy=xy, use_nodes=use_nodes):
                    self.parser.get_closest_aerialways(point(xy), use_nodes=use_nodes)
                    self.assertEqual(self.parser.profiler.current_operations, {})
        with self.assertRaises(ValueError):
            self.parser.get_closest_aerialways(point((0, 0)), bottom_only=True, top_only=True)
        self.assertEqual(self.parser.profiler.current_operations, {})

    def test_lift_without_stations_is_found_by_its_line(self):
        self.bare_lift("bare", BOTTOM, TOP)

        found = self.parser.get_aerialways(point(BOTTOM), point(TOP))
        self.assertEqual([(lift.name, uphill) for lift, uphill in found], [("bare", True)])

    def test_lift_near_one_end_only_is_not_ridden(self):
        self.bare_lift("passing", (-1000, 0), (50, 0), (1000, 0))

        self.assertEqual(self.parser.get_aerialways(point(BOTTOM), point(TOP)), [])
        self.assertEqual(self.parser.get_aerialways(point(TOP), point(BOTTOM)), [])

    def test_climb_on_foot_past_a_tower_has_no_lift(self):
        self.bare_lift("passing", (-1000, 0), (50, 0), (1000, 0))

        laps = self.lift_rides(track((0, 0, 1500), (0, 1000, 1900), (0, 0, 1500)))

        self.assertEqual(laps, [[]])

    def test_nearest_lift_that_reaches_the_other_end_wins(self):
        self.bare_lift("passing", (-1000, 0), (10, 0), (1000, 0))
        self.bare_lift("ridden", (60, 0), (60, 1000))

        self.assertEqual([lift.name for lift, _ in self.parser.get_aerialways(point(BOTTOM), point(TOP))], ["ridden"])


class StationFallbackTests(FallbackTestCase):
    """One end of the ride has stations nearby, the other has none within 250 m."""

    def found(self, start, end):
        return [lift.name for lift, _ in self.parser.get_aerialways(point(start), point(end))]

    def test_lift_that_ends_400_m_away_is_ignored(self):
        self.lift("lift")

        self.assertEqual(self.found(BOTTOM, (0, 1400)), [])
        self.assertEqual(self.found((0, 1400), BOTTOM), [])

    def test_lift_passing_the_end_without_stations_is_ignored(self):
        self.lift("lift")
        self.bare_lift("passing", (-1000, 1500), (50, 1500), (1000, 1500))

        self.assertEqual(self.found(BOTTOM, (0, 1500)), [])
        self.assertEqual(self.found((0, 1500), BOTTOM), [])

    def test_lift_with_a_node_near_the_other_end_is_found(self):
        self.lift("lift", via=[(0, 500)])
        self.lift("elsewhere", top=(3000, 1000))

        self.assertEqual(self.found(BOTTOM, (0, 400)), ["lift"])
        self.assertEqual(self.found((0, 600), BOTTOM), ["lift"])


class OneStationResortTests(FallbackTestCase):
    """Echo Chair, which the resort has without stations, with a station at one of its ends."""

    ENDS = {"bottom": "echo_bottom", "top": "echo_top"}

    def setUp(self):
        super().setUp()
        build_resort()

    def add_station(self, end):
        node = Aerialway.objects.get(name="Echo Chair").way.waynode_set.order_by("sequence")
        node = node.first().node if end == "bottom" else node.last().node
        station = Station.objects.create(node=node, name=self.ENDS[end], station=end)
        Aerialway.objects.get(name="Echo Chair").station_nodes.add(station)

    def rides(self):
        return [[ride[:2] for ride in rides] for rides in self.lift_rides(day("lift_without_stations"))]

    TWICE = [[("Echo Chair", True)], [("Echo Chair", True)]]

    def test_without_stations_and_with_either_one(self):
        for end in (None, "bottom", "top"):
            with self.subTest(station=end):
                if end:
                    Station.objects.filter(name__startswith="echo").delete()
                    self.add_station(end)
                Activity.objects.all().delete()
                cache.clear()
                self.parser = ActivityParser()

                self.assertEqual(self.rides(), self.TWICE)

    def test_a_tows_stations_beside_the_top_do_not_take_the_ride(self):
        self.add_station("bottom")
        self.lift("tow", bottom=(2650, 2700), top=(2800, 2850), kind="rope_tow")

        self.assertEqual(self.rides(), self.TWICE)


class OneStationLiftTests(LiftRankingTestCase):
    START_, MIDDLE, END = (0, 0), (0, 1050), (0, 2100)

    def one_station(self, name, bottom, top, keep="bottom", **kwargs):
        lift = self.lift(name, bottom=bottom, top=top, **kwargs)
        lift.station_nodes.remove(self.stations[top if keep == "bottom" else bottom])
        self.stations.pop(top if keep == "bottom" else bottom).delete()
        return lift

    def found(self, start, end):
        return [(lift.name, uphill) for lift, uphill in ActivityParser().get_aerialways(point(start), point(end))]

    def left_out(self, name, without):
        parser = ActivityParser()
        ids = frozenset(Aerialway.objects.filter(name=without).values_list("pk", flat=True))
        rides = parser.get_aerialways(point(self.START_), point(self.END), without=ids)
        return [lift.name for lift, _ in rides]

    def test_a_left_out_lift_does_not_come_back_through_its_far_end(self):
        self.lift("short", self.START_, (0, 1700))
        self.one_station("far", (0, 1750), self.END)

        self.assertEqual(self.left_out("short", without="far"), [])

    def test_a_left_out_twin_does_not_come_back_on_its_edge(self):
        for name in ("one", "two"):
            self.lift(name, self.START_, self.MIDDLE)
        self.lift("upper", self.MIDDLE, self.END)

        for name, other in (("one", "two"), ("two", "one")):
            with self.subTest(left_out=name):
                cache.clear()
                self.assertEqual(self.left_out(other, without=name), [other, "upper"])

    def test_a_left_out_lift_does_not_count_against_the_path_over_a_far_end(self):
        start, stored_end = self.station(self.START_, "bottom"), self.station(self.END, "top")
        far = Station(id=-7, node=stored_end.node)
        lifts = {name: Aerialway(id=number, name=name) for number, name in enumerate(("far", "stored", "gone"), 1)}
        graph = {
            start: [(2100, far, lifts["far"]), (2100, far, lifts["gone"]), (2100, stored_end, lifts["stored"])],
            far: [],
            stored_end: [],
        }

        def preferred(*without):
            return ActivityParser()._prefer_stored_stations(
                graph,
                [start, far],
                point(self.START_),
                point(self.END),
                [start],
                [stored_end],
                frozenset(lifts[name].pk for name in without),
            )

        self.assertEqual(preferred("gone"), [start, stored_end])
        self.assertEqual(preferred("gone", "stored"), [start, far])

    def test_in_a_chain_with_another_lift_in_either_order(self):
        for first, keep in ((True, "bottom"), (True, "top"), (False, "bottom"), (False, "top")):
            with self.subTest(one_station_lift_first=first, station=keep):
                add_first = self.one_station if first else self.lift
                add_second = self.lift if first else self.one_station
                add_first("first", self.START_, (0, 1000), **({"keep": keep} if first else {}))
                add_second("second", (0, 1100), self.END, **({} if first else {"keep": keep}))
                cache.clear()

                self.assertEqual(self.found(self.START_, self.END), [("first", True), ("second", True)])

                Aerialway.objects.all().delete()
                Station.objects.all().delete()
                self.stations.clear()

    def test_a_busy_station_keeps_its_walks(self):
        # Two lifts and a one-station lift share a station, 300 m from where three others start
        self.lift("first", bottom=self.START_, top=(0, 1000))
        self.lift("other", bottom=(800, 1000), top=(0, 1000))
        self.one_station("short of its top", (0, 1000), (-800, 1000))
        for name, top in (("second", self.END), ("east", (700, 1300)), ("west", (-700, 1300))):
            self.lift(name, bottom=(0, 1300), top=top)
        cache.clear()

        self.assertEqual(self.found(self.START_, self.END), [("first", True), ("second", True)])

    def test_far_ends_take_no_walk_from_stored_stations(self):
        self.lift("first", bottom=self.START_, top=(0, 1000))
        self.lift("second", bottom=(0, 1300), top=self.END)

        def walks():
            cache.clear()
            graph = ActivityParser().build_lift_graph(point(self.START_), max_walking_connections=1)
            return {
                station.pk: sorted(neighbor.pk for _, neighbor, lift in edges if not lift and neighbor.pk > 0)
                for station, edges in graph.items()
                if station.pk > 0
            }

        before = walks()
        # Its far end is nearer to the top of "first" than the bottom of "second" is
        self.one_station("near", (900, 1000), (0, 1100))

        after = walks()
        self.assertEqual({pk: after[pk] for pk in before}, before)

    def test_two_one_station_lifts_are_joined_at_their_far_ends(self):
        # A walk of 100 m from the far end of the first to that of the second
        self.one_station("first", self.START_, (0, 1000))
        self.one_station("second", (0, 1100), self.END, keep="top")
        cache.clear()

        self.assertEqual(self.found(self.START_, self.END), [("first", True), ("second", True)])

    def test_from_the_top_station_of_the_lift_below_it_goes_up(self):
        self.lift("first", bottom=self.START_, top=(0, 1000))
        self.one_station("second", (0, 1000), self.END)
        cache.clear()

        self.assertEqual(self.found(self.START_, self.END), [("first", True), ("second", True)])

    def test_a_neighbour_with_one_station_has_to_end_much_nearer(self):
        # A chair, a short walk, then "right" or its neighbour, which is a little shorter and ends 145 m beside it
        self.lift("chair", bottom=(0, -700), top=(0, -100))
        self.lift("right", bottom=(0, 0), top=(0, 1000))
        self.one_station("neighbour", (30, 0), (145, 980))
        cache.clear()

        for x, expected in ((0, "right"), (90, "right"), (115, "neighbour"), (145, "neighbour")):
            with self.subTest(metres_beside=x):
                found = self.found((0, -700), (x, 1000))

                self.assertEqual(found, [("chair", True), (expected, True)])

    def test_a_neighbour_whose_far_end_is_in_the_middle_of_the_way(self):
        # The neighbour's one station is its top, 188 m beside the end; over its far end the way is a little shorter
        self.lift("chair", bottom=(0, -700), top=(0, -100))
        self.lift("right", bottom=(0, 0), top=(0, 1000))
        self.one_station("neighbour", (30, -20), (170, 920), keep="top")
        cache.clear()

        self.assertEqual(self.found((0, -700), (0, 1000)), [("chair", True), ("right", True)])

    def test_a_one_station_lift_is_not_swapped_for_a_walk(self):
        # Over a station beside it the way to the second lift is walked, only a little longer
        self.one_station("first", self.START_, (0, 450))
        self.lift("second", bottom=(0, 540), top=self.END)
        self.lift("elsewhere", bottom=(60, 270), top=(900, 270))
        cache.clear()

        self.assertEqual(self.found(self.START_, self.END), [("first", True), ("second", True)])

    def test_a_one_station_lift_is_not_swapped_for_a_long_way_round(self):
        # "round" starts a walk of 450 m away and shares the top station
        self.lift("chair", bottom=(0, -700), top=(0, -100))
        self.lift("round", bottom=(-450, -100), top=(0, 1000))
        self.one_station("straight", (30, 0), (0, 1000), keep="top")
        cache.clear()

        self.assertEqual(self.found((0, -700), (0, 1000)), [("chair", True), ("straight", True)])

    def test_a_walk_over_a_far_end_stays_without_a_ride(self):
        # Between two stations 900 m apart there is only the far end of a one-station lift to walk over
        self.lift("from the start", bottom=(0, 0), top=(-900, 0))
        self.lift("from the end", bottom=(0, 900), top=(-900, 900))
        self.one_station("aside", (800, 450), (0, 450))
        cache.clear()

        self.assertEqual(self.found((0, 0), (0, 900)), [])

    def test_left_early_beside_another_lifts_station_it_is_found_by_its_line(self):
        self.one_station("ridden", self.START_, self.END, via=[(0, 600)])
        self.lift("other", bottom=(900, 600), top=(60, 600))

        self.assertEqual(self.found(self.START_, (0, 600)), [("ridden", True)])
        self.assertEqual(self.found((0, 600), self.START_), [("ridden", True)])

    def test_a_line_that_ends_400_m_short_of_the_climb_gives_none(self):
        self.one_station("short", self.START_, (0, 1000))

        self.assertEqual(self.found(self.START_, (0, 1400)), [])

    def test_a_line_of_one_node_has_no_far_end(self):
        lift = self.one_station("stub", self.START_, (0, 1000))
        lift.way.waynode_set.filter(sequence=0).delete()

        graph = self.parser.build_lift_graph(point(self.START_))

        self.assertEqual([station.pk for station in graph if station.pk < 0], [])
        self.assertEqual(self.found(self.START_, (0, 1400)), [])

    def test_no_station_is_stored_and_a_cached_graph_gives_the_same(self):
        self.one_station("lift", self.START_, (0, 1000))
        self.lift("other", bottom=(900, 1000), top=(60, 1000))
        stations = Station.objects.count()

        for graph in ("built", "cached"):
            with self.subTest(graph=graph):
                self.assertEqual(self.found(self.START_, (0, 1000)), [("lift", True)])
                self.assertEqual(Station.objects.count(), stations)

    def test_50_one_station_lifts_take_one_more_query(self):
        def queries():
            cache.clear()
            with CaptureQueriesContext(connection) as captured:
                ActivityParser().build_lift_graph(point(self.START_))
            return len(captured)

        self.lift("two stations")
        queries()  # what a process reads only once
        before = queries()
        for number in range(50):
            self.one_station(f"{number}", (20 * number + 20, 0), (20 * number + 20, 1000))

        self.assertEqual(queries(), before + 1)


class LiftsInFrontTests(LiftRankingTestCase):
    """A walk from a neighbour's station to a chain of lifts is shorter than riding its short first lift."""

    VALLEY, MIDDLE, SUMMIT = (0, 0), (0, 500), (0, 1500)
    CARPET = (82, 57.5)  # 100 m from the valley, 450 m from the middle

    def build(self, keep_far_end=False):
        village = self.lift("Village Chair", self.VALLEY, self.MIDDLE)
        if keep_far_end:
            village.station_nodes.remove(self.stations.pop(self.VALLEY))
            Station.objects.filter(name=f"bottom {self.VALLEY}").delete()
        self.lift("Summit Chair", self.MIDDLE, self.SUMMIT)
        self.lift("carpet", self.CARPET, (182, 57.5), kind="magic_carpet")
        cache.clear()
        return village

    def found(self, start, without=frozenset()):
        rides = ActivityParser().get_aerialways(point(start), point(self.SUMMIT), without=without)
        return [(lift.name, uphill) for lift, uphill in rides]

    BOTH = [("Village Chair", True), ("Summit Chair", True)]

    def test_the_short_first_chair_counts(self):
        self.build()

        self.assertEqual(self.found(self.VALLEY), self.BOTH)

    def test_from_the_carpets_station_only_the_second_chair_counts(self):
        self.build()

        self.assertEqual(self.found(self.CARPET), [("Summit Chair", True)])

    def test_a_left_out_lift_does_not_come_back_in_front(self):
        village = self.build()

        self.assertEqual(self.found(self.VALLEY, without=frozenset([village.pk])), [("Summit Chair", True)])

    def test_the_first_chair_may_have_one_station(self):
        self.build(keep_far_end=True)

        self.assertEqual(self.found(self.VALLEY), self.BOTH)

    def test_the_second_search_takes_no_query(self):
        self.build()
        parser = ActivityParser()
        ride = point(self.VALLEY), point(self.SUMMIT)
        parser.get_aerialways(*ride)  # builds the graph, which the parser keeps with the stations

        with self.assertNumQueries(1):  # the search for a direct lift
            self.assertEqual(len(parser.get_aerialways(*ride)), 2)


def recorded(*parts):
    """A day of recorded ``parts``, each through (x, y, altitude) corners, a sample every 8 m and 10 min between parts."""
    points, seconds = [], 0
    for corners in parts:
        samples = [corners[0]]
        for a, b in zip(corners, corners[1:]):
            steps = max(1, round(hypot(b[0] - a[0], b[1] - a[1]) / 8))
            samples += [tuple(p + i / steps * (q - p) for p, q in zip(a, b)) for i in range(1, steps + 1)]
        for x, y, altitude in samples:
            lon, lat = lonlat(x, y)
            points.append(TrackPoint(START + timedelta(seconds=seconds), lat, lon, altitude))
            seconds += 2
        seconds += 600
    return Track(provider="file", external_id="t", points=points, timezone="UTC")


class TrackAgainstLiftsInFrontTests(FallbackTestCase):
    """
    Chair B, 550 m, ends 10 m before chair A begins. A third station near the start is nearer to A than B is long, so
    only the second search finds B.
    """

    START_ = (0, 0, 1500)
    B_TOP, A_BOTTOM, A_TOP = (0, 550, 1700), (0, 560, 1700), (600, 1300, 2000)
    THIRD = (-150, 190)  # 242 m from the start, 399 m from A

    def build(self, b_down=False, carpet=False):
        ends = (0, 0), (0, 550)
        self.lift("B", *(reversed(ends) if b_down else ends))
        self.lift("A", self.A_BOTTOM[:2], self.A_TOP[:2])
        self.lift("third", self.THIRD, (-400, 190), kind="magic_carpet" if carpet else "chair_lift")
        cache.clear()

    def start_again(self):
        Activity.objects.all().delete()
        Aerialway.objects.all().delete()
        Station.objects.all().delete()
        self.stations.clear()
        cache.clear()
        self.parser = ActivityParser()

    def rides(self, *parts):
        """The first lap's lifts; after the last part's corners the run goes back down."""
        *before, last = parts
        track_ = recorded(*before, [*last, self.A_TOP, (300, 500, 1600), self.START_])
        return [(name, up) for name, up, _ in self.lift_rides(track_)[0]]

    def beside(self, metres):
        """On foot from the start to A, ``metres`` beside B."""
        return [self.START_, (metres, 60, 1520), (metres, 500, 1680), self.A_BOTTOM]

    ONLY_A, BOTH = [("A", True)], [("B", True), ("A", True)]

    def test_walked_beside_the_first_chair(self):
        for metres, carpet in ((60, False), (150, False), (250, False), (60, True)):
            with self.subTest(metres=metres, carpet=carpet):
                self.build(carpet=carpet)
                self.assertEqual(self.rides(self.beside(metres)), self.ONLY_A)
                self.start_again()

    def test_walked_across_the_line_of_the_first_chair(self):
        self.build()

        walk = [self.START_, (200, 100, 1540), (-200, 450, 1660), self.A_BOTTOM]

        self.assertEqual(self.rides(walk), self.ONLY_A)

    def test_skied_down_beside_a_lift_that_leads_down(self):
        down = [(0, 0, 1720), self.A_BOTTOM]
        for name, parts in (("recorded", [down]), ("in a gap", [down[:1], down[1:]])):
            with self.subTest(name):
                self.build(b_down=True)
                self.assertEqual(self.rides(*parts), self.ONLY_A)
                self.start_again()

    def test_both_chairs_ridden(self):
        for name, parts in (
            ("recorded", [[self.START_, self.B_TOP, self.A_BOTTOM]]),
            ("in a gap", [[self.START_], []]),  # the straight line to A's top passes up to 185 m beside B
            ("half in a gap", [[self.START_, (0, 250, 1590)], [(0, 500, 1680), self.A_BOTTOM]]),
        ):
            with self.subTest(name):
                self.build()
                self.assertEqual(self.rides(*parts), self.BOTH)
                self.start_again()

    def test_the_first_chair_recorded_and_the_second_in_a_gap(self):
        self.build()

        self.assertEqual(self.rides([self.START_, self.B_TOP], []), self.BOTH)

    def test_walked_beside_the_first_chair_then_a_gap(self):
        self.build()

        walk = [self.START_, (60, 60, 1520), (60, 250, 1600)]

        self.assertEqual(self.rides(walk, []), self.ONLY_A)

    def test_of_two_lifts_in_front_one_is_contradicted(self):
        # Two short chairs in the place of B, up to A's station; the second one walked past 60 m beside it
        middle = (0, 280, 1600)
        for name, way, expected in (
            ("both ridden", [middle], [("lower", True), ("upper", True), *self.ONLY_A]),
            ("one walked", [middle, (60, 320, 1620), (60, 520, 1690)], self.ONLY_A),
        ):
            with self.subTest(name):
                self.lift("lower", (0, 0), middle[:2])
                self.lift("upper", middle[:2], self.A_BOTTOM[:2])
                self.lift("A", self.A_BOTTOM[:2], self.A_TOP[:2])
                self.lift("third", self.THIRD, (-400, 190))
                cache.clear()
                self.assertEqual(self.rides([self.START_, *way, self.A_BOTTOM]), expected)
                self.start_again()


class SecondResultTests(LiftRankingTestCase):
    """When the result that counts the way to the start is not taken, on graphs with made-up distances."""

    START_, END = (0, 0), (0, 3000)
    AWAY = (0, 200)  # also a station near the start

    def found(self, *edges, left_out=None):
        """The lifts from ``START_`` to ``END`` over ``edges`` of (from, to, metres, lift name or None for a walk)."""
        places = {"near": self.START_, "away": self.AWAY, "end": self.END}
        stations, lifts, graph = {}, {}, {}
        for a, b, metres, name in edges:
            for key in (a, b):
                xy = places.get(key) or (1000, 500 * (len(stations) + 1))
                if key not in stations:
                    stations[key] = self.station(xy, key)
            lift = name and lifts.setdefault(name, Aerialway(id=len(lifts) + 1, name=name))
            graph.setdefault(stations[a], []).append((metres, stations[b], lift))
        parser = ActivityParser()
        with patch.object(parser, "build_lift_graph", return_value=graph):
            without = frozenset([lifts[left_out].pk]) if left_out else frozenset()
            rides = parser.get_aerialways(point(self.START_), point(self.END), without=without)
            return [lift.name for lift, _ in rides]

    def test_lifts_in_front_are_taken(self):
        found = self.found(("away", "end", 1000, "A"), ("near", "away", 150, "B"))

        self.assertEqual(found, ["B", "A"])

    def test_the_second_search_leaves_out_the_same_lifts(self):
        edges = ("away", "end", 1000, "A"), ("near", "away", 150, "B"), ("near", "end", 500, "gone")

        self.assertEqual(self.found(*edges, left_out="gone"), ["B", "A"])

    def test_the_cheapest_start_goes_first_in_any_order(self):
        first, second = self.station(self.START_, "bottom"), self.station(self.AWAY, "bottom")

        path = ActivityParser().dijkstra(
            [first, second], [first], {second: [(100, first, None)]}, start_costs={first: 500}
        )

        self.assertEqual(path, [second, first])

    def test_another_chain_is_not_taken(self):
        found = self.found(("away", "end", 1000, "A"), ("near", "m", 500, "B"), ("m", "end", 600, "C"))

        self.assertEqual(found, ["A"])

    def test_a_lift_added_at_the_end_is_not_taken(self):
        found = self.found(("away", "end", 1000, "A"), ("near", "m", 500, "A"), ("m", "end", 600, "C"))

        self.assertEqual(found, ["A"])

    def test_a_lift_added_in_the_middle_is_not_taken(self):
        found = self.found(
            ("away", "m", 500, "A"),
            ("m", "n", 100, None),
            ("n", "end", 500, "C"),
            ("near", "o", 500, "A"),
            ("o", "p", 300, "B"),
            ("p", "end", 400, "C"),
        )

        self.assertEqual(found, ["A", "C"])


class GraphOrderTests(LiftRankingTestCase):
    MID = (0, 600)

    def three_stations(self, altitudes=(None, None, None), with_line=True):
        """Stations created top, bottom, mid; the line runs from bottom to top."""
        top, bottom, mid = (
            self.station(xy, kind) for xy, kind in ((TOP, "top"), (BOTTOM, "bottom"), (self.MID, "mid"))
        )
        for station, altitude in zip((top, bottom, mid), altitudes):
            Station.objects.filter(pk=station.pk).update(altitude=altitude)
        lift = self.lift("lift", via=[(20, 300), (10, 610)], with_line=with_line)
        lift.station_nodes.add(mid)
        return lift

    def joined(self):
        graph = self.parser.build_lift_graph(point(BOTTOM))
        return {frozenset((a.station, b.station)) for a, edges in graph.items() for _, b, lift in edges if lift}

    EXPECTED = {frozenset(("bottom", "mid")), frozenset(("mid", "top"))}

    def test_stations_are_joined_along_the_line(self):
        self.three_stations()

        self.assertEqual(self.joined(), self.EXPECTED)

    def test_without_a_line_they_are_joined_by_altitude(self):
        self.three_stations(altitudes=(2000, 1500, 1800), with_line=False)

        self.assertEqual(self.joined(), self.EXPECTED)

    def test_one_lift_over_two_legs_is_one_ride(self):
        self.three_stations()
        self.lift("upper", bottom=TOP, top=(0, 2500))

        found = self.parser.get_aerialways(point(BOTTOM), point((0, 2500)))

        self.assertEqual(names(lift for lift, _ in found), ["lift", "upper"])


class LegScoringTests(LiftRankingTestCase):
    def test_parallel_lifts_on_a_short_leg_are_ranked_by_that_leg(self):
        bottom, junction, saddle, summit = (0, -1500), (0, 0), (0, 400), (2000, 300)
        self.lift("lower", bottom=bottom, top=junction)
        self.lift("west", bottom=junction, top=saddle, via=[(-50, 200)])
        self.lift("east", bottom=junction, top=saddle, via=[(50, 200)])
        # Most samples are on this lift; all of them are nearer to the east lift
        self.lift("upper", bottom=saddle, top=summit)

        for name, x in (("west", -50), ("east", 50)):
            ride = ride_along(bottom, junction, per_leg=8) + ride_along(junction, (x, 200), saddle, per_leg=3)
            ride += ride_along(saddle, summit, per_leg=16)
            with self.subTest(ride=name):
                found = self.parser.get_aerialways(point(bottom), point(summit), ride=ride)
                self.assertEqual(names(lift for lift, _ in found), ["lower", name, "upper"])


class ExceptionTests(FallbackTestCase):
    def setUp(self):
        super().setUp()
        self.original = self.lift("original")
        self.original.way.osm_id = REPLACED_OSM_ID
        self.original.way.save()
        self.day = track((0, 0, 1500), (0, 1000, 1900), (0, 0, 1500))

    def test_missing_replacement_keeps_the_lift_and_warns(self):
        with self.assertLogs("core", "WARNING") as logs:
            laps = self.lift_rides(self.day)

        self.assertEqual([[ride[0] for ride in rides] for rides in laps], [["original"]])
        warning = next(line for line in logs.output if "replacement" in line)
        self.assertNotRegex(warning, r"\d")

    def test_replacement_is_used_when_present(self):
        replacement = self.lift("replacement", bottom=(3000, 0), top=(3000, 1000))
        replacement.way.osm_id = REPLACEMENT_OSM_ID
        replacement.way.save()

        self.assertEqual(self.parser.apply_exceptions(self.original), replacement)


class SyntheticDayTests(FallbackTestCase):
    """The first lap on the regression resort, with noise."""

    def test_first_lift(self):
        build_resort()
        leg = [pause(), lift("Bravo West"), pause(), run("Bravo Blue"), pause()]
        with patch.dict(DAYS, {"valley": leg}):
            laps = self.lift_rides(day("valley"))

        self.assertEqual([[ride[:2] for ride in rides] for rides in laps], [[("Bravo West", True)]])
