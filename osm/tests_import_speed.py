"""The ways pass of the OSM import: the stored rows, and that they are written in batches."""

from unittest import mock

from celery.exceptions import SoftTimeLimitExceeded
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext

from osm import osm_parser
from osm.geodesy import line_length_m
from osm.models import Aerialway, Node, Piste, Station, Way, WayNode
from osm.osm_parser import OSMHandler, confirm_lifts_and_pistes, process_nodes, process_ways
from osm.osm_segments import mark_outdated_pistes
from osm.tests_streaming import ALL, FIXTURE, stored_rows

TIMESTAMPS = {"created_on", "modified_on", "verified_on", "geom_updated_on"}
STATION = {"aerialway": "station"}
BOTTOM = {**STATION, "aerialway:station": "bottom"}
TOP = {**STATION, "aerialway:station": "top"}

# OSM id: (lon, lat, tags)
NODES = {
    1: (7.000, 46.000, {}),
    2: (7.001, 46.000, {}),
    3: (7.002, 46.001, {}),
    4: (7.003, 46.002, {}),
    10: (7.010, 46.010, {**BOTTOM, "name": "Valley", "ele": "1200 m"}),
    11: (7.011, 46.011, {}),
    12: (7.012, 46.012, {**TOP, "name": "Ridge", "ele": "1800.5"}),
    13: (7.013, 46.013, {**STATION, "ele": "high"}),
    20: (7.020, 46.020, {"ele": "2000", "name": "Peak"}),
    21: (7.021, 46.021, {"ele": "1500"}),
    22: (7.022, 46.022, {}),
    23: (7.023, 46.023, {}),
}
UNKNOWN_NODE = 999
PISTE, CLOSED, LOOP, SHARED_NODES, NORDIC = 100, 101, 102, 103, 104
LIFT, SECOND_LIFT, NO_STATIONS, GOODS = 200, 201, 202, 203
OTHER = 300

# OSM id: (node OSM ids, tags)
WAYS = {
    PISTE: (
        [1, 2, 3],
        {
            "piste:type": "downhill",
            "piste:difficulty": "easy",
            "piste:grooming": "classic",
            "name": "N" * 300,
            "lit": "yes",
            "oneway": "yes",
            "ref": "7",
            "piste:ref": "8",
        },
    ),
    CLOSED: ([1, 2, 3, 1], {"piste:type": "downhill", "piste:name": "Loop"}),
    LOOP: ([4, 4], {"piste:type": "downhill"}),
    SHARED_NODES: ([3, UNKNOWN_NODE, 2], {"piste:type": "downhill", "piste:ref": "9", "oneway": "no"}),
    NORDIC: ([3, 4], {"piste:type": "nordic"}),
    LIFT: (
        [10, 11, 12],
        {
            "aerialway": "chair_lift",
            "bubble": "yes",
            "aerialway:capacity": "2400",
            "aerialway:duration": "5:30",
            "aerialway:occupancy": "six",
            "heating": "yes",
            "name": "Sun chair",
            "piste:type": "downhill",  # a lift wins over a piste
        },
    ),
    SECOND_LIFT: ([12, 13], {"aerialway": "gondola", "aerialway:occupancy": "8"}),
    NO_STATIONS: ([20, 22, 21], {"aerialway": "drag_lift", "name": "Drag"}),
    GOODS: ([22, 23], {"aerialway": "goods"}),
    OTHER: ([1, 4], {"highway": "track"}),
}


def run_import(ways, nodes=NODES):
    """Feed hand-filled handler lists through the node and way processing (no file involved)."""
    handler = OSMHandler((True, True, False, False))
    handler.nodes = [{"osm_id": i, "geom": f"POINT({x} {y})", "tags": tags} for i, (x, y, tags) in nodes.items()]
    handler.ways = [{"osm_id": i, "nodes": refs, "tags": tags} for i, (refs, tags) in ways.items()]
    process_nodes(handler)
    process_ways(handler)
    confirm_lifts_and_pistes(handler)


