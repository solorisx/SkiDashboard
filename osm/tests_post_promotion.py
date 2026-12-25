"""The data migrations that replace the manual steps after a promotion: lengths (0022) and drifted pistes (0023)."""

from datetime import datetime, timezone as dt_timezone
from importlib import import_module
from io import StringIO
from unittest.mock import patch

from django.apps import apps
from django.contrib.gis.geos import LineString, Point
from django.db import transaction
from django.test import SimpleTestCase, TestCase

from activities.utils import completeness_cache
from osm.geodesy import line_length_m
from osm.models import Node, Piste, PisteSegment, Way, WayNode
from osm.osm_segments import mark_outdated_pistes

lengths = import_module("osm.migrations.0022_piste_length_geodesic")
drift = import_module("osm.migrations.0023_mark_drifted_pistes")

LINE = ((7.0, 46.0), (7.0, 46.009), (7.013, 46.009))
RING = ((7.0, 46.0), (7.001, 46.0), (7.001, 46.001), (7.0, 46.0))
MARKED_ON = datetime(2026, 1, 1, tzinfo=dt_timezone.utc)


def make_piste(osm_id, coords, geom=True, **kwargs):
    """A piste on a way with one node per coordinate; repeating a coordinate reuses its node."""
    way = Way.objects.create(osm_id=osm_id)
    nodes = {}
    for sequence, coord in enumerate(coords):
        if coord not in nodes:
            nodes[coord] = Node.objects.create(osm_id=osm_id * 100 + sequence, geom=Point(*coord, srid=4326))
        WayNode.objects.create(way=way, node=nodes[coord], sequence=sequence)
    kwargs.setdefault("piste_type", "downhill")
    return Piste.objects.create(way=way, geom=LineString(*coords, srid=4326) if geom else None, **kwargs)


def old_length(geom):
    """What the previous code stored."""
    return geom.transform(3857, clone=True).length


def run(migration):
    with patch("sys.stdout", new_callable=StringIO) as stdout:
        migration.forward(apps, None)
    return stdout.getvalue()


class PisteLengthMigrationTests(TestCase):
    def setUp(self):
        self.line = make_piste(1, LINE)
        self.two_nodes = make_piste(2, LINE[:2])
        self.ring = make_piste(3, RING)
        self.no_geom = make_piste(4, LINE, geom=False)
        self.segment = PisteSegment.objects.create(geom=LineString(*LINE, srid=4326))
        self.bare_segment = PisteSegment.objects.create()
        self.unset_segment = PisteSegment.objects.create(geom=LineString(*LINE[:2], srid=4326))
        for piste in (self.line, self.two_nodes, self.ring):
            Piste.objects.filter(pk=piste.pk).update(length=old_length(piste.geom))
        Piste.objects.filter(pk=self.no_geom.pk).update(length=12.0)
        PisteSegment.objects.filter(pk=self.segment.pk).update(length=old_length(self.segment.geom))
        PisteSegment.objects.filter(pk=self.bare_segment.pk).update(length=42.0)
        PisteSegment.objects.filter(pk=self.unset_segment.pk).update(length=None)

    def length_of(self, obj):
        return type(obj).objects.get(pk=obj.pk).length

    def test_lengths_are_geodesic(self):
        run(lengths)
        for obj in (self.line, self.two_nodes, self.segment, self.unset_segment):
            self.assertAlmostEqual(self.length_of(obj), line_length_m(obj.geom), delta=0.001)

    def test_areas_and_pistes_without_geometry_have_no_length(self):
        run(lengths)
        self.assertIsNone(self.length_of(self.ring))
        self.assertIsNone(self.length_of(self.no_geom))

    def test_segment_without_geometry_keeps_its_value(self):
        run(lengths)
        self.assertEqual(self.length_of(self.bare_segment), 42.0)

    def test_second_run_changes_nothing(self):
        before = list(Piste.objects.order_by("pk").values_list("modified_on", flat=True))
        self.assertIn("Updated 4 pistes and 2 segments", run(lengths))
        self.assertIn("Updated 0 pistes and 0 segments", run(lengths))
        self.assertEqual(list(Piste.objects.order_by("pk").values_list("modified_on", flat=True)), before)


