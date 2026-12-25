from datetime import timedelta
from io import StringIO
from unittest import mock

from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon, Point, Polygon
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from activities.models import Activity, ActivityPisteSegment, Lap, LiftRide, PisteRide
from activities.strava_interface import StravaWritePermissionError
from activities.tasks import recompute_activity_segments_task, update_strava_description_task
from activities.tests.test_dashboard import make_activity
from core.models import UserProfile
from osm.models import Aerialway, Node, Piste, PisteSegment, SkiArea, Way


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
        # negative ids never exist (database ids are positive), whatever the id sequence is
        ids = list(range(-1, -121, -1))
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
        recompute_activity_segments_task(self.ids + list(range(-1, -61, -1)))
        self.assertEqual(self.calc.call_count, 3)
        self.requeue.assert_called_once()

    def test_deleted_id_is_skipped(self):
        Activity.objects.filter(id=self.ids[0]).delete()
        recompute_activity_segments_task(self.ids)
        self.assertEqual(self.calc.call_count, 2)

    def test_escaping_exception_requeues_unprocessed_ids(self):
        self.calc.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            recompute_activity_segments_task(self.ids)
        self.requeue.assert_called_once_with(args=(self.ids,), kwargs={"_failures": 1}, countdown=30)

    def test_in_bulk_raising_requeues_chunk_and_rest_with_failure_count(self):
        ids = list(range(1000, 1060))
        with mock.patch("activities.tasks.Activity.objects.in_bulk", side_effect=RuntimeError("db")):
            with self.assertRaises(RuntimeError):
                recompute_activity_segments_task(ids)
        self.requeue.assert_called_once_with(args=(ids,), kwargs={"_failures": 1}, countdown=30)

    def test_backoff_doubles_per_failure(self):
        self.calc.side_effect = KeyboardInterrupt
        for failures, countdown in [(1, 60), (2, 120), (3, 240), (4, 480)]:
            self.requeue.reset_mock()
            with self.assertRaises(KeyboardInterrupt):
                recompute_activity_segments_task(self.ids, _failures=failures)
            self.requeue.assert_called_once_with(
                args=(self.ids,), kwargs={"_failures": failures + 1}, countdown=countdown
            )

    def test_gives_up_after_max_failures_and_logs_dropped_count(self):
        self.calc.side_effect = KeyboardInterrupt
        with self.assertLogs("activities.tasks", level="ERROR") as logs:
            with self.assertRaises(KeyboardInterrupt):
                recompute_activity_segments_task(self.ids, _failures=5)
        self.requeue.assert_not_called()
        self.assertEqual(len(logs.records), 1)
        self.assertIn(f"dropped {len(self.ids)}", logs.output[0])

    def test_clean_run_requeues_without_failure_counter(self):
        ids = list(range(-1, -121, -1))
        recompute_activity_segments_task(ids, _failures=3)
        self.requeue.assert_called_once_with(args=(ids[50:],), countdown=30)


class RecomputeLeavesRidesUntouchedTests(TestCase):
    def test_laps_and_rides_untouched_without_mocks(self):
        user = User.objects.create_user("skier", "skier@example.com", "pw")
        activity = make_activity(user, timezone.now(), 5100)
        track = LineString((7.0, 46.0), (7.0, 46.01), srid=4326)
        Activity.objects.filter(id=activity.id).update(geom=track)
        now = timezone.now()
        lap = Lap.objects.create(
            activity=activity,
            geom=track,
            timestamp=now,
            start_time=now,
            start_position=Point(7.0, 46.0, srid=4326),
            end_position=Point(7.0, 46.01, srid=4326),
            total_elapsed_time=timedelta(minutes=5),
            total_timer_time=timedelta(minutes=5),
            total_distance=1000,
            total_ascent=0,
            total_descent=100,
        )
        aerialway = Aerialway.objects.create(aerialway="chair_lift", geom=track)
        piste = Piste.objects.create(way=Way.objects.create(osm_id=31), piste_type="downhill", geom=track)
        LiftRide.objects.create(lap=lap, aerialway=aerialway, uphill=True, timestamp=now)
        PisteRide.objects.create(lap=lap, piste=piste, timestamp=now)
        segment = PisteSegment.objects.create(geom=track)
        segment.piste.add(piste)

        def counts():
            return (Lap.objects.count(), LiftRide.objects.count(), PisteRide.objects.count())

        before = counts()
        self.assertEqual(before, (1, 1, 1))
        recompute_activity_segments_task([activity.id])
        self.assertEqual(before, counts())
        self.assertEqual(ActivityPisteSegment.objects.filter(activity=activity).count(), 1)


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

    def test_no_eligible_activities_shows_info(self):
        activity = make_activity(self.user, timezone.now(), 8500)
        Activity.objects.filter(id=activity.id).update(strava_id=None)
        with mock.patch("activities.tasks.update_strava_description_task.apply_async") as queue:
            resp = self._post([activity])
        queue.assert_not_called()
        self.assertTrue(any("Nothing was queued" in str(m) for m in resp.context["messages"]))

    def test_over_50_is_refused(self):
        activities = [make_activity(self.user, timezone.now(), 8000 + i) for i in range(51)]
        with mock.patch("activities.tasks.update_strava_description_task.apply_async") as queue:
            self._post(activities)
        queue.assert_not_called()


class UpdateStravaDescriptionTaskTests(TestCase):
    def setUp(self):
        user = User.objects.create_user("skier", "skier@example.com", "pw")
        self.activity = make_activity(user, timezone.now(), 9100)
        account = SocialAccount.objects.create(user=user, provider="strava", uid="1")
        app = SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        SocialToken.objects.create(app=app, account=account, token="t", expires_at=timezone.now() + timedelta(days=1))

    def _run(self, **kwargs):
        with mock.patch("activities.activity_parser.ActivityParser.update_strava_description", **kwargs) as strava:
            with self.assertLogs("activities.tasks", level="INFO") as logs:
                update_strava_description_task(self.activity.id)
        strava.assert_called_once()
        return "\n".join(logs.output)

    def test_updated(self):
        self.assertIn("updated", self._run(return_value=True))

    def test_skipped(self):
        self.assertIn("skipped", self._run(return_value=False))

    def test_missing_write_permission_logs_warning(self):
        out = self._run(side_effect=StravaWritePermissionError("no scope"))
        self.assertIn("WARNING", out)
