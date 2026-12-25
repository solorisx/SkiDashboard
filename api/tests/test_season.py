"""GET /season: this season so far, against last season by the same day."""

from datetime import datetime, timedelta, timezone
from unittest import mock

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from activities.models import Activity
from core.models import UserProfile
from core.moved import OLD_APP_COOKIE
from core.premium import grant_premium

from .support import make_activity
from .test_areas import make_covered_area, make_lift, make_piste, ride


def on(year, month, day, hour=10, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


class SeasonTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("u")
        self.other = User.objects.create_user("o")
        UserProfile.objects.create(user=self.user, timezone="Europe/Zurich")
        enabled = override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({self.user.pk}))
        enabled.enable()
        self.addCleanup(enabled.disable)
        self.today(on(2026, 12, 24, 12))

    def today(self, now):
        """Sets the clock and signs in: a session from another date would have expired."""
        patcher = mock.patch("django.utils.timezone.now", return_value=now)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(self.user)

    def day(self, *when, user=None, descent=1000, **fields):
        return make_activity(
            user or self.user, start_time=on(*when), timestamp=on(*when), total_descent=descent, **fields
        )

    def season(self, status=200):
        response = self.client.get("/api/v1/season")
        self.assertEqual(response.status_code, status, response.content)
        return response.json()


class Season(SeasonTestCase):
    def test_both_seasons(self):
        self.day(2025, 12, 20)
        self.day(2025, 12, 20, 14, descent=500)  # the same ski day
        self.day(2025, 12, 24, descent=None)  # the day of the comparison
        self.day(2025, 12, 25)  # the day after
        self.day(2026, 2, 1)
        self.day(2026, 12, 1, descent=2000)
        self.day(2026, 12, 1, 14, descent=300)
        self.day(2026, 12, 3)

        data = self.season()

        self.assertEqual(data["season"], "2026-2027")
        self.assertEqual((data["line"]["end"], data["line"]["before_until"]), (176, 176))
        self.assertEqual((data["until"], data["first_before"]), ("2025-12-24", "2025-12-20"))
        self.assertEqual(data["now"], {"days": 2, "descent": 3300.0, "new": {"lifts": 0, "pistes": 0}})
        self.assertEqual(data["before"], {"days": 2, "descent": 1500.0})
        self.assertEqual(data["line"]["now"], [{"day": 153, "descent": 2300.0}, {"day": 155, "descent": 1000.0}])
        self.assertEqual([x["day"] for x in data["line"]["before"]], [172, 176, 177, 215])

    def test_no_season_before_is_not_a_season_of_zero(self):
        self.day(2026, 12, 1)
        data = self.season()
        self.assertEqual((data["before"], data["first_before"], data["line"]["before"]), (None, None, []))

        self.day(2026, 2, 1)
        self.assertEqual(self.season()["before"], {"days": 0, "descent": 0.0})

    def test_nothing_at_all(self):
        data = self.season()
        self.assertEqual((data["now"]["days"], data["before"]), (0, None))

    def test_new_is_new_ever(self):
        area = make_covered_area()
        old, fresh, piste = make_lift(area), make_lift(area), make_piste(area)
        piste.name = "Fictive Run"  # an unnamed piste is never new
        piste.save()
        ride(self.user, area, [old], on(2026, 1, 5))
        ride(self.user, area, [old, fresh, piste], on(2026, 12, 2))
        ride(self.user, area, [fresh, piste], on(2026, 12, 3))

        self.assertEqual(self.season()["now"]["new"], {"lifts": 1, "pistes": 1})

    def test_the_persons_date_and_each_days_own(self):
        # 00:30 on 25 December in Zurich; 24 December where it was skied
        self.day(2025, 12, 24, 23, 30, descent=2000)
        self.day(2025, 12, 25, 1, timezone="America/Denver")
        self.day(2026, 12, 1)

        data = self.season()
        self.assertEqual(data["before"]["days"], 1)
        self.assertEqual(data["line"]["before"], [{"day": 176, "descent": 1000.0}, {"day": 177, "descent": 2000.0}])

        self.today(on(2026, 12, 24, 23, 30))  # already the 25th in Zurich
        data = self.season()
        self.assertEqual((data["until"], data["before"]["days"]), ("2025-12-25", 2))

    def test_season_start_on_29_february(self):
        UserProfile.objects.filter(user=self.user).update(season_start_month=2, season_start_day=29)
        self.today(on(2028, 2, 28))
        # The season before ended on 27 February 2027: the running one's first day isn't part of it
        self.day(2026, 5, 5)
        self.day(2027, 2, 28)

        data = self.season()

        self.assertEqual((data["season"], data["until"]), ("2027-2028", "2027-02-28"))
        self.assertEqual((data["now"]["days"], data["before"]["days"]), (1, 1))

    def test_today_is_the_persons_date(self):
        UserProfile.objects.filter(user=self.user).update(timezone="Pacific/Auckland")
        self.today(on(2026, 6, 30, 13))  # already 1 July in Auckland

        data = self.season()

        self.assertEqual((data["season"], data["until"], data["line"]["end"]), ("2026-2027", "2025-07-01", 0))

    def test_a_day_dated_ahead_of_the_persons_zone_is_in_the_line_too(self):
        # 25 December where it was skied, still the 24th for the person
        self.day(2026, 12, 24, 11, timezone="Pacific/Kiritimati")

        data = self.season()

        self.assertEqual((data["now"]["days"], data["line"]["end"]), (1, 177))
        self.assertEqual(data["line"]["now"], [{"day": 177, "descent": 1000.0}])

    def test_the_line_is_cut_on_the_day_the_figure_is(self):
        # A 29 February in the running season: 1 March is day 244 now and day 243 a year before
        self.today(on(2028, 3, 1))
        self.day(2027, 3, 2)

        data = self.season()

        self.assertEqual((data["line"]["end"], data["line"]["before_until"]), (244, 243))
        self.assertEqual((data["line"]["before"][0]["day"], data["before"]["days"]), (244, 0))

    def test_every_plan_sees_last_season_and_the_figures_are_the_dashboards(self):
        for when in ((2025, 12, 1), (2025, 12, 24), (2026, 1, 1), (2026, 12, 1), (2026, 12, 2)):
            self.day(*when)

        with override_settings(PREMIUM_ENABLED=True):
            free = self.season()
            grant_premium(self.user, "admin")
            self.assertEqual(self.season(), free)
        self.assertEqual(free["before"]["days"], 2)

        self.client.cookies[OLD_APP_COOKIE] = "1"  # else the dashboard leads to the client
        context = self.client.get("/home/").context
        self.assertEqual(free["now"]["days"], context["total_stats"]["total_ski_days"])
        self.assertEqual(free["now"]["descent"], context["total_stats"]["total_descent"])
        self.assertEqual(free["before"]["days"], context["compare_stats"]["total_ski_days"])
        self.assertEqual(free["before"]["descent"], context["compare_stats"]["total_descent"])
        listed = self.client.get("/api/v1/days", {"season": free["season"]}).json()
        self.assertEqual(len({row["date"] for row in listed["items"]}), free["now"]["days"])

    def test_others_days_do_not_count(self):
        self.day(2026, 12, 1)
        mine = self.season()
        self.day(2026, 12, 2, user=self.other)
        self.day(2025, 12, 2, user=self.other)

        self.assertEqual(self.season(), mine)

    def test_signed_out(self):
        self.client.logout()
        self.season(401)

    def test_queries_do_not_grow_with_the_days(self):
        area = make_covered_area()
        lift, piste = make_lift(area), make_piste(area)
        for when in (on(2025, 12, 1), on(2026, 12, 1)):
            ride(self.user, area, [lift, piste], when)

        def queries():
            self.season()  # the first request after a change also fills the caches
            with CaptureQueriesContext(connection) as captured:
                self.season()
            return len(captured)  # read now: the next request empties the log

        one = queries()
        for n in range(1, 60):
            for when in (on(2025, 9, 1), on(2026, 9, 1)):
                ride(self.user, area, [lift, piste], when + timedelta(days=n))
        self.assertEqual(Activity.objects.count(), 120)

        self.assertEqual(queries(), one)


