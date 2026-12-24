from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from activities.models import Activity, LiftRide
from activities.tests.helpers import make_activity, make_lift_ride
from activities.utils.seasons import (
    get_season_bounds,
    get_season_dates,
    get_season_for_activity,
    parse_season_string,
)
from core.models import UserProfile
from core.premium import grant_premium, is_valid_season_label
from osm.models import Aerialway, SkiArea, Way

TODAY = date(2026, 2, 15)  # season 2025-2026 (default 1 July start)
CURRENT = "2025-2026"
PAST = "2024-2025"
AJAX = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
ARABIC_INDIC = "\u0662\u0660\u0662\u0664-\u0662\u0660\u0662\u0665"  # 2024-2025 in Arabic-Indic digits
MIXED_DIGITS = "2" + ARABIC_INDIC[1:]  # starts like a year, the rest is Arabic-Indic
# As they appear in a URL path (%0A is a trailing newline)
BAD_LABELS = ("0000-0001", "0001-0002", "0999-1000", "2024-2025%0A", ARABIC_INDIC, MIXED_DIGITS)
MALFORMED_LABELS = ("abc", "2025", "2025-2027", "2026-2025", *BAD_LABELS)
BOUNDARY_LABELS = ("1000-1001", "9998-9999")


@override_settings(PREMIUM_ENABLED=True)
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

    def season_urls(self, season):
        """Every page that takes a season label in its path (the share image is premium only and listed apart)."""
        area = self.area.id
        return [build(season) for _, build in self.routes().values()] + [
            f"/activities/ski-area-completeness/all/{season}/",
            f"/activities/ski-area-piste-completeness/all/{season}/",
            f"/activities/ski-area-completeness/{area}/{season}/",
            f"/activities/ski-area-piste-completeness/{area}/{season}/",
            f"/activities/skiarea/{area}/{season}",
        ]

    def share_image(self, season):
        cache.clear()  # the image is rate limited; a 429 would hide the result
        return self.client.get(f"/activities/insights/{season}/share-image/")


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

    def test_prior_season_stats_hidden_for_free_user(self):
        for url in ("/activities/insights/", f"/activities/insights/{CURRENT}/"):
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200)
                self.assertIsNone(resp.context["prior_season_stats"])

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

    def test_completeness_detail_without_season_counts_current_season_only(self):
        Activity.objects.filter(user=self.free).update(ski_area=self.area)  # 2 current, 1 prior
        resp = self.client.get(f"/activities/ski-area-completeness/{self.area.id}/")
        self.assertEqual(resp.context["selected_season"], CURRENT)
        self.assertEqual(resp.context["total_visits"], 2)
        self.assertEqual(resp.context["ridden_lifts_with_stats"][0]["total_rides"], 2)
        self.assertEqual(resp.context["completeness"]["total_ridden"], 1)

    def test_completeness_without_season_ignores_prior_season_lifts(self):
        # The lift was ridden only in the prior season: it must not count as ridden for a free user
        LiftRide.objects.filter(lap__activity__user=self.free, lap__activity__timestamp__year=2026).delete()
        resp = self.client.get(f"/activities/ski-area-completeness/{self.area.id}/")
        self.assertEqual(resp.context["completeness"]["total_ridden"], 0)
        resp = self.client.get(f"/activities/ski-area-completeness/{self.area.id}/{PAST}/")
        self.assertRedirects(resp, reverse("premium_info"), fetch_redirect_response=False)
        url = reverse("reload_ski_area_completeness", args=[self.area.id])
        resp = self.client.get(url, **AJAX)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["completeness"]["total_ridden"], 0)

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
        for season in MALFORMED_LABELS:
            for url in self.season_urls(season):
                with self.subTest(url=url):
                    self.assertEqual(self.client.get(url).status_code, 404)

    def test_boundary_seasons_are_valid_but_outside_the_free_plan(self):
        for season in BOUNDARY_LABELS:
            for url in self.season_urls(season):
                with self.subTest(url=url):
                    resp = self.client.get(url)
                    self.assertRedirects(resp, reverse("premium_info"), fetch_redirect_response=False)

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
        self.assertRedirects(resp, reverse("premium_info"), fetch_redirect_response=False)

    def test_liftrides_season_buttons_only_offer_current_season(self):
        resp = self.client.get("/activities/liftrides")
        self.assertEqual(resp.context["seasons"], [CURRENT])

    def test_stored_leap_day_start_does_not_break_free_user(self):
        UserProfile.objects.filter(user=self.free).update(season_start_month=2, season_start_day=29)
        self.assertEqual(self.client.get("/activities/insights/").status_code, 200)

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

    def test_prior_season_stats_for_specific_season(self):
        resp = self.client.get(f"/activities/insights/{CURRENT}/")
        self.assertEqual(resp.context["prior_season_stats"]["total_activities"], 1)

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
        for season in MALFORMED_LABELS:
            for url in self.season_urls(season):
                with self.subTest(url=url):
                    self.assertEqual(self.client.get(url).status_code, 404)
            with self.subTest(share_image=season):
                self.assertEqual(self.share_image(season).status_code, 404)

    def test_boundary_seasons_work(self):
        for month, day in ((7, 1), (1, 1), (12, 31)):
            for tz in ("Pacific/Kiritimati", "America/Los_Angeles"):
                UserProfile.objects.filter(user=self.premium).update(
                    season_start_month=month, season_start_day=day, timezone=tz
                )
                for season in BOUNDARY_LABELS:
                    for url in self.season_urls(season):
                        with self.subTest(start=(month, day), tz=tz, url=url):
                            self.assertEqual(self.client.get(url).status_code, 200)
                    with self.subTest(start=(month, day), tz=tz, share_image=season):
                        self.assertEqual(self.share_image(season).status_code, 200)

    def test_refresh_apis_reject_malformed_season(self):
        for name in ("reload_ski_area_completeness", "reload_ski_area_piste_completeness"):
            url = reverse(name, args=[self.area.id])
            for season in ("0000-0001", "2024-2025\n", ARABIC_INDIC):
                with self.subTest(name=name, season=season):
                    self.assertEqual(self.client.get(url, {"season": season}, **AJAX).status_code, 400)

    def test_apis_allow_past_season(self):
        self.assertEqual(self.client.get("/api/season-stats/?season=previous", **AJAX).status_code, 200)
        url = reverse("reload_ski_area_completeness", args=[self.area.id])
        self.assertEqual(self.client.get(url, {"season": PAST}, **AJAX).status_code, 200)


