"""Ways without a name take the name and number of the relation that draws their piste, on invented maps."""

import tempfile
from datetime import datetime
from datetime import timezone as tz
from itertools import count
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import quoteattr

from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from api.tests.test_areas import AreasTestCase, piste_groups_queued, ride
from osm import history, osm_parser, piste_groups, piste_relations
from osm.models import Piste, SkiArea
from osm.piste_relations import Label, Member, Relation, decide

LOGGER = "osm.piste_relations"
ROUTE = {"type": "route", "route": "piste", "piste:type": "downhill"}


def run(west=0, metres=100, north=0, **tags):
    """A way of ``metres`` eastwards, ``west`` metres from the corner and ``north`` metres up."""
    tags = {"piste:type": "downhill", **{key.replace("__", ":"): value for key, value in tags.items()}}
    return (west, metres, north), tags


def relation(*members, **tags):
    """Members are way ids, or (kind, id)."""
    members = [member if isinstance(member, tuple) else ("way", member) for member in members]
    return members, {**ROUTE, **{key.replace("__", ":"): value for key, value in tags.items()}}


def osm_xml(ways, relations):
    nodes, lines = {}, []
    ids = count(1)

    def node(west, north):
        # About 76 km per degree of longitude and 111 km per degree of latitude at 47 degrees
        return nodes.setdefault((10.0 + west / 76000, 47.01 + north / 111000), next(ids))

    def tag_lines(tags):
        return "".join(f"<tag k={quoteattr(k)} v={quoteattr(v)}/>" for k, v in tags.items())

    for way_id, ((west, metres, north), tags) in ways.items():
        refs = "".join(f'<nd ref="{node(x, north)}"/>' for x in (west, west + metres))
        lines.append(f'<way id="{way_id}">{refs}{tag_lines(tags)}</way>')
    for relation_id, (members, tags) in relations.items():
        refs = "".join(f'<member type="{kind}" ref="{ref}" role=""/>' for kind, ref in members)
        lines.append(f'<relation id="{relation_id}">{refs}{tag_lines(tags)}</relation>')
    points = [f'<node id="{number}" lat="{lat:.7f}" lon="{lon:.7f}"/>' for (lon, lat), number in nodes.items()]
    return f'<?xml version="1.0" encoding="UTF-8"?><osm version="0.6">{"".join(points + lines)}</osm>'


def import_map(ways, relations=None, scope=(True, True, False, False)):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "map.osm"
        path.write_text(osm_xml(ways, relations or {}))
        osm_parser.parse_osm_file(str(path), scope)


def labels():
    """{way OSM id: (name, ref)} of the stored pistes."""
    return {way: (name, ref) for way, name, ref in Piste.objects.values_list("way__osm_id", "name", "ref")}