def fields(obj):
    """All stored fields except ids and timestamps, with stations by OSM node id."""
    row = {
        field.name: getattr(obj, field.name)
        for field in obj._meta.concrete_fields
        if field.name not in TIMESTAMPS | {"id", "way"}
    }
    for name in ("bottom_station", "top_station"):
        if row.get(name):
            row[name] = row[name].node.osm_id
    if row["geom"]:
        row["geom"] = row["geom"].coords
    return row


def lifts():
    rows = {}
    for lift in Aerialway.objects.all():
        station_nodes = sorted(lift.station_nodes.values_list("node__osm_id", flat=True))
        rows[lift.way.osm_id] = {**fields(lift), "station_nodes": station_nodes}
    return rows


def pistes():
    return {piste.way.osm_id: fields(piste) for piste in Piste.objects.all()}


def line(*refs):
    return tuple(NODES[ref][:2] for ref in refs)


def length(osm_id):
    return line_length_m(Piste.objects.get(way__osm_id=osm_id).geom)


def lift_row(**values):
    return {
        "geom": None,
        "aerialway_bubble": False,
        "aerialway_capacity": None,
        "aerialway_duration": None,
        "aerialway_heating": False,
        "aerialway_occupancy": None,
        "bottom_station": None,
        "top_station": None,
        "station_nodes": [],
        **values,
    }


def piste_row(**values):
    return {
        "lit": False,
        "name": None,
        "oneway": False,
        "piste_difficulty": None,
        "piste_grooming": None,
        "piste_type": "downhill",
        "ref": None,
        "segments_generated": False,
        **values,
    }


def stamps(model, key="way__osm_id"):
    return {row.pop(key): row for row in model.objects.values(key, "id", "created_on", "modified_on", "verified_on")}


