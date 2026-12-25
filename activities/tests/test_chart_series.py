"""Chart series must not be multiplied by the number of badges an activity has."""

import io
import json
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.test import TestCase
from django.urls import reverse

from activities.models import Activity, ActivityBadge, Badge
from core.models import UserProfile
from core.premium import grant_premium
from osm.models import SkiArea


def make_activity(user, when, strava_id, **kwargs):
    defaults = {
        "user": user,
        "name": "Ski day",
        "strava_id": strava_id,
        "timestamp": when,
        "start_time": when,
        "total_elapsed_time": timedelta(hours=5),
        "total_timer_time": timedelta(hours=4),
        "total_distance": 30000,
        "start_position": Point(7.1, 46.5, srid=4326),
        "sport_profile_name": "AlpineSki",
    }
    return Activity.objects.create(**{**defaults, **kwargs})


def utc(*args):
    return datetime(*args, tzinfo=dt_timezone.utc)


class ChartSeriesBadgeJoinTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.create(user=self.user, profile_confirmed=True)
        grant_premium(self.user, source="test")
        self.client.force_login(self.user)

        area = SkiArea.objects.create(name="Verbier", osm_id=1)
        self.a = make_activity(self.user, utc(2026, 1, 10, 10), 1, total_descent=1000, num_lift_rides=5, ski_area=area)
        self.b = make_activity(self.user, utc(2026, 1, 12, 10), 2, total_descent=500, num_lift_rides=3, ski_area=area)
        for step in (25, 50, 75):
            badge = Badge.objects.create(natural_key=f"AREA:1:LIFTS:{step}", name=f"Badge {step}", description="Test")
            ActivityBadge.objects.create(activity=self.a, badge=badge)

    def test_insights_monthly_row(self):
        resp = self.client.get(reverse("activity_insights_season", args=["2025-2026"]))

        january = next(m for m in json.loads(resp.context["monthly_stats"]) if m["month"] == "Jan 2026")
        self.assertEqual(january, {"month": "Jan 2026", "count": 2, "descent": 1500, "lifts": 8})

    def test_dashboard_chart_series(self):
        resp = self.client.get("/home/")

        self.assertEqual(sum(week["descent"] for week in resp.context["weekly_current"]), 1500)
        self.assertEqual(resp.context["area_breakdown"], [{"name": "Verbier", "descent": 1500}])

    def test_share_image_monthly_descent(self):
        with mock.patch(
            "activities.utils.image_generator.generate_season_share_image_bytes", return_value=io.BytesIO(b"png")
        ) as generate:
            resp = self.client.get(reverse("generate_season_share_image", args=["2025-2026"]))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(generate.call_args.kwargs["monthly_stats"], [{"month": "Jan", "descent": 1500}])

    def test_activity_list_keeps_badge_counts(self):
        resp = self.client.get(reverse("activity_list"), {"season": "2025-2026"})

        counts = {activity.pk: activity.badge_count for activity in resp.context["page_obj"]}
        self.assertEqual(counts, {self.a.pk: 3, self.b.pk: 0})
