from django.test import SimpleTestCase, TestCase

from osm.models import Aerialway, Piste
from osm.osm_parser import OSMHandler, duration_to_minutes, process_nodes, process_ways

NODES = {1: (7.000, 46.0), 2: (7.001, 46.0), 3: (7.002, 46.0)}
WAY = 100


def run_import(tags, refs=(1, 2, 3), nodes=NODES):
    """Feed hand-filled handler lists through the node and way processing (no file involved)."""
    handler = OSMHandler((True, True, False, False))
    handler.nodes = [{"osm_id": i, "geom": f"POINT({x} {y})", "tags": {}} for i, (x, y) in nodes.items()]
    handler.ways = [{"osm_id": WAY, "nodes": list(refs), "tags": tags}]
    process_nodes(handler)
    process_ways(handler)


class DurationTests(SimpleTestCase):
    def test_values(self):
        cases = {
            "8": 8,
            "3.5": 4,
            "2.5": 3,
            "5:30": 6,
            "1:05:00": 65,
            "0:45": 1,
            "0": 1,
            "junk": None,
            "": None,
            "5:xx": None,
            "1:2:3:4": None,
            "-3": None,
            "nan": None,
            None: None,
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(duration_to_minutes(value), expected)


class HeatingTagTests(TestCase):
    def assert_heated(self, tags, expected):
        run_import({"aerialway": "chair_lift", **tags})
        self.assertIs(Aerialway.objects.get(way__osm_id=WAY).aerialway_heating, expected)

    def test_heating_only(self):
        self.assert_heated({"heating": "yes"}, True)

    def test_aerialway_heating_only(self):
        self.assert_heated({"aerialway:heating": "yes"}, True)

    def test_not_heated(self):
        self.assert_heated({"heating": "no"}, False)


class RetaggedPisteTests(TestCase):
    def test_piste_retagged_downhill_with_changed_nodes_is_marked(self):
        run_import({"piste:type": "nordic"})
        Piste.objects.get(way__osm_id=WAY).update_geometry()

        run_import({"piste:type": "downhill"}, refs=(1, 3))

        piste = Piste.objects.get(way__osm_id=WAY)
        self.assertEqual(piste.piste_type, "downhill")
        self.assertIsNone(piste.geom_updated_on)