class Import(TestCase):
    def test_unnamed_ways_take_the_label_and_are_one_piste(self):
        ways = {
            1: run(0, piste__difficulty="red"),
            2: run(100, piste__difficulty="red"),
            3: run(200, piste__difficulty="red"),
            4: run(300, piste__difficulty="red", name="Egg"),
        }
        import_map(ways, {10: relation(1, 2, 3, 4, name="Moos", ref="4")})

        self.assertEqual(labels(), {1: ("Moos", "4"), 2: ("Moos", "4"), 3: ("Moos", "4"), 4: ("Egg", None)})
        pks = dict(Piste.objects.values_list("way__osm_id", "pk"))
        grouped = piste_groups._group(history.cutoff())
        self.assertEqual({grouped[pks[way]] for way in (1, 2, 3)}, {pks[1]})
        self.assertNotEqual(grouped.get(pks[4], pks[4]), pks[1])

    def test_name_and_number_of_a_way_stay_together(self):
        ways = {1: run(0, ref="7"), 2: run(100, name="Egg"), 3: run(200, piste__name="Hang"), 4: run(300, name=" ")}
        import_map(ways, {10: relation(1, 2, 3, 4, name="Moos", ref="4")})

        self.assertEqual(labels(), {1: (None, "7"), 2: ("Egg", None), 3: ("Hang", None), 4: ("Moos", "4")})

    def test_the_label_is_that_of_the_importer(self):
        import_map(
            {1: run(0), 2: run(100), 3: run(200)},
            {
                10: relation(1, name="5a"),  # a number as name is the number too
                11: relation(2, piste__name="Moos", piste__ref="4", name="Route 4", ref="R4"),
                12: relation(3, name="Talabfahrt", highway="residential"),  # a relation's highway says nothing
            },
        )

        self.assertEqual(labels(), {1: ("5a", "5a"), 2: ("Moos", "4"), 3: ("Talabfahrt", None)})

    def test_grade_of_the_relation_only_where_the_way_has_none(self):
        ways = {1: run(0), 2: run(100, piste__difficulty="easy")}
        import_map(ways, {10: relation(1, 2, ref="4", piste__difficulty="intermediate")})
        self.assertEqual(
            dict(Piste.objects.values_list("way__osm_id", "piste_difficulty")), {1: "intermediate", 2: "easy"}
        )

        # The stored grade stays when the relation has another now
        import_map(ways, {10: relation(1, 2, ref="4", piste__difficulty="advanced")})
        self.assertEqual(Piste.objects.get(way__osm_id=1).piste_difficulty, "intermediate")

    def test_the_shortest_relation_wins_then_the_lower_id(self):
        ways = {1: run(0), 2: run(100, metres=300), 3: run(400), 4: run(500), 5: run(600)}
        import_map(
            ways,
            {
                10: relation(1, 2, ref="4"),
                11: relation(1, 3, ref="5a"),
                13: relation(4, 5, ref="7"),
                12: relation(4, 5, ref="8"),
            },
        )

        self.assertEqual(labels()[1], (None, "5a"))
        self.assertEqual(labels()[4], (None, "8"))

    def test_each_excluded_kind_gives_no_label(self):
        excluded = [
            {"type": "multipolygon"},
            {"site": "piste"},
            {"route": "hiking"},
            {"type": "network", "route": ""},
            {"piste:type": "nordic"},
            {"piste:type": "connection"},
            {"piste:type": "downhill;skitour"},
            {"piste:type": "downhill; hike"},
            {"piste:type": "downhill;nordic"},
            {"piste:type": "downhill;freeride"},
            {"disused": "yes"},
            {"piste:status": "planned"},
            {"piste:difficulty": "freeride"},
            {"piste:grooming": "backcountry"},
            {"ref": ""},
        ]
        ways = {number: run(number * 100) for number in range(1, len(excluded) + 1)}
        relations = {}
        for number, tags in enumerate(excluded, 1):
            relations[number] = [("way", number)], {**ROUTE, "ref": str(number), **tags}

        import_map(ways, relations)

        self.assertEqual(set(labels().values()), {(None, None)})

    def test_included_kinds(self):
        ways = {1: run(0), 2: run(100), 3: run(200)}
        relations = {
            10: ([("way", 1)], {"route": "ski", "piste:type": "downhill", "ref": "1"}),
            11: ([("way", 2)], {"type": "route", "piste:type": "downhill", "ref": "2"}),
            12: ([("way", 3)], {"type": "route", "route": "ski", "piste:type": "sled;downhill", "ref": "3"}),
        }
        import_map(ways, relations)

        self.assertEqual(labels(), {1: (None, "1"), 2: (None, "2"), 3: (None, "3")})

    def test_members_missing_none_twice_or_a_relation(self):
        ways = {1: run(0), 2: run(100, metres=150), 3: run(250)}
        relations = {
            10: relation(1, 1, 3, 999, ("relation", 11), ("node", 1), ref="4"),
            11: relation(1, 2, ref="5"),
            12: relation(ref="6"),
        }

        with self.assertNoLogs(LOGGER, "WARNING"):
            import_map(ways, relations)

        # Counted twice, way 1 would make relation 10 the longer one
        self.assertEqual(labels(), {1: (None, "4"), 2: (None, "5"), 3: (None, "4")})

    def test_a_way_on_a_street_has_its_label_before_the_confirmation(self):
        seen = []
        real = osm_parser.confirm_lifts_and_pistes

        def confirm(handler):
            seen.append(labels())
            return real(handler)

        ways = {1: run(0, highway="residential", name="Dorfstrasse", ref="L1")}
        with mock.patch.object(osm_parser, "confirm_lifts_and_pistes", confirm):
            import_map(ways, {10: relation(1, ref="4")})

        self.assertEqual(seen, [{1: (None, "4")}])

    def test_the_same_file_again_renamed_and_gone(self):
        ways = {1: run(0), 2: run(100)}
        relations = {10: relation(1, 2, name="Moos", ref="4", piste__difficulty="easy")}
        import_map(ways, relations)

        with CaptureQueriesContext(connection) as captured, self.assertLogs(LOGGER, "INFO") as logs:
            import_map(ways, relations)
        self.assertIn("2 ways take a label, 0 pistes written", logs.output[0])
        # The one bulk update of pistes that names the grade is this step's
        self.assertFalse([q for q in captured if 'SET "name" = ' in q["sql"] and "piste_difficulty" in q["sql"]])

        import_map(ways, {10: relation(1, 2, name="Mulde", ref="4a")})
        self.assertEqual(labels(), {1: ("Mulde", "4a"), 2: ("Mulde", "4a")})

        import_map(ways)
        self.assertEqual(labels(), {1: ("Mulde", "4a"), 2: ("Mulde", "4a")})
        self.assertEqual(set(Piste.objects.values_list("piste_difficulty", flat=True)), {"easy"})

    def test_an_error_is_a_warning_and_the_import_goes_on(self):
        with (
            mock.patch.object(piste_relations, "decide", side_effect=ValueError("boom")),
            self.assertLogs(LOGGER, "WARNING"),
        ):
            import_map({1: run(0)}, {10: relation(1, ref="4")})

        self.assertEqual(labels(), {1: (None, None)})
        self.assertIsNotNone(Piste.objects.get().verified_on)

    def test_the_time_limit_stops_the_import(self):
        with (
            mock.patch.object(piste_relations, "decide", side_effect=SoftTimeLimitExceeded()),
            self.assertRaises(SoftTimeLimitExceeded),
        ):
            import_map({1: run(0)}, {10: relation(1, ref="4")})

    def test_an_error_in_the_writing_leaves_all_labels(self):
        ways = {1: run(0), 2: run(100)}
        import_map(ways)
        real = Piste.objects.bulk_update

        def fail_after_writing(*args, **kwargs):
            real(*args, **kwargs)
            raise ValueError("boom")

        with (
            mock.patch.object(Piste.objects, "bulk_update", side_effect=fail_after_writing),
            self.assertLogs(LOGGER, "WARNING"),
        ):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "map.osm"
                path.write_text(osm_xml(ways, {10: relation(1, 2, ref="4")}))
                piste_relations.label_ways(str(path), [1, 2])

        self.assertEqual(set(labels().values()), {(None, None)})

    def test_queries_grow_only_with_the_blocks(self):
        def queries(number, block):
            Piste.objects.all().delete()
            ways = {way: run(way * 100) for way in range(1, number + 1)}
            import_map(ways)
            relations = {10: Relation(Label(None, "4"), None, tuple(ways))}
            with mock.patch.object(piste_relations, "BLOCK", block), CaptureQueriesContext(connection) as captured:
                self.assertEqual(piste_relations._write_labels(relations, list(ways)), (number, 0, number))
            return len(captured)

        self.assertEqual(queries(3, 100), queries(30, 100))
        self.assertGreater(queries(30, 10), queries(30, 100))