class ActivityListSeasonTests(SeasonAccessBase):
    url = "/activities/"

    def ids(self, resp):
        if resp.context["is_grouped"]:
            return {a.id for g in resp.context["grouped_activities"] for a in g["activities"]}
        return {a.id for a in resp.context["page_obj"]}

    def user_ids(self, user, current_only):
        qs = Activity.objects.filter(user=user)
        if current_only:
            qs = qs.filter(timestamp__year=2026)
        return set(qs.values_list("id", flat=True))

    def test_url_prefix_matches_route(self):
        self.assertEqual(reverse("activity_list"), self.url)

    # Free users
    def test_free_without_season_shows_current_season_only(self):
        self.login(self.free)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.ids(resp), self.user_ids(self.free, True))
        self.assertEqual(len(self.ids(resp)), 2)
        self.assertIsNone(resp.context["current_season_filter"])

    def test_free_current_season_label_same_result_without_redirect(self):
        self.login(self.free)
        resp = self.client.get(self.url, {"season": CURRENT})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.ids(resp), self.user_ids(self.free, True))
        self.assertEqual(resp.context["current_season_filter"], CURRENT)

    def test_free_past_season_redirects_to_premium_info(self):
        self.login(self.free)
        resp = self.client.get(self.url, {"season": PAST})
        self.assertRedirects(resp, reverse("premium_info"), fetch_redirect_response=False)
        messages = [str(m) for m in resp.wsgi_request._messages]
        self.assertIn("Upgrade to Premium to view past seasons.", messages)

    def test_free_malformed_season_falls_back_to_current_season(self):
        self.login(self.free)
        for bad in ("abc", "2025", "2026-2025", "2025-2027", "1-2-3", "0000-0001", "2024-2025\n", ARABIC_INDIC):
            with self.subTest(season=bad):
                resp = self.client.get(self.url, {"season": bad})
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(self.ids(resp), self.user_ids(self.free, True))
                self.assertIsNone(resp.context["current_season_filter"])

    def test_free_user_without_profile_gets_free_rules(self):
        user = User.objects.create_user("noprofile", "noprofile@example.com", "pw")
        for n, when in enumerate(
            (datetime(2026, 2, 1, 10, tzinfo=dt_timezone.utc), datetime(2025, 2, 1, 10, tzinfo=dt_timezone.utc))
        ):
            make_activity(user, when, 900 + n)
        self.login(user)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.ids(resp), self.user_ids(user, True))
        self.assertEqual(len(self.ids(resp)), 1)
        resp = self.client.get(self.url, {"season": PAST})
        self.assertRedirects(resp, reverse("premium_info"), fetch_redirect_response=False)

    def test_free_custom_season_start_is_respected(self):
        # Season starting 1 January: on 2026-02-15 the current season is 2026-2027
        UserProfile.objects.filter(user=self.free).update(season_start_month=1, season_start_day=1)
        self.login(self.free)
        resp = self.client.get(self.url)
        self.assertEqual(self.ids(resp), self.user_ids(self.free, True))
        resp = self.client.get(self.url, {"season": CURRENT})
        self.assertRedirects(resp, reverse("premium_info"), fetch_redirect_response=False)
        resp = self.client.get(self.url, {"season": "2026-2027"})
        self.assertEqual(self.ids(resp), self.user_ids(self.free, True))

    def test_free_grouped_view_stays_in_current_season(self):
        self.login(self.free)
        resp = self.client.get(self.url, {"group_by": "ski_area"})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context["is_grouped"])
        self.assertEqual(resp.context["total_activities"], 2)
        self.assertEqual(self.ids(resp), self.user_ids(self.free, True))

    def test_free_ski_area_filter_stays_in_current_season(self):
        Activity.objects.filter(user=self.free).update(ski_area=self.area)  # includes the past-season activity
        self.login(self.free)
        resp = self.client.get(self.url, {"ski_area": self.area.id})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.ids(resp), self.user_ids(self.free, True))
        resp = self.client.get(self.url, {"ski_area": self.area.id, "group_by": "ski_area"})
        self.assertEqual(resp.context["total_activities"], 2)

    def test_free_pagination_stays_in_current_season(self):
        for n in range(13):
            make_activity(self.free, datetime(2026, 1, 1 + n, 10, tzinfo=dt_timezone.utc), 500 + n)
        self.login(self.free)
        resp = self.client.get(self.url)
        paginator = resp.context["page_obj"].paginator
        self.assertEqual(paginator.count, 15)  # 2 + 13 current-season activities, none of the past one
        self.assertEqual(paginator.num_pages, 2)
        page2 = self.client.get(self.url, {"page": 2})
        self.assertEqual(len(self.ids(page2)), 3)
        past_id = Activity.objects.get(user=self.free, timestamp__year=2025).id
        self.assertNotIn(past_id, self.ids(resp) | self.ids(page2))

    def test_free_template_has_no_all_seasons_option(self):
        self.login(self.free)
        resp = self.client.get(self.url)
        self.assertNotContains(resp, "All Seasons")
        self.assertEqual(resp.context["available_seasons"], [CURRENT])

    # Premium users
    def test_premium_without_season_shows_all_seasons(self):
        self.login(self.premium)
        resp = self.client.get(self.url)
        self.assertEqual(self.ids(resp), self.user_ids(self.premium, False))
        self.assertEqual(len(self.ids(resp)), 3)
        self.assertContains(resp, "All Seasons")

    def test_premium_valid_seasons_filter_as_before(self):
        self.login(self.premium)
        resp = self.client.get(self.url, {"season": PAST})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(self.ids(resp)), 1)
        resp = self.client.get(self.url, {"season": CURRENT})
        self.assertEqual(self.ids(resp), self.user_ids(self.premium, True))
        self.assertEqual(resp.context["current_season_filter"], CURRENT)

    def test_premium_grouped_view_includes_all_seasons(self):
        self.login(self.premium)
        resp = self.client.get(self.url, {"group_by": "ski_area"})
        self.assertEqual(resp.context["total_activities"], 3)


