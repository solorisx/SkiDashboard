import warnings
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon, Point
from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from activities.models import ActivityPisteSegment
from activities.tests.test_dashboard import make_activity
from osm import tasks
from osm.models import Node, Piste, PisteSegment, SkiArea, Way, WayNode
from osm.osm_parser import parse_osm_file
from osm.osm_segments import update_piste_segments

SAMPLE = str(Path(__file__).parent / "testdata" / "pistes_small.osm")
OLD_LINE = ((7.0, 46.0), (7.001, 46.0))
NEW_LINE = ((7.0, 46.0), (7.001, 46.0), (7.002, 46.0))


def make_piste(osm_id, outdated=True, piste_type="downhill"):
    """A piste over NEW_LINE; an outdated one still stores OLD_LINE."""
    way = Way.objects.create(osm_id=osm_id)
    for sequence, point in enumerate(NEW_LINE):
        node = Node.objects.create(osm_id=osm_id * 10 + sequence, geom=Point(*point, srid=4326))
        WayNode.objects.create(way=way, node=node, sequence=sequence)
    return Piste.objects.create(
        way=way,
        piste_type=piste_type,
        geom=LineString(OLD_LINE if outdated else NEW_LINE, srid=4326),
        geom_updated_on=timezone.now() + timedelta(days=-1 if outdated else 1),
    )


def give_segment(piste):
    segment = PisteSegment.objects.create(geom=LineString(OLD_LINE, srid=4326))
    piste.segments.add(segment)
    return segment


def run_time_warnings(function):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        function()
    return [str(warning.message) for warning in caught if issubclass(warning.category, RuntimeWarning)]


class RunForAllPistes(TestCase):
    def test_builds_no_segments_but_refreshes_the_line(self):
        outdated = make_piste(1)
        current = make_piste(2, outdated=False)

        tasks.update_piste_segments_task()

        self.assertEqual(PisteSegment.objects.count(), 0)
        outdated.refresh_from_db()
        self.assertEqual(outdated.geom.coords, NEW_LINE)
        self.assertFalse(outdated.is_geom_outdated())
        self.assertEqual(Piste.objects.get(pk=current.pk).geom_updated_on, current.geom_updated_on)

    @patch("activities.tasks.recompute_activity_segments_task")
    def test_rebuilds_existing_segments_and_queues_their_activities(self, recompute):
        piste = make_piste(1)
        old = give_segment(piste)
        activity = make_activity(User.objects.create_user("u"), timezone.now(), 1)
        ActivityPisteSegment.objects.create(activity=activity, piste_segment=old)

        tasks.update_piste_segments_task()

        piste.refresh_from_db()
        self.assertEqual(piste.geom.coords, NEW_LINE)
        self.assertEqual(piste.segments.count(), 2)
        recompute.delay.assert_called_once_with([activity.pk])

    def test_reads_only_downhill_pistes(self):
        downhill = make_piste(1)
        make_piste(2, piste_type="nordic")

        with patch("osm.osm_segments._update_one_piste", return_value=set()) as one:
            update_piste_segments()

        self.assertEqual([call.args[0].pk for call in one.call_args_list], [downhill.pk])

    def test_a_second_run_changes_nothing(self):
        give_segment(make_piste(1))
        make_piste(2)
        tasks.update_piste_segments_task()

        def state():
            return (
                list(Piste.objects.order_by("pk").values_list("geom", "geom_updated_on", "modified_on")),
                list(PisteSegment.objects.order_by("pk").values_list("pk", "modified_on", "piste")),
            )

        before = state()
        tasks.update_piste_segments_task()
        self.assertEqual(state(), before)

    def test_refreshing_a_line_warns_about_no_naive_time(self):
        make_piste(1)
        self.assertEqual(run_time_warnings(tasks.update_piste_segments_task), [])

    def test_a_first_line_warns_about_no_naive_time(self):
        self.assertEqual(run_time_warnings(lambda: parse_osm_file(SAMPLE, [True, True, True, True])), [])
        self.assertTrue(Piste.objects.filter(geom__isnull=False, geom_updated_on__isnull=False).exists())

    def test_an_import_and_its_follow_up_build_no_segments(self):
        parse_osm_file(SAMPLE, [True, True, True, True])
        self.assertTrue(Piste.objects.filter(piste_type="downhill").exists())

        with patch.object(tasks.update_piste_segments_task, "delay", tasks.update_piste_segments_task):
            tasks.osm_import_followups_task()

        self.assertEqual(PisteSegment.objects.count(), 0)


