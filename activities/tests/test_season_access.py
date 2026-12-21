from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.test import TestCase
from django.urls import reverse

from activities.models import Activity, Lap, LiftRide
from core.models import UserProfile
from core.premium import grant_premium
from osm.models import Aerialway, SkiArea, Way

TODAY = date(2026, 2, 15)  # season 2025-2026 (default 1 July start)
CURRENT = "2025-2026"
PAST = "2024-2025"
AJAX = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}


def make_activity(user, when, strava_id):
    return Activity.objects.create(
        user=user,
        name="Ski day",
        strava_id=strava_id,
        timestamp=when,
        start_time=when,
        total_elapsed_time=timedelta(hours=5),
        total_timer_time=timedelta(hours=4),
        total_distance=30000,
        total_descent=4000,
        start_position=Point(7.1, 46.5, srid=4326),
        sport_profile_name="AlpineSki",
    )


def make_lift_ride(activity, aerialway, when):
    lap = Lap.objects.create(
        activity=activity,
        timestamp=when,
        start_time=when,
        start_position=Point(7.1, 46.5, srid=4326),
        end_position=Point(7.1, 46.5, srid=4326),
        total_elapsed_time=timedelta(minutes=5),
        total_timer_time=timedelta(minutes=5),
        total_distance=1000,
    )
    return LiftRide.objects.create(lap=lap, aerialway=aerialway, uphill=True, timestamp=when)


class SeasonAccessBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.free = User.objects.create_user("free", "free@example.com", "pw")
        UserProfile.objects.create(user=cls.free, profile_confirmed=True)
        cls.premium = User.objects.create_user("prem", "prem@example.com", "pw")
        UserProfile.objects.create(user=cls.premium, profile_confirmed=True)
        grant_premium(cls.premium, source="test")
        cls.area = SkiArea.objects.create(osm_id=1, name="Test Area")
        way = Way.objects.create(osm_id=100)
        cls.area.ways.add(way)
        cls.lift = Aerialway.objects.create(aerialway="chair_lift", name="Test Lift", way=way)
        n = 0
        for user in (cls.free, cls.premium):
            # Two activities in the current season, one in the previous season
            for when in (
                datetime(2026, 2, 1, 10, tzinfo=dt_timezone.utc),
                datetime(2026, 2, 2, 10, tzinfo=dt_timezone.utc),
                datetime(2025, 2, 1, 10, tzinfo=dt_timezone.utc),
            ):
                n += 1
                act = make_activity(user, when, n)
                make_lift_ride(act, cls.lift, when)

    def setUp(self):
        patcher = mock.patch("activities.utils.seasons.timezone.localdate", return_value=TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def login(self, user):
        self.client.force_login(user)

    def routes(self):
        """Season-aware routes: (url without season, url builder for a season)."""
        return {
            "insights": ("/activities/insights/", lambda s: f"/activities/insights/{s}/"),
            "lift_insights": ("/activities/lift-insights/", lambda s: f"/activities/lift-insights/{s}/"),
            "piste_insights": ("/activities/piste-insights/", lambda s: f"/activities/piste-insights/{s}/"),
            "liftrides": ("/activities/liftrides", lambda s: f"/activities/liftrides/{s}"),
        }


class FreeUserSeasonTests(SeasonAccessBase):
    def setUp(self):
        super().setUp()
        self.login(self.free)

    def test_url_prefix_matches_routes(self):
        # Guards the hard-coded paths used below
        self.assertEqual(reverse("activity_insights"), "/activities/insights/")
        self.assertEqual(reverse("lift_ride_list"), "/activities/liftrides")

    def test_insights_without_season_shows_current_season_only(self):
        resp = self.client.get("/activities/insights/")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.context["is_all_seasons"])
        self.assertEqual(resp.context["selected_season"], CURRENT)
        self.assertEqual(resp.context["overall_stats"]["total_activities"], 2)
        self.assertEqual(len(resp.context["recent_activities"]), 2)
        self.assertNotContains(resp, "All Seasons")

    def test_lift_insights_without_season_shows_current_season_only(self):
        resp = self.client.get("/activities/lift-insights/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["selected_season"], CURRENT)
        self.assertEqual(len(resp.context["recent_rides"]), 2)
        self.assertNotContains(resp, "All Seasons")

    def test_piste_insights_without_season_uses_current_season(self):
        resp = self.client.get("/activities/piste-insights/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["selected_season"], CURRENT)
        self.assertNotContains(resp, "All Seasons")

    def test_liftrides_without_season_shows_current_season_only(self):
        resp = self.client.get("/activities/liftrides")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["selected_season"], CURRENT)
        self.assertEqual(resp.context["total_rides"], 2)
        self.assertNotContains(resp, "All Seasons")

    def test_liftrides_all_seasons_route_shows_current_season_only(self):
        resp = self.client.get("/activities/liftrides/all-seasons/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["total_rides"], 2)

    def test_completeness_pages_without_season_use_current_season(self):
        for url in (
            "/activities/ski-area-completeness/all/",
            "/activities/ski-area-piste-completeness/all/",
            f"/activities/ski-area-completeness/{self.area.id}/",
            f"/activities/ski-area-piste-completeness/{self.area.id}/",
        ):
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.context["selected_season"], CURRENT)
                self.assertNotContains(resp, "All Seasons")

    def test_explicit_current_season_works(self):
        resp = self.client.get(f"/activities/insights/{CURRENT}/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["overall_stats"]["total_activities"], 2)

    def test_past_season_redirects_to_premium_info(self):
        urls = [build(PAST) for _, build in self.routes().values()]
        urls += [
            f"/activities/ski-area-completeness/all/{PAST}/",
            f"/activities/ski-area-piste-completeness/all/{PAST}/",
            f"/activities/ski-area-completeness/{self.area.id}/{PAST}/",
            f"/activities/ski-area-piste-completeness/{self.area.id}/{PAST}/",
        ]
        for url in urls:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertRedirects(resp, reverse("premium_info"), fetch_redirect_response=False)

    def test_year_based_liftride_routes_redirect_to_season_view(self):
        for url in ("/activities/liftrides/all/", "/activities/liftrides/2025/"):
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertRedirects(resp, reverse("lift_ride_list"), fetch_redirect_response=False)

    def test_malformed_season_is_404(self):
        for season in ("abc", "2025", "2025-2027", "2026-2025"):
            for _, build in self.routes().values():
                with self.subTest(season=season, url=build(season)):
                    self.assertEqual(self.client.get(build(season)).status_code, 404)

    def test_season_stats_api(self):
        self.assertEqual(self.client.get("/api/season-stats/", **AJAX).status_code, 200)
        resp = self.client.get("/api/season-stats/?season=current", **AJAX)
        self.assertEqual(resp.status_code, 200)
        resp = self.client.get("/api/season-stats/?season=previous", **AJAX)
        self.assertEqual(resp.status_code, 403)
        self.assertIn("error", resp.json())

    def test_reload_apis_reject_past_season(self):
        for name in ("reload_ski_area_completeness", "reload_ski_area_piste_completeness"):
            url = reverse(name, args=[self.area.id])
            with self.subTest(name=name):
                self.assertEqual(self.client.get(url, {"season": PAST}, **AJAX).status_code, 403)
                self.assertEqual(self.client.get(url, **AJAX).status_code, 200)
                self.assertEqual(self.client.get(url, {"season": CURRENT}, **AJAX).status_code, 200)

    def test_missing_profile_fails_closed(self):
        user = User.objects.create_user("noprofile", "np@example.com", "pw")
        self.client.force_login(user)
        resp = self.client.get(f"/activities/insights/{PAST}/")
        self.assertEqual(resp.status_code, 302)

    def test_custom_season_start_gives_current_season_bounds(self):
        # Season starts 1 Feb: on 15 Feb 2026 the current season is 2026-2027 and starts on 1 Feb 2026
        profile = self.free.userprofile
        profile.season_start_month, profile.season_start_day = 2, 1
        profile.save()
        resp = self.client.get("/activities/insights/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["selected_season"], "2026-2027")
        # Only the two activities on/after 1 Feb 2026 count; the 2025 one does not
        self.assertEqual(resp.context["overall_stats"]["total_activities"], 2)


class PremiumUserSeasonTests(SeasonAccessBase):
    def setUp(self):
        super().setUp()
        self.login(self.premium)

    def test_no_season_means_all_seasons(self):
        resp = self.client.get("/activities/insights/")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context["is_all_seasons"])
        self.assertEqual(resp.context["overall_stats"]["total_activities"], 3)
        self.assertContains(resp, "All Seasons")

    def test_lift_insights_and_liftrides_all_seasons(self):
        resp = self.client.get("/activities/lift-insights/")
        self.assertEqual(len(resp.context["recent_rides"]), 3)
        resp = self.client.get("/activities/liftrides/all-seasons/")
        self.assertEqual(resp.context["total_rides"], 3)
        self.assertContains(resp, "All Seasons")

    def test_valid_seasons_work(self):
        resp = self.client.get(f"/activities/insights/{PAST}/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["overall_stats"]["total_activities"], 1)
        resp = self.client.get(f"/activities/insights/{CURRENT}/")
        self.assertEqual(resp.context["overall_stats"]["total_activities"], 2)
        for _, build in self.routes().values():
            self.assertEqual(self.client.get(build(PAST)).status_code, 200)

    def test_year_based_liftride_routes_work(self):
        self.assertEqual(self.client.get("/activities/liftrides/all/").status_code, 200)
        self.assertEqual(self.client.get("/activities/liftrides/2025/").status_code, 200)

    def test_malformed_season_is_404(self):
        for season in ("abc", "2025", "2025-2027", "2026-2025"):
            for _, build in self.routes().values():
                with self.subTest(season=season, url=build(season)):
                    self.assertEqual(self.client.get(build(season)).status_code, 404)

    def test_apis_allow_past_season(self):
        self.assertEqual(self.client.get("/api/season-stats/?season=previous", **AJAX).status_code, 200)
        url = reverse("reload_ski_area_completeness", args=[self.area.id])
        self.assertEqual(self.client.get(url, {"season": PAST}, **AJAX).status_code, 200)
