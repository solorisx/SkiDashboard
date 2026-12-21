""" "Ski Days" counts distinct local calendar days, not activities."""

import io
import json
from datetime import date
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from activities.models import Activity, Trip
from activities.tests.test_chart_series import make_activity, utc
from activities.utils.seasons import count_ski_days
from core.models import UserProfile
from core.premium import grant_premium


class SkiDaysBase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.create(user=self.user, profile_confirmed=True, timezone="Europe/Zurich")
        grant_premium(self.user, source="test")
        self.client.force_login(self.user)

    def add(self, *when, **kwargs):
        activity = make_activity(self.user, utc(*when), Activity.objects.count() + 1, **kwargs)
        return activity


class CountSkiDaysTests(SkiDaysBase):
    def count(self):
        return count_ski_days(Activity.objects.filter(user=self.user))

    def test_two_activities_on_one_local_day_count_once(self):
        self.add(2026, 1, 10, 9)
        self.add(2026, 1, 10, 13)

        self.assertEqual(self.count(), 1)

    def test_activities_either_side_of_local_midnight_count_twice(self):
        # 23:30 on 10 January and 00:30 on 11 January in Zurich; both are 10 January in UTC
        self.add(2026, 1, 10, 22, 30)
        self.add(2026, 1, 10, 23, 30)

        self.assertEqual(self.count(), 2)

    def test_no_activities(self):
        self.assertEqual(self.count(), 0)

    def test_single_query(self):
        self.add(2026, 1, 10, 9)
        self.add(2026, 1, 11, 9, timezone="America/Denver")

        with self.assertNumQueries(1):
            self.assertEqual(self.count(), 2)


class SkiDaysViewTests(SkiDaysBase):
    def setUp(self):
        super().setUp()
        # This season: three activities on two days. Prior season: two activities on one day.
        self.activities = [self.add(2026, 1, 10, 9), self.add(2026, 1, 10, 13), self.add(2026, 1, 11, 9)]
        self.add(2025, 1, 10, 9)
        self.add(2025, 1, 10, 13)

    def test_dashboard(self):
        resp = self.client.get("/home/")

        self.assertEqual(resp.context["total_stats"]["total_ski_days"], 2)
        self.assertEqual(resp.context["total_stats"]["total_num_activities"], 3)
        self.assertEqual(resp.context["prev_stats"]["total_ski_days"], 1)
        self.assertEqual(resp.context["deltas"]["days"], "+1")
        self.assertContains(resp, "2 days on snow")
        self.assertContains(resp, '<div class="kpi-value" id="kpiDays">2</div>', html=True)

    def test_insights(self):
        resp = self.client.get(reverse("activity_insights_season", args=["2025-2026"]))

        self.assertEqual(resp.context["overall_stats"]["total_activities"], 3)
        self.assertEqual(resp.context["overall_stats"]["ski_days"], 2)
        self.assertEqual(resp.context["prior_season_stats"]["ski_days"], 1)
        january = next(m for m in json.loads(resp.context["monthly_stats"]) if m["month"] == "Jan 2026")
        self.assertEqual(january["count"], 2)
        self.assertRegex(resp.content.decode(), r">Ski Days</td>\s*<td[^>]*>2</td>\s*<td[^>]*>1</td>")

    def test_insights_month_follows_the_local_date(self):
        # 00:30 on 1 February in Zurich, still 31 January in UTC
        self.add(2026, 1, 31, 23, 30)

        resp = self.client.get(reverse("activity_insights_season", args=["2025-2026"]))

        counts = {m["month"]: m["count"] for m in json.loads(resp.context["monthly_stats"])}
        self.assertEqual((counts["Jan 2026"], counts["Feb 2026"]), (2, 1))

    def test_share_image(self):
        with mock.patch(
            "activities.utils.image_generator.generate_season_share_image_bytes", return_value=io.BytesIO(b"png")
        ) as generate:
            self.client.get(reverse("generate_season_share_image", args=["2025-2026"]))

        stats = generate.call_args.kwargs["stats"]
        self.assertEqual((stats["ski_days"], stats["total_activities"]), (2, 3))

    def test_share_image_draws_ski_days(self):
        from activities.utils import image_generator

        drawn = []
        real_text = image_generator.ImageDraw.ImageDraw.text

        def record(draw, xy, text, *args, **kwargs):
            drawn.append(text)
            return real_text(draw, xy, text, *args, **kwargs)

        with mock.patch.object(image_generator.ImageDraw.ImageDraw, "text", record):
            self.client.get(reverse("generate_season_share_image", args=["2025-2026"]))

        self.assertEqual(drawn[drawn.index("Ski Days") - 1], "2")

    def test_trip_detail(self):
        trip = Trip.objects.create(
            user=self.user, name="Trip", start_date=date(2026, 1, 10), end_date=date(2026, 1, 11)
        )
        Activity.objects.filter(pk__in=[a.pk for a in self.activities]).update(trip=trip)

        resp = self.client.get(reverse("trip_detail", args=[trip.pk]))

        self.assertEqual(resp.context["ski_days"], 2)
        self.assertRegex(resp.content.decode(), r">2</div>\s*<small[^>]*>Ski Days</small>")
