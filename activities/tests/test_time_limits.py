"""A soft time limit inside ``process_track`` must reach the caller, not be swallowed by a broad except."""

from unittest.mock import MagicMock, patch

from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth import get_user_model
from django.contrib.gis.geos import LineString
from django.core.cache import cache
from django.test import TestCase

from activities import area_badges, days
from activities.activity_parser import ActivityParser, ProfileManager, process_track
from activities.models import Activity
from activities.signals import _flush_trip_reclusters, _local
from activities.tasks import refresh_badges_task, send_activity_summary_email_task
from activities.utils import completeness
from api.tests.test_areas import make_covered_area, make_lift
from core.models import UserProfile
from osm.models import Piste, SkiAreaNetwork, SkiAreaNetworkMember, Way

from .test_process_track import make_track

User = get_user_model()


class SoftTimeLimitTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")

    def patch(self, target, attribute, **kwargs):
        patcher = patch.object(target, attribute, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def assert_propagates(self, call, *args):
        with self.assertRaises(SoftTimeLimitExceeded):
            call(*args)

    def test_from_get_aerialways(self):
        station = MagicMock()
        station.get_osm_url.side_effect = SoftTimeLimitExceeded()
        self.patch(ActivityParser, "find_direct_lift", return_value=(None, True))
        self.patch(ActivityParser, "get_closest_stations", return_value=[station])
        self.patch(ActivityParser, "build_lift_graph", return_value={})
        self.patch(ActivityParser, "dijkstra", return_value=[station])

        self.assert_propagates(process_track, self.user, make_track())
        station.get_osm_url.assert_called_once()
        self.assertFalse(Activity.objects.exists())

    def test_from_piste_coverage(self):
        # Along the whole synthetic track
        Piste.objects.create(way=Way.objects.create(osm_id=1), geom=LineString((8.0, 46.0), (8.0, 46.02), srid=4326))
        is_area = self.patch(Piste, "is_area", side_effect=SoftTimeLimitExceeded())

        self.assert_propagates(process_track, self.user, make_track())
        is_area.assert_called_once()
        self.assertFalse(Activity.objects.exists())

    def test_from_summary_email(self):
        UserProfile.objects.create(user=self.user, opt_in_summary_email=True)
        patcher = patch("activities.summary_mail.render_to_string", side_effect=SoftTimeLimitExceeded())
        render = patcher.start()
        self.addCleanup(patcher.stop)

        activity = process_track(self.user, make_track(), notify=False)
        self.assert_propagates(send_activity_summary_email_task, activity.id)
        render.assert_called_once()

    def test_from_summary_email_rides(self):
        UserProfile.objects.create(user=self.user, opt_in_summary_email=True)
        activity = process_track(self.user, make_track(), notify=False)
        self.patch(days, "day_rides", side_effect=SoftTimeLimitExceeded())

        self.assert_propagates(ActivityParser().send_activity_summary_email, activity)

    def test_from_profiling(self):
        parser = ActivityParser()
        parser.activity = MagicMock()
        self.patch(ProfileManager, "get_summary", side_effect=SoftTimeLimitExceeded())

        self.assert_propagates(parser.profiler.persist_stats)
        self.assert_propagates(parser.profiler.notify_admin)

    def test_from_lift_and_piste_lookups(self):
        area = MagicMock()
        type(area).geom = property(lambda self: (_ for _ in ()).throw(SoftTimeLimitExceeded()))
        self.assert_propagates(completeness.get_available_lifts_in_ski_area, area)
        self.assert_propagates(completeness.get_available_pistes_in_ski_area, area)

        self.patch(completeness.connection, "cursor", side_effect=SoftTimeLimitExceeded())
        self.assert_propagates(completeness._find_lifts_by_constructed_geometry, area, MagicMock())

    def test_from_area_badge_lines(self):
        cache.clear()
        area = make_covered_area()
        members = self.patch(area_badges.area_map, "members", side_effect=SoftTimeLimitExceeded())

        self.assert_propagates(area_badges.refresh, self.user, {area.pk: False})
        members.assert_called_once()

    def test_from_area_and_network_badge_judging(self):
        cache.clear()
        area = make_covered_area()
        network = SkiAreaNetwork.objects.create(name="Pass")
        for member in (area, make_covered_area("B"), make_covered_area("C")):
            make_lift(member)
            SkiAreaNetworkMember.objects.create(ski_area_network=network, member=member)
        for target in ("_visit_rows", "_judge_area"):
            with self.subTest(target), patch.object(area_badges, target, side_effect=SoftTimeLimitExceeded()) as heavy:
                self.assert_propagates(
                    refresh_badges_task, self.user.pk, [["2026-01-01T12:00:00+00:00", "", [area.pk]]]
                )
                heavy.assert_called_once()

    def test_from_trip_clustering(self):
        with patch("activities.trips.cluster_activities_into_trips", side_effect=SoftTimeLimitExceeded()):
            _local.trip_users = {self.user.pk}
            self.assert_propagates(_flush_trip_reclusters)

    def test_from_way_geometry(self):
        way = Way.objects.create(osm_id=2)
        with patch.object(type(way.nodes), "all", side_effect=SoftTimeLimitExceeded(), create=True):
            self.assert_propagates(getattr, way, "constructed_geom")
