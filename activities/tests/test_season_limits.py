"""A season starts and ends at midnight in the user's time zone on the pages and in the completeness figures."""

from datetime import date, datetime
from unittest import mock
from zoneinfo import ZoneInfo

from django.test import RequestFactory
from django.urls import reverse

from activities.tests.test_local_day_stats import LocalDayBase
from activities.utils.completeness import calculate_ski_area_completeness, calculate_ski_area_piste_completeness
from activities.views.api import home_stats

ZONES = ("Europe/Zurich", "America/Denver")
SEASON = "2025-2026"
XHR = {"X-Requested-With": "XMLHttpRequest"}


class SeasonLimitTests(LocalDayBase):
    def setUp(self):
        super().setUp()
        mock.patch.stopall()  # the base class replaces the completeness figures
        patcher = mock.patch("activities.utils.seasons.user_today", return_value=date(2026, 1, 10))
        patcher.start()
        self.addCleanup(patcher.stop)

    def use_zone(self, zone):
        self.profile.timezone = zone
        self.profile.save()
        self.user.refresh_from_db()
        self.client.force_login(self.user)
        return ZoneInfo(zone)

    def rides_at_both_limits(self, zone):
        """One ride just inside and one just outside each end of the 2025-2026 season, at local time."""
        tz = self.use_zone(zone)
        inside = [datetime(2025, 7, 1, 0, 30, tzinfo=tz), datetime(2026, 6, 30, 23, 30, tzinfo=tz)]
        outside = [datetime(2025, 6, 30, 23, 30, tzinfo=tz), datetime(2026, 7, 1, 0, 30, tzinfo=tz)]
        ids = set()
        for when in inside + outside:
            activity = self.add_activity(when, tz=zone)
            activity.total_descent = 100 if when in inside else 1  # tells inside from outside in the sums
            activity.save()
            if when in inside:
                ids.add(activity.pk)
        return ids

    def test_activity_list(self):
        for zone in ZONES:
            with self.subTest(zone):
                self.user.activity_set.all().delete()
                ids = self.rides_at_both_limits(zone)
                response = self.client.get(reverse("activity_list"), {"season": SEASON})
                self.assertEqual({a.pk for a in response.context["page_obj"]}, ids)

    def test_insights(self):
        for zone in ZONES:
            with self.subTest(zone):
                self.user.activity_set.all().delete()
                ids = self.rides_at_both_limits(zone)
                context = self.client.get(reverse("activity_insights_season", args=[SEASON])).context
                self.assertEqual({a.pk for a in context["recent_activities"]}, ids)
                self.assertEqual(context["overall_stats"]["ski_days"], 2)
                self.assertEqual(context["prior_season_stats"]["total_descent"], 1)

    def test_season_stats_and_home_stats(self):
        for zone in ZONES:
            with self.subTest(zone):
                self.user.activity_set.all().delete()
                self.rides_at_both_limits(zone)
                stats = self.client.get(reverse("season_stats_api"), headers=XHR).json()
                self.assertEqual(stats["total_stats"]["total_descent"], 200)
                request = RequestFactory().get("/")
                request.user = self.user
                home = home_stats(request)
                self.assertEqual(home["total_stats"]["total_descent"], 200)
                self.assertEqual(home["prev_stats"]["total_descent"], 1)

    def test_home_stats_shows_the_latest_season_by_the_local_date(self):
        # 30 June in Denver is 1 July in UTC
        tz = self.use_zone("America/Denver")
        self.add_activity(datetime(2025, 6, 30, 20, 0, tzinfo=tz), tz="America/Denver")
        request = RequestFactory().get("/")
        request.user = self.user
        home = home_stats(request)
        self.assertEqual((home["season"], home["total_stats"]["total_num_activities"]), ("2024-2025", 1))

    def test_completeness(self):
        for zone in ZONES:
            tz = ZoneInfo(zone)
            for when, season in (
                (datetime(2025, 7, 1, 0, 30, tzinfo=tz), SEASON),
                (datetime(2025, 6, 30, 23, 30, tzinfo=tz), "2024-2025"),
            ):
                with self.subTest(zone=zone, season=season):
                    self.user.activity_set.all().delete()
                    self.use_zone(zone)
                    self.add_activity(when, tz=zone)
                    for year, ridden in ((season, 1), ("2024-2025" if season == SEASON else SEASON, 0)):
                        lifts = calculate_ski_area_completeness(self.user, self.area, force_calc=True, season=year)
                        pistes = calculate_ski_area_piste_completeness(
                            self.user, self.area, force_calc=True, season=year
                        )
                        self.assertEqual(lifts["total_ridden"], ridden)
                        self.assertEqual(len(pistes["pistes_ridden"]), ridden)
