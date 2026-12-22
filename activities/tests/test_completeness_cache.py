import re
import socket
from datetime import datetime
from datetime import timezone as dt_timezone
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString
from django.core.cache import cache
from django.test import TestCase, override_settings
from djmoney.money import Money

from activities.activity_parser import ActivityParser, ProfileManager, process_track, sync_strava_activity
from activities.ingest.track import track_to_streams
from activities.models import PisteRide
from activities.tests.test_process_track import make_track
from activities.tests.test_season_access import make_activity, make_lift_ride
from activities.tests.test_strava_attach import strava_payload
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

    def test_per_activity_results_expire_after_seven_days(self):
        activity = self._activity()
        with mock.patch.object(completeness.cache, "set", wraps=cache.set) as cache_set:
            completeness.calculate_activity_completeness(activity)
            completeness.calculate_activity_piste_completeness(activity)

        timeouts = {call.args[0]: call.args[2] for call in cache_set.call_args_list}
        for kind in ("activity_completeness", "activity_piste_completeness"):
            key = completeness_cache.key(kind, self.user.id, activity.id)
            self.assertEqual(timeouts[key], 7 * 24 * 60 * 60)

    def test_profile_save_without_relevant_change_keeps_version(self):
        version = completeness_cache.user_version(self.user.id)

        self.profile.opt_in_newsletter = True
        self.profile.save()
        self.profile.save(update_fields=["opt_in_newsletter"])

        self.assertEqual(completeness_cache.user_version(self.user.id), version)

    def test_season_start_change_refreshes_season_figures(self):
        make_lift_ride(self._activity(), self.lift, WHEN)  # 1 February 2026
        self.assertEqual(self._lifts_ridden(), 1)

        # "2025-2026" now runs from 1 February 2025 to 31 January 2026
        self.profile.season_start_month = 2
        self.profile.save()
        self.assertEqual(self._lifts_ridden(), 0)

        # and now from 2 February 2025 to 1 February 2026
        self.profile.season_start_day = 2
        self.profile.save()
        self.assertEqual(self._lifts_ridden(), 1)