class SpecialRuns(TestCase):
    """``decide`` on a run "Runde" over the pistes 1, 2 and 3 and a way of its own."""

    def decide(self, shared=(300, 300, 300), own=100, label=("Runde", None), others=("1", "2", "3"), way_refs=()):
        """Whether "Runde" is special. ``others``: the relation that holds each shared way. ``way_refs``: the number
        each shared way has itself.
        """
        ways = {way: Member(Label(None, None), length) for way, length in enumerate(shared, 1)}
        for way, ref in enumerate(way_refs, 1):
            ways[way] = Member(Label(None, ref), ways[way].length)
        ways[99] = Member(Label(None, None), own)
        relations = {100: Relation(Label(*label), None, tuple(ways))}
        for way, ref in enumerate(others, 1):
            if ref:
                relations.setdefault(int(ref), Relation(Label(None, ref), None, ()))
                relations[int(ref)] = relations[int(ref)]._replace(ways=(*relations[int(ref)].ways, way))
        chosen, special = decide(relations, ways)
        self.assertEqual(chosen.get(99), None if 100 in special else 100)
        return 100 in special

    def test_a_long_run_over_other_pistes_gives_no_label(self):
        self.assertTrue(self.decide())

    def test_half_on_others_or_with_a_number_it_gives_one(self):
        self.assertFalse(self.decide(own=900))
        self.assertFalse(self.decide(label=("Runde", "9")))
        self.assertFalse(self.decide(label=("9 km", "9 km")))

    def test_the_name_as_number_is_no_number(self):
        self.assertTrue(self.decide(label=("Runde", "Runde")))
        self.assertFalse(self.decide(label=("Runde", "R")))

    def test_four_fifths_of_the_length_are_needed(self):
        self.assertTrue(self.decide(shared=(400, 400), own=200, others=("1", "2")))
        self.assertFalse(self.decide(shared=(400, 399), own=201, others=("1", "2")))

    def test_two_others_with_their_part_each(self):
        self.assertFalse(self.decide(shared=(900,), others=("1",)))
        self.assertFalse(self.decide(shared=(2000, 90), others=("1", "2")))  # under 5 %
        self.assertTrue(self.decide(shared=(1800, 110), others=("1", "2")))
        self.assertFalse(self.decide(shared=(400, 49), own=0, others=("1", "2")))  # under 50 m
        self.assertTrue(self.decide(shared=(400, 50), own=0, others=("1", "2")))

    def test_ways_with_a_label_of_their_own_count_as_others(self):
        self.assertTrue(self.decide(others=(), way_refs=("1", "2", "3")))

    def test_a_number_and_the_named_piste_of_that_number_are_one_other(self):
        ways = {1: Member(Label(None, "5"), 500), 2: Member(Label(None, None), 500)}
        relations = {
            100: Relation(Label("Runde", None), None, (1, 2)),
            5: Relation(Label("Talabfahrt", "5"), None, (2,)),
        }

        self.assertEqual(decide(relations, ways)[1], set())

    def test_a_special_run_is_left_out_of_the_shortest(self):
        ways = {way: Member(Label(None, None), 100) for way in (1, 2, 3)}
        relations = {
            100: Relation(Label("Runde", None), None, (1, 2)),
            1: Relation(Label(None, "1"), None, (1, 3)),
            2: Relation(Label(None, "2"), None, (2, 3)),
        }
        ways[3] = Member(Label(None, None), 1000)

        chosen, special = decide(relations, ways)

        self.assertEqual(special, {100})
        self.assertEqual((chosen[1], chosen[2]), (1, 2))


