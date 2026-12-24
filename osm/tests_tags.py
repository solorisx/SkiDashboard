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


class PisteLabelTests(TestCase):
    """The name and number of a piste, where the way is also something else."""

    def label(self, **tags):
        """The stored (name, number) of a downhill way; ``piste__name`` stands for ``piste:name``."""
        run_import({"piste:type": "downhill", **{key.replace("__", ":"): value for key, value in tags.items()}})
        piste = Piste.objects.get(way__osm_id=WAY)
        return piste.name, piste.ref

    def test_the_piste_tags_win(self):
        self.assertEqual(self.label(name="Forest Road", piste__name="Easy Mile"), ("Easy Mile", None))
        self.assertEqual(self.label(ref="T5", piste__ref="8"), (None, "8"))
        self.assertEqual(self.label(ref="8"), (None, "8"))

    def test_an_empty_tag_counts_as_missing(self):
        for empty in ("", "   "):
            with self.subTest(empty=empty):
                self.assertEqual(
                    self.label(name="Easy Mile", piste__name=empty, ref="8", piste__ref=empty), ("Easy Mile", "8")
                )
                self.assertEqual(self.label(name=empty, ref=empty), (None, None))

    def test_the_name_of_a_street_is_not_used(self):
        streets = ["unclassified", "residential", "living_street", "pedestrian", "road"]
        for kind in ("motorway", "trunk", "primary", "secondary", "tertiary"):
            streets += [kind, f"{kind}_link"]
        for highway in streets:
            with self.subTest(highway=highway):
                # Its ref is the road's too
                self.assertEqual(self.label(highway=highway, name="Station Street", ref="4"), (None, None))
                self.assertEqual(self.label(highway=highway, ref="4", piste__ref="5"), (None, "5"))
                self.assertEqual(
                    self.label(highway=highway, name="Station Street", piste__name="Home Run"), ("Home Run", None)
                )

    def test_the_name_of_a_track_or_path_stays(self):
        for highway in ("service", "track", "path", "footway", "cycleway", "steps", "bridleway"):
            with self.subTest(highway=highway):
                self.assertEqual(self.label(highway=highway, name="Easy Mile", ref="5"), ("Easy Mile", "5"))

    def test_a_name_that_is_a_number_is_also_the_number(self):
        for name in ("12", "12a", "12 B", " 7 "):
            with self.subTest(name=name):
                self.assertEqual(self.label(name=name), (name.strip(), name.strip()))
                self.assertEqual(self.label(piste__name=name), (name.strip(), name.strip()))
        self.assertEqual(self.label(name="12", piste__ref="8"), ("12", "8"))
        self.assertEqual(self.label(name="12", ref="8"), ("12", "8"))

    def test_other_names_give_no_number(self):
        for name in ("Run 12", "2000er", "12ab", "1.5"):
            with self.subTest(name=name):
                self.assertEqual(self.label(name=name), (name, None))

    def test_long_values_are_cut(self):
        for prefix in ("", "piste__"):
            with self.subTest(prefix=prefix):
                tags = {f"{prefix}name": "N" * 300, f"{prefix}ref": "R" * 300}
                self.assertEqual(self.label(**tags), ("N" * 255, "R" * 255))

    def test_a_later_import_relabels_the_stored_piste(self):
        self.label(name="Forest Road")
        stored = Piste.objects.get(way__osm_id=WAY).pk
        # A name changed by hand is replaced too, as by every import
        Piste.objects.filter(pk=stored).update(name="Edited by hand")

        self.assertEqual(self.label(name="Forest Road", piste__name="Easy Mile"), ("Easy Mile", None))

        self.assertEqual(Piste.objects.get(way__osm_id=WAY).pk, stored)


class SeveralUsesTests(TestCase):
    """A piste:type that lists several uses."""

    def stored_type(self, value):
        run_import({"piste:type": value})
        return Piste.objects.get(way__osm_id=WAY).piste_type

    def test_downhill_then_connection_wins(self):
        cases = {
            "downhill;sled": "downhill",
            "sled; downhill": "downhill",
            "Downhill;hike": "downhill",
            "connection;nordic": "connection",
            "nordic; Connection ": "connection",
            "connection;downhill": "downhill",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(self.stored_type(value), expected)

    def test_other_values_are_stored_as_they_are(self):
        for value in ("sled;hike", "downhill_bike;sled", "nordic", "Downhill", "Sled; Hike"):
            with self.subTest(value=value):
                self.assertEqual(self.stored_type(value), value)

    def test_a_stored_piste_becomes_downhill(self):
        run_import({"piste:type": "nordic"})
        piste = Piste.objects.get(way__osm_id=WAY)
        piste.update_geometry()
        Piste.objects.filter(pk=piste.pk).update(piste_type="downhill;sled")

        run_import({"piste:type": "downhill;sled"}, refs=(1, 3))

        after = Piste.objects.get(way__osm_id=WAY)
        self.assertEqual((after.pk, after.piste_type), (piste.pk, "downhill"))
        self.assertIsNone(after.geom_updated_on)
        self.assertEqual(after.way.tags["piste:type"], "downhill;sled")
