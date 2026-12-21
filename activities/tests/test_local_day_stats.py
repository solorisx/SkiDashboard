"""Lift/piste day counts and the weekly lift chart follow the activity's local date."""

import json
import re
from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone
from unittest import mock
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, Point
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities.models import Lap, LiftRide, PisteRide
from activities.tests.test_season_access import make_activity
from activities.utils.seasons import local_dates
from core.models import UserProfile
from core.premium import grant_premium
from osm.models import Aerialway, Piste, SkiArea, Way

TOKYO = ZoneInfo("Asia/Tokyo")
COMPLETENESS = {"completion_percentage": 0}
SEASON = "2025-2026"


class LocalDayBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("skier", "skier@example.com", "pw")
        cls.profile = UserProfile.objects.create(user=cls.user, profile_confirmed=True)
        grant_premium(cls.user, source="test")
        cls.area = SkiArea.objects.create(osm_id=1, name="Test Area")
        lift_way = Way.objects.create(osm_id=100)
        piste_way = Way.objects.create(osm_id=200)
        cls.area.ways.add(lift_way, piste_way)
        cls.lift = Aerialway.objects.create(aerialway="chair_lift", name="Test Lift", way=lift_way)
        # Pistes need a geometry (over 100 m long) to be listed for a ski area
        line = LineString((7.1, 46.5), (7.11, 46.5), srid=4326)
        cls.piste = Piste.objects.create(name="Test Piste", way=piste_way, piste_type="downhill", geom=line)

    def setUp(self):
        self.count = 0
        self.client.force_login(self.user)
        for target in (
            "activities.views.lift_insights.calculate_ski_area_completeness",
            "activities.views.piste_insights.calculate_ski_area_piste_completeness",
            "activities.utils.completeness.calculate_ski_area_piste_completeness",
        ):
            patcher = mock.patch(target, return_value=COMPLETENESS)
            patcher.start()
            self.addCleanup(patcher.stop)

    def add_activity(self, when, tz="Asia/Tokyo", rides=1):
        """An activity starting at the aware datetime ``when`` with ``rides`` lift and piste rides."""
        self.count += 1
        activity = make_activity(self.user, when.astimezone(dt_timezone.utc), self.count)
        activity.timezone = tz
        activity.ski_area = self.area
        activity.save()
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
        for _ in range(rides):
            LiftRide.objects.create(lap=lap, aerialway=self.lift, uphill=True, timestamp=when)
            PisteRide.objects.create(lap=lap, piste=self.piste, timestamp=when)
        return activity

    def lift_stats(self, *args):
        name = "ski_area_completeness_detail_season" if args else "ski_area_completeness_detail"
        response = self.client.get(reverse(name, args=[self.area.id, *args]))
        return response.context["ridden_lifts_with_stats"][0]

    def piste_stats(self, *args):
        name = "ski_area_piste_completeness_detail_season" if args else "ski_area_piste_completeness_detail"
        response = self.client.get(reverse(name, args=[self.area.id, *args]))
        return response.context["ridden_pistes_with_stats"][0]

    def weekly(self, *args):
        name = "lift_insights_season" if args else "lift_insights"
        return json.loads(self.client.get(reverse(name, args=args)).context["weekly_lifts"])


class LocalDatesTests(LocalDayBase):
    def test_tokyo_date_in_one_query(self):
        ids = [self.add_activity(datetime(2026, 1, 10, 8, 30, tzinfo=TOKYO)).pk for _ in range(3)]
        with self.assertNumQueries(1):
            dates = local_dates(ids)
        self.assertEqual(dates, {pk: date(2026, 1, 10) for pk in ids})

    def test_empty_timezone_falls_back_to_profile_then_utc(self):
        when = datetime(2026, 1, 9, 23, 30, tzinfo=dt_timezone.utc)
        activity = self.add_activity(when, tz="")
        self.assertEqual(local_dates([activity.pk]), {activity.pk: date(2026, 1, 9)})
        self.profile.timezone = "Asia/Tokyo"
        self.profile.save()
        self.assertEqual(local_dates([activity.pk]), {activity.pk: date(2026, 1, 10)})


