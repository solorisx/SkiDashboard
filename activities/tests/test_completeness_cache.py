import re
from datetime import datetime
from datetime import timezone as dt_timezone
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings

from activities.models import PisteRide
from activities.tests.test_season_access import make_activity, make_lift_ride
from activities.utils import completeness, completeness_cache
from core.models import UserProfile
from osm.models import Aerialway, Piste, SkiArea, Way

SEASON = "2025-2026"
WHEN = datetime(2026, 2, 1, 10, tzinfo=dt_timezone.utc)
LATER = datetime(2026, 2, 2, 10, tzinfo=dt_timezone.utc)
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "completeness-cache"}}


@override_settings(CACHES=LOCMEM)
class CompletenessCacheTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        self.other = User.objects.create_user("other", "other@example.com", "pw")
        self.profile = UserProfile.objects.create(user=self.user)
        self.area = SkiArea.objects.create(osm_id=1, name="Test Area")
        way = Way.objects.create(osm_id=100)
        self.area.ways.add(way)
        self.lift = Aerialway.objects.create(aerialway="chair_lift", name="Lift A", way=way)
        self.piste = Piste.objects.create(piste_type="downhill", name="Run", way=way)

        for name, value in (
            ("get_available_lifts_in_ski_area", Aerialway.objects.all()),
            ("get_available_pistes_in_ski_area", Piste.objects.all()),
        ):
            patcher = mock.patch.object(completeness, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        Piste.objects.filter(pk=self.piste.pk).update(length=500)

    def _activity(self, user=None, when=WHEN, strava_id=1):
        activity = make_activity(user or self.user, when, strava_id)
        activity.ski_area = self.area
        activity.save()
        return activity

    def _lifts_ridden(self, user=None):
        result = completeness.calculate_ski_area_completeness(user or self.user, self.area, season=SEASON)
        return result["total_ridden"]

    def _distance_ridden(self):
        result = completeness.calculate_ski_area_piste_completeness(self.user, self.area, season=SEASON)
        return result["total_distance_ridden"]

    def test_lift_ride_added_and_deleted_refreshes_season_figures(self):
        activity = self._activity()
        self.assertEqual(self._lifts_ridden(), 0)

        ride = make_lift_ride(activity, self.lift, WHEN)
        self.assertEqual(self._lifts_ridden(), 1)

        ride.delete()
        self.assertEqual(self._lifts_ridden(), 0)

    def test_piste_ride_added_and_deleted_refreshes_season_figures(self):
        activity = self._activity()
        lap = make_lift_ride(activity, self.lift, WHEN).lap
        self.assertEqual(self._distance_ridden(), 0)

        ride = PisteRide.objects.create(lap=lap, piste=self.piste, timestamp=WHEN)
        self.assertEqual(self._distance_ridden(), 500)

        ride.delete()
        self.assertEqual(self._distance_ridden(), 0)

    def test_activity_delete_refreshes_ski_area_and_season_figures(self):
        activity = self._activity()
        make_lift_ride(activity, self.lift, WHEN)
        self.assertEqual(self._lifts_ridden(), 1)
        self.assertEqual(completeness.calculate_ski_area_completeness(self.user, self.area)["total_ridden"], 1)

        activity.delete()

        self.assertEqual(self._lifts_ridden(), 0)
        self.assertEqual(completeness.calculate_ski_area_completeness(self.user, self.area)["total_ridden"], 0)

    def test_earlier_ride_refreshes_new_lifts_of_later_activity(self):
        later = self._activity(when=LATER, strava_id=2)
        make_lift_ride(later, self.lift, LATER)
        self.assertEqual(completeness.calculate_activity_completeness(later)["new_lifts_discovered"], 1)

        make_lift_ride(self._activity(), self.lift, WHEN)

        self.assertEqual(completeness.calculate_activity_completeness(later)["new_lifts_discovered"], 0)

    def test_excluded_lift_types_change_refreshes_activity_completeness(self):
        activity = self._activity()
        self.assertEqual(completeness.calculate_activity_completeness(activity)["total_lifts_available"], 1)
        completeness.get_available_lifts_in_ski_area.return_value = Aerialway.objects.none()

        with (
            mock.patch("activities.tasks.recalculate_completeness_task.delay"),
            mock.patch("activities.tasks.reassign_badges_task.delay"),
        ):
            self.profile.excluded_lift_types = ["chair_lift"]
            self.profile.save()

        self.assertEqual(completeness.calculate_activity_completeness(activity)["total_lifts_available"], 0)

    def test_bump_leaves_other_users_cache_untouched(self):
        activity = self._activity(user=self.other, strava_id=3)
        make_lift_ride(activity, self.lift, WHEN)
        self.assertEqual(self._lifts_ridden(self.other), 1)
        key = completeness_cache.key("completeness", self.other.id, self.area.id, SEASON)

        completeness_cache.bump(self.user.id)

        self.assertEqual(completeness_cache.key("completeness", self.other.id, self.area.id, SEASON), key)
        self.assertEqual(cache.get(key)["total_ridden"], 1)

    def test_results_expire(self):
        make_lift_ride(self._activity(), self.lift, WHEN)
        with mock.patch.object(completeness.cache, "set", wraps=cache.set) as cache_set:
            self._lifts_ridden()
            self._distance_ridden()
        self.assertTrue(cache_set.call_args_list)
        for call in cache_set.call_args_list:
            self.assertIsNotNone(call.args[2])


class CompletenessKeyLocationTests(TestCase):
    def test_no_completeness_key_is_built_outside_the_cache_module(self):
        pattern = re.compile(r"""\bf["'](?:\w+_)?completeness_""")
        root = Path(settings.BASE_DIR) / "activities"
        offenders = [
            str(path.relative_to(root))
            for path in root.rglob("*.py")
            if "tests" not in path.parts
            and path.name != "completeness_cache.py"
            and pattern.search(path.read_text(encoding="utf-8"))
        ]
        self.assertEqual(offenders, [])