class DriftedPisteMigrationTests(TestCase):
    def setUp(self):
        self.identical = make_piste(1, LINE, geom_updated_on=MARKED_ON)
        self.noise = make_piste(2, LINE, geom_updated_on=MARKED_ON)
        self.moved = make_piste(3, LINE, geom_updated_on=MARKED_ON)
        self.added = make_piste(4, LINE, geom_updated_on=MARKED_ON)
        self.removed = make_piste(5, LINE, geom_updated_on=MARKED_ON)
        self.reversed = make_piste(6, LINE, geom_updated_on=MARKED_ON)
        self.no_geom = make_piste(7, LINE, geom=False, geom_updated_on=MARKED_ON)
        self.one_node = make_piste(8, LINE, geom_updated_on=MARKED_ON)
        self.nordic = make_piste(9, LINE, geom_updated_on=MARKED_ON, piste_type="nordic")

        self.set_geom(self.noise, [(x + 1e-9, y) for x, y in LINE])
        self.move_node(self.moved)
        self.move_node(self.nordic)
        node = Node.objects.create(osm_id=999, geom=Point(7.02, 46.01, srid=4326))
        WayNode.objects.create(way=self.added.way, node=node, sequence=10)
        WayNode.objects.filter(way=self.removed.way, sequence=1).delete()
        self.set_geom(self.reversed, LINE[::-1])
        WayNode.objects.filter(way=self.one_node.way, sequence__gt=0).delete()

        self.expected = {p.pk for p in (self.moved, self.added, self.removed, self.reversed, self.no_geom)}

    def set_geom(self, piste, coords):
        Piste.objects.filter(pk=piste.pk).update(geom=LineString(*coords, srid=4326))

    def move_node(self, piste):
        Node.objects.filter(waynode__way=piste.way, waynode__sequence=1).update(geom=Point(7.001, 46.008, srid=4326))

    def marked(self):
        return set(Piste.objects.filter(geom_updated_on__isnull=True).values_list("pk", flat=True))

    def run_drift(self):
        with patch("celery.current_app.send_task") as send_task:
            with self.captureOnCommitCallbacks(execute=True):
                run(drift)
                send_task.assert_not_called()  # only after commit
        return send_task

    def test_marks_drifted_downhill_pistes(self):
        send_task = self.run_drift()
        self.assertEqual(self.marked(), self.expected)
        send_task.assert_called_once_with("osm.tasks.update_piste_segments_task", countdown=600)

    def test_marks_what_mark_outdated_pistes_marks(self):
        with transaction.atomic():
            mark_outdated_pistes(Piste.objects.all())
            by_command = self.marked()
            transaction.set_rollback(True)
        self.run_drift()
        self.assertEqual(self.marked(), by_command)

    def test_unreachable_broker_does_not_fail_the_migration(self):
        with patch("celery.current_app.send_task", side_effect=OSError("broker down")):
            with self.assertLogs("core", "WARNING") as logs:
                with self.captureOnCommitCallbacks(execute=True):
                    run(drift)
        self.assertEqual(self.marked(), self.expected)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("piste segment rebuild not queued", logs.output[0])
        self.assertNotIn("broker down", logs.output[0])

    def test_queues_nothing_when_nothing_is_marked(self):
        Piste.objects.filter(pk__in=self.expected).delete()
        self.run_drift().assert_not_called()
        self.assertEqual(self.marked(), set())


class CompletenessFormatTests(SimpleTestCase):
    def test_format_orphans_results_cached_with_old_lengths(self):
        self.assertGreaterEqual(completeness_cache.FORMAT, 5)
