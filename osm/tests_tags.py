from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext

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
                Piste.objects.all().delete()  # a stored piste keeps its label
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


class KeptPisteTagsTests(TestCase):
    """What a stored piste keeps when OSM drops its tags."""

    TAGS = {"piste:type": "downhill", "piste:name": "Easy Mile", "piste:ref": "8", "piste:difficulty": "easy"}

    def stored(self):
        piste = Piste.objects.get(way__osm_id=WAY)
        return piste.name, piste.ref, piste.piste_difficulty

    def then(self, first=TAGS, piste_type="downhill", **tags):
        """Import ``first``, then a way of ``piste_type`` with only ``tags``; return (name, number, grade)."""
        Piste.objects.all().delete()
        run_import(first)
        run_import({"piste:type": piste_type, **{key.replace("__", ":"): value for key, value in tags.items()}})
        return self.stored()

    def test_all_three_stay_also_at_later_imports(self):
        self.assertEqual(self.then(), ("Easy Mile", "8", "easy"))
        pk = Piste.objects.get().pk

        run_import({"piste:type": "downhill", "piste:name": "  "})

        self.assertEqual(self.stored(), ("Easy Mile", "8", "easy"))
        self.assertEqual(Piste.objects.get().pk, pk)

    def test_name_and_number_go_together(self):
        self.assertEqual(self.then(piste__ref="8"), (None, "8", "easy"))
        self.assertEqual(self.then(piste__name="Easy Mile"), ("Easy Mile", None, "easy"))
        self.assertEqual(self.then(piste__name="Home Run"), ("Home Run", None, "easy"))

    def test_a_new_grade_replaces_the_stored_one(self):
        self.assertEqual(self.then(piste__difficulty="advanced"), ("Easy Mile", "8", "advanced"))

    def test_only_a_piste_of_the_same_type_keeps_them(self):
        self.assertEqual(self.then(piste_type="sled"), (None, None, None))

    def test_the_stored_type_is_read_as_the_new_one(self):
        run_import(self.TAGS)
        Piste.objects.update(piste_type="downhill;sled")

        run_import({"piste:type": "downhill;sled"})

        self.assertEqual(self.stored(), ("Easy Mile", "8", "easy"))

    def test_no_label_is_kept_on_a_street(self):
        first = {"piste:type": "downhill", "name": "Station Street", "piste:difficulty": "easy"}
        self.assertEqual(self.then(first=first, highway="residential"), (None, None, "easy"))
        self.assertEqual(self.then(first=first, highway="track"), ("Station Street", None, "easy"))

    def test_freeride_and_grooming_are_not_kept(self):
        self.assertEqual(self.then(first={**self.TAGS, "piste:difficulty": "freeride"}), ("Easy Mile", "8", None))
        self.then(first={**self.TAGS, "piste:grooming": "backcountry"})
        self.assertIsNone(Piste.objects.get().piste_grooming)

    def test_a_new_piste_without_tags_has_none(self):
        run_import({"piste:type": "downhill"})

        self.assertEqual(self.stored(), (None, None, None))

    def test_one_query_for_a_batch_and_none_if_nothing_is_missing(self):
        def queries(tags, count):
            handler = OSMHandler((False, True, False, False))
            handler.ways = [{"osm_id": 500 + i, "nodes": [1, 2, 3], "tags": tags} for i in range(count)]
            process_ways(handler)  # the first import of these ways writes their lines
            with CaptureQueriesContext(connection) as captured:
                process_ways(handler)
            return len(captured)

        run_import(self.TAGS)
        complete = queries(self.TAGS, 5)

        self.assertEqual(queries({"piste:type": "downhill"}, 5), complete + 1)
        self.assertEqual(queries({"piste:type": "downhill"}, 25), complete + 1)


class KeptLiftNameTests(TestCase):
    def name_after(self, first, then):
        Aerialway.objects.all().delete()
        run_import({"aerialway": "chair_lift", "name": "Sun Chair", **first})
        run_import(then)
        return Aerialway.objects.get(way__osm_id=WAY).name

    def test_the_name_stays_for_the_same_type_of_lift(self):
        self.assertEqual(self.name_after({}, {"aerialway": "chair_lift"}), "Sun Chair")
        self.assertEqual(self.name_after({}, {"aerialway": "chair_lift", "name": " "}), "Sun Chair")

    def test_a_new_name_or_type_replaces_it(self):
        self.assertEqual(self.name_after({}, {"aerialway": "chair_lift", "name": "Moon Chair"}), "Moon Chair")
        self.assertEqual(self.name_after({}, {"aerialway": "gondola"}), f"Unnamed aerialway {WAY}")
