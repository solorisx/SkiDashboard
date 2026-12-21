"""Stored activity cost and value follow the season passes."""

from datetime import date, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from djmoney.money import Money

from activities.activity_parser import ActivityParser
from activities.models import Activity
from core.models import UserProfile
from cost.models import SeasonPass, TicketPrice
from cost.tasks import recompute_activity_costs
from osm.models import SkiArea, SkiAreaNetwork, SkiAreaNetworkMember

ZURICH = ZoneInfo("Europe/Zurich")
FALLBACK = Money(60, "EUR")


class CostRefreshTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.create(user=self.user, profile_confirmed=True, timezone="Europe/Zurich")
        self.area = SkiArea.objects.create(osm_id=1, name="Home Area")
        self.other_area = SkiArea.objects.create(osm_id=2, name="Other Area")

        self.fallback = mock.patch("cost.prices.get_fallback_daypass_price", return_value=FALLBACK)
        self.fallback.start()
        self.addCleanup(self.fallback.stop)
        delay = mock.patch.object(recompute_activity_costs, "delay", side_effect=recompute_activity_costs)
        self.delay = delay.start()
        self.addCleanup(delay.stop)

    def activity(self, day, area=None, cost=FALLBACK, value=FALLBACK, user=None):
        when = datetime(day.year, day.month, day.day, 10, 0, tzinfo=ZURICH)
        return Activity.objects.create(
            user=user or self.user,
            name=f"run {day}",
            ski_area=area or self.area,
            timestamp=when,
            start_time=when,
            timezone="Europe/Zurich",
            total_elapsed_time=timedelta(hours=5),
            total_timer_time=timedelta(hours=4),
            total_distance=30000,
            total_descent=4000,
            total_ascent=100,
            start_position=Point(8.5, 46.7, srid=4326),
            sport_profile_name="AlpineSki",
            cost=cost,
            value=value,
        )

    def add_pass(self, valid_from=date(2026, 1, 1), valid_until=date(2026, 3, 31), **target):
        with self.captureOnCommitCallbacks(execute=True):
            return SeasonPass.objects.create(
                user=self.user,
                valid_from=valid_from,
                valid_until=valid_until,
                price=Money(300, "CHF"),
                **(target or {"skiarea": self.area}),
            )

    def assert_amounts(self, activity, cost, value=FALLBACK):
        activity.refresh_from_db()
        self.assertEqual((activity.cost, activity.value), (cost, value))