@override_settings(CACHES=LOCMEM)
class CompletenessCacheImportTests(TestCase):
    """An import leaves the figures it computed in the cache, and replaces older ones."""

    def setUp(self):
        self._block_network()
        cache.clear()
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        self.area = SkiArea.objects.create(osm_id=1, name="Test Area")
        way = Way.objects.create(osm_id=100)
        self.area.ways.add(way)
        self.lift = Aerialway.objects.create(aerialway="chair_lift", name="Lift A", way=way)
        self.piste_way = way

        # the fallback day pass price looks up the ski area's country in OSM
        price = mock.patch("cost.prices.get_fallback_daypass_price", return_value=Money(60, "EUR"))
        price.start()
        self.addCleanup(price.stop)
        self.available_lifts = self._patch(
            completeness, "get_available_lifts_in_ski_area", side_effect=lambda *args, **kwargs: Aerialway.objects.all()
        )
        self.available_pistes = self._patch(
            completeness, "get_available_pistes_in_ski_area", side_effect=lambda *args, **kwargs: Piste.objects.all()
        )
        self._patch(ActivityParser, "_find_ski_area", return_value=self.area)
        self._patch(ActivityParser, "send_activity_summary_email")
        self._patch(ActivityParser, "update_strava_description")
        self._patch(ProfileManager, "notify_admin")

    def _block_network(self):
        """Fail the test on any outbound connection, even one whose error the code under test swallows."""
        calls = []

        def refuse(*args, **kwargs):
            calls.append(args)
            raise OSError("tests must not open network connections")

        for target, attribute in ((socket.socket, "connect"), (socket, "getaddrinfo")):
            patcher = mock.patch.object(target, attribute, refuse)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(lambda: self.assertEqual(calls, [], "test tried to use the network"))

    def _patch(self, target, attribute, **kwargs):
        patcher = mock.patch.object(target, attribute, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _add_piste_along_track(self):
        # part of the first lap of make_track(), which goes north along 8.0
        return Piste.objects.create(
            piste_type="downhill", name="Run", way=self.piste_way, geom=LineString((8.0, 46.0055), (8.0, 46.009))
        )

    def _view(self, activity):
        completeness.calculate_activity_completeness(activity)
        completeness.calculate_activity_piste_completeness(activity)
        completeness.calculate_ski_area_completeness(self.user, self.area)
        completeness.calculate_ski_area_piste_completeness(self.user, self.area)
        completeness.calculate_ski_area_completeness(self.user, self.area, season=SEASON)

    def _assert_view_does_not_recompute(self, activity):
        self.available_lifts.reset_mock()
        self.available_pistes.reset_mock()

        self._view(activity)

        self.available_lifts.assert_not_called()
        self.available_pistes.assert_not_called()

    def test_view_after_track_import_uses_cached_figures(self):
        self._add_piste_along_track()

        activity = process_track(self.user, make_track())

        self._assert_view_does_not_recompute(activity)

    def test_view_after_strava_import_uses_cached_figures(self):
        with (
            mock.patch("activities.activity_parser.load_activity", return_value=strava_payload()),
            mock.patch("activities.activity_parser.load_activity_streams", return_value=track_to_streams(make_track())),
            mock.patch("activities.activity_parser.load_activity_laps", return_value=[]),
        ):
            activity = sync_strava_activity(self.user, "42")

        self._assert_view_does_not_recompute(activity)

    def test_import_with_bulk_created_piste_rides_refreshes_figures(self):
        activity = process_track(self.user, make_track())
        season_figures = completeness.calculate_ski_area_piste_completeness(self.user, self.area, season=SEASON)
        self.assertEqual(season_figures["total_distance_ridden"], 0)
        piste = self._add_piste_along_track()

        with mock.patch.object(PisteRide.objects, "bulk_create", wraps=PisteRide.objects.bulk_create) as bulk_create:
            process_track(self.user, make_track(), activity=activity)

        bulk_create.assert_called()
        season_figures = completeness.calculate_ski_area_piste_completeness(self.user, self.area, season=SEASON)
        self.assertAlmostEqual(season_figures["total_distance_ridden"], piste.length, delta=1)


class CompletenessKeyLocationTests(TestCase):
    KINDS = r"(?:(?:\w+_)?completeness|ski_area_lifts|available_pistes|previous_lifts)_"
    PATTERN = re.compile(
        rf"""\b(?:f|rf|fr)["']{KINDS}"""  # f-string
        rf"""|["']{KINDS}[^"'\n]*(?:\{{|%)"""  # str.format or %
        rf"""|["']{KINDS}[^"'\n]*["']\s*\+""",  # concatenation
        re.IGNORECASE,
    )

    def test_pattern_matches_hand_built_keys_only(self):
        built = (
            'f"completeness_{user.id}"',
            "rf'ski_area_lifts_{user.id}'",
            'FR"previous_lifts_{user.id}"',
            '"activity_completeness_{}".format(activity.id)',
            '"available_pistes_%s" % area.id',
            '"piste_completeness_" + str(user.id)',
        )
        for code in built:
            self.assertRegex(code, self.PATTERN)
        for code in (
            'completeness_cache.key("available_pistes_distance", user.id)',
            'key("ski_area_lifts", 1)',
        ):
            self.assertNotRegex(code, self.PATTERN)

    def test_no_completeness_key_is_built_outside_the_cache_module(self):
        root = Path(settings.BASE_DIR) / "activities"
        offenders = [
            str(path.relative_to(root))
            for path in root.rglob("*.py")
            if "tests" not in path.parts
            and path.name != "completeness_cache.py"
            and self.PATTERN.search(path.read_text(encoding="utf-8"))
        ]
        self.assertEqual(offenders, [])
