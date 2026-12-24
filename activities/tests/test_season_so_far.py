"""The dashboard compares a running season with the one before up to the same day."""

from datetime import date, datetime
from datetime import timezone as dt_timezone
from unittest import mock

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from activities.models import Activity
from activities.utils.seasons import last_season_until, until_day
from core.models import UserProfile
from cost.models import SeasonPass
from osm.models import SkiArea

from .test_dashboard import make_activity


def utc(*args):
    return datetime(*args, tzinfo=dt_timezone.utc)


class SeasonSoFarTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        self.profile = UserProfile.objects.create(user=self.user, profile_confirmed=True, timezone="Europe/Zurich")
        self.client.force_login(self.user)
        self.today(utc(2026, 12, 24, 12))
        self.number = 0

    def today(self, now):
        patcher = mock.patch("django.utils.timezone.now", return_value=now)
        patcher.start()
        self.addCleanup(patcher.stop)

    def day(self, *when, area=None, **fields):
        self.number += 1
        activity = make_activity(self.user, utc(*when), self.number)
        Activity.objects.filter(pk=activity.pk).update(ski_area=area, num_lift_rides=10, **fields)
        return activity


class LastSeasonUntilTests(SeasonSoFarTestCase):
    def until(self, now, start=(2026, 7, 1), month=7, day=1, zone="Europe/Zurich"):
        UserProfile.objects.filter(pk=self.profile.pk).update(
            season_start_month=month, season_start_day=day, timezone=zone
        )
        with mock.patch("django.utils.timezone.now", return_value=now):
            return last_season_until(User.objects.get(pk=self.user.pk), datetime(*start))

    def test_the_same_day_a_year_earlier(self):
        cases = {
            "first day": (utc(2026, 7, 1, 12), (2026, 7, 1), date(2025, 7, 1)),
            "31 December": (utc(2026, 12, 31, 12), (2026, 7, 1), date(2025, 12, 31)),
            "1 January": (utc(2027, 1, 1, 12), (2026, 7, 1), date(2026, 1, 1)),
            "28 February": (utc(2027, 2, 28, 12), (2026, 7, 1), date(2026, 2, 28)),
            "1 March": (utc(2027, 3, 1, 12), (2026, 7, 1), date(2026, 3, 1)),
            "leap 28 February": (utc(2028, 2, 28, 12), (2027, 7, 1), date(2027, 2, 28)),
            "29 February": (utc(2028, 2, 29, 12), (2027, 7, 1), date(2027, 2, 28)),
            "leap 1 March": (utc(2028, 3, 1, 12), (2027, 7, 1), date(2027, 3, 1)),
            "28 February after a leap year": (utc(2029, 2, 28, 12), (2028, 7, 1), date(2028, 2, 28)),
            "last day": (utc(2027, 6, 30, 12), (2026, 7, 1), date(2026, 6, 30)),
        }
        for name, (now, start, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.until(now, start), expected)

    def test_a_finished_season_counts_all_of_the_one_before(self):
        self.assertIsNone(self.until(utc(2027, 7, 1, 12)))
        self.assertIsNone(self.until(utc(2026, 12, 24), start=(2025, 7, 1)))

    def test_before_the_season_it_is_its_first_day(self):
        self.assertEqual(self.until(utc(2026, 6, 30, 12)), date(2025, 7, 1))

    def test_other_season_starts(self):
        self.assertEqual(self.until(utc(2026, 12, 24, 12), (2026, 11, 15), 11, 15), date(2025, 12, 24))
        self.assertEqual(self.until(utc(2026, 11, 15, 12), (2026, 11, 15), 11, 15), date(2025, 11, 15))
        self.assertEqual(self.until(utc(2028, 2, 29, 12), (2028, 2, 29), 2, 29), date(2027, 2, 28))
        self.assertEqual(self.until(utc(2027, 12, 24, 12), (2027, 2, 28), 2, 29), date(2026, 12, 24))

    def test_never_before_the_first_day_of_the_season_before(self):
        # Starts on 29 February, so on 28 February in other years
        self.assertEqual(self.until(utc(2029, 2, 28, 12), (2029, 2, 28), 2, 29), date(2028, 2, 29))

    def test_today_is_the_persons_date(self):
        cases = {
            "just after midnight in Auckland": ("Pacific/Auckland", utc(2026, 12, 23, 11, 30), date(2025, 12, 24)),
            "just after midnight in Los Angeles": ("America/Los_Angeles", utc(2026, 12, 24, 8, 30), date(2025, 12, 24)),
            "evening in Los Angeles": ("America/Los_Angeles", utc(2026, 12, 24, 7, 30), date(2025, 12, 23)),
            "New Year's Eve in Zurich": ("Europe/Zurich", utc(2026, 12, 31, 22, 30), date(2025, 12, 31)),
            "New Year in Zurich": ("Europe/Zurich", utc(2026, 12, 31, 23, 30), date(2026, 1, 1)),
        }
        for name, (zone, now, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.until(now, zone=zone), expected)