class SeasonLabelTests(SimpleTestCase):
    def test_is_valid_season_label(self):
        cases = {
            "1000-1001": True,
            "2024-2025": True,
            "9998-9999": True,
            "0000-0001": False,
            "0001-0002": False,
            "0999-1000": False,
            "2024-2025\n": False,
            "\n2024-2025": False,
            "2024-2025 ": False,
            ARABIC_INDIC: False,
            "2023-2025": False,
            "2025-2024": False,
            "2024-2024": False,
            "9999-10000": False,
            "": False,
            None: False,
        }
        for label, expected in cases.items():
            with self.subTest(label=label):
                self.assertIs(is_valid_season_label(label), expected)


class SeasonStartClampTests(TestCase):
    """Stored season starts that don't exist every year are clamped instead of raising."""

    def user_with_start(self, month, day):
        user = User.objects.create_user(f"u{month}_{day}", f"u{month}_{day}@example.com", "pw")
        UserProfile.objects.create(user=user, profile_confirmed=True, season_start_month=month, season_start_day=day)
        return User.objects.get(pk=user.pk)

    def test_leap_day_start_clamps_to_28_feb_in_non_leap_year(self):
        user = self.user_with_start(2, 29)
        start, end = get_season_bounds(2025, user)  # season 2025-2026: 28 Feb 2025 to 28 Feb 2026 (clamped)
        self.assertEqual((start.year, start.month, start.day), (2025, 2, 28))
        self.assertEqual((end.year, end.month, end.day), (2026, 2, 27))
        parsed_start, parsed_end = parse_season_string("2025-2026", user)
        self.assertEqual(parsed_start.date(), date(2025, 2, 28))
        self.assertEqual(parsed_end.date(), date(2026, 2, 27))

    def test_leap_day_start_uses_29_feb_in_leap_year(self):
        user = self.user_with_start(2, 29)
        parsed_start, parsed_end = parse_season_string("2023-2024", user)
        self.assertEqual(parsed_start.date(), date(2023, 2, 28))
        self.assertEqual(parsed_end.date(), date(2024, 2, 28))

    def test_get_season_dates_does_not_raise(self):
        user = self.user_with_start(2, 29)
        with mock.patch("activities.utils.seasons.timezone.localdate", return_value=date(2026, 2, 28)):
            start, end = get_season_dates(current=True, user=user)
            self.assertEqual(start.date(), date(2026, 2, 28))
            prior_start, _ = get_season_dates(current=False, user=user)
            self.assertEqual(prior_start.date(), date(2025, 2, 28))

    def test_get_season_for_activity_does_not_raise(self):
        user = self.user_with_start(2, 29)
        for when, expected in (
            (datetime(2026, 2, 27, 12, tzinfo=dt_timezone.utc), (2025, 2026)),
            (datetime(2026, 2, 28, 12, tzinfo=dt_timezone.utc), (2026, 2027)),
        ):
            activity = Activity(user=user, start_time=when)
            self.assertEqual(get_season_for_activity(activity), expected)

    def test_31_april_start_clamps_to_30_april(self):
        user = self.user_with_start(4, 31)
        start, _ = get_season_bounds(2025, user)
        self.assertEqual((start.month, start.day), (4, 30))
        self.assertEqual(parse_season_string("2025-2026", user)[0].date(), date(2025, 4, 30))

    def test_invalid_month_or_day_falls_back_to_default(self):
        for month, day in ((13, 1), (0, 1), (7, 0), (-1, 5)):
            with self.subTest(month=month, day=day):
                user = self.user_with_start(month, day)
                start, _ = get_season_bounds(2025, user)
                self.assertEqual((start.month, start.day), (7, 1))
                self.assertEqual(parse_season_string("2025-2026", user)[0].date(), date(2025, 7, 1))

    def test_default_start_unchanged(self):
        start, end = parse_season_string("2025-2026")
        self.assertEqual(start, datetime(2025, 7, 1))
        self.assertEqual(end, datetime(2026, 7, 1) - timedelta(microseconds=1))


