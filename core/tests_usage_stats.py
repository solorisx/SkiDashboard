from datetime import date, datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, Point
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities.models import Activity
from core.models import UserProfile
from core.usage_stats import usage_stats


def at(year, month, day, hour=12, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=dt_timezone.utc)


# Wednesday of ISO week 2027-W07
NOW = at(2027, 2, 17)


class UsageFixture(TestCase):
    number = 0

    def user(self, joined, verified=True, strava=False, **fields):
        UsageFixture.number += 1
        name = f"skier{UsageFixture.number}"
        user = User.objects.create_user(name, f"{name}@example.com", "pw", date_joined=joined, **fields)
        UserProfile.objects.create(user=user, profile_confirmed=True)
        # A real sign-up has the address row before it is confirmed
        EmailAddress.objects.create(user=user, email=user.email, verified=verified)
        if strava:
            SocialAccount.objects.create(user=user, provider="strava", uid=name)
        return user

    def day(self, user, start, imported=None, tz="UTC"):
        activity = Activity.objects.create(
            user=user,
            name="Invented day",
            geom=LineString((9.2, 46.8), (9.21, 46.81), srid=4326),
            timestamp=start,
            start_time=start,
            timezone=tz,
            total_elapsed_time=timedelta(hours=1),
            total_timer_time=timedelta(hours=1),
            total_distance=1000,
            start_position=Point(9.2, 46.8, srid=4326),
            sport_profile_name="AlpineSki",
        )
        # created_on is auto_now_add
        Activity.objects.filter(pk=activity.pk).update(created_on=imported or start)
        return activity

    def row(self, year, week, now=NOW):
        return next(row for row in usage_stats(now)["weeks"] if (row["year"], row["week"]) == (year, week))


class UsageFigureTests(UsageFixture):
    def test_week_and_year_boundaries(self):
        # 2026 has 53 ISO weeks: 3 January 2027 (Sunday) is still in 2026-W53
        sunday = self.user(at(2027, 1, 3, 23, 59))
        monday = self.user(at(2027, 1, 4, 0, 0))
        self.day(sunday, at(2027, 1, 3, 23, 59))
        self.day(monday, at(2027, 1, 4, 0, 0))

        for year, week in [(2026, 53), (2027, 1)]:
            with self.subTest(week=week):
                row = self.row(year, week)
                self.assertEqual((row["signed_up"], row["activated"], row["skied"]), (1, 1, 1))
        weeks = usage_stats(NOW)["weeks"]
        self.assertEqual(len(weeks), 26)
        self.assertEqual((weeks[0]["year"], weeks[0]["week"]), (2027, 7))
        self.assertEqual((weeks[-1]["year"], weeks[-1]["week"]), (2026, 35))

    def test_week_one_starting_in_december_has_the_iso_year(self):
        # 2026-W01 starts on Monday 29 December 2025
        self.user(at(2025, 12, 30))

        row = self.row(2026, 1, now=at(2026, 1, 14))

        self.assertEqual((row["monday"], row["signed_up"]), (date(2025, 12, 29), 1))

    def test_hand_counted_fixture(self):
        # Joined in W02: one activates on day 7 exactly, one a minute later, one never imports
        week = at(2027, 1, 11)
        first = self.user(week)
        late = self.user(week, verified=False, strava=True)
        self.user(week)
        self.day(first, at(2027, 1, 12), imported=week + timedelta(days=7))
        self.day(first, at(2027, 1, 19))
        self.day(late, at(2027, 1, 13), imported=week + timedelta(days=7, minutes=1))

        stats = usage_stats(NOW)

        self.assertEqual(
            {key: stats[key] for key in ("signed_up", "activated", "second_day", "with_activity")},
            {"signed_up": 3, "activated": 1, "second_day": 1, "with_activity": 2},
        )
        row = self.row(2027, 2)
        self.assertEqual((row["signed_up"], row["activated"], row["skied"]), (3, 1, 2))
        self.assertEqual(self.row(2027, 3)["skied"], 1)

    def test_history_import_adds_one_activation_and_no_past_weeks(self):
        joined = at(2027, 2, 1)
        user = self.user(joined)
        for days_before in (1, 40, 120, 300):
            self.day(user, joined - timedelta(days=days_before), imported=joined + timedelta(hours=1))

        stats = usage_stats(NOW)

        self.assertEqual((stats["activated"], stats["second_day"]), (1, 0))
        self.assertEqual(sum(row["activated"] for row in stats["weeks"]), 1)
        self.assertEqual(sum(row["skied"] for row in stats["weeks"]), 0)

    def test_unverified_and_staff_accounts_are_not_counted(self):
        joined = at(2027, 2, 1)
        for user in (
            self.user(joined, verified=False),
            self.user(joined, is_staff=True),
            self.user(joined, strava=True, is_superuser=True),
        ):
            self.day(user, joined + timedelta(days=1))
            self.day(user, joined + timedelta(days=2))
        # A verified email and a Strava link: once
        self.user(joined, strava=True)

        stats = usage_stats(NOW)

        self.assertEqual(
            {key: stats[key] for key in ("signed_up", "activated", "second_day", "with_activity")},
            {"signed_up": 1, "activated": 0, "second_day": 0, "with_activity": 0},
        )
        self.assertEqual(sum(row["skied"] for row in stats["weeks"]), 0)

    def test_two_activities_on_one_date_are_not_a_second_day(self):
        user = self.user(at(2027, 1, 1))
        # 08:00 and 14:00 in Tokyo on 13 January: two UTC dates, one day of skiing
        self.day(user, at(2027, 1, 12, 23), tz="Asia/Tokyo")
        self.day(user, at(2027, 1, 13, 5), tz="Asia/Tokyo")
        self.assertEqual(usage_stats(NOW)["second_day"], 0)

        self.day(user, at(2027, 1, 14, 5), tz="Asia/Tokyo")
        self.assertEqual(usage_stats(NOW)["second_day"], 1)

    def test_recent_weeks_are_so_far(self):
        # Last day of W05 is 7 February: its 7 days are over once 15 February starts
        self.assertEqual([row["so_far"] for row in usage_stats(NOW)["weeks"][:4]], [True, True, False, False])
        self.assertTrue(self.row(2027, 5, now=at(2027, 2, 14))["so_far"])
        self.assertFalse(self.row(2027, 5, now=at(2027, 2, 15))["so_far"])

    def test_gone_quiet(self):
        quiet = self.user(at(2026, 11, 1))
        stays = self.user(at(2026, 11, 1))
        # W03 is the last week of the earlier window seen from W07, W04 the first of the recent one
        self.day(quiet, at(2027, 1, 24))
        self.day(stays, at(2027, 1, 24))
        self.day(stays, at(2027, 1, 25))

        self.assertEqual(self.row(2027, 7)["gone_quiet"], 1)
        self.assertEqual(self.row(2027, 6)["gone_quiet"], 0)

    def test_gone_quiet_window_ends(self):
        # Seen from W07 (15 February): the earlier window is 4 to 7 weeks back, the recent one 0 to 3
        joined = at(2026, 11, 1)
        # 7 weeks back: still in the earlier window
        self.day(self.user(joined), at(2026, 12, 28))
        # 8 weeks back: before it
        self.day(self.user(joined), at(2026, 12, 27))
        # 4 weeks back and again this week: not quiet
        returned = self.user(joined)
        self.day(returned, at(2027, 1, 18))
        self.day(returned, at(2027, 2, 15))

        self.assertEqual(self.row(2027, 7)["gone_quiet"], 1)

    def test_gone_quiet_only_december_to_april(self):
        weeks = usage_stats(at(2027, 5, 12))["weeks"]
        by_week = {(row["year"], row["week"]): row["gone_quiet"] for row in weeks}
        # Thursdays: 6 May, 29 April, 3 December, 26 November
        self.assertIsNone(by_week[(2027, 18)])
        self.assertEqual(by_week[(2027, 17)], 0)
        self.assertEqual(by_week[(2026, 49)], 0)
        self.assertIsNone(by_week[(2026, 48)])


