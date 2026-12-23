from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon, Point, Polygon
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from activities.models import ActivityPisteSegment
from activities.tests.test_dashboard import make_activity
from core.models import UserProfile
from osm.models import Aerialway, Node, Piste, PisteSegment, SkiArea, Way, WayNode
from osm.osm_segments import update_piste_segments
from osm.tasks import SEGMENT_UPDATE_LOCK_SECONDS, segment_update_lock_key, update_piste_segments_task

URL = "/osm/admin/update_segments/"


def make_piste(osm_id=1, geom_updated_on=None, with_nodes=True, piste_type="downhill"):
    way = Way.objects.create(osm_id=osm_id)
    if with_nodes:
        for seq in range(2):
            node = Node.objects.create(osm_id=osm_id * 10 + seq, geom=Point(7.0 + seq * 0.01, 46.0, srid=4326))
            WayNode.objects.create(way=way, node=node, sequence=seq)
    return Piste.objects.create(way=way, piste_type=piste_type, geom_updated_on=geom_updated_on)


class UpdateSegmentsViewTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user("staff", "staff@example.com", "pw", is_staff=True)
        UserProfile.objects.create(user=self.staff, profile_confirmed=True)
        self.client.force_login(self.staff)
        cache.clear()
        patcher = mock.patch("osm.views.update_piste_segments_task")
        self.task = patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(cache.clear)

    def test_valid_osm_id_is_queued(self):
        self.client.post(URL, {"osm_id": "123"})
        self.task.delay.assert_called_once_with(123)

    def test_lock_ttl_is_the_shared_constant(self):
        with mock.patch("osm.views.cache.add", return_value=True) as add:
            self.client.post(URL, {"osm_id": "123"})
        add.assert_called_once_with(segment_update_lock_key(123), 1, timeout=SEGMENT_UPDATE_LOCK_SECONDS)

    def test_empty_and_zero_queue_all(self):
        self.client.post(URL, {"osm_id": ""})
        self.task.delay.assert_called_once_with(None)
        cache.delete(segment_update_lock_key(None))
        self.task.reset_mock()
        self.client.post(URL, {"osm_id": "0"})
        self.task.delay.assert_called_once_with(None)

    def test_invalid_osm_id_queues_nothing(self):
        resp = self.client.post(URL, {"osm_id": "abc"}, follow=True)
        self.task.delay.assert_not_called()
        self.assertTrue(any("Invalid" in str(m) for m in resp.context["messages"]))

    def test_second_post_while_locked_queues_nothing(self):
        self.client.post(URL, {"osm_id": "123"})
        self.client.post(URL, {"osm_id": "123"})
        self.task.delay.assert_called_once_with(123)

    def test_empty_zero_and_none_share_lock_key(self):
        self.assertEqual(segment_update_lock_key(None), segment_update_lock_key(0))
        self.assertEqual(segment_update_lock_key(None), "zz-lock:update-segments:all")
        self.client.post(URL, {"osm_id": ""})
        self.client.post(URL, {"osm_id": "0"})
        self.task.delay.assert_called_once_with(None)

    def test_delay_failure_releases_lock(self):
        self.task.delay.side_effect = RuntimeError("broker down")
        self.client.post(URL, {"osm_id": "123"})
        self.assertIsNone(cache.get(segment_update_lock_key(123)))

    def test_segments_not_run_in_request(self):
        with mock.patch("osm.osm_segments.update_piste_segments") as inline:
            self.client.post(URL, {"osm_id": "123"})
        inline.assert_not_called()
        self.task.delay.assert_called_once_with(123)


class UpdatePisteSegmentsTaskTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_time_limit_is_below_lock_lifetime(self):
        self.assertEqual(SEGMENT_UPDATE_LOCK_SECONDS, 2 * 3600)
        self.assertEqual(update_piste_segments_task.time_limit, SEGMENT_UPDATE_LOCK_SECONDS - 300)

    @mock.patch("osm.osm_segments.update_piste_segments", side_effect=RuntimeError("boom"))
    def test_lock_released_when_update_raises(self, _update):
        cache.add(segment_update_lock_key(7), 1, timeout=60)
        with self.assertRaises(RuntimeError):
            update_piste_segments_task(7)
        self.assertIsNone(cache.get(segment_update_lock_key(7)))

    @mock.patch("activities.tasks.recompute_activity_segments_task")
    @mock.patch("osm.osm_segments.update_piste_segments")
    def test_queues_exactly_one_recompute_with_all_ids(self, update, recompute):
        update.return_value = set(range(120, 0, -1))
        update_piste_segments_task(None)
        recompute.delay.assert_called_once_with(list(range(1, 121)))

    @mock.patch("activities.tasks.recompute_activity_segments_task")
    @mock.patch("osm.osm_segments.update_piste_segments", return_value=set())
    def test_no_dispatch_without_ids(self, _update, recompute):
        update_piste_segments_task(None)
        recompute.delay.assert_not_called()