class RunsThatBuild(TestCase):
    def assert_built(self, piste):
        self.assertEqual(piste.segments.count(), len(NEW_LINE) - 1)

    def test_the_task_for_one_piste(self):
        piste = make_piste(1)
        tasks.update_piste_segments_task(1)
        self.assert_built(piste)

    def test_update_segments_command(self):
        piste = make_piste(1)
        call_command("update_segments")
        self.assert_built(piste)

    def test_update_segment_command(self):
        piste = make_piste(1)
        geom = MultiPolygon(LineString(NEW_LINE, srid=4326).buffer(0.01), srid=4326)
        area = SkiArea.objects.create(osm_id=5, name="Area", geom=geom)
        call_command("update_segment", area.osm_id)
        self.assert_built(piste)


def pistes_read(**kwargs):
    """The ids of the pistes a run looks at one by one."""
    with patch("osm.osm_segments._update_one_piste", return_value=set()) as one:
        update_piste_segments(**kwargs)
    return {call.args[0].pk for call in one.call_args_list}


class OnlyOutdatedPistesAreRead(TestCase):
    """A run that builds nothing selects in the database what Piste.is_geom_outdated() would call outdated."""

    STAMP = datetime(2026, 1, 10, tzinfo=dt_timezone.utc)
    BEFORE = STAMP - timedelta(days=1)
    AFTER = STAMP + timedelta(days=1)

    def piste(self, stamp=STAMP, node_times=(BEFORE, BEFORE, BEFORE), way_time=BEFORE):
        way = Way.objects.create(osm_id=self.next_id())
        for sequence, modified_on in enumerate(node_times):
            node = Node.objects.create(osm_id=self.next_id(), geom=Point(7.0 + sequence, 46.0, srid=4326))
            WayNode.objects.create(way=way, node=node, sequence=sequence)
            Node.objects.filter(pk=node.pk).update(modified_on=modified_on)  # update() sets no auto_now
        Way.objects.filter(pk=way.pk).update(modified_on=way_time)
        return Piste.objects.create(way=way, piste_type="downhill", geom_updated_on=stamp)

    def next_id(self):
        self.last_id = getattr(self, "last_id", 0) + 1
        return self.last_id

    def test_the_query_and_the_method_agree(self):
        after_first = (self.AFTER, self.BEFORE, self.BEFORE)
        cases = {
            "never updated": (self.piste(stamp=None), True),
            "updated after every node": (self.piste(), False),
            "updated before every node": (self.piste(node_times=(self.AFTER,) * 3), True),
            "one node changed since": (self.piste(node_times=after_first), True),
            "a node changed at the moment of the update": (self.piste(node_times=(self.STAMP,) * 3), False),
            # Only nodes count: mark_outdated_pistes() is what finds a way that lost or gained a node
            "only the way changed since": (self.piste(way_time=self.AFTER), False),
            "no way nodes": (self.piste(node_times=()), False),
            "no way nodes, never updated": (self.piste(stamp=None, node_times=()), False),
            "a single node, never updated": (self.piste(stamp=None, node_times=(self.BEFORE,)), True),
        }

        read = pistes_read(build_missing=False)

        for name, (piste, outdated) in cases.items():
            with self.subTest(name):
                self.assertIs(Piste.objects.get(pk=piste.pk).is_geom_outdated(), outdated)
                self.assertIs(piste.pk in read, outdated)

    def test_one_piste_is_selected_the_same_way(self):
        current, outdated = self.piste(), self.piste(stamp=None)
        self.assertEqual(pistes_read(osm_id=current.way.osm_id, build_missing=False), set())
        self.assertEqual(pistes_read(osm_id=outdated.way.osm_id, build_missing=False), {outdated.pk})
        Piste.objects.filter(pk=outdated.pk).update(piste_type="nordic")
        self.assertEqual(pistes_read(osm_id=outdated.way.osm_id, build_missing=False), set())

    def test_a_forced_or_building_run_reads_the_current_ones_too(self):
        current = self.piste()
        self.assertEqual(pistes_read(build_missing=False, force=True), {current.pk})
        self.assertEqual(pistes_read(), {current.pk})

    def test_queries_do_not_grow_with_current_pistes(self):
        def queries():
            with CaptureQueriesContext(connection) as captured:
                update_piste_segments(build_missing=False)
            return len(captured)

        give_segment(self.piste())
        few = queries()
        for _ in range(5):
            give_segment(self.piste())
            self.piste()

        self.assertEqual(queries(), few)


class RefreshPisteGeometryBuilding(TestCase):
    def test_for_all_pistes_builds_no_segments(self):
        piste = make_piste(1)
        call_command("refresh_piste_geometry", stdout=StringIO())
        piste.refresh_from_db()
        self.assertEqual(piste.geom.coords, NEW_LINE)
        self.assertEqual(PisteSegment.objects.count(), 0)

    def test_for_one_piste_builds_its_segments(self):
        piste = make_piste(1)
        call_command("refresh_piste_geometry", "--osm-id", "1", stdout=StringIO())
        self.assertEqual(piste.segments.count(), len(NEW_LINE) - 1)
