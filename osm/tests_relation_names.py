"""Names and numbers that stand only on a piste relation."""

import os
import tempfile
from unittest import mock

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from osm import osm_parser
from osm.models import Node, Piste, SkiArea, Way
from osm.tests_streaming import stored_rows

ALL = (True, True, True, True)
PLAIN = {"piste:type": "downhill"}
RED = {"type": "route", "route": "piste", "piste:type": "downhill", "piste:difficulty": "easy", "name": "Red 9"}
BLUE = {**RED, "name": "Blue 3"}
WAYS = {10: PLAIN, 11: PLAIN}


def tag_xml(tags):
    return "".join(f'<tag k="{key}" v="{value}"/>' for key, value in tags.items())


def osm_xml(ways, relations):
    """Every way has two nodes of its own; ``relations`` holds (tags, member way numbers)."""
    nodes = "".join(
        f'<node id="{way * 10 + end}" version="1" lat="{46 + way / 10000}" lon="{7 + end / 1000}"/>'
        for way in sorted(ways)
        for end in (1, 2)
    )
    body = "".join(
        f'<way id="{way}" version="1"><nd ref="{way * 10 + 1}"/><nd ref="{way * 10 + 2}"/>{tag_xml(tags)}</way>'
        for way, tags in sorted(ways.items())
    )
    for number, (tags, members) in enumerate(relations, start=500):
        refs = "".join(f'<member type="way" ref="{way}" role=""/>' for way in members)
        body += f'<relation id="{number}" version="1">{refs}{tag_xml(tags)}</relation>'
    return f'<?xml version="1.0" encoding="UTF-8"?><osm version="0.6">{nodes}{body}</osm>'


def import_map(ways=WAYS, relations=(), scope=ALL):
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "invented.osm")
        with open(path, "w") as file:
            file.write(osm_xml(ways, relations))
        return osm_parser.parse_osm_file(path, scope)


def labels():
    return {osm_id: (name, ref) for osm_id, name, ref in Piste.objects.values_list("way__osm_id", "name", "ref")}


def forget():
    for model in (SkiArea, Way, Node):
        model.objects.all().delete()


