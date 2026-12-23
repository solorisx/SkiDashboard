"""Membership, document and cache of the area maps, on the synthetic resort of the parser regression tests."""

import json
from itertools import count
from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon, Polygon
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities.tests.regression.resort import build_resort, lonlat
from osm import area_map, topology
from osm.models import Aerialway, Node, Piste, SkiArea, Station, Way, WayNode
from osm.osm_parser import parse_osm_file
from osm.osm_segments import update_piste_segments
from osm.tasks import update_piste_geometry_task

PEAK_LIFTS = {"Alpha Gondola", "Bravo East", "Bravo West", "Charlie T-Bar", "Delta Platter"}
_osm_ids = count(1)


def make_way(points):
    """A way through (x, y) positions, in resort metres."""
    way = Way.objects.create(osm_id=next(_osm_ids))
    nodes = []
    for sequence, (x, y) in enumerate(points):
        lon, lat = lonlat(x, y)
        node = Node.objects.create(osm_id=next(_osm_ids), geom=f"SRID=4326;POINT({lon} {lat})")
        WayNode.objects.create(way=way, node=node, sequence=sequence)
        nodes.append(node)
    return way, nodes


def make_lift(name, points, kind="chair_lift", **fields):
    """A lift with a station at its first and last point."""
    way, nodes = make_way(points)
    lift = Aerialway.objects.create(way=way, name=name, aerialway=kind, **fields)
    for node in {nodes[0], nodes[-1]}:
        lift.station_nodes.add(Station.objects.create(node=node))
    return lift


def make_piste(name, points, **fields):
    way, _ = make_way(points)
    geom = LineString([lonlat(x, y) for x, y in points], srid=4326)
    return Piste.objects.create(way=way, name=name, geom=geom, **{"piste_type": "downhill", **fields})


class ResortTestCase(TestCase):
    def setUp(self):
        cache.clear()
        build_resort()
        self.area = SkiArea.objects.get(name="Fictive Peak")

    def read(self, area=None):
        body, etag = area_map.document((area or self.area).pk)
        return json.loads(body), etag

    def names(self, kind):
        return {feature["properties"]["name"] for feature in self.read()[0][kind]["features"]}