class StoredRowsTests(TestCase):
    maxDiff = None

    def assert_timestamps_set(self):
        for model in (Aerialway, Piste, Station, Way):
            for row in model.objects.values():
                self.assertTrue(row["created_on"] and row["modified_on"] and row["verified_on"], row)
        self.assertFalse(Piste.objects.filter(geom_updated_on__isnull=True).exists())

    def expected_lifts(self):
        return {
            LIFT: lift_row(
                aerialway="chair_lift",
                aerialway_bubble=True,
                aerialway_capacity=2400,
                aerialway_duration=6,
                aerialway_heating=True,
                name="Sun chair",
                bottom_station=10,
                top_station=12,
                station_nodes=[10, 12],
            ),
            SECOND_LIFT: lift_row(
                aerialway="gondola",
                aerialway_occupancy=8,
                name=f"Unnamed aerialway {SECOND_LIFT}",
                top_station=12,
                station_nodes=[12, 13],
            ),
            NO_STATIONS: lift_row(
                aerialway="drag_lift", name="Drag", bottom_station=21, top_station=20, station_nodes=[20, 21]
            ),
            GOODS: lift_row(aerialway="goods", name=f"Unnamed aerialway {GOODS}"),
        }

    def expected_pistes(self):
        return {
            PISTE: piste_row(
                geom=line(1, 2, 3),
                length=length(PISTE),
                lit=True,
                name="N" * 255,
                oneway=True,
                piste_difficulty="easy",
                piste_grooming="classic",
                ref="8",
            ),
            CLOSED: piste_row(geom=line(1, 2, 3, 1), length=None, name="Loop"),
            SHARED_NODES: piste_row(geom=line(3, 2), length=length(SHARED_NODES), ref="9"),
            NORDIC: piste_row(geom=line(3, 4), length=length(NORDIC), piste_type="nordic"),
        }

    def test_first_import(self):
        run_import(WAYS)

        rows = stored_rows()
        self.assertEqual(rows["nodes"], [(i, (x, y), tags) for i, (x, y, tags) in NODES.items()])
        self.assertEqual(rows["ways"], [(i, tags) for i, (_, tags) in WAYS.items()])
        self.assertEqual(
            rows["way_nodes"],
            [(i, seq, ref) for i, (refs, _) in WAYS.items() for seq, ref in enumerate(refs) if ref != UNKNOWN_NODE],
        )
        self.assertEqual(
            rows["stations"],
            [
                (10, "Valley", 1200.0, "bottom"),
                (12, "Ridge", 1800.5, "top"),
                (13, None, None, None),
                (20, "Peak", 2000.0, "top"),
                (21, "Drag Bottom", 1500.0, "bottom"),
            ],
        )
        self.assertEqual(lifts(), self.expected_lifts())
        self.assertEqual(pistes(), self.expected_pistes())
        self.assertGreater(length(PISTE), 100)
        self.assert_timestamps_set()

    def test_reimport_with_changed_tags_and_node_lists(self):
        run_import(WAYS)
        expected_lifts, expected_pistes = self.expected_lifts(), self.expected_pistes()
        # Not written by the import, so a re-import must keep them
        lift_line = Piste.objects.get(way__osm_id=PISTE).geom
        Aerialway.objects.filter(way__osm_id__in=[LIFT, NO_STATIONS]).update(geom=lift_line)
        Piste.objects.filter(way__osm_id=PISTE).update(segments_generated=True, length=12.5)
        Piste.objects.filter(way__osm_id=NORDIC).update(geom=None, length=None)
        before = {model: stamps(model) for model in (Aerialway, Piste)}
        ways_before, stations_before = stamps(Way, "osm_id"), stamps(Station, "node__osm_id")

        nodes = {**NODES, 12: (7.012, 46.012, {**TOP, "name": "Summit"})}
        ways = {
            **WAYS,
            PISTE: ([1, 3, 4], {"piste:type": "downhill", "piste:difficulty": "advanced"}),
            SHARED_NODES: ([2, 2], WAYS[SHARED_NODES][1] | {"name": "Not stored"}),  # now skipped
            LIFT: ([12, 11], {"aerialway": "gondola", "name": "Moon gondola"}),
            NO_STATIONS: ([20, 22, 23], {"aerialway": "drag_lift", "name": "Drag"}),
            GOODS: ([22, 23], {"aerialway": "station"}),  # one excluded type to another: the lift stays
        }
        run_import(ways, nodes)

        self.assertEqual(stored_rows()["ways"], [(i, tags) for i, (_, tags) in ways.items()])
        self.assertEqual(
            stored_rows()["way_nodes"],
            [(i, seq, ref) for i, (refs, _) in ways.items() for seq, ref in enumerate(refs) if ref != UNKNOWN_NODE],
        )
        self.assertEqual(
            stored_rows()["stations"],
            [
                (10, "Valley", 1200.0, "bottom"),
                (12, "Summit", None, "top"),
                (13, None, None, None),
                (20, "Peak", 2000.0, "bottom"),
                (21, "Drag Bottom", 1500.0, "bottom"),
                (23, "Drag Top", None, "top"),
            ],
        )
        self.assertEqual(
            lifts(),
            {
                LIFT: lift_row(
                    geom=lift_line.coords,
                    aerialway="gondola",
                    name="Moon gondola",
                    top_station=12,
                    station_nodes=[12],
                ),
                SECOND_LIFT: expected_lifts[SECOND_LIFT],
                NO_STATIONS: {
                    **expected_lifts[NO_STATIONS],
                    "geom": lift_line.coords,
                    "bottom_station": 20,
                    "top_station": 23,
                    "station_nodes": [20, 23],
                },
                GOODS: expected_lifts[GOODS],
            },
        )
        # The line of a piste with a changed node list is only marked; the segment update rebuilds it
        self.assertEqual(
            pistes(),
            {
                **expected_pistes,
                PISTE: piste_row(
                    geom=line(1, 2, 3),
                    length=12.5,
                    piste_difficulty="advanced",
                    segments_generated=True,
                    name="N" * 255,  # the way has lost its name and number
                    ref="8",
                ),
            },
        )
        outdated = Piste.objects.filter(geom_updated_on=None)
        self.assertEqual(set(outdated.values_list("way__osm_id", flat=True)), {PISTE, SHARED_NODES})

        # Same rows as before; only the ways keep their modified_on, and the skipped piste is only confirmed
        rewritten = [(stamps(model), before[model]) for model in before] + [
            (stamps(Station, "node__osm_id"), stations_before)
        ]
        for after, old in rewritten:
            for osm_id, row in old.items():
                self.assertEqual(after[osm_id]["id"], row["id"])
                self.assertEqual(after[osm_id]["created_on"], row["created_on"])
                if osm_id == SHARED_NODES:
                    # Skipped, but in the file: only confirmed
                    self.assertEqual(after[osm_id], {**row, "verified_on": after[osm_id]["verified_on"]})
                    self.assertGreater(after[osm_id]["verified_on"], row["verified_on"])
                elif osm_id in (10, 21, GOODS):
                    self.assertEqual(after[osm_id], row)
                else:
                    self.assertGreater(after[osm_id]["modified_on"], row["modified_on"])
                    self.assertGreater(after[osm_id]["verified_on"], row["verified_on"])
        for osm_id, row in stamps(Way, "osm_id").items():
            self.assertEqual(row["modified_on"], ways_before[osm_id]["modified_on"])
            self.assertGreater(row["verified_on"], ways_before[osm_id]["verified_on"])

    def test_unchanged_reimport_keeps_all_rows(self):
        run_import(WAYS)
        before = stored_rows(), lifts(), pistes()

        run_import(WAYS)

        self.assertEqual((stored_rows(), lifts(), pistes()), before)
        self.assert_timestamps_set()

    def test_the_oldest_of_several_bottom_stations_is_used(self):
        nodes = {i: (7 + i / 1000, 46.0, BOTTOM) for i in (1, 2, 3)}
        run_import({}, nodes)
        for osm_id in (3, 1, 2):
            Station.objects.create(node=Node.objects.get(osm_id=osm_id))

        run_import({LIFT: ([1, 2, 3], {"aerialway": "chair_lift"})}, nodes)

        self.assertEqual(lifts()[LIFT]["bottom_station"], 3)
        self.assertIsNone(lifts()[LIFT]["top_station"])

    def test_a_way_that_cannot_be_written_is_logged_and_skipped(self):
        bad_piste, bad_lift, bad_station = 110, 210, 211
        nodes = {**NODES, 30: (7.03, 46.03, {**BOTTOM, "name": "S" * 256})}
        bad = {
            bad_piste: ([1, 2], {"piste:type": "downhill", "piste:difficulty": "D" * 256}),
            bad_lift: ([10, 12], {"aerialway": "A" * 256}),
            bad_station: ([30, 12], {"aerialway": "t-bar"}),
        }

        with self.assertLogs("osm.osm_parser", "ERROR") as logs:
            run_import(bad | WAYS, nodes)

        self.assertEqual(len(logs.output), len(bad))
        for osm_id, message in zip(bad, logs.output):
            self.assertIn(f"way {osm_id} ", message)
        self.assertEqual(lifts(), self.expected_lifts())
        self.assertEqual(pistes(), self.expected_pistes())
        self.assertEqual(Way.objects.count(), len(bad | WAYS))  # the ways themselves are stored
        self.assertFalse(Station.objects.filter(node__osm_id=30).exists())


