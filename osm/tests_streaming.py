import contextlib
import gzip
import os
import tempfile
from pathlib import Path
from unittest import mock

import requests
from django.test import SimpleTestCase, TestCase

from osm import osm_downloader, osm_parser, piste_relations
from osm.models import Aerialway, Node, Piste, SkiArea, SkiAreaBoundary, Station, Way, WayNode

FIXTURE = str(Path(__file__).parent / "testdata" / "pistes_small.osm")
ALL = (True, True, True, True)
COUNTS = {"nodes": 10, "ways": 3, "relations": 1, "areas": 1}
PASSES = ["nodes", "ways", "relations", "areas"]


def stored_rows():
    """Everything the import writes, by OSM id rather than primary key."""
    return {
        "nodes": sorted((n.osm_id, n.geom.coords, n.tags) for n in Node.objects.all()),
        "ways": sorted((w.osm_id, w.tags) for w in Way.objects.all()),
        "way_nodes": sorted(WayNode.objects.values_list("way__osm_id", "sequence", "node__osm_id")),
        "pistes": list(
            Piste.objects.order_by("way__osm_id").values_list("way__osm_id", "name", "piste_type", "piste_difficulty")
        ),
        "piste_lines": [p.geom.coords for p in Piste.objects.order_by("way__osm_id")],
        "lifts": list(
            Aerialway.objects.order_by("way__osm_id").values_list(
                "way__osm_id", "name", "aerialway", "bottom_station__node__osm_id", "top_station__node__osm_id"
            )
        ),
        "stations": sorted(Station.objects.values_list("node__osm_id", "name", "altitude", "station")),
        "areas": sorted((a.osm_id, a.name, a.tags, a.geom.wkt if a.geom else None) for a in SkiArea.objects.all()),
        "area_ways": sorted(SkiArea.ways.through.objects.values_list("skiarea__osm_id", "way__osm_id")),
        "boundaries": sorted((b.way.osm_id, b.name, b.geom.wkt) for b in SkiAreaBoundary.objects.all()),
    }


class StreamingImportTests(TestCase):
    def run_import(self, batch_size, scope=ALL):
        """Import the fixture, recording the process_* calls and the arguments of each pass."""
        events, applied = [], []

        def spy(kind):
            real = getattr(osm_parser, f"process_{kind}")

            def wrapper(handler):
                items = getattr(handler, kind)
                events.append((kind, len(items)))
                if kind == "ways":
                    self.assertFalse(any("geom" in way for way in items))
                real(handler)

            return mock.patch.object(osm_parser, f"process_{kind}", wrapper)

        real_delete = osm_parser.delete_orphan_nodes_batch
        real_apply = osm_parser.OSMHandler.apply_file

        def delete():
            events.append(("orphans", 0))
            real_delete()

        def apply(handler, filename, **kwargs):
            applied.append(kwargs)
            real_apply(handler, filename, **kwargs)

        with (
            mock.patch.object(osm_parser, "OSM_IMPORT_BATCH", batch_size),
            mock.patch.object(osm_parser, "delete_orphan_nodes_batch", delete),
            mock.patch.object(osm_parser.OSMHandler, "apply_file", apply),
            spy("nodes"),
            spy("ways"),
            spy("relations"),
            spy("areas"),
        ):
            counts = osm_parser.parse_osm_file(FIXTURE, scope)
        return counts, events, applied

    def test_small_batches_store_the_same_rows(self):
        self.run_import(1000)
        expected = stored_rows()
        for model in (SkiAreaBoundary, SkiArea, Way, Node):
            model.objects.all().delete()

        counts, events, _ = self.run_import(2)

        self.assertEqual(stored_rows(), expected)
        self.assertEqual(counts, COUNTS)
        self.assertLessEqual(max(size for _, size in events), 2)
        # One pass per scope, in order, with the orphans deleted once after the last way batch
        kinds = [kind for kind, _ in events]
        self.assertEqual(kinds, sorted(kinds, key=(PASSES[:2] + ["orphans"] + PASSES[2:]).index))
        self.assertEqual(kinds.count("orphans"), 1)
        # 10 nodes are five full batches: the last flush still calls, with nothing left
        self.assertEqual([size for kind, size in events if kind == "nodes"], [2, 2, 2, 2, 2, 0])

    def test_rows_of_the_fixture(self):
        self.run_import(2)

        rows = stored_rows()
        self.assertNotIn(10, [node[0] for node in rows["nodes"]])  # orphan
        self.assertEqual(rows["lifts"], [(200, "Sun chair", "chair_lift", 4, 5)])
        self.assertEqual(rows["area_ways"], [(500, 100), (500, 200)])
        self.assertEqual([boundary[:2] for boundary in rows["boundaries"]], [(300, "Testberg")])

    def test_only_the_areas_pass_uses_a_location_index_which_is_removed(self):
        _, _, applied = self.run_import(1000)

        self.assertEqual(len(applied), 4)
        for kwargs in applied[:3]:
            self.assertFalse(kwargs.get("locations"))
            self.assertNotIn("idx", kwargs)
        self.assertTrue(applied[3]["locations"])
        index_type, path = applied[3]["idx"].split(",", 1)
        self.assertEqual(index_type, "sparse_file_array")
        self.assertFalse(os.path.exists(os.path.dirname(path)))

    def test_relation_labels_are_read_once_and_only_with_ways(self):
        for scope, reads in ((ALL, 1), ((True, False, True, True), 0)):
            with mock.patch.object(piste_relations.RelationLabelHandler, "apply_file") as read:
                self.run_import(1000, scope)
            self.assertEqual(read.call_count, reads)

    def test_disabled_scopes_are_not_read(self):
        counts, events, applied = self.run_import(1000, (True, False, False, False))

        self.assertEqual(counts, {"nodes": 10, "ways": 0, "relations": 0, "areas": 0})
        self.assertEqual(events, [("nodes", 10)])
        self.assertEqual(len(applied), 1)

    def test_logs_duration_and_peak_rss_after_each_pass(self):
        with self.assertLogs("osm.osm_parser", "INFO") as logs:
            osm_parser.parse_osm_file(FIXTURE, ALL)

        passes = [line for line in logs.output if "peak RSS" in line]
        self.assertEqual(len(passes), 4)