class Membership(ResortTestCase):
    def test_document(self):
        document, _ = self.read()
        self.assertEqual((document["id"], document["name"]), (self.area.pk, "Fictive Peak"))
        self.assertIn("OpenStreetMap", document["attribution"])
        self.assertIn("ODbL", document["attribution"])
        self.assertEqual(document["boundary"]["type"], "MultiPolygon")
        # Echo Chair has no station, Foxtrot Chair is in the other area
        self.assertEqual(self.names("lifts"), PEAK_LIFTS)
        self.assertNotIn("Foxtrot Run", self.names("pistes"))
        self.assertEqual(len(document["pistes"]["features"]), 9)
        gondola = next(f for f in document["lifts"]["features"] if f["properties"]["name"] == "Alpha Gondola")
        self.assertEqual(gondola["id"], Aerialway.objects.get(name="Alpha Gondola").pk)
        self.assertEqual(gondola["properties"], {"name": "Alpha Gondola", "type": "gondola"})

    def test_lift_types(self):
        for name, kind in (("carpet", "magic_carpet"), ("tow", "rope_tow"), ("zip", "zip_line"), ("goods", "goods")):
            make_lift(name, [(100, 100), (100, 300)], kind)
        self.assertEqual(self.names("lifts"), PEAK_LIFTS | {"carpet", "tow"})

    def test_one_station_inside_is_enough(self):
        make_lift("in and out", [(2900, 100), (3500, 100)])
        make_lift("outside", [(3500, 100), (3600, 100)])
        self.assertEqual(self.names("lifts"), PEAK_LIFTS | {"in and out"})

    def test_pistes(self):
        line = [(100, 100), (100, 500)]
        make_piste("freeride", line, piste_difficulty="freeride")
        make_piste("backcountry", line, piste_grooming="backcountry")
        make_piste("nordic", line, piste_type="nordic")
        make_piste("link", line, piste_type="connection", ref="7", piste_difficulty="easy")
        make_piste("short", [(100, 100), (100, 150)])
        make_piste("crossing", [(2900, 100), (3500, 100)])
        make_piste("outside", [(3500, 100), (3600, 100)])

        features = {f["properties"]["name"]: f["properties"] for f in self.read()[0]["pistes"]["features"]}
        self.assertLessEqual({"link", "short", "crossing"}, set(features))
        self.assertFalse({"freeride", "backcountry", "nordic", "outside"} & set(features))
        self.assertEqual(features["link"], {"name": "link", "ref": "7", "difficulty": "easy", "counted": False})
        self.assertFalse(features["short"]["counted"])
        self.assertTrue(features["crossing"]["counted"])

    def test_members_of_many_areas_in_two_queries(self):
        far = SkiArea.objects.get(name="Fictive Far")
        with self.assertNumQueries(2):
            found = area_map.members([self.area.pk, far.pk])
        self.assertEqual(list(found.lifts[far.pk].values()), ["chair_lift"])
        self.assertEqual(len(found.lifts[self.area.pk]), 5)
        self.assertEqual(list(found.pistes[far.pk].values()), [True])

    def test_more_than_100_lifts(self):
        for number in range(105):
            make_lift(f"extra {number}", [(10 + number * 20, 2900), (10 + number * 20, 2950)])
        self.assertEqual(len(self.read()[0]["lifts"]["features"]), 110)

    def test_lines(self):
        lon, lat = lonlat(50, 50)
        end = lonlat(70, 500)
        make_lift("stored line", [(100, 100), (100, 300)], geom=LineString((lon, lat), end, srid=4326))
        make_lift("one node", [(200, 200)])
        lines = {f["properties"]["name"]: f["geometry"]["coordinates"] for f in self.read()[0]["lifts"]["features"]}
        self.assertEqual(lines["stored line"], [[round(v, 5) for v in point] for point in ((lon, lat), end)])
        self.assertNotIn("one node", lines)

    def test_simplified_lines_keep_both_ends(self):
        # The towers in between are within 1 m of a straight line
        points = [(100, 100), (101, 200), (100, 300), (101, 400), (100, 500)]
        make_lift("straight", points)
        make_piste("straight", points)
        document, _ = self.read()
        ends = [[round(v, 5) for v in lonlat(*points[i])] for i in (0, -1)]
        for kind in ("lifts", "pistes"):
            line = next(f for f in document[kind]["features"] if f["properties"]["name"] == "straight")
            self.assertEqual(line["geometry"]["coordinates"], ends, kind)

    def test_uncovered(self):
        square = MultiPolygon(Polygon.from_bbox((0, 0, 1, 1)), srid=4326)
        areas = [
            SkiArea.objects.create(osm_id=1, name="No boundary"),
            SkiArea.objects.create(osm_id=2, name="", geom=square),
            SkiArea.objects.create(osm_id=3, name=None, geom=square),
            SkiArea.objects.create(osm_id=4, name="Unnamed area 4", geom=square),
        ]
        for pk in [area.pk for area in areas] + [0, -1, 10**9, 10**30]:
            self.assertIsNone(area_map.document(pk), pk)