class OldDays(AreasTestCase):
    def test_a_way_that_gets_a_name_is_new_on_its_first_day_only(self):
        piste_groups_queued()
        area = SkiArea.objects.create(
            osm_id=8_800_000_001, name="Alp", geom=MultiPolygon(Polygon.from_bbox((9.9, 46.9, 10.1, 47.1)), srid=4326)
        )
        ways = {1: run(0, metres=200, piste__difficulty="easy")}  # too short to be new without a name
        import_map(ways)
        piste = Piste.objects.get()
        days = [ride(self.user, area, [piste], datetime(2026, 1, day, 9, tzinfo=tz.utc)) for day in (3, 4)]

        def new_pistes():
            rows = {row["id"]: row["new"]["pistes"] for row in self.get("/api/v1/days")["items"]}
            return [rows[day.pk] for day in days]

        def most_ridden():
            return self.get("/api/v1/areas/most-ridden")["pistes"]

        self.assertEqual(new_pistes(), [0, 0])
        self.assertEqual(most_ridden(), {"items": [], "unnamed": True})

        import_map(ways, {10: relation(1, name="Moos", ref="4")})

        self.assertEqual(new_pistes(), [1, 0])
        (row,) = most_ridden()["items"]
        self.assertEqual((row["name"], row["ref"], row["days"]), ("Moos", "4", 2))
