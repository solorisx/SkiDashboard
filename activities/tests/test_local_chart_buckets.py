"""Monthly and weekly chart buckets and share image days follow the activity's local date."""

import io
import json
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from unittest import mock
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities.tests.test_chart_series import make_activity
from core.models import UserProfile
from core.premium import grant_premium
from osm.models import SkiArea

TOKYO = ZoneInfo("Asia/Tokyo")
SEASON = "2025-2026"
SHARE_IMAGE = "activities.utils.image_generator.generate_season_share_image_bytes"


class ChartBucketBase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.create(user=self.user, profile_confirmed=True)
        grant_premium(self.user, source="test")
        self.client.force_login(self.user)
        self.area = SkiArea.objects.create(name="Test Area", osm_id=1)
        self.count = 0

    def add(self, when, descent=1000, rides=5, area=None):
        """An activity in Tokyo starting at the aware datetime ``when``."""
        self.count += 1
        when = when.astimezone(dt_timezone.utc)
        return make_activity(
            self.user,
            when,
            self.count,
            timezone="Asia/Tokyo",
            total_descent=descent,
            num_lift_rides=rides,
            ski_area=area or self.area,
        )

    def insights(self, season=SEASON):
        url = reverse("activity_insights_season", args=[season]) if season else reverse("activity_insights")
        return self.client.get(url).context

    def months(self, season=SEASON):
        return {m["month"]: m for m in json.loads(self.insights(season)["monthly_stats"])}

    def share_kwargs(self):
        with mock.patch(SHARE_IMAGE, return_value=io.BytesIO(b"png")) as generate:
            self.client.get(reverse("generate_season_share_image", args=[SEASON]))
        return generate.call_args.kwargs


class InsightsMonthTests(ChartBucketBase):
    def test_first_morning_of_the_month_is_in_that_month(self):
        self.add(datetime(2026, 2, 1, 7, tzinfo=TOKYO))  # 31 January in UTC

        for season in (SEASON, None):
            with self.subTest(season=season):
                months = self.months(season)
                self.assertEqual(months["Feb 2026"], {"month": "Feb 2026", "count": 1, "descent": 1000, "lifts": 5})
                if "Jan 2026" in months:
                    self.assertEqual(months["Jan 2026"]["descent"], 0)

    def test_monthly_sums_equal_the_season_totals(self):
        self.add(datetime(2026, 1, 15, 10, tzinfo=TOKYO), descent=700, rides=2)
        self.add(datetime(2026, 2, 1, 7, tzinfo=TOKYO), descent=300, rides=4)
        # Local 1 July, but 30 June in UTC, so the season filter puts it in the season before
        self.add(datetime(2025, 7, 1, 7, tzinfo=TOKYO), descent=200, rides=1)

        for season in (SEASON, "2024-2025", None):
            with self.subTest(season=season):
                context = self.insights(season)
                months = json.loads(context["monthly_stats"])
                totals = context["overall_stats"]
                self.assertEqual(sum(m["descent"] for m in months), totals["total_descent"])
                self.assertEqual(sum(m["lifts"] for m in months), totals["total_lift_rides"])
                self.assertEqual(sum(m["count"] for m in months), totals["ski_days"])

    def test_months_are_in_calendar_order(self):
        self.add(datetime(2025, 12, 10, 10, tzinfo=TOKYO))
        self.add(datetime(2026, 2, 10, 10, tzinfo=TOKYO))

        months = list(self.months(None))

        self.assertEqual(months, sorted(months, key=lambda m: datetime.strptime(m, "%b %Y")))
        self.assertEqual(months[:3], ["Dec 2025", "Jan 2026", "Feb 2026"])


class ShareImageTests(ChartBucketBase):
    def test_monthly_descent_uses_local_months_in_order(self):
        self.add(datetime(2026, 2, 1, 7, tzinfo=TOKYO), descent=300)
        self.add(datetime(2025, 12, 10, 10, tzinfo=TOKYO), descent=200)

        self.assertEqual(
            self.share_kwargs()["monthly_stats"], [{"month": "Dec", "descent": 200}, {"month": "Feb", "descent": 300}]
        )

    def test_top_ski_area_days_are_local_days(self):
        # 08:30 and 12:00 on 1 February in Tokyo; 31 January and 1 February in UTC
        self.add(datetime(2026, 1, 31, 23, 30, tzinfo=dt_timezone.utc))
        self.add(datetime(2026, 2, 1, 3, tzinfo=dt_timezone.utc))

        self.assertEqual(self.share_kwargs()["top_ski_areas"], [{"ski_area__name": "Test Area", "count": 1}])

    def test_top_five_ski_areas_by_days(self):
        for i in range(6):
            area = SkiArea.objects.create(name=f"Area {i}", osm_id=10 + i)
            for day in range(i + 1):
                self.add(datetime(2026, 1, 1 + day, 10, tzinfo=TOKYO), area=area)

        top = self.share_kwargs()["top_ski_areas"]

        self.assertEqual(
            [(a["ski_area__name"], a["count"]) for a in top], [(f"Area {i}", i + 1) for i in (5, 4, 3, 2, 1)]
        )


class DashboardWeekTests(ChartBucketBase):
    @mock.patch("activities.utils.seasons.timezone.localdate", return_value=datetime(2026, 1, 20).date())
    def test_monday_morning_counts_in_the_new_week(self, _today):
        self.add(datetime(2026, 1, 12, 8, tzinfo=TOKYO), descent=800)  # Sunday in UTC
        self.add(datetime(2025, 1, 13, 8, tzinfo=TOKYO), descent=600)  # Sunday in UTC, prior season

        context = self.client.get("/home/").context

        # Offsets are days from the season start (1 July) to the week's Monday
        self.assertEqual(context["weekly_current"], [{"offset": 195, "descent": 800}])
        self.assertEqual(context["weekly_prior"], [{"offset": 196, "descent": 600}])


class QueryCountTests(ChartBucketBase):
    def test_query_count_does_not_grow_with_activities(self):
        urls = [
            "/home/",
            reverse("activity_insights"),
            reverse("activity_insights_season", args=[SEASON]),
            reverse("generate_season_share_image", args=[SEASON]),
        ]

        def count_queries(url):
            with mock.patch(SHARE_IMAGE, return_value=io.BytesIO(b"png")):
                self.client.get(url)  # warm up session and caches
                with CaptureQueriesContext(connection) as queries:
                    self.assertEqual(self.client.get(url).status_code, 200)
            return len(queries)

        start = datetime(2025, 12, 1, 10, tzinfo=TOKYO)
        for i in range(6):
            self.add(start + timedelta(days=i))
        few = {url: count_queries(url) for url in urls}
        for i in range(6, 20):
            self.add(start + timedelta(days=i))

        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(count_queries(url), few[url])