class Caching(ResortTestCase):
    def rebuilds(self, change):
        """Whether the area's document is built again after ``change``."""
        self.read()
        change()
        with patch("osm.area_map._build", wraps=area_map._build) as build:
            self.read()
        return build.called

    def test_cached_until_the_map_changes(self):
        self.assertFalse(self.rebuilds(lambda: None))
        self.assertTrue(self.rebuilds(topology.bump_map))
        self.assertTrue(self.rebuilds(topology.bump))
        with patch("osm.area_map.FORMAT", 0):
            with patch("osm.area_map._build", wraps=area_map._build) as build:
                self.read()
        self.assertTrue(build.called)

    def test_etag_follows_the_content(self):
        _, etag = self.read()
        topology.bump_map()
        self.assertEqual(self.read()[1], etag)
        Aerialway.objects.filter(name="Bravo East").update(name="Bravo")
        self.assertEqual(self.read()[1], etag)  # still cached
        topology.bump_map()
        self.assertNotEqual(self.read()[1], etag)

    def test_import_rebuilds_and_only_nodes_or_ways_change_topology(self):
        def parse(scope):
            with patch("osm.osm_parser._run_pass", return_value=0):
                parse_osm_file("unused.pbf", scope)

        for scope, topology_changes in (
            ((True, False, False, False), True),
            ((False, True, False, False), True),
            ((False, False, True, False), False),
            ((False, False, False, True), False),
        ):
            with self.subTest(scope=scope):
                before = topology.version()
                self.assertTrue(self.rebuilds(lambda: parse(scope)))
                self.assertEqual(topology.version() != before, topology_changes)

    def test_piste_tasks_rebuild(self):
        for task in (update_piste_geometry_task, update_piste_segments):
            with self.subTest(task=task.__name__):
                before = topology.version()
                self.assertTrue(self.rebuilds(task))
                self.assertEqual(topology.version(), before)

    def test_admin_edits_rebuild(self):
        self.client.force_login(User.objects.create_superuser("admin", "admin@example.test", "pw"))
        way, nodes = make_way([(10, 10), (20, 20)])
        spare_way, boundary_way = (Way.objects.create(osm_id=next(_osm_ids)) for _ in range(2))
        areas = [SkiArea.objects.create(osm_id=next(_osm_ids), name=name) for name in ("one", "two")]
        tags = {"tags": '{"a": "b"}'}
        objects = {
            Node: (
                [nodes[0], Node.objects.create(osm_id=next(_osm_ids), geom="SRID=4326;POINT(1 1)")],
                {"osm_id": nodes[0].osm_id, "geom": "SRID=4326;POINT(2 2)", **tags},
            ),
            Way: ([way, spare_way], {"osm_id": way.osm_id, **tags}),
            Piste: (
                list(Piste.objects.order_by("pk")[:2]),
                {"way": Piste.objects.order_by("pk")[0].way_id, "name": "edited"},
            ),
            SkiArea: (
                areas,
                {
                    "osm_id": areas[0].osm_id,
                    "name": "edited",
                    "ways": [boundary_way.pk],
                    "way": boundary_way.pk,
                    "country": "CH",
                    **tags,
                }
                | {
                    f"{price}_{i}": v
                    for price in ("daypass_price", "seasonpass_price")
                    for i, v in ((0, ""), (1, "CHF"))
                },
            ),
        }
        for model, ((first, second), form_data) in objects.items():
            name = f"admin:osm_{model._meta.model_name}"

            def save():
                response = self.client.post(reverse(f"{name}_change", args=[first.pk]), form_data)
                self.assertEqual(
                    response.status_code,
                    302,
                    response.status_code == 200 and response.context["adminform"].form.errors,
                )

            def delete():
                response = self.client.post(reverse(f"{name}_delete", args=[first.pk]), {"post": "yes"})
                self.assertEqual(response.status_code, 302)

            def bulk_delete():
                data = {"action": "delete_selected", "_selected_action": [second.pk], "post": "yes"}
                self.assertEqual(self.client.post(reverse(f"{name}_changelist"), data).status_code, 302)

            for change in (save, delete, bulk_delete):
                with self.subTest(model=model.__name__, change=change.__name__):
                    before = topology.version()
                    self.assertTrue(self.rebuilds(change))
                    # Ways and nodes are lift topology too
                    self.assertEqual(topology.version() != before, model in (Node, Way))

    def test_query_count_does_not_grow_with_the_lifts(self):
        def queries():
            cache.clear()
            topology.map_version()
            with CaptureQueriesContext(connection) as cold:
                self.read()
            with CaptureQueriesContext(connection) as warm:
                self.read()
            return len(cold), len(warm)

        Aerialway.objects.exclude(name="Alpha Gondola").delete()
        one = queries()
        for number in range(19):
            make_lift(f"extra {number}", [(10 + number * 20, 2900), (10 + number * 20, 2950)])
        self.assertEqual(queries(), one)
        self.assertEqual(len(self.read()[0]["lifts"]["features"]), 20)


class Limit(ResortTestCase):
    def setUp(self):
        super().setUp()
        # Bends of about 8 m: kept at 5 m precision, dropped at 10 m
        make_piste("zigzag", [(100 + 8 * (i % 2), 100 + 40 * i) for i in range(40)])
        self.fine = len(area_map._build(self.area.pk, self.area.name, area_map.LINE_TOLERANCE))
        self.coarse = len(area_map._build(self.area.pk, self.area.name, area_map.COARSE_LINE_TOLERANCE))
        self.assertLess(self.coarse, self.fine)

    def test_rebuilt_coarser(self):
        with patch("osm.area_map.MAX_BYTES", self.coarse), self.assertNoLogs("osm.area_map", "WARNING"):
            self.assertEqual(len(area_map.document(self.area.pk)[0]), self.coarse)

    def test_still_too_large_is_served_with_a_warning(self):
        with patch("osm.area_map.MAX_BYTES", 10), self.assertLogs("osm.area_map", "WARNING") as logs:
            self.assertEqual(len(area_map.document(self.area.pk)[0]), self.coarse)
        self.assertIn(f"ski area {self.area.pk} ", logs.output[0])