class UniqueDaysTests(LocalDayBase):
    def assert_unique_days(self, expected):
        for label, stats in (("lift", self.lift_stats), ("piste", self.piste_stats)):
            for args in ((), (SEASON,)):
                with self.subTest(page=label, season=args):
                    self.assertEqual(stats(*args)["unique_days"], expected)

    def test_two_runs_on_one_local_day(self):
        # 08:30 local is the previous day in UTC, 16:00 local is the same day
        self.add_activity(datetime(2026, 1, 10, 8, 30, tzinfo=TOKYO))
        self.add_activity(datetime(2026, 1, 10, 16, tzinfo=TOKYO))
        self.assert_unique_days(1)

    def test_two_utc_dates_on_one_local_day(self):
        self.add_activity(datetime(2026, 1, 9, 23, 30, tzinfo=dt_timezone.utc))
        self.add_activity(datetime(2026, 1, 10, 3, tzinfo=dt_timezone.utc))
        self.assert_unique_days(1)

    def test_two_local_days_on_one_utc_date(self):
        self.add_activity(datetime(2026, 1, 10, 16, tzinfo=TOKYO))
        self.add_activity(datetime(2026, 1, 11, 8, 30, tzinfo=TOKYO))
        self.assert_unique_days(2)

    def test_ride_counts_and_first_last_ride(self):
        first = datetime(2026, 1, 10, 8, 30, tzinfo=TOKYO)
        last = datetime(2026, 1, 11, 8, 30, tzinfo=TOKYO)
        self.add_activity(first, rides=2)
        self.add_activity(last)
        for stats in (self.lift_stats(), self.piste_stats()):
            self.assertEqual(
                (stats["total_rides"], stats["first_ride"], stats["last_ride"], stats["unique_days"]),
                (3, first, last, 2),
            )


class WeeklyLiftTests(LocalDayBase):
    def test_monday_morning_counts_in_the_new_week(self):
        self.add_activity(datetime(2026, 1, 12, 8, tzinfo=TOKYO), rides=2)
        self.add_activity(datetime(2026, 1, 8, 10, tzinfo=TOKYO))
        expected = [{"week": "Jan 05", "count": 1}, {"week": "Jan 12", "count": 2}]
        for args in ((), (SEASON,)):
            with self.subTest(season=args):
                self.assertEqual(self.weekly(*args), expected)

    def test_labels_carry_the_year_when_the_range_exceeds_one_year(self):
        self.add_activity(datetime(2025, 1, 7, 10, tzinfo=TOKYO))
        self.add_activity(datetime(2026, 1, 13, 10, tzinfo=TOKYO))
        self.assertEqual([row["week"] for row in self.weekly()], ["Jan 06 2025", "Jan 12 2026"])

    def test_activity_ids_are_not_sent_to_the_database(self):
        for day in (8, 9):
            self.add_activity(datetime(2026, 1, day, 10, tzinfo=TOKYO))
        with CaptureQueriesContext(connection) as queries:
            self.weekly()
        id_list = re.compile(r'"activities_activity"\."id" IN \(\d')
        self.assertEqual([q["sql"] for q in queries if id_list.search(q["sql"])], [])

    def test_no_rides(self):
        self.assertEqual(self.weekly(), [])


class QueryCountTests(LocalDayBase):
    def test_query_count_does_not_grow_with_activities(self):
        urls = [
            reverse("lift_insights"),
            reverse("ski_area_completeness_detail", args=[self.area.id]),
            reverse("ski_area_piste_completeness_detail", args=[self.area.id]),
        ]

        def count_queries(url):
            self.client.get(url)  # warm up session and caches
            with CaptureQueriesContext(connection) as queries:
                self.client.get(url)
            return len(queries)

        start = datetime(2025, 12, 1, 10, tzinfo=TOKYO)
        for i in range(12):  # the detail pages list the 10 latest activities
            self.add_activity(start + timedelta(days=i))
        few = {url: count_queries(url) for url in urls}
        for i in range(12, 30):
            self.add_activity(start + timedelta(days=i))

        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(count_queries(url), few[url])


class RecordRowTests(LocalDayBase):
    def test_record_rows_load_no_geometry(self):
        self.add_activity(datetime(2026, 1, 10, 10, tzinfo=TOKYO))
        lift = self.client.get(reverse("lift_insights")).context
        piste = self.client.get(reverse("piste_insights")).context
        records = [
            lift["most_unique_lifts_day"][0],
            piste["best_single_day_activity"][0],
            piste["most_unique_pistes_day"][0],
        ]
        for record in records:
            self.assertIn("geom", record.get_deferred_fields())

    def test_best_single_day_loads_only_what_the_page_shows(self):
        activity = self.add_activity(datetime(2026, 1, 10, 10, tzinfo=TOKYO))
        activity.num_lift_rides = 1
        activity.save()
        record = self.client.get(reverse("lift_insights")).context["best_single_day_activity"]
        deferred = record.get_deferred_fields()
        self.assertLessEqual({"total_distance", "start_position", "ski_area_id"}, deferred)
        self.assertFalse(deferred & {"name", "start_time", "timezone", "num_lift_rides"})
