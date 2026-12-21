"""Badges sit on the activity that earned them and go away when it no longer qualifies."""

from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import OperationalError, connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from activities.badges import BADGE_CONFIGS, assign_badges, reassign_all_badges
from activities.models import ActivityBadge
from activities.tests.helpers import make_activity, make_lift_ride
from activities.utils import completeness
from osm.models import Aerialway, LiftFilterConfig, SkiArea, Way

WHEN = datetime(2026, 2, 1, 10, tzinfo=dt_timezone.utc)
DAY = timedelta(days=1)
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "badges"}}


@override_settings(CACHES=LOCMEM)
class BadgeTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        self.area = SkiArea.objects.create(osm_id=1, name="Test Area")
        self.lifts = []
        for n in range(4):
            way = Way.objects.create(osm_id=100 + n)
            self.lifts.append(Aerialway.objects.create(aerialway="chair_lift", name=f"L{n}", way=way))
        self.strava_id = 0

    def _map_lifts(self):
        patcher = mock.patch.object(
            completeness,
            "get_available_lifts_in_ski_area",
            return_value=Aerialway.objects.filter(pk__in=[lift.pk for lift in self.lifts]),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _activity(self, when=WHEN, lifts=(), area=True, **fields):
        self.strava_id += 1
        activity = make_activity(self.user, when, self.strava_id)
        activity.ski_area = self.area if area else None
        for name, value in fields.items():
            setattr(activity, name, value)
        activity.save()
        for lift in lifts:
            make_lift_ride(activity, lift, activity.start_time)
        return activity

    def _keys(self, activity, prefix=""):
        return set(
            ActivityBadge.objects.filter(activity=activity, badge__natural_key__startswith=prefix).values_list(
                "badge__natural_key", flat=True
            )
        )


class CompletenessBadgeTests(BadgeTestCase):
    def setUp(self):
        super().setUp()
        self._map_lifts()
        self.a = self._activity(WHEN, self.lifts[:1])
        self.b = self._activity(WHEN + 7 * DAY, self.lifts[1:3])
        self.c = self._activity(WHEN + 14 * DAY, self.lifts[3:])

    def _assert_thresholds(self):
        self.assertEqual(self._keys(self.a, "COMPLETENESS_"), {"COMPLETENESS_25"})
        self.assertEqual(self._keys(self.b, "COMPLETENESS_"), {"COMPLETENESS_50", "COMPLETENESS_75"})
        self.assertEqual(self._keys(self.c, "COMPLETENESS_"), {"COMPLETENESS_100"})

    def test_threshold_goes_to_the_activity_that_crossed_it(self):
        for activity in (self.a, self.b, self.c):
            assign_badges(activity)
        self._assert_thresholds()

        reassign_all_badges(self.user)
        self._assert_thresholds()

    def test_import_order_does_not_matter(self):
        for activity in (self.c, self.a, self.b):
            assign_badges(activity)
        self._assert_thresholds()

    def test_one_import_settles_the_whole_area(self):
        assign_badges(self.a)
        self._assert_thresholds()

    def test_activity_moved_out_of_the_area_loses_the_badge(self):
        reassign_all_badges(self.user)
        self.c.ski_area = None
        self.c.save()

        assign_badges(self.c)

        self.assertEqual(self._keys(self.c, "COMPLETENESS_"), set())

    def test_query_count_is_bounded(self):
        """Neither later activities nor a long run of earlier days may add queries."""

        def queries():
            with CaptureQueriesContext(connection) as context:
                assign_badges(self.c)
            return len(context)

        def add_days(first, last):
            for offset in range(first, last):
                self._activity(self.c.start_time - offset * DAY, self.lifts[:1])
                self._activity(self.c.start_time + offset * DAY, self.lifts)

        add_days(1, 11)
        assign_badges(self.c)  # creates the badge rows
        assign_badges(self.c)
        with_n_days = queries()
        add_days(11, 31)
        assign_badges(self.c)  # the longer streak and the moved thresholds are new badges
        with_3n_days = queries()

        self.assertLessEqual(with_n_days, 60)
        self.assertLessEqual(with_3n_days, 60)


class FailedLookupTests(BadgeTestCase):
    def _assert_badges_survive(self, lifts_to_map):
        with mock.patch.object(completeness, "get_available_lifts_in_ski_area", return_value=lifts_to_map):
            activity = self._activity(WHEN, self.lifts)
            assign_badges(activity)
        before = self._keys(activity)
        self.assertIn("COMPLETENESS_100", before)
        self.assertIn("DAILY_COMPLETENESS_100", before)

        # The test area's lifts aren't mapped, so the real lookup reaches the lift type filter
        with mock.patch.object(LiftFilterConfig, "filter_lifts_queryset", side_effect=OperationalError("timeout")):
            assign_badges(activity)
            reassign_all_badges(self.user)

        self.assertEqual(self._keys(activity), before)

    def test_badges_survive_a_failed_lookup(self):
        self._assert_badges_survive(Aerialway.objects.filter(pk__in=[lift.pk for lift in self.lifts]))

    def test_only_badge_callers_see_the_error(self):
        with mock.patch.object(LiftFilterConfig, "filter_lifts_queryset", side_effect=OperationalError("timeout")):
            self.assertFalse(completeness.get_available_lifts_in_ski_area(self.area).exists())
            with self.assertRaises(OperationalError):
                completeness.get_available_lifts_in_ski_area(self.area, raise_errors=True)


class UnmappedAreaTests(BadgeTestCase):
    def test_no_completeness_badges_without_mapped_lifts(self):
        activity = self._activity(WHEN, self.lifts)
        self.assertTrue(completeness.get_available_lifts_in_ski_area(self.area, user=self.user).exists())

        assign_badges(activity)

        self.assertEqual(self._keys(activity, "COMPLETENESS_"), set())
        self.assertEqual(self._keys(activity, "DAILY_COMPLETENESS_"), set())

    def test_fallback_can_be_switched_off(self):
        self._activity(WHEN, self.lifts)

        lifts = completeness.get_available_lifts_in_ski_area(self.area, self.user, include_ridden_fallback=False)

        self.assertFalse(lifts.exists())


class StreakBadgeTests(BadgeTestCase):
    def test_no_ski_area_streak_without_a_ski_area(self):
        self._activity(WHEN, area=False)
        second = self._activity(WHEN + DAY, area=False)

        assign_badges(second)

        self.assertEqual(self._keys(second, "STREAK_"), {"STREAK_GENERAL_2D"})

    def test_streak_uses_local_days(self):
        # 23:30 UTC on 1 Feb is already 2 Feb in Tokyo, so these are consecutive local days
        self._activity(WHEN.replace(hour=23, minute=30), timezone="Asia/Tokyo")
        second = self._activity(WHEN + 2 * DAY, timezone="Asia/Tokyo")

        assign_badges(second)

        self.assertEqual(self._keys(second, "STREAK_"), {"STREAK_GENERAL_2D", "STREAK_SKI_AREA_2D"})

    def test_two_utc_days_on_one_local_day_are_no_streak(self):
        self._activity(WHEN.replace(hour=23, minute=30), timezone="Asia/Tokyo")
        second = self._activity(WHEN + DAY, timezone="Asia/Tokyo")

        assign_badges(second)

        self.assertEqual(self._keys(second, "STREAK_"), set())

    def test_broken_streak_is_removed(self):
        first = self._activity(WHEN)
        second = self._activity(WHEN + DAY)
        assign_badges(second)
        first.delete()

        assign_badges(second)

        self.assertEqual(self._keys(second, "STREAK_"), set())


class RemovalTests(BadgeTestCase):
    def test_fewer_lift_rides_remove_the_badge(self):
        activity = self._activity(num_lift_rides=12)
        assign_badges(activity)
        activity.num_lift_rides = 6
        activity.save()

        assign_badges(activity)

        self.assertEqual(self._keys(activity, "LIFTS_"), {"LIFTS_5_DAY"})

    def test_elevation_badge_counts_descent(self):
        climbed = self._activity(WHEN, total_ascent=25000, total_descent=9999)
        skied = self._activity(WHEN + 7 * DAY, total_ascent=0, total_descent=10000)

        assign_badges(climbed)
        assign_badges(skied)

        self.assertEqual(self._keys(climbed, "ELEVATION_"), set())
        self.assertEqual(self._keys(skied, "ELEVATION_"), {"ELEVATION_10K_DAY"})
        self.assertEqual(BADGE_CONFIGS["ELEVATION_10K_DAY"]["name"], "10'000 m skied in a day")

    def test_daily_and_variety_badges_follow_the_rides(self):
        self.lifts.append(
            Aerialway.objects.create(aerialway="chair_lift", name="L4", way=Way.objects.create(osm_id=104))
        )
        self._map_lifts()
        activity = self._activity(WHEN, self.lifts)
        assign_badges(activity)
        self.assertEqual(self._keys(activity, "DAILY_"), {"DAILY_COMPLETENESS_100"})
        self.assertEqual(self._keys(activity, "LIFT_VARIETY_"), {"LIFT_VARIETY_5"})

        activity.laps.all().delete()
        assign_badges(activity)

        self.assertEqual(self._keys(activity, "DAILY_"), set())
        self.assertEqual(self._keys(activity, "LIFT_VARIETY_"), set())