class RelationLabelTests(TestCase):
    def test_ways_without_a_label_get_the_relations(self):
        with self.assertLogs("osm.osm_parser", "INFO") as logs:
            counts = import_map(relations=[(RED, (10, 11))])

        self.assertEqual(labels(), {10: ("Red 9", None), 11: ("Red 9", None)})
        self.assertEqual(counts, {"nodes": 4, "ways": 2, "relations": 0, "areas": 0})
        lines = [line for line in logs.output if "piste relations" in line]
        self.assertEqual(len(lines), 1)
        self.assertIn("Read 1 piste relations", lines[0])
        self.assertIn("2 ways labelled", lines[0])

    def test_the_labels_tags_are_read_as_those_of_a_way(self):
        cases = {
            "piste tags first": ({"name": "A", "piste:name": "B", "ref": "1", "piste:ref": "2"}, ("B", "2")),
            "a number as name": ({"name": "7a"}, ("7a", "7a")),
            "a number only": ({"name": "", "ref": "4"}, (None, "4")),
            "long": ({"name": "N" * 300}, ("N" * 255, None)),
        }
        for case, (tags, expected) in cases.items():
            with self.subTest(case):
                forget()
                import_map(relations=[({**RED, **tags}, (10,))])
                self.assertEqual(labels()[10], expected)

    def test_a_way_with_a_name_or_number_of_its_own_keeps_exactly_that(self):
        ways = {10: {**PLAIN, "name": "Own"}, 11: {**PLAIN, "ref": "5"}}
        import_map(ways, [({**RED, "ref": "9"}, (10, 11))])

        self.assertEqual(labels(), {10: ("Own", None), 11: (None, "5")})

    def test_two_relations(self):
        cases = {
            "different": ([RED, BLUE], (None, None)),
            "different, then the first again": ([RED, BLUE, RED], (None, None)),
            "different number": ([{**RED, "ref": "1"}, {**RED, "ref": "2"}], (None, None)),
            "case and spaces": ([RED, {**RED, "name": "red9"}], ("Red 9", None)),
        }
        for case, (relations, expected) in cases.items():
            with self.subTest(case):
                forget()
                import_map(relations=[(tags, (10,)) for tags in relations])
                self.assertEqual(labels()[10], expected)

    def test_the_grade_of_the_way(self):
        ways = {
            10: {**PLAIN, "piste:difficulty": "easy"},
            11: {**PLAIN, "piste:difficulty": "advanced"},
            12: {**PLAIN, "piste:difficulty": "intermediate"},
        }
        import_map(ways, [(RED, (10, 11, 12)), ({**RED, "piste:difficulty": "intermediate"}, (10, 11, 12))])

        self.assertEqual(labels(), {10: ("Red 9", None), 11: (None, None), 12: ("Red 9", None)})
        self.assertEqual(Piste.objects.get(way__osm_id=11).piste_difficulty, "advanced")

    def test_the_grade_of_the_way_is_not_changed(self):
        import_map(relations=[(RED, (10,))])

        self.assertIsNone(Piste.objects.get(way__osm_id=10).piste_difficulty)

    def test_only_downhill_pistes_get_a_label(self):
        ways = {10: {"piste:type": "nordic"}, 11: {"piste:type": "downhill;sled"}}
        import_map(ways, [(RED, (10, 11))])

        self.assertEqual(labels(), {10: (None, None), 11: ("Red 9", None)})

    def test_a_way_on_a_street(self):
        import_map({10: {**PLAIN, "highway": "residential", "name": "Village Street"}}, [(RED, (10,))])

        self.assertEqual(labels()[10], ("Red 9", None))

    def test_which_relations_label(self):
        without = {key: value for key, value in RED.items() if key != "piste:difficulty"}
        no_route = {key: value for key, value in RED.items() if key != "route"}
        no_type = {key: value for key, value in RED.items() if key != "type"}
        for case, tags in {
            "type=route alone": no_route,
            "route=piste alone": no_type,
            "route=ski": {**no_type, "route": "ski"},
            "list with downhill": {**RED, "piste:type": "downhill;sled"},
        }.items():
            with self.subTest(case):
                forget()
                import_map(relations=[(tags, (10,))])
                self.assertEqual(labels()[10], ("Red 9", None))
        for case, tags in {
            "no grade": without,
            "nordic": {**RED, "piste:type": "nordic"},
            "tour": {**RED, "piste:type": "skitour"},
            "tour that is also downhill": {**RED, "piste:type": "downhill;skitour"},
            "hike that is also downhill": {**RED, "piste:type": "hike; downhill"},
            "hiking route": {**RED, "route": "hiking"},
            "no route at all": {**no_route, "type": "collection"},
            "multipolygon": {**RED, "type": "multipolygon"},
            "site": {**RED, "site": "piste"},
        }.items():
            with self.subTest(case):
                forget()
                import_map(relations=[(tags, (10,))])
                self.assertEqual(labels()[10], (None, None))

    def test_a_second_import_changes_nothing(self):
        import_map(relations=[(RED, (10, 11))])
        before = stored_rows(), labels()

        import_map(relations=[(RED, (10, 11))])

        self.assertEqual((stored_rows(), labels()), before)

    def test_the_relations_label_goes_before_the_stored_one(self):
        import_map(relations=[(RED, (10,))])

        import_map(relations=[(BLUE, (10,))])

        self.assertEqual(labels()[10], ("Blue 3", None))

    def test_the_stored_label_stays_when_the_relation_is_gone(self):
        import_map(relations=[(RED, (10,))])

        import_map()

        self.assertEqual(labels()[10], ("Red 9", None))

    def test_also_when_a_batch_is_written_way_by_way(self):
        ways = {**WAYS, 12: {**PLAIN, "piste:difficulty": "D" * 256}}
        with self.assertLogs("osm.osm_parser", "ERROR") as logs:
            import_map(ways, [(RED, (10, 11))])

        self.assertEqual(len(logs.output), 1)
        self.assertEqual(labels(), {10: ("Red 9", None), 11: ("Red 9", None)})

    def test_an_import_without_ways_does_not_read_the_relations_first(self):
        import_map()
        before = stored_rows()

        with mock.patch.object(osm_parser, "RelationLabelHandler") as reader:
            import_map(relations=[(RED, (10, 11))], scope=(True, False, True, True))

        reader.assert_not_called()
        self.assertEqual(stored_rows(), before)

    def test_no_more_queries_per_batch(self):
        counts = []
        for named in (False, True):
            forget()
            import_map(scope=(True, False, False, False))
            handler = osm_parser.OSMHandler((False, True, False, False))
            handler.ways = [{"osm_id": i, "nodes": [i * 10 + 1, i * 10 + 2], "tags": PLAIN} for i in WAYS]
            if named:
                handler.relation_labels.add(list(WAYS), "Red 9", None, "easy")
            with CaptureQueriesContext(connection) as queries:
                osm_parser.process_ways(handler)
            counts.append(len(queries))

        self.assertEqual(counts[0], counts[1])
        self.assertEqual(labels(), {10: ("Red 9", None), 11: ("Red 9", None)})