class DownloadTests(SimpleTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        chdir = contextlib.chdir(directory.name)
        chdir.__enter__()
        self.addCleanup(chdir.__exit__, None, None, None)
        Path("planet_pistes-osmium.osm").write_bytes(b"old data")
        Path("planet_pistes-state.txt").write_text("1")

    def load(self, status_code=200, chunks=()):
        state = mock.Mock(status_code=200, text="2")
        download = mock.Mock(status_code=status_code)
        download.iter_content.return_value = chunks
        with mock.patch("requests.get", side_effect=[state, download]):
            result = osm_downloader.load_osm()
        return result, download

    def assert_files(self, data, state):
        self.assertEqual(sorted(os.listdir()), ["planet_pistes-osmium.osm", "planet_pistes-state.txt"])
        self.assertEqual(Path("planet_pistes-osmium.osm").read_bytes(), data)
        self.assertEqual(Path("planet_pistes-state.txt").read_text(), state)

    def test_success_streams_in_chunks(self):
        compressed = gzip.compress(b"<osm/>")

        result, download = self.load(chunks=[compressed[:5], compressed[5:]])

        self.assertTrue(result)
        download.iter_content.assert_called_once_with(1024 * 1024)
        self.assert_files(b"<osm/>", "2")

    def test_error_status_keeps_the_old_files(self):
        with self.assertRaises(osm_downloader.OSMDownloadError):
            self.load(status_code=503)

        self.assert_files(b"old data", "1")

    def test_failure_part_way_keeps_the_old_files(self):
        def chunks():
            yield gzip.compress(b"<osm/>")[:5]
            raise requests.exceptions.ChunkedEncodingError("connection lost")

        with self.assertRaises(requests.exceptions.ChunkedEncodingError):
            self.load(chunks=chunks())

        self.assert_files(b"old data", "1")

    def test_truncated_archive_keeps_the_old_files(self):
        with self.assertRaises(EOFError):
            self.load(chunks=[gzip.compress(b"<osm/>" * 100)[:-10]])

        self.assert_files(b"old data", "1")