@patch("django.utils.timezone.now", return_value=NOW)
class UsagePageTests(UsageFixture):
    def setUp(self):
        self.staff = self.user(at(2027, 1, 1), is_staff=True)
        self.url = reverse("usage_admin")

    def test_staff_only(self, _now):
        response = self.client.get(self.url)
        self.assertRedirects(response, f"{reverse('admin:login')}?next={self.url}", fetch_redirect_response=False)
        self.client.force_login(self.user(at(2027, 1, 1)))
        response = self.client.get(self.url)
        self.assertRedirects(response, f"{reverse('admin:login')}?next={self.url}", fetch_redirect_response=False)

    def test_shows_counts_only(self, _now):
        user = self.user(at(2027, 2, 1), first_name="Invented", last_name="Person")
        self.day(user, at(2027, 2, 2))
        self.client.force_login(self.staff)

        response = self.client.get(self.url)

        self.assertContains(response, "2027-W05")
        self.assertContains(response, "so far", status_code=200)
        self.assertContains(response, f'href="{self.url}"')
        self.assertEqual(response.content.decode().count("<h1"), 1)
        for personal in (user.email, user.username, "Invented", "Person"):
            self.assertNotContains(response, personal)

    def test_constant_queries_without_geometry(self, _now):
        def queries():
            with CaptureQueriesContext(connection) as context:
                usage_stats(NOW)
            return [query["sql"] for query in context.captured_queries]

        self.day(self.user(at(2027, 1, 1)), at(2027, 1, 2))
        one = queries()
        for _ in range(3):
            user = self.user(at(2027, 1, 1))
            self.day(user, at(2027, 1, 2))
            self.day(user, at(2027, 1, 3), tz=None)

        many = queries()

        self.assertEqual(len(one), 2)
        self.assertEqual(len(many), 2)
        for column in ('"geom"', "polyline", "start_position"):
            self.assertNotIn(column, " ".join(many))