class CostRefreshTests(CostRefreshTestCase):
    def test_new_pass_zeroes_cost_and_keeps_value_in_its_currency(self):
        covered = self.activity(date(2026, 1, 20))
        elsewhere = self.activity(date(2026, 1, 21), area=self.other_area)

        self.add_pass()

        self.assert_amounts(covered, Money(0, "EUR"))
        self.assert_amounts(elsewhere, FALLBACK)
        row = Activity.objects.filter(pk=covered.pk).values("cost_currency", "value_currency").get()
        self.assertEqual(row, {"cost_currency": "EUR", "value_currency": "EUR"})

    def test_ticket_price_is_stored_as_an_amount(self):
        TicketPrice.objects.create(
            skiarea=self.area, price=Money(81, "CHF"), valid_from=date(2026, 1, 1), valid_until=date(2026, 3, 31)
        )
        activity = self.activity(date(2026, 1, 20), cost=None, value=None)

        season_pass = self.add_pass()
        self.assert_amounts(activity, Money(0, "CHF"), Money(81, "CHF"))

        with self.captureOnCommitCallbacks(execute=True):
            season_pass.delete()
        self.assert_amounts(activity, Money(81, "CHF"), Money(81, "CHF"))

    def test_deleting_the_pass_restores_the_price(self):
        activity = self.activity(date(2026, 1, 20))
        season_pass = self.add_pass()

        with self.captureOnCommitCallbacks(execute=True):
            season_pass.delete()

        self.assert_amounts(activity, FALLBACK)

    def test_shortening_the_pass(self):
        before = self.activity(date(2025, 12, 20))
        kept = self.activity(date(2026, 1, 20))
        dropped = self.activity(date(2026, 3, 1))
        season_pass = self.add_pass()
        with self.captureOnCommitCallbacks(execute=True):
            season_pass.valid_until = date(2026, 2, 1)
            season_pass.save()

        self.assert_amounts(before, FALLBACK)
        self.assert_amounts(kept, Money(0, "EUR"))
        self.assert_amounts(dropped, FALLBACK)

    def test_network_pass_follows_membership_dates(self):
        network = SkiAreaNetwork.objects.create(name="Network")
        SkiAreaNetworkMember.objects.create(
            ski_area_network=network,
            member=self.other_area,
            valid_from=date(2026, 1, 10),
            valid_to=date(2026, 2, 10),
        )
        member = self.activity(date(2026, 1, 20), area=self.other_area)
        too_early = self.activity(date(2026, 1, 9), area=self.other_area)
        non_member = self.activity(date(2026, 1, 20))

        self.add_pass(skiarea_network=network)

        self.assert_amounts(member, Money(0, "EUR"))
        self.assert_amounts(too_early, FALLBACK)
        self.assert_amounts(non_member, FALLBACK)

    def test_other_users_activities_are_untouched(self):
        other = User.objects.create_user("other", "other@example.com", "pw")
        theirs = self.activity(date(2026, 1, 20), cost=Money(5, "CHF"), value=Money(7, "CHF"), user=other)
        self.activity(date(2026, 1, 20))

        self.add_pass()

        self.assert_amounts(theirs, Money(5, "CHF"), Money(7, "CHF"))

    def test_country_is_looked_up_once_per_area(self):
        self.fallback.stop()
        for day in (20, 21, 22):
            self.activity(date(2026, 1, day))
            self.activity(date(2026, 1, day), area=self.other_area)

        # A failed lookup leaves the country empty, which must not repeat it for every day
        with mock.patch("osm.models.get_country_code", return_value=None) as lookup:
            recompute_activity_costs(self.user.pk)

        self.assertEqual(lookup.call_count, 2)

    def test_country_lookup_keeps_the_fields_that_are_not_loaded(self):
        self.fallback.stop()
        SkiArea.objects.filter(pk=self.area.pk).update(tags={"piste:type": "downhill"})
        activity = self.activity(date(2026, 1, 20))

        with mock.patch("osm.models.get_country_code", return_value="CH"):
            with CaptureQueriesContext(connection) as captured:
                recompute_activity_costs(self.user.pk)

        self.assert_amounts(activity, Money(75, "CHF"), Money(75, "CHF"))
        self.area.refresh_from_db()
        self.assertEqual((self.area.country.code, self.area.tags), ("CH", {"piste:type": "downhill"}))
        self.assertFalse([q for q in captured.captured_queries if '"osm_skiarea"."tags"' in q["sql"]])

    def test_recompute_does_not_save_activities(self):
        self.activity(date(2026, 1, 20))

        with mock.patch("activities.trips.cluster_activities_into_trips") as cluster:
            self.add_pass()

        self.delay.assert_called_once_with(self.user.pk)
        cluster.assert_not_called()

    def test_queries_per_area_and_day(self):
        self.activity(date(2026, 1, 20))
        with CaptureQueriesContext(connection) as one:
            recompute_activity_costs(self.user.pk)
        for _ in range(4):
            self.activity(date(2026, 1, 20))
        with CaptureQueriesContext(connection) as five:
            recompute_activity_costs(self.user.pk)

        # Unchanged rows are not written and the price is looked up once
        self.assertEqual(len(five), len(one))
        self.assertFalse([q for q in five.captured_queries if q["sql"].startswith("UPDATE")])

    def test_missing_user_is_ignored(self):
        recompute_activity_costs(0)

    def test_deleting_the_user_does_not_raise(self):
        self.add_pass()
        self.delay.reset_mock()
        user_id = self.user.pk

        with self.captureOnCommitCallbacks(execute=True):
            self.user.delete()

        self.delay.assert_called_once_with(user_id)

    def test_broker_failure_does_not_break_the_save(self):
        self.delay.side_effect = OSError("broker down")

        with self.assertLogs("django.test", level="ERROR"):
            self.add_pass()

        self.assertEqual(SeasonPass.objects.count(), 1)


class AssignCostTests(CostRefreshTestCase):
    def test_uncovered_and_covered(self):
        TicketPrice.objects.create(
            skiarea=self.area, price=Money(81, "CHF"), valid_from=date(2026, 1, 1), valid_until=date(2026, 3, 31)
        )
        activity = self.activity(date(2026, 1, 20), cost=None, value=None)

        ActivityParser().assign_cost(activity)
        self.assert_amounts(activity, Money(81, "CHF"), Money(81, "CHF"))

        self.add_pass()
        ActivityParser().assign_cost(activity)
        self.assert_amounts(activity, Money(0, "CHF"), Money(81, "CHF"))
