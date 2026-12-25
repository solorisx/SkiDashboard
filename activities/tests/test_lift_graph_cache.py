from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.test import TestCase

from activities.activity_parser import ActivityParser
from osm import topology
from osm.models import Aerialway, Node, Station, Way, WayNode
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
            graph = ActivityParser().build_lift_graph(START)

        self.assertNotIn(second.id, lifts_in(graph))

    def test_bump_rebuilds_the_graph(self):
        self.parser.build_lift_graph(START)
        second = make_lift(2, 7.001)

        topology.bump()

        # A parser holds its graphs for the import it serves; the next one sees the bump
        self.assertEqual(lifts_in(ActivityParser().build_lift_graph(START)), {self.first.id, second.id})

    def test_format_change_rebuilds_the_graph(self):
        self.parser.build_lift_graph(START)
        second = make_lift(2, 7.001)

        with patch("activities.activity_parser.LIFT_GRAPH_FORMAT", 0):
            self.assertIn(second.id, lifts_in(ActivityParser().build_lift_graph(START)))

    def test_a_graph_without_far_ends_is_not_reused(self):
        # Graphs of format 4 were built before one-station lifts had a far end
        with patch("activities.activity_parser.LIFT_GRAPH_FORMAT", 4):
            self.parser.build_lift_graph(START)
        second = make_lift(2, 7.001)

        self.assertIn(second.id, lifts_in(ActivityParser().build_lift_graph(START)))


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

    def test_nodes_only_import_bumps(self):
        version = topology.version()
        self.parse((True, False, False, False))
        self.assertNotEqual(topology.version(), version)

    def test_failure_after_ways_still_bumps(self):
        version = topology.version()
        with (
            patch("osm.osm_parser.OSMHandler.apply_file"),
            patch("osm.osm_parser.process_nodes"),
            patch("osm.osm_parser.process_ways"),
            patch("osm.osm_parser.delete_orphan_nodes_batch"),
            patch("osm.osm_parser.process_relations"),
            patch("osm.osm_parser.process_areas", side_effect=RuntimeError("boom")),
        ):
            with self.assertRaises(RuntimeError):
                parse_osm_file("unused.pbf", (True, True, True, True))
        self.assertNotEqual(topology.version(), version)

    def test_station_task_bumps(self):
        lift = make_lift(1, 7.0)  # then without stations but with its way nodes: the task has some to make
        for sequence, station in enumerate(lift.station_nodes.order_by("node__osm_id")):
            WayNode.objects.create(way=lift.way, node=station.node, sequence=sequence)
        lift.station_nodes.clear()
        version = topology.version()
        create_aerialway_stations_task()
        self.assertNotEqual(topology.version(), version)


class AdminTopologyBumpTests(TestCase):
    def setUp(self):
        cache.clear()
        self.lift = make_lift(1, 7.0)
        self.station = self.lift.station_nodes.first()
        self.admin = User.objects.create_superuser("admin", "admin@example.test", "pw")
        self.client.force_login(self.admin)

    def assertBumps(self, request):
        version = topology.version()
        request()
        self.assertNotEqual(topology.version(), version)

    def test_saving_a_station_bumps(self):
        def save():
            response = self.client.post(
                f"/admin/osm/station/{self.station.id}/change/",
                {"node": self.station.node_id, "name": "Renamed", "station": "top", "_save": "Save"},
            )
            self.assertEqual(response.status_code, 302)

        self.assertBumps(save)

    def test_saving_an_aerialway_bumps(self):
        def save():
            response = self.client.post(
                f"/admin/osm/aerialway/{self.lift.id}/change/",
                {
                    "way": self.lift.way_id,
                    "aerialway": "gondola",
                    "name": "Renamed",
                    "station_nodes": [self.station.id],
                    "bottom_station": self.station.id,
                    "top_station": self.station.id,
                    "_save": "Save",
                },
            )
            self.assertEqual(response.status_code, 302)

        self.assertBumps(save)

    def test_deleting_a_station_bumps(self):
        def delete():
            response = self.client.post(f"/admin/osm/station/{self.station.id}/delete/", {"post": "yes"})
            self.assertEqual(response.status_code, 302)

        self.assertBumps(delete)

    def test_deleting_an_aerialway_bumps(self):
        def delete():
            response = self.client.post(f"/admin/osm/aerialway/{self.lift.id}/delete/", {"post": "yes"})
            self.assertEqual(response.status_code, 302)

        self.assertBumps(delete)

    def test_bulk_deleting_aerialways_bumps(self):
        def delete():
            response = self.client.post(
                "/admin/osm/aerialway/",
                {"action": "delete_selected", "_selected_action": [self.lift.id], "post": "yes"},
            )
            self.assertEqual(response.status_code, 302)

        self.assertBumps(delete)

    def test_bulk_deleting_stations_bumps(self):
        def delete():
            response = self.client.post(
                "/admin/osm/station/",
                {"action": "delete_selected", "_selected_action": [self.station.id], "post": "yes"},
            )
            self.assertEqual(response.status_code, 302)

        self.assertBumps(delete)

    def assert_lift_leaves_graph(self, request):
        self.assertIn(self.lift.id, lifts_in(ActivityParser().build_lift_graph(START)))

        self.assertEqual(request().status_code, 302)

        self.assertNotIn(self.lift.id, lifts_in(ActivityParser().build_lift_graph(START)))

    def delete(self, model, pk):
        return self.client.post(f"/admin/osm/{model}/{pk}/delete/", {"post": "yes"})

    def bulk_delete(self, model, pk):
        data = {"action": "delete_selected", "_selected_action": [pk], "post": "yes"}
        return self.client.post(f"/admin/osm/{model}/", data)

    def test_deleting_a_way_removes_its_lift_from_the_graph(self):
        self.assert_lift_leaves_graph(lambda: self.delete("way", self.lift.way_id))

    def test_bulk_deleting_a_way_removes_its_lift_from_the_graph(self):
        self.assert_lift_leaves_graph(lambda: self.bulk_delete("way", self.lift.way_id))

    def test_deleting_a_station_node_removes_its_lift_from_the_graph(self):
        self.assert_lift_leaves_graph(lambda: self.delete("node", self.station.node_id))

    def test_bulk_deleting_a_station_node_removes_its_lift_from_the_graph(self):
        self.assert_lift_leaves_graph(lambda: self.bulk_delete("node", self.station.node_id))

    def test_moving_a_node_bumps(self):
        node = self.station.node

        def move():
            response = self.client.post(
                f"/admin/osm/node/{node.id}/change/",
                {"osm_id": node.osm_id, "geom": "SRID=4326;POINT(7.01 46.01)", "tags": '{"a": "b"}'},
            )
            self.assertEqual(response.status_code, 302)

        self.assertBumps(move)
