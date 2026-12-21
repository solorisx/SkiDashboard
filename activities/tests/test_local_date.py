"""Day-level logic uses the local date where the activity happened, not the UTC date."""

import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.test import TestCase
from django.urls import reverse

from activities.activity_parser import ActivityParser
from activities.models import Activity, Trip
from activities.trips import cluster_activities_into_trips
from core.premium import grant_premium
from core.models import UserProfile

TOKYO = ZoneInfo("Asia/Tokyo")


def tokyo(day, hour=8, minute=30):
    """A January 2026 moment in Tokyo; before 09:00 it is still the previous day in UTC."""
    return datetime(2026, 1, day, hour, minute, tzinfo=TOKYO)


class LocalDateTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.create(user=self.user, profile_confirmed=True, timezone="Europe/Zurich")

    def make_activity(self, when, tz="Asia/Tokyo", descent=4000):
        return Activity.objects.create(
            user=self.user,
            name="Ski day",
            timestamp=when,
            start_time=when,
            timezone=tz,
            total_elapsed_time=timedelta(hours=5),
            total_timer_time=timedelta(hours=4),
            total_distance=30000,
            total_descent=descent,
            start_position=Point(138.5, 36.7, srid=4326),
            sport_profile_name="AlpineSki",
        )

    def trip_dates(self):
        return list(Trip.objects.filter(user=self.user).order_by("start_date").values_list("start_date", "end_date"))


class LocalDateHelperTests(LocalDateTestCase):
    def test_uses_the_activity_timezone(self):
        from activities.utils.seasons import local_date

        activity = self.make_activity(tokyo(10))
        activity.refresh_from_db()

        self.assertEqual(local_date(activity), date(2026, 1, 10))

    def test_falls_back_to_the_profile_timezone(self):
        from activities.utils.seasons import local_date

        profile = self.user.userprofile
        profile.timezone = "Asia/Tokyo"
        profile.save()
        activity = self.make_activity(tokyo(10), tz="")
        activity.refresh_from_db()

        self.assertEqual(local_date(activity), date(2026, 1, 10))


class TripLocalDateTests(LocalDateTestCase):
    def test_gap_of_three_local_days_is_two_trips(self):
        # In UTC these are 10 and 12 January, a gap of only two days
        self.make_activity(tokyo(10, 15))
        self.make_activity(tokyo(13, 8))

        self.assertEqual(
            self.trip_dates(), [(date(2026, 1, 10), date(2026, 1, 10)), (date(2026, 1, 13), date(2026, 1, 13))]
        )

    def test_gap_of_two_local_days_is_one_trip(self):
        # In UTC these are 9 and 12 January, a gap of three days
        self.make_activity(tokyo(10, 8))
        self.make_activity(tokyo(12, 15))

        self.assertEqual(self.trip_dates(), [(date(2026, 1, 10), date(2026, 1, 12))])
        self.assertTrue(Trip.objects.get(user=self.user).auto_name.endswith("Jan 10-12, 2026"))

    def rename_trip(self, trip, start, end):
        Trip.objects.filter(pk=trip.pk).update(name="Powder week", name_modified=True, start_date=start, end_date=end)

    def test_renamed_trip_survives_a_date_shift(self):
        self.make_activity(tokyo(10))
        trip = Trip.objects.get(user=self.user)
        self.rename_trip(trip, date(2026, 1, 9), date(2026, 1, 9))  # dates as stored from UTC

        cluster_activities_into_trips(self.user)

        renamed = Trip.objects.get(user=self.user)
        self.assertEqual((renamed.pk, renamed.name), (trip.pk, "Powder week"))
        self.assertEqual((renamed.start_date, renamed.end_date), (date(2026, 1, 10), date(2026, 1, 10)))
        self.assertTrue(renamed.auto_name.endswith("Jan 10, 2026"))

    def test_one_trip_is_not_reused_for_two_clusters(self):
        first = self.make_activity(tokyo(10))
        second = self.make_activity(tokyo(20))
        first.refresh_from_db()
        trip = first.trip
        self.rename_trip(trip, date(2026, 1, 1), date(2026, 1, 2))
        Activity.objects.filter(user=self.user).update(trip=trip)

        cluster_activities_into_trips(self.user)

        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.trip_id, trip.pk)
        self.assertNotEqual(second.trip_id, trip.pk)
        self.assertEqual(Trip.objects.filter(user=self.user).count(), 2)

    def test_exact_date_match_wins_over_reuse(self):
        first = self.make_activity(tokyo(10))
        second = self.make_activity(tokyo(20))
        second.refresh_from_db()
        trip = second.trip
        self.rename_trip(trip, date(2026, 1, 20), date(2026, 1, 20))
        Activity.objects.filter(user=self.user).update(trip=trip)

        cluster_activities_into_trips(self.user)

        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(second.trip_id, trip.pk)
        self.assertNotEqual(first.trip_id, trip.pk)


class CalendarLocalDateTests(LocalDateTestCase):
    def test_heatmap_sums_descent_per_local_day(self):
        self.make_activity(tokyo(10), descent=1000)
        self.make_activity(tokyo(10, 14), descent=500)
        grant_premium(self.user, source="test")  # free users only see the current season
        self.client.force_login(self.user)

        response = self.client.get(reverse("activity_insights"))

        self.assertEqual(json.loads(response.context["calendar_data"]), {"2026-01-10": 1500})


class AssignCostLocalDateTests(LocalDateTestCase):
    @mock.patch("activities.activity_parser.has_seasonpass", return_value=False)
    @mock.patch("activities.activity_parser.get_daypass_price", return_value=None)
    def test_price_and_season_pass_use_the_local_date(self, get_price, has_pass):
        # Stored times come back from the database in UTC, as when an activity is reprocessed
        skiarea = SimpleNamespace(name="Test area")
        activity = mock.MagicMock(user=self.user, ski_area=skiarea, timezone="Asia/Tokyo")
        activity.start_time = tokyo(10).astimezone(ZoneInfo("UTC"))

        ActivityParser().assign_cost(activity)

        get_price.assert_called_once_with(skiarea, date(2026, 1, 10), self.user)
        has_pass.assert_called_once_with(self.user, skiarea, date(2026, 1, 10))
