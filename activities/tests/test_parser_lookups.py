"""The parser's station and lift lookups use the spatial index, and a lift graph costs a fixed number of queries."""

from django.contrib.gis.db.models.functions import Distance
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from pyproj import Geod

from activities.activity_parser import ActivityParser
from osm.models import Aerialway, Node, Station, Way

WGS84 = Geod(ellps="WGS84")
SPHERE = Geod(a=6371008.771415, b=6371008.771415)  # as ST_DistanceSphere measures
ORIGIN = (7.0, 46.0)


def point(lon_lat=ORIGIN):
    return Point(*lon_lat, srid=4326)


def away(metres, bearing, origin=ORIGIN):
    """The position ``metres`` from ``origin`` in the direction ``bearing``, as (lon, lat)."""
    lon, lat, _ = SPHERE.fwd(*origin, bearing, metres)
    return lon, lat


def make_station(osm_id, position):
    node = Node.objects.create(osm_id=osm_id, geom=point(position))
    return Station.objects.create(node=node)


def make_lift(osm_id, *stations):
    lift = Aerialway.objects.create(way=Way.objects.create(osm_id=osm_id), aerialway="chair_lift")
    lift.station_nodes.set(stations)
    return lift


class LookupTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.parser = ActivityParser()


class SpatialIndexTests(LookupTestCase):
    def assertUsesDWithin(self, func, table):
        with CaptureQueriesContext(connection) as context:
            func()
        lookups = [q["sql"] for q in context.captured_queries if "ST_DistanceSphere" in q["sql"] and table in q["sql"]]
        self.assertTrue(lookups)
        for sql in lookups:
            self.assertIn("ST_DWithin", sql)

    def test_the_three_lookups_prefilter_with_dwithin(self):
        make_lift(1, make_station(1, ORIGIN), make_station(2, away(1000, 0)))

        self.assertUsesDWithin(lambda: self.parser.get_closest_stations(point()), "osm_station")
        self.assertUsesDWithin(lambda: list(self.parser.get_closest_aerialways(point())), "osm_aerialway")
        self.assertUsesDWithin(lambda: self.parser.build_lift_graph(point()), "osm_station")

    def test_lookups_find_the_same_stations_and_lifts_at_the_limit(self):
        osm_id = 0
        for latitude in (0.0, 46.0, 69.0, -46.0):
            for bearing in (0, 45, 90, 180, 270):
                with self.subTest(latitude=latitude, bearing=bearing):
                    origin = (10.0 + bearing / 10, latitude)
                    stations = []
                    for metres in (251, 249, 50):
                        osm_id += 1
                        stations.append(make_station(osm_id, away(metres, bearing, origin)))
                    far, near_limit, near = stations
                    lifts = [make_lift(s.node.osm_id, s) for s in stations]

                    unfiltered = Station.objects.annotate(distance=Distance("node__geom", point(origin)))
                    expected = list(unfiltered.filter(distance__lte=250).order_by("distance", "id"))

                    self.assertEqual(expected, [near, near_limit])
                    self.assertEqual(self.parser.get_closest_stations(point(origin)), expected)
                    self.assertEqual(list(self.parser.get_closest_aerialways(point(origin))), [lifts[2], lifts[1]])
                    graph = self.parser.build_lift_graph(point(origin), max_area=250)
                    self.assertEqual(set(graph), {near, near_limit})
                    self.assertNotIn(far, graph)
                    self.parser = ActivityParser()
                    Station.objects.all().delete()

    def test_repeated_station_lookup_runs_no_queries(self):
        station = make_station(1, ORIGIN)
        self.parser.get_closest_stations(point())

        with self.assertNumQueries(0):
            self.assertEqual(self.parser.get_closest_stations(point()), [station])


class LiftGraphTests(LookupTestCase):
    def add_lifts(self, first, last):
        """Stations 120 m apart, so that each has walking neighbours, joined in pairs by lifts."""
        for number in range(first, last):
            station = make_station(number + 1, away(120 * number, 90))
            if number % 2:
                make_lift(number, Station.objects.get(node__osm_id=number), station)

    def count_cold_build(self):
        cache.clear()
        with CaptureQueriesContext(connection) as context:
            graph = ActivityParser().build_lift_graph(point())
        return len(context.captured_queries), len(graph)

    def test_query_count_does_not_grow_with_the_stations(self):
        self.add_lifts(0, 5)
        queries, stations = self.count_cold_build()
        self.assertEqual(stations, 5)

        self.add_lifts(5, 20)

        self.assertEqual(self.count_cold_build(), (queries, 20))

    def test_second_build_within_the_radius_runs_no_queries(self):
        self.add_lifts(0, 4)
        graph = self.parser.build_lift_graph(point())

        with self.assertNumQueries(0):
            self.assertIs(self.parser.build_lift_graph(point(away(4900, 0))), graph)

        self.assertIsNot(self.parser.build_lift_graph(point(away(5100, 0))), graph)
        self.assertIsNot(self.parser.build_lift_graph(point(), max_distance=100), graph)

    def test_a_graph_from_the_database_cache_is_held(self):
        self.add_lifts(0, 4)
        ActivityParser().build_lift_graph(point())
        graph = self.parser.build_lift_graph(point())

        with self.assertNumQueries(0):
            self.assertIs(self.parser.build_lift_graph(point()), graph)

    def test_edge_weights_are_metres(self):
        east, north = make_station(1, away(400, 90)), make_station(2, away(400, 0))
        base = make_station(3, ORIGIN)
        make_lift(1, base, make_station(4, away(2000, 90)))

        graph = self.parser.build_lift_graph(point())

        edges = [(station, neighbour, weight) for station in graph for weight, neighbour, _ in graph[station]]
        self.assertTrue({(base, east), (base, north)} <= {(a, b) for a, b, _ in edges})
        for station, neighbour, weight in edges:
            a, b = station.node.geom, neighbour.node.geom
            geodesic = WGS84.inv(a.x, a.y, b.x, b.y)[2]
            self.assertAlmostEqual(weight, geodesic, delta=geodesic / 100)

    def test_walking_connections_are_the_nearest_with_ties_by_id(self):
        base = make_station(1, ORIGIN)
        farther = make_station(2, away(300, 0))
        twin_a, twin_b = make_station(3, away(200, 0)), make_station(4, away(200, 0))
        make_station(5, away(600, 180))

        graph = self.parser.build_lift_graph(point(), max_walking_connections=1)

        # base takes the lower id of the twins; the other twin reaches base only through its own choice
        self.assertEqual([neighbour for _, neighbour, _ in graph[base]][0], twin_a)
        self.assertEqual({neighbour for _, neighbour, _ in graph[twin_b]}, {twin_a})
        self.assertEqual({neighbour for _, neighbour, _ in graph[farther]}, {twin_a})

    def test_equally_cheap_paths_over_coincident_stations(self):
        start, end = make_station(1, ORIGIN), make_station(2, away(1000, 0))
        twins = [make_station(3, away(500, 0)), make_station(4, away(500, 0))]
        # Both twins reach the same station at the same cost
        graph = {start: [(1.0, twin, None) for twin in twins], **{twin: [(1.0, end, None)] for twin in twins}}

        path = self.parser.dijkstra([start], [end], graph)

        self.assertEqual(path, [start, twins[0], end])
