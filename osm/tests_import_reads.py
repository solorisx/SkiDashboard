"""What the OSM import and its follow-ups read of the nodes: their table is by far the largest one."""

from types import SimpleNamespace
from unittest import mock

from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from osm.models import Node, Piste, Station, Way, WayNode
from osm.osm_parser import delete_orphan_nodes_batch
from osm.osm_segments import update_piste_segments
from osm.tests_import_speed import BOTTOM, run_import
from osm.tests_streaming import stored_rows
from osm.views import _estimated_rows

NODES = {ref: (7 + ref / 10000, 46.0, {}) for ref in range(1, 7)} | {7: (7.01, 46.01, BOTTOM), 8: (7.02, 46.02, BOTTOM)}
WAYS = {
    100: ([1, 2, 3], {"piste:type": "downhill"}),
    101: ([4, 5, 6], {"piste:type": "downhill"}),
    200: ([7, 8], {"aerialway": "gondola"}),
}
CHANGED = {**WAYS, 101: ([6, 4], {"piste:type": "downhill"})}


def execute(sql):
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return cursor.fetchone() if cursor.description else None


def full_reads_of_nodes():
    """How often this transaction has read the whole table of nodes."""
    return execute("SELECT seq_scan FROM pg_stat_xact_user_tables WHERE relname = 'osm_node'")[0]


def way_node_ids():
    return set(WayNode.objects.values_list("id", flat=True))


class WaysStepTests(TestCase):
    def setUp(self):
        # Enough nodes that Postgres looks a few of them up in an index
        execute(
            "INSERT INTO osm_node (osm_id, geom, tags, created_on, modified_on) "
            "SELECT 1000000 + i, ST_SetSRID(ST_MakePoint(8, 47), 4326), '{}', now(), now() "
            "FROM generate_series(1, 20000) AS i"
        )
        run_import({}, NODES)
        execute("ANALYZE osm_node")
        # A join can then only be made by reading the table as a whole, as Postgres chooses to on the full tables
        execute("SET LOCAL enable_nestloop = off")
        execute("SET LOCAL enable_mergejoin = off")

    def test_a_join_with_the_nodes_would_be_counted(self):
        run_import(WAYS, NODES)
        before = full_reads_of_nodes()

        list(WayNode.objects.values_list("node__osm_id", flat=True))

        self.assertGreater(full_reads_of_nodes(), before)

    def test_first_repeated_and_changed_import_never_read_all_nodes(self):
        for name, ways in (("first", WAYS), ("repeated", WAYS), ("changed", CHANGED)):
            with self.subTest(name):
                before = full_reads_of_nodes()
                kept = way_node_ids()

                run_import(ways, {})  # no nodes: only the ways step is measured

                self.assertEqual(full_reads_of_nodes(), before)
                if name == "repeated":
                    self.assertEqual(way_node_ids(), kept)

        self.assertEqual(
            [row for row in stored_rows()["way_nodes"] if row[0] == 101],
            [(101, 0, 6), (101, 1, 4)],
        )

    def test_a_batch_with_many_nodes_looks_them_up_in_parts(self):
        # 4000 of the 20000 nodes in one batch: looked up at once, Postgres reads the whole table
        ways = {
            900 + way: ([1000001 + 100 * way + node for node in range(100)], {"piste:type": "downhill"})
            for way in range(40)
        }
        before = full_reads_of_nodes()

        with mock.patch("osm.osm_segments.NODE_LOOKUP_SIZE", 100):
            run_import(ways, {})

        self.assertEqual(full_reads_of_nodes(), before)
        self.assertEqual(len(stored_rows()["way_nodes"]), 4000)
        self.assertEqual(Piste.objects.filter(geom__isnull=False).count(), 40)

    def test_a_broken_off_import_keeps_the_node_lists(self):
        run_import(WAYS, {})
        kept = way_node_ids()

        with mock.patch.object(WayNode.objects, "bulk_create", side_effect=SoftTimeLimitExceeded):
            with self.assertRaises(SoftTimeLimitExceeded):
                run_import(CHANGED, {})

        self.assertEqual(way_node_ids(), kept)


