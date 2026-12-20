from io import StringIO
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon, Polygon
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from activities.models import Activity, Lap, LiftRide, PisteRide
from activities.strava_interface import StravaWritePermissionError
from activities.tasks import recompute_activity_segments_task, update_strava_description_task
from activities.tests.test_dashboard import make_activity
from core.models import UserProfile
from osm.models import Node, Piste, SkiArea, Way


class RecomputeActivitySegmentsTaskTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        self.activities = [make_activity(self.user, timezone.now(), 5000 + i) for i in range(3)]
        self.ids = [a.id for a in self.activities]
        patcher = mock.patch("activities.activity_parser.calc_ridden_segments")
        self.calc = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(recompute_activity_segments_task, "apply_async")
        self.requeue = patcher.start()
        self.addCleanup(patcher.stop)

    def test_chunks_of_50_and_requeue_with_countdown(self):
        ids = list(range(1000, 1120))
        recompute_activity_segments_task(ids)
        # none of the made-up ids exist, so nothing is recomputed, but the remainder is re-queued
        self.requeue.assert_called_once_with(args=(ids[50:],), countdown=30)

    def test_small_batch_has_no_requeue(self):
        recompute_activity_segments_task(self.ids)
        self.assertEqual(self.calc.call_count, 3)
        self.requeue.assert_not_called()

    def test_exactly_50_calls_for_large_batch(self):
        Activity.objects.exclude(id__in=self.ids[:1]).delete()
        recompute_activity_segments_task([self.ids[0]] * 120)
        self.assertEqual(self.calc.call_count, 50)
        self.requeue.assert_called_once_with(args=([self.ids[0]] * 70,), countdown=30)

    def test_manually_modified_activity_is_recomputed(self):
        Activity.objects.filter(id=self.ids[0]).update(manually_modified=True)
        recompute_activity_segments_task([self.ids[0]])
        self.assertEqual(self.calc.call_args[0][0].id, self.ids[0])

    def test_failure_does_not_stop_chunk_or_requeue(self):
        self.calc.side_effect = [RuntimeError("bad"), None, None]
        recompute_activity_segments_task(self.ids + list(range(2000, 2060)))
        self.assertEqual(self.calc.call_count, 3)
        self.requeue.assert_called_once()

    def test_deleted_id_is_skipped(self):
        Activity.objects.filter(id=self.ids[0]).delete()
        recompute_activity_segments_task(self.ids)
        self.assertEqual(self.calc.call_count, 2)

    def test_laps_and_rides_untouched(self):
        counts = lambda: (Lap.objects.count(), LiftRide.objects.count(), PisteRide.objects.count())  # noqa: E731
        before = counts()
        recompute_activity_segments_task(self.ids)
        self.assertEqual(before, counts())


class UpdateSegmentCommandTests(TestCase):
    def setUp(self):
        user = User.objects.create_user("skier", "skier@example.com", "pw")
        self.activity = make_activity(user, timezone.now(), 6001)
        area_geom = MultiPolygon(Polygon(((6, 45), (8, 45), (8, 47), (6, 47), (6, 45)), srid=4326), srid=4326)
        self.area = SkiArea.objects.create(osm_id=777, name="Test area", geom=area_geom)
        way = Way.objects.create(osm_id=88)
        Node.objects.create(osm_id=880, geom="POINT(7 46)")
        Piste.objects.create(way=way, piste_type="downhill", geom=LineString((7, 46), (7.01, 46.01), srid=4326))

    def _run(self, *args):
        with (
            mock.patch("core.management.commands.update_segment.update_piste_segments") as update,
            mock.patch("core.management.commands.update_segment.calc_ridden_segments") as calc,
        ):
            update.return_value = {self.activity.id}
            call_command("update_segment", *args, stdout=StringIO())
        return update, calc

    def test_without_reset(self):
        update, calc = self._run(str(self.area.osm_id))
        update.assert_called_once_with(88, force=True)
        calc.assert_called_once()
        self.assertIsInstance(calc.call_args[0][0], Activity)

    def test_with_reset(self):
        update, calc = self._run(str(self.area.osm_id), "--reset")
        calc.assert_called_once()
        self.assertIsInstance(calc.call_args[0][0], Activity)


class AdminStravaDescriptionActionTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("root", "root@example.com", "pw")
        UserProfile.objects.create(user=self.admin, profile_confirmed=True)
        self.client.force_login(self.admin)
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")

    def _post(self, activities):
        return self.client.post(
            reverse("admin:activities_activity_changelist"),
            {"action": "update_strava_descriptions", "_selected_action": [a.id for a in activities]},
            follow=True,
        )

    def test_up_to_50_queues_staggered_tasks(self):
        activities = [make_activity(self.user, timezone.now(), 7000 + i) for i in range(3)]
        with (
            mock.patch("activities.tasks.update_strava_description_task.apply_async") as queue,
            mock.patch("activities.activity_parser.ActivityParser.update_strava_description") as strava,
        ):
            self._post(activities)
        strava.assert_not_called()
        self.assertEqual(queue.call_count, 3)
        self.assertEqual(sorted(c.kwargs["countdown"] for c in queue.call_args_list), [0, 30, 60])

    def test_over_50_is_refused(self):
        activities = [make_activity(self.user, timezone.now(), 8000 + i) for i in range(51)]
        with mock.patch("activities.tasks.update_strava_description_task.apply_async") as queue:
            self._post(activities)
        queue.assert_not_called()


class UpdateStravaDescriptionTaskTests(TestCase):
    def setUp(self):
        user = User.objects.create_user("skier", "skier@example.com", "pw")
        self.activity = make_activity(user, timezone.now(), 9100)

    def _run(self, **kwargs):
        with mock.patch("activities.activity_parser.ActivityParser.update_strava_description", **kwargs) as strava:
            with self.assertLogs("activities.tasks", level="INFO") as logs:
                update_strava_description_task(self.activity.id)
        strava.assert_called_once()
        return "\n".join(logs.output)

    def test_updated(self):
        self.assertIn("updated", self._run(return_value=True))

    def test_skipped_or_failed(self):
        self.assertIn("skipped or failed", self._run(return_value=False))

    def test_missing_write_permission_logs_warning(self):
        out = self._run(side_effect=StravaWritePermissionError("no scope"))
        self.assertIn("WARNING", out)