class UntilDayTests(SeasonSoFarTestCase):
    def test_by_local_date(self):
        same = self.day(2025, 12, 24, 10)
        self.day(2025, 12, 25, 10)
        # 00:30 on the 25th in Zurich
        self.day(2025, 12, 24, 23, 30)
        # 24 December where it was skied
        west = self.day(2025, 12, 25, 1, timezone="America/Denver")

        activities = Activity.objects.filter(user=self.user)

        self.assertEqual(set(until_day(activities, date(2025, 12, 24))), {same, west})
        self.assertEqual(until_day(activities, None).count(), 4)


class DashboardComparisonTests(SeasonSoFarTestCase):
    def setUp(self):
        super().setUp()
        self.near = SkiArea.objects.create(name="Near", osm_id=1)
        self.later = SkiArea.objects.create(name="Later", osm_id=2)

    def last_season(self):
        self.day(2025, 12, 20, 10, area=self.near)
        self.day(2025, 12, 24, 10, area=self.near)  # the day of the comparison
        self.day(2025, 12, 25, 10, area=self.later)  # the day after
        self.day(2026, 2, 1, 10, area=self.later)

    def this_season(self):
        for day in (1, 2, 3):
            self.day(2026, 12, day, 10, area=self.near)

    def page(self):
        response = self.client.get("/home/")
        self.assertEqual(response.status_code, 200)
        return response

    def test_compares_up_to_the_same_day(self):
        self.last_season()
        self.this_season()

        response = self.page()

        self.assertEqual(
            response.context["deltas"],
            {"descent": "+4000.0", "distance_km": "+30.0", "lift_rides": "+10", "days": "+1", "areas": "0"},
        )
        self.assertContains(response, "up vs last season by 24 Dec:", count=4)
        self.assertContains(response, "no change vs last season by 24 Dec:", count=1)
        self.assertContains(response, '<span aria-hidden="true">vs last season by 24 Dec</span>', count=5)
        self.assertNotContains(response, "no ski day by")

    def test_other_figures_are_as_before(self):
        self.last_season()
        self.this_season()
        SeasonPass.objects.create(
            user=self.user, skiarea=self.near, price=300, valid_from=date(2026, 7, 1), valid_until=date(2027, 6, 30)
        )

        context = self.page().context

        self.assertEqual(
            context["total_stats"],
            {
                "total_distance_km": 90,
                "total_descent": 12000,
                "total_num_laps": 0,
                "total_num_lift_rides": 30,
                "total_num_activities": 3,
                "total_ski_days": 3,
            },
        )
        self.assertEqual(context["prev_stats"]["total_descent"], 16000)
        self.assertEqual(context["prev_stats"]["total_ski_days"], 4)
        self.assertEqual((context["unique_areas"], context["prev_unique_areas"]), (1, 2))
        self.assertEqual(context["weekly_current"], [{"offset": 152, "descent": 12000}])
        self.assertEqual([week["descent"] for week in context["weekly_prior"]], [4000, 8000, 4000])
        self.assertEqual(context["area_breakdown"], [{"name": "Near", "descent": 12000}])
        self.assertEqual([p["activities"] for p in context["season_passes"].values()], [3])
        self.assertEqual(context["avg_cost_per_day"], {"amount": 100.0, "currency": "CHF"})
        self.assertContains(self.page(), "Season 2025-2026: 16\u202f000 m.")

    def test_no_days_by_then(self):
        self.day(2026, 2, 1, 10, area=self.later)
        self.this_season()

        response = self.page()

        self.assertContains(response, "Last season you had no ski day by 24 Dec yet.")
        self.assertNotContains(response, "vs last season")
        self.assertNotContains(response, 'bi-arrow-up"')

    def test_a_figure_that_was_zero_by_then(self):
        self.day(2025, 12, 1, 10, total_descent=0)
        self.this_season()

        response = self.page()

        # Distance, lift rides and days: no descent and no area by then
        self.assertContains(response, "up vs last season by 24 Dec:", count=3)
        self.assertNotContains(response, "no ski day by")

    def test_no_season_before(self):
        self.this_season()

        response = self.page()

        self.assertNotContains(response, "vs last season")
        self.assertNotContains(response, "no ski day by")

    def test_a_finished_season_is_compared_whole(self):
        self.last_season()
        self.day(2024, 12, 1, 10, area=self.near)

        response = self.page()

        self.assertTrue(response.context["showing_latest_season"])
        self.assertIsNone(response.context["compare_until"])
        self.assertEqual(
            response.context["deltas"],
            {"descent": "+12000.0", "distance_km": "+90.0", "lift_rides": "+30", "days": "+3", "areas": "+1"},
        )
        self.assertContains(response, "up vs last season:", count=5)
        self.assertNotContains(response, "vs last season by")

    def test_two_recordings_on_one_day_last_season_are_one_day(self):
        self.day(2025, 12, 20, 10)
        self.day(2025, 12, 20, 14)
        self.this_season()

        self.assertEqual(self.page().context["compare_stats"]["total_ski_days"], 1)

    def test_equal_distances_are_no_change(self):
        # 37.035 km: at a half, the database and Python can round apart
        self.day(2025, 12, 20, 10, total_distance=37035)
        self.day(2026, 12, 20, 10, total_distance=37035)

        response = self.page()

        context = response.context
        self.assertEqual(context["total_stats"]["total_distance_km"], context["compare_stats"]["total_distance_km"])
        self.assertContains(response, "no change vs last season by 24 Dec:", count=4)
        self.assertNotContains(response, 'bi-arrow-up"')
        self.assertNotContains(response, 'bi-arrow-down"')

    def test_equal_descents_are_no_change(self):
        # Floats added in another order differ in their last digit
        for number, metres in enumerate((0.1, 0.2, 0.3)):
            self.day(2025, 12, 1 + number, 10, total_descent=metres)
        for number, metres in enumerate((0.3, 0.2, 0.1)):
            self.day(2026, 12, 1 + number, 10, total_descent=metres)

        response = self.page()

        self.assertEqual(
            response.context["total_stats"]["total_descent"], response.context["compare_stats"]["total_descent"]
        )

    def test_at_most_two_queries_more(self):
        self.this_season()
        for day in range(1, 21):
            self.day(2025, 12, day, 10, area=self.near)
        self.page()

        with CaptureQueriesContext(connection) as running:
            self.page()
        with mock.patch("activities.views.api.last_season_until", return_value=None):
            with CaptureQueriesContext(connection) as whole:
                self.page()

        self.assertEqual(len(running) - len(whole), 2)