class Seasons(SeasonTestCase):
    def seasons(self):
        response = self.client.get("/api/v1/seasons")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["seasons"]

    def test_no_day_at_all(self):
        self.assertEqual(self.seasons(), [])

    def test_only_seasons_with_days_newest_first(self):
        self.day(2023, 2, 1)  # one day
        self.day(2025, 12, 1)
        self.day(2025, 12, 1, 14)
        self.day(2026, 1, 5)
        self.day(2026, 12, 1)
        self.day(2020, 12, 1, user=self.other)

        self.assertEqual(self.seasons(), ["2026-2027", "2025-2026", "2022-2023"])

    def test_a_day_at_the_edge_is_offered_where_the_figures_hold_it(self):
        UserProfile.objects.filter(user=self.user).update(season_start_month=9, season_start_day=30)
        area = make_covered_area()
        lift = make_lift(area)
        # 23:30 UTC on 29 September is 30 September in the profile's zone, the new season, and still 29 where it was
        ride(self.user, area, [lift], on(2025, 9, 29, 23, 30))
        Activity.objects.filter(user=self.user).update(timezone="America/Denver")

        (label,) = self.seasons()

        self.assertEqual(label, "2025-2026")
        areas = self.client.get("/api/v1/areas", {"season": label}).json()
        self.assertEqual([found["lifts"]["ridden"] for found in areas], [1])

    @override_settings(PREMIUM_ENABLED=True)
    def test_a_limited_plan_gets_the_current_season_only(self):
        self.day(2025, 12, 1)
        self.assertEqual(self.seasons(), [])
        self.day(2026, 12, 1)
        self.assertEqual(self.seasons(), ["2026-2027"])

        grant_premium(self.user, "manual")
        self.assertEqual(self.seasons(), ["2026-2027", "2025-2026"])

    def test_as_many_queries_for_many_days_as_for_one(self):
        self.day(2025, 12, 1)
        with CaptureQueriesContext(connection) as one:
            self.seasons()
        for month in range(1, 6):
            self.day(2024, month, 1)
        with CaptureQueriesContext(connection) as many:
            self.seasons()
        self.assertEqual(len(many), len(one))