class QueryCountTests(TestCase):
    """``count`` ways per kind, each with its own nodes, so nothing is shared."""

    def ways(self, count, tags, node_tags=None):
        nodes, ways = {}, {}
        for index in range(count):
            refs = [1000 + 3 * index + offset for offset in range(3)]
            for ref in refs:
                nodes[ref] = (7 + ref / 10000, 46.0, {})
            if node_tags:
                nodes[refs[0]] = (*nodes[refs[0]][:2], node_tags)
            ways[100 + index] = (refs, tags)
        return ways, nodes

    def count_queries(self, ways, nodes):
        """The queries of process_ways for a first import and for a re-import, which updates every row."""
        Way.objects.all().delete()
        Node.objects.all().delete()
        run_import({}, nodes)
        counts = []
        for _ in range(2):
            handler = OSMHandler((False, True, False, False))
            handler.ways = [{"osm_id": i, "nodes": refs, "tags": tags} for i, (refs, tags) in ways.items()]
            with CaptureQueriesContext(connection) as queries:
                process_ways(handler)
            counts.append(len(queries))
        return counts

    def test_pistes(self):
        few, many = (self.count_queries(*self.ways(count, {"piste:type": "downhill"})) for count in (4, 40))

        self.assertEqual(many, few)
        self.assertEqual(Piste.objects.filter(geom__isnull=False, length__gt=0).count(), 40)

    def test_lifts_with_station_nodes(self):
        few, many = (self.count_queries(*self.ways(count, {"aerialway": "gondola"}, BOTTOM)) for count in (4, 40))

        self.assertEqual(many, few)
        self.assertEqual(Aerialway.objects.filter(bottom_station__isnull=False).count(), 40)

    def test_a_lift_without_station_nodes_adds_a_constant(self):
        four, five, forty = (self.count_queries(*self.ways(count, {"aerialway": "gondola"})) for count in (4, 5, 40))

        for run in range(2):
            self.assertEqual(forty[run] - four[run], 36 * (five[run] - four[run]))

    def test_mark_outdated_pistes_reads_the_nodes_of_all_pistes_at_once(self):
        run_import(*self.ways(40, {"piste:type": "downhill"}))
        WayNode.objects.filter(way__osm_id__in=[100, 120], sequence=1).delete()

        with CaptureQueriesContext(connection) as queries:
            marked = mark_outdated_pistes(Piste.objects.all())

        self.assertEqual(marked, 2)
        self.assertEqual(len([q for q in queries if 'FROM "osm_waynode"' in q["sql"]]), 1)
        self.assertEqual(
            set(Piste.objects.filter(geom_updated_on=None).values_list("way__osm_id", flat=True)), {100, 120}
        )


