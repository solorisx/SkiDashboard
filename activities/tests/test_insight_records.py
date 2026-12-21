"""Records and top ski areas on the lift and piste insights pages."""

from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities.models import Lap, LiftRide, PisteRide
from activities.tests.test_season_access import make_activity
from core.models import UserProfile
from core.premium import grant_premium
from osm.models import Aerialway, Piste, SkiArea, Way

START = datetime(2025, 12, 1, 10, tzinfo=dt_timezone.utc)
SEASON = "2025-2026"
PAGES = ("lift_insights", "piste_insights")


class InsightsBase(TestCase):
    percentages: dict = {}

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.create(user=cls.user, profile_confirmed=True)
        grant_premium(cls.user, source="test")
        cls.area = SkiArea.objects.create(osm_id=1, name="Test Area")
        cls.lifts = [
            Aerialway.objects.create(aerialway="chair_lift", name=f"Lift {i}", way=Way.objects.create(osm_id=100 + i))
            for i in range(3)
        ]
        cls.pistes = [Piste.objects.create(name=f"Piste {i}", way=Way.objects.create(osm_id=200 + i)) for i in range(3)]

    def setUp(self):
        self.count = 0
        self.client.force_login(self.user)
        self.patch_completeness("lift_insights.calculate_ski_area_completeness")
        self.patch_completeness("piste_insights.calculate_ski_area_piste_completeness")

    def patch_completeness(self, target):
        patcher = mock.patch(f"activities.views.{target}", side_effect=self.completeness)
        patcher.start()
        self.addCleanup(patcher.stop)

    def completeness(self, user, ski_area, season=None):
        return {"completion_percentage": self.percentages.get(ski_area.name, 0)}

    def add_day(self, when, area=None, rides=(0,)):
        """One activity with a lap holding a lift ride and a piste ride for each index in ``rides``."""
        self.count += 1
        activity = make_activity(self.user, when, self.count)
        activity.ski_area = area or self.area
        activity.num_lift_rides = len(rides)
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
        for index in rides:
            LiftRide.objects.create(lap=lap, aerialway=self.lifts[index], uphill=True, timestamp=when)
            PisteRide.objects.create(lap=lap, piste=self.pistes[index], timestamp=when)
        return activity


class RecordTests(InsightsBase):
    def test_record_is_found_among_all_activities(self):
        for i in range(1, 60):
            self.add_day(START + timedelta(days=i))
        # The oldest day, stored last, so an arbitrary first 50 rows do not contain it
        record = self.add_day(START, rides=(0, 0, 1, 2))

        lift = self.client.get(reverse("lift_insights")).context
        piste = self.client.get(reverse("piste_insights")).context
        self.assertEqual(lift["most_unique_lifts_day"], (record, 3))
        self.assertEqual(piste["best_single_day_activity"], (record, 4))
        self.assertEqual(piste["most_unique_pistes_day"], (record, 3))

    def test_tie_goes_to_the_latest_day(self):
        latest = self.add_day(START + timedelta(days=2))
        self.add_day(START)

        lift = self.client.get(reverse("lift_insights")).context
        piste = self.client.get(reverse("piste_insights")).context
        self.assertEqual(lift["most_unique_lifts_day"], (latest, 1))
        self.assertEqual(piste["best_single_day_activity"], (latest, 1))
        self.assertEqual(piste["most_unique_pistes_day"], (latest, 1))

    def test_records_respect_season(self):
        self.add_day(START - timedelta(days=365), rides=(0, 1, 2))
        current = self.add_day(START)

        lift = self.client.get(reverse("lift_insights_season", args=[SEASON])).context
        piste = self.client.get(reverse("piste_insights_season", args=[SEASON])).context
        self.assertEqual(lift["most_unique_lifts_day"], (current, 1))
        self.assertEqual(piste["best_single_day_activity"], (current, 1))
        self.assertEqual(piste["most_unique_pistes_day"], (current, 1))

    def test_no_record_without_rides(self):
        self.add_day(START, rides=())

        lift = self.client.get(reverse("lift_insights")).context
        piste = self.client.get(reverse("piste_insights")).context
        self.assertIsNone(lift["most_unique_lifts_day"])
        self.assertIsNone(piste["best_single_day_activity"])
        self.assertIsNone(piste["most_unique_pistes_day"])

    def test_query_count_does_not_grow_with_activities(self):
        # The season selector's own queries (activities/utils/seasons.py) are not what this measures
        for page in PAGES:
            patcher = mock.patch(f"activities.views.{page}.get_seasons", return_value=[SEASON])
            patcher.start()
            self.addCleanup(patcher.stop)

        def count_queries(url_name):
            self.client.get(reverse(url_name))  # warm up session and caches
            with CaptureQueriesContext(connection) as queries:
                self.client.get(reverse(url_name))
            return len(queries)

        for i in range(5):
            self.add_day(START + timedelta(days=i))
        few = {page: count_queries(page) for page in PAGES}
        for i in range(5, 20):
            self.add_day(START + timedelta(days=i))

        for page in PAGES:
            with self.subTest(page=page), self.assertNumQueries(few[page]):
                self.client.get(reverse(page))


class TopSkiAreaTests(InsightsBase):
    def setUp(self):
        super().setUp()
        # Area i gets i + 1 visits this season, and the more visited an area, the less complete it is
        self.areas = [SkiArea.objects.create(osm_id=10 + i, name=f"Area {i:02}") for i in range(12)]
        self.percentages = {area.name: 100 - i for i, area in enumerate(self.areas)}
        for i, area in enumerate(self.areas):
            for n in range(i + 1):
                self.add_day(START + timedelta(days=n), area=area)
        # Visits in another season must not count
        for n in range(20):
            self.add_day(START - timedelta(days=365 + n), area=self.areas[0])

    def test_most_visited_areas_are_listed_by_completeness(self):
        for page in PAGES:
            with self.subTest(page=page):
                context = self.client.get(reverse(f"{page}_season", args=[SEASON])).context
                shown = context["ski_area_completeness"]
                self.assertEqual([row["ski_area"] for row in shown], self.areas[2:])
                self.assertEqual([row["visit_count"] for row in shown], list(range(3, 13)))
                self.assertEqual(context["total_ski_areas"], 12)

    def test_overall_percentage_is_not_in_the_context(self):
        for page in PAGES:
            with self.subTest(page=page):
                context = self.client.get(reverse(page)).context
                self.assertEqual(context["overall_completeness"], {"total_ski_areas": 12})
