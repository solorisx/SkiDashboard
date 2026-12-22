from unittest.mock import patch

from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.test import TestCase

from activities.activity_parser import ActivityParser
from osm import topology
from osm.models import Aerialway, Node, Station, Way
from osm.osm_parser import parse_osm_file
from osm.tasks import create_aerialway_stations_task

START = Point(7.0, 46.0, srid=4326)


def make_lift(osm_id, lon):
    way = Way.objects.create(osm_id=osm_id)
    stations = []
    for offset, position in enumerate(("bottom", "top")):
        node = Node.objects.create(osm_id=osm_id * 10 + offset, geom=Point(lon, 46.0 + offset * 0.005, srid=4326))
        stations.append(Station.objects.create(node=node, station=position))
    lift = Aerialway.objects.create(way=way, aerialway="chair_lift")
    lift.station_nodes.set(stations)
    return lift


def lifts_in(graph):
    return {lift.id for edges in graph.values() for _, _, lift in edges if lift}


class LiftGraphCacheTests(TestCase):
    def setUp(self):
        cache.clear()
        self.first = make_lift(1, 7.0)
        self.parser = ActivityParser()

    def test_cached_graph_is_reused_without_a_bump(self):
        self.parser.build_lift_graph(START)
        second = make_lift(2, 7.001)

        # Only cache reads: the topology version, the spatial index and the graph
        with self.assertNumQueries(3):
            graph = self.parser.build_lift_graph(START)

        self.assertNotIn(second.id, lifts_in(graph))

    def test_bump_rebuilds_the_graph(self):
        self.parser.build_lift_graph(START)
        second = make_lift(2, 7.001)

        topology.bump()

        self.assertEqual(lifts_in(self.parser.build_lift_graph(START)), {self.first.id, second.id})

    def test_format_change_rebuilds_the_graph(self):
        self.parser.build_lift_graph(START)
        second = make_lift(2, 7.001)

        with patch("activities.activity_parser.LIFT_GRAPH_FORMAT", 0):
            self.assertIn(second.id, lifts_in(self.parser.build_lift_graph(START)))


class TopologyVersionTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_version_is_stable_until_bumped(self):
        version = topology.version()
        self.assertEqual(topology.version(), version)

        topology.bump()

        self.assertNotEqual(topology.version(), version)

    def parse(self, scope):
        with (
            patch("osm.osm_parser.OSMHandler.apply_file"),
            patch("osm.osm_parser.process_nodes"),
            patch("osm.osm_parser.process_ways"),
            patch("osm.osm_parser.process_relations"),
            patch("osm.osm_parser.process_areas"),
        ):
            parse_osm_file("unused.pbf", scope)

    def test_import_of_ways_bumps(self):
        version = topology.version()
        self.parse((False, False, True, True))
        self.assertEqual(topology.version(), version)

        self.parse((False, True, False, False))
        self.assertNotEqual(topology.version(), version)

    def test_station_task_bumps(self):
        version = topology.version()
        create_aerialway_stations_task()
        self.assertNotEqual(topology.version(), version)