class OutdatedPistesTests(TestCase):
    def test_their_ids_are_read_without_a_server_side_cursor(self):
        run_import(WAYS, NODES)
        cursors, workers = [], []

        def record(execute, sql, params, many, context):
            if "EXISTS" in sql and 'modified_on" >' in sql:
                cursors.append(getattr(context["cursor"].cursor, "name", None))
                workers.append(parallel_workers())
            return execute(sql, params, many, context)

        with connection.execute_wrapper(record):
            update_piste_segments(build_missing=False)

        self.assertEqual(cursors, [None])
        self.assertEqual(workers, ["0"])


def parallel_workers():
    return execute("SHOW max_parallel_workers_per_gather")[0]


class OrphanNodesTests(TestCase):
    def setUp(self):
        run_import(WAYS, NODES)
        self.used = set(Node.objects.values_list("osm_id", flat=True))
        self.orphans = {osm_id: Node.objects.create(osm_id=osm_id, geom=Point(8, 47)) for osm_id in range(900, 905)}

    def osm_ids(self):
        return set(Node.objects.values_list("osm_id", flat=True))

    def test_the_ids_are_read_once_and_without_parallel_workers(self):
        reads = []

        def record(execute, sql, params, many, context):
            if sql.startswith("SELECT") and '"osm_node"' in sql:
                reads.append(parallel_workers())
            return execute(sql, params, many, context)

        with connection.execute_wrapper(record):
            self.assertEqual(delete_orphan_nodes_batch(batch_size=2), 5)

        self.assertEqual(reads, ["0"])
        self.assertEqual(self.osm_ids(), self.used)

    def test_a_dry_run_counts_and_keeps_them(self):
        self.assertEqual(delete_orphan_nodes_batch(batch_size=2, dry_run=True), 5)
        self.assertEqual(self.osm_ids(), self.used | set(self.orphans))

    def test_a_node_taken_into_use_after_the_read_stays(self):
        way = Way.objects.create(osm_id=999)
        taken = []

        def take_into_use(execute, sql, params, many, context):
            if sql.startswith("DELETE") and not taken:
                taken.append(True)
                WayNode.objects.create(way=way, node=self.orphans[900], sequence=0)
                Station.objects.create(node=self.orphans[901])
            return execute(sql, params, many, context)

        with connection.execute_wrapper(take_into_use):
            self.assertEqual(delete_orphan_nodes_batch(), 3)

        self.assertEqual(self.osm_ids(), self.used | {900, 901})
        self.assertTrue(WayNode.objects.filter(way=way).exists())
        self.assertTrue(Station.objects.filter(node=self.orphans[901]).exists())


class StaffPageNodeCountTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("staff", "staff@example.com", "x", is_staff=True)
        self.client.force_login(user)

    def test_shows_an_estimate_without_counting(self):
        run_import({}, NODES)
        execute("ANALYZE osm_node")

        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("sync_osm"))

        self.assertEqual(response.context["db_stats"]["nodes"], Node.objects.count())
        self.assertContains(response, "Nodes (estimate):")
        self.assertEqual([q["sql"] for q in queries if 'FROM "osm_node"' in q["sql"]], [])

    def test_a_table_never_analyzed_has_no_estimate(self):
        execute("CREATE TABLE never_analyzed (id int)")
        model = SimpleNamespace(_meta=SimpleNamespace(db_table="never_analyzed"))

        self.assertIsNone(_estimated_rows(model))

    def test_says_so_if_there_is_no_estimate_yet(self):
        with mock.patch("osm.views._estimated_rows", return_value=None):
            response = self.client.get(reverse("sync_osm"))

        self.assertContains(response, "not yet known")
