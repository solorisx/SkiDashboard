from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, Point
from django.test import TestCase
from django.utils import timezone

from activities.models import ActivityPisteSegment
from activities.tests.test_dashboard import make_activity
from osm.models import Node, Piste, PisteSegment, Way, WayNode
from osm.osm_segments import update_piste_segments

original_generate_segments = Piste.generate_segments


def make_outdated_piste(osm_id):
    """A downhill piste with stale stored geometry, one linked segment and an old geom_updated_on."""
    way = Way.objects.create(osm_id=osm_id)
    for seq in range(2):
        node = Node.objects.create(osm_id=osm_id * 10 + seq, geom=Point(7.0 + seq * 0.01, 46.0, srid=4326))
        WayNode.objects.create(way=way, node=node, sequence=seq)
    old_geom = LineString((8.0, 47.0), (8.01, 47.0), srid=4326)
    piste = Piste.objects.create(
        way=way,
        piste_type="downhill",
        geom=old_geom,
        geom_updated_on=timezone.now() - timedelta(days=30),
    )
    old_segment = PisteSegment.objects.create(geom=old_geom)
    piste.segments.add(old_segment)
    return piste, old_segment


class PisteSegmentRollbackTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("rider", "rider@example.com", "pw")
        self.pistes = []
        self.activities = {}
        self.old_segments = {}
        for index in (1, 2, 3):
            piste, old_segment = make_outdated_piste(index)
            self.pistes.append(piste)
            self.old_segments[piste.id] = old_segment
            activity = make_activity(self.user, timezone.now() - timedelta(days=index), strava_id=index)
            ActivityPisteSegment.objects.create(activity=activity, piste_segment=old_segment)
            self.activities[piste.id] = activity
        self.failing = self.pistes[1]
        self.failing_before = Piste.objects.get(pk=self.failing.pk)
        self.fail = True

    def _generate_segments(self, piste, regenerate=False):
        if not (self.fail and piste.pk == self.failing.pk):
            return original_generate_segments(piste, regenerate=regenerate)
        piste.segments.clear()
        raise RuntimeError("segment generation failed")

    def _run(self):
        with mock.patch.object(Piste, "generate_segments", autospec=True, side_effect=self._generate_segments):
            return update_piste_segments()

    def test_failing_piste_is_rolled_back_and_others_update(self):
        self.assertTrue(Piste.objects.get(pk=self.failing.pk).is_geom_outdated())

        with self.assertLogs("core", level="ERROR") as logs:
            affected_ids = self._run()

        failed = Piste.objects.get(pk=self.failing.pk)
        self.assertEqual(failed.geom, self.failing_before.geom)
        self.assertEqual(failed.geom_updated_on, self.failing_before.geom_updated_on)
        self.assertEqual(list(failed.segments.all()), [self.old_segments[failed.pk]])

        for piste in (self.pistes[0], self.pistes[2]):
            updated = Piste.objects.get(pk=piste.pk)
            self.assertGreater(updated.geom_updated_on, piste.geom_updated_on)
            self.assertEqual(updated.segments.count(), 1)
            self.assertNotIn(self.old_segments[piste.pk], updated.segments.all())

        self.assertEqual(affected_ids, {self.activities[self.pistes[0].id].id, self.activities[self.pistes[2].id].id})

        error_messages = [r.getMessage() for r in logs.records if r.levelname == "ERROR"]
        self.assertEqual(len(error_messages), 1)
        self.assertIn(f"piste {self.failing.id}", error_messages[0])

    def test_second_run_without_fault_retries_failed_piste(self):
        with self.assertLogs("core", level="ERROR"):
            self._run()
        failed = Piste.objects.get(pk=self.failing.pk)
        self.assertTrue(failed.is_geom_outdated())

        self.fail = False
        affected_ids = self._run()

        failed = Piste.objects.get(pk=self.failing.pk)
        self.assertGreater(failed.geom_updated_on, self.failing_before.geom_updated_on)
        self.assertNotIn(self.old_segments[failed.pk], failed.segments.all())
        self.assertIn(self.activities[failed.pk].id, affected_ids)