class SoftTimeLimitTests(TestCase):
    """The per-item error handling must not swallow the soft time limit of the import task."""

    def test_raised_while_writing_a_batch_and_while_retrying_way_by_way(self):
        ways = {PISTE: WAYS[PISTE]}
        for effects in ([SoftTimeLimitExceeded()], [ValueError(), SoftTimeLimitExceeded()]):
            with self.subTest(effects=effects):
                with mock.patch.object(osm_parser, "_write_pistes", side_effect=effects) as write:
                    with self.assertRaises(SoftTimeLimitExceeded):
                        run_import(ways)
                self.assertEqual(write.call_count, len(effects))

    def test_raised_in_every_pass(self):
        targets = {
            "nodes": (osm_parser.json, "dumps"),
            "ways": (Way.objects, "bulk_create"),
            "relations": (osm_parser.SkiArea.objects, "update_or_create"),
            "areas": (osm_parser.SkiAreaBoundary.objects, "update_or_create"),
        }
        for index, (kind, target) in enumerate(targets.items()):
            with self.subTest(kind=kind), mock.patch.object(*target, side_effect=SoftTimeLimitExceeded):
                with self.assertRaises(SoftTimeLimitExceeded):
                    osm_parser.parse_osm_file(FIXTURE, tuple(position == index for position in range(4)))

    def test_deadline_is_checked_before_and_after_the_orphan_nodes_are_deleted(self):
        events = []

        def progress(kind, count):
            events.append(kind)
            if "orphans" in events:
                raise SoftTimeLimitExceeded

        with mock.patch.object(osm_parser, "delete_orphan_nodes_batch", lambda: events.append("orphans")):
            with self.assertRaises(SoftTimeLimitExceeded):
                osm_parser.parse_osm_file(FIXTURE, ALL, progress=progress)

        self.assertEqual(events[-3:], ["ways", "orphans", "ways"])


class TagParserTests(SimpleTestCase):
    def test_soft_time_limit_is_not_a_parse_error(self):
        value = mock.MagicMock()
        value.strip.side_effect = value.replace.side_effect = value.__int__.side_effect = SoftTimeLimitExceeded
        for parse in (osm_parser.duration_to_minutes, osm_parser.ele_to_float, osm_parser.str_to_int):
            with self.subTest(parse=parse.__name__), self.assertRaises(SoftTimeLimitExceeded):
                parse(value)