class UpdatePisteSegmentsQueryTests(TestCase):
    def test_returns_affected_activity_ids_without_strava_calls(self):
        old = timezone.now() - timedelta(days=30)
        piste = make_piste(osm_id=5, geom_updated_on=old, with_nodes=True)
        piste.geom = LineString((7.0, 46.0), (7.0, 46.01), srid=4326)
        piste.save()
        segment = PisteSegment.objects.create(geom=LineString((7.0, 46.0), (7.0, 46.01), srid=4326))
        segment.piste.add(piste)
        users = [User.objects.create_user(f"u{i}", f"u{i}@example.com", "pw") for i in range(2)]
        activities = [make_activity(u, timezone.now(), 9000 + i) for i, u in enumerate(users)]
        for activity in activities:
            ActivityPisteSegment.objects.create(activity=activity, piste_segment=segment)

        new_line = LineString((7.0, 46.0), (7.0, 46.02), srid=4326)
        with (
            mock.patch.object(Piste, "update_geometry", return_value=new_line),
            mock.patch.object(Piste, "generate_segments") as generate,
            mock.patch("activities.tasks.sync_strava_activity_task") as sync_task,
            mock.patch("activities.batch.parse_strava_activity") as parse,
        ):
            ids = update_piste_segments(5)

        self.assertEqual(ids, {a.id for a in activities})
        generate.assert_called_once_with(regenerate=True)
        sync_task.assert_not_called()
        sync_task.delay.assert_not_called()
        parse.assert_not_called()


class UpdatePisteSegmentsFailureIsolationTests(TestCase):
    def test_failing_piste_does_not_lose_other_ids(self):
        pistes = [make_piste(osm_id=100 + i) for i in range(3)]
        expected = {pistes[0].id: {1}, pistes[2].id: {3}}

        def fake_update(piste, *args):
            if piste.id == pistes[1].id:
                raise RuntimeError("boom")
            return expected[piste.id]

        with (
            mock.patch("osm.osm_segments._update_one_piste", side_effect=fake_update),
            self.assertLogs("core", level="ERROR") as logs,
        ):
            ids = update_piste_segments()
        self.assertEqual(ids, {1, 3})
        self.assertIn(f"piste {pistes[1].id}", "\n".join(logs.output))


class IsGeomOutdatedTests(TestCase):
    def test_no_nodes_is_not_outdated(self):
        self.assertFalse(make_piste(osm_id=1, with_nodes=False).is_geom_outdated())

    def test_null_geom_updated_on_with_nodes_is_outdated(self):
        self.assertTrue(make_piste(osm_id=2, geom_updated_on=None).is_geom_outdated())

    def test_newer_node_is_outdated(self):
        piste = make_piste(osm_id=3, geom_updated_on=timezone.now() - timedelta(days=1))
        self.assertTrue(piste.is_geom_outdated())

    def test_older_node_is_not_outdated(self):
        piste = make_piste(osm_id=4, geom_updated_on=timezone.now() + timedelta(days=1))
        self.assertFalse(piste.is_geom_outdated())


class AerialwayLocationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        square = Polygon(((6.9, 45.9), (7.1, 45.9), (7.1, 46.1), (6.9, 46.1), (6.9, 45.9)))
        cls.area = SkiArea.objects.create(osm_id=1, name="Area", geom=MultiPolygon(square, srid=4326))
        cls.inside = LineString((7.0, 46.0), (7.01, 46.0), srid=4326)
        cls.outside = LineString((8.0, 46.0), (8.01, 46.0), srid=4326)

    def test_no_way_uses_own_geom(self):
        lift = Aerialway.objects.create(aerialway="chair_lift", geom=self.inside)
        self.assertEqual(lift.get_location, self.area)

    def test_no_way_and_geom_outside_every_area(self):
        lift = Aerialway.objects.create(aerialway="chair_lift", geom=self.outside)
        self.assertIsNone(lift.get_location)

    def test_no_way_and_no_geom(self):
        lift = Aerialway.objects.create(aerialway="chair_lift")
        self.assertIsNone(lift.get_location)

    def test_way_without_nodes_and_no_geom(self):
        lift = Aerialway.objects.create(aerialway="chair_lift", way=Way.objects.create(osm_id=5))
        self.assertIsNone(lift.get_location)

    def test_way_in_ski_area_takes_precedence_over_geom(self):
        other = SkiArea.objects.create(osm_id=2, name="Other")
        way = Way.objects.create(osm_id=5)
        other.ways.add(way)
        lift = Aerialway.objects.create(aerialway="chair_lift", way=way, geom=self.inside)
        self.assertEqual(lift.get_location, other)

    def test_way_outside_ski_area_uses_node_geometry(self):
        way = Way.objects.create(osm_id=5)
        for seq in range(2):
            node = Node.objects.create(osm_id=50 + seq, geom=Point(7.0 + seq * 0.01, 46.0, srid=4326))
            WayNode.objects.create(way=way, node=node, sequence=seq)
        lift = Aerialway.objects.create(aerialway="chair_lift", way=way)
        self.assertEqual(lift.get_location, self.area)

    def test_str_and_osm_url_without_way(self):
        lift = Aerialway.objects.create(aerialway="chair_lift", name="Lonely")
        self.assertEqual(str(lift), "Aerialway ? - Lonely")
        self.assertIsNone(lift.get_osm_url())

    def test_str_and_osm_url_with_way(self):
        lift = Aerialway.objects.create(aerialway="chair_lift", name="T", way=Way.objects.create(osm_id=5))
        self.assertEqual(str(lift), "Aerialway 5 - T")
        self.assertEqual(lift.get_osm_url(), "https://www.openstreetmap.org/way/5")