# 1 July, 01:00 in Auckland; 30 June, 15:00 in Zurich
TURN_OF_SEASON = datetime(2026, 6, 30, 13, tzinfo=dt_timezone.utc)
OLD_SEASON, NEW_SEASON = "2025-2026", "2026-2027"


def clock(moment=TURN_OF_SEASON):
    return mock.patch("django.utils.timezone.now", return_value=moment)


def user_in(zone, **profile):
    user = User.objects.create_user(zone, f"{zone.replace('/', '-').lower()}@example.com", "pw")
    UserProfile.objects.create(user=user, timezone=zone, profile_confirmed=True, **profile)
    return user


@override_settings(PREMIUM_ENABLED=True)
class UsersDaySeasonTests(TestCase):
    """The current season is that of the date in the user's time zone."""

    def seasons(self, zone):
        user = user_in(zone)
        self.client.force_login(user)
        with clock():
            listed = self.client.get("/activities/").context["available_seasons"]
        return user, listed

    def test_old_activity_list(self):
        self.assertEqual(self.seasons("Pacific/Auckland")[1], [NEW_SEASON])
        self.assertEqual(self.seasons("Europe/Zurich")[1], [OLD_SEASON])

    def test_free_user_may_open_the_new_season_only(self):
        self.client.force_login(user_in("Pacific/Auckland"))
        with clock():
            opened = self.client.get(f"/activities/insights/{NEW_SEASON}/")
            refused = self.client.get(f"/activities/insights/{OLD_SEASON}/")

        self.assertEqual(opened.status_code, 200)
        self.assertRedirects(refused, "/premium/", fetch_redirect_response=False)


class UnreadableSeasonOnTheListTests(TestCase):
    """``/activities/?season=`` never fails on a season that cannot be read; it counts as none."""

    # A number no date can hold, a year below the first one, and digits int() reads but a label must not have
    LABELS = ("99999999999999999999-1", "1-1", MIXED_DIGITS)

    def test_no_season_filter(self):
        user = user_in("Pacific/Kiritimati", season_start_month=1, season_start_day=1)
        self.client.force_login(user)
        for premium_enabled in (True, False):
            for paying in (True, False):
                if paying:
                    grant_premium(user, source="test")
                else:
                    UserProfile.objects.filter(user=user).update(is_premium=False, premium_expires_at=None)
                for label in self.LABELS:
                    with self.subTest(label=label, flag=premium_enabled, paying=paying):
                        with override_settings(PREMIUM_ENABLED=premium_enabled):
                            response = self.client.get("/activities/", {"season": label})

                        self.assertEqual(response.status_code, 200)
                        self.assertIsNone(response.context["current_season_filter"])