class NodeRowsTests(TestCase):
    def process(self, nodes):
        handler = OSMHandler((True, False, False, False))
        handler.nodes = [{"osm_id": i, "geom": f"POINT({x} {y})", "tags": tags} for i, (x, y, tags) in nodes.items()]
        process_nodes(handler)

    def rows(self):
        return {row.pop("osm_id"): row for row in Node.objects.values()}

    def test_same_rows_as_the_orm_stores(self):
        nodes = {
            1: (-122.9574281, -45.1234567, {}),
            2: (0.1 + 0.2, 1e-07, {"name": "Größe 雪 🎿", "quote": "a\"b\\c'd%s{}"}),
            3: (179.9999999, -89.9999999, {"nested": {"list": [1, None, True, "x"]}, "empty": ""}),
            2**40: (7, 46, {"ele": "1200"}),
        }
        self.process(nodes)
        actual = {i: (row["geom"].srid, row["geom"].wkb.hex(), row["tags"]) for i, row in self.rows().items()}

        Node.objects.all().delete()
        Node.objects.bulk_create(Node(osm_id=i, geom=f"POINT({x} {y})", tags=tags) for i, (x, y, tags) in nodes.items())
        expected = {i: (row["geom"].srid, row["geom"].wkb.hex(), row["tags"]) for i, row in self.rows().items()}

        self.assertEqual(actual, expected)

    def test_new_rows_share_one_timestamp(self):
        self.process({1: (7, 46, {}), 2: (8, 46, {})})

        stamps = {row[name] for row in self.rows().values() for name in ("created_on", "modified_on", "verified_on")}
        self.assertEqual(len(stamps), 1)
        self.assertIsNotNone(stamps.pop())

    def test_only_changed_rows_are_written(self):
        nodes = {1: (7.1, 46, {"a": "1", "b": "2"}), 2: (7.2, 46, {}), 3: (7.3, 46, {"a": "1"}), 4: (7.4, 46, {})}
        self.process(nodes)
        before = self.rows()

        # The key order of tags is not a change; a move of 1e-7 degrees is
        self.process({**nodes, 1: (7.1, 46, {"b": "2", "a": "1"}), 2: (7.2000001, 46, {}), 3: (7.3, 46, {"a": "2"})})

        after = self.rows()
        self.assertEqual((after[1], after[4]), (before[1], before[4]))
        self.assertEqual(after[2]["geom"].coords, (7.2000001, 46))
        self.assertEqual(after[3]["tags"], {"a": "2"})
        for osm_id in (2, 3):
            self.assertEqual(after[osm_id]["id"], before[osm_id]["id"])
            self.assertEqual(after[osm_id]["created_on"], before[osm_id]["created_on"])
            self.assertGreater(after[osm_id]["modified_on"], before[osm_id]["modified_on"])
            self.assertEqual(after[osm_id]["verified_on"], after[osm_id]["modified_on"])

    def test_query_count_does_not_depend_on_the_number_of_nodes(self):
        counts = []
        for count in (2, 20):
            with CaptureQueriesContext(connection) as queries:
                self.process({i: (7, 46, {}) for i in range(count)})
            counts.append(len(queries))
            self.assertEqual(len([q for q in queries if "INSERT" in q["sql"]]), 1)

        self.assertEqual(counts[0], counts[1])

    def test_a_bad_row_fails_only_its_own_batch(self):
        nodes = {i: (7, 46, {}) for i in range(2500)}
        nodes[1500] = ("east", 46, {})

        with self.assertLogs("osm.osm_parser", "ERROR") as logs:
            self.process(nodes)

        self.assertEqual(len(logs.output), 1)
        self.assertIn("chunk 1 of nodes", logs.output[0])
        self.assertEqual(set(self.rows()), {*range(1000), *range(2000, 2500)})
