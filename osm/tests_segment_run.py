import warnings
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon, Point
from django.core.management import call_command
from django.test import TestCase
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
