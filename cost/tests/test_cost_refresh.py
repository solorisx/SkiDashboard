"""Stored activity cost and value follow the season passes."""

from datetime import date, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

import requests
from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from djmoney.money import Money

from activities.activity_parser import ActivityParser, process_track
from activities.models import Activity
from activities.tests.test_process_track import make_track, square
from core.models import UserProfile
from cost.models import SeasonPass, TicketPrice
from cost.tasks import fill_area_country, recompute_activity_costs
from osm.models import SkiArea, SkiAreaNetwork, SkiAreaNetworkMember
from osm.osm_interface import OVERPASS_CLIENT_TIMEOUT, get_country_code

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
        lookup = mock.patch.object(fill_area_country, "delay")  # no broker here
        lookup.start()
        self.addCleanup(lookup.stop)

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

    def test_recompute_does_not_load_the_area_map_data(self):
        self.fallback.stop()
        self.activity(date(2026, 1, 20))

        with CaptureQueriesContext(connection) as captured:
            recompute_activity_costs(self.user.pk)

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


CHF75 = Money(75, "CHF")
EUR60 = Money(60, "EUR")


class CountryLookupTestCase(TransactionTestCase):
    """Real commits: an area without a country, and the tasks run in place of being queued."""

    def setUp(self):
        cache.clear()
        for target in (
            "activities.tasks.send_activity_summary_email_task.delay",
            "activities.tasks.update_strava_description_task.delay",
            "activities.tasks.refresh_badges_task.delay",
            "activities.tasks.reassign_badges_task.delay",
            "activities.tasks.recalculate_completeness_task.delay",
        ):
            self.patch(mock.patch(target))
        self.recompute = self.patch(
            mock.patch.object(recompute_activity_costs, "delay", side_effect=recompute_activity_costs)
        )
        self.fill = self.patch(mock.patch.object(fill_area_country, "delay", side_effect=fill_area_country))
        self.in_transaction = []
        self.lookup = self.patch(mock.patch("osm.models.get_country_code", side_effect=self.answer))
        self.country = "at"
        self.user = self.make_user("skier")
        self.area = SkiArea.objects.create(osm_id=1, name="Area", geom=square(46.0, 8.0))

    def patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def answer(self, osm_id, osm_type):
        self.in_transaction.append(connection.in_atomic_block)
        return self.country

    def make_user(self, name):
        user = User.objects.create_user(name, f"{name}@example.com", "pw")
        UserProfile.objects.create(user=user, profile_confirmed=True, timezone="Europe/Zurich")
        return user

    def day(self, user=None, area=None, day=20, cost=None):
        when = datetime(2026, 1, day, 10, 0, tzinfo=ZURICH)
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
            value=cost,
        )

    def price(self, activity):
        """Price the day as an analysis does, within a transaction."""
        with transaction.atomic():
            ActivityParser().assign_cost(activity)

    def amounts(self, activity):
        activity.refresh_from_db()
        return activity.cost, activity.value

    def stored_country(self):
        return SkiArea.objects.values_list("country", flat=True).get(pk=self.area.pk)


class CountryLookupTests(CountryLookupTestCase):
    def test_an_analysis_asks_nothing_before_its_commit(self):
        self.fill.side_effect = None  # queued only

        with transaction.atomic():
            activity = process_track(self.user, make_track())
            self.fill.assert_not_called()

        self.assertEqual(activity.ski_area, self.area)
        self.lookup.assert_not_called()
        self.fill.assert_called_once_with(self.area.pk)
        self.assertEqual(self.amounts(activity), (CHF75, CHF75))

    def test_the_price_follows_after_the_commit(self):
        activity = process_track(self.user, make_track())

        self.assertEqual(self.in_transaction, [False])
        self.assertEqual(self.stored_country(), "AT")
        self.assertEqual(self.amounts(activity), (EUR60, EUR60))

    def test_every_skier_of_the_area_follows_and_covered_days_stay_free(self):
        other = self.make_user("other")
        theirs = self.day(user=other, cost=CHF75)
        covered_user = self.make_user("holder")
        with mock.patch("cost.signals.recompute_activity_costs.delay"):
            SeasonPass.objects.create(
                user=covered_user,
                skiarea=self.area,
                valid_from=date(2026, 1, 1),
                valid_until=date(2026, 3, 31),
                price=Money(300, "CHF"),
            )
        covered = self.day(user=covered_user, cost=Money(0, "CHF"))
        activity = self.day()
        modified_on = SkiArea.objects.get(pk=self.area.pk).modified_on

        self.price(activity)

        self.assertEqual(self.amounts(activity), (EUR60, EUR60))
        self.assertEqual(self.amounts(theirs), (EUR60, EUR60))
        self.assertEqual(self.amounts(covered), (Money(0, "EUR"), EUR60))
        self.assertGreater(SkiArea.objects.get(pk=self.area.pk).modified_on, modified_on)

    def test_no_answer_keeps_the_price_and_asks_once_a_day(self):
        self.country = None
        first, second = self.day(day=20), self.day(day=21)

        with self.assertNoLogs("core", level="WARNING"):
            self.price(first)
            self.price(second)

        self.assertEqual(self.lookup.call_count, 1)
        self.assertIsNone(self.stored_country())
        self.assertEqual(self.amounts(first), (CHF75, CHF75))
        self.recompute.assert_not_called()

        cache.clear()  # a day later
        self.country = "at"
        self.price(second)

        self.assertEqual(self.lookup.call_count, 2)
        self.assertEqual(self.amounts(first), (EUR60, EUR60))

    def test_an_answer_that_is_no_country_code_counts_as_none(self):
        activity = self.day()

        for answer in ("Switzerland", "C", "4x", ""):
            with self.subTest(answer=answer):
                self.country = answer
                with self.assertLogs("core", level="INFO"):
                    fill_area_country(self.area.pk)  # raises nothing
                self.assertIsNone(self.stored_country())

        cache.clear()
        self.lookup.reset_mock()
        self.country = "Switzerland"
        self.price(activity)
        self.price(activity)

        self.assertEqual(self.lookup.call_count, 1)
        self.assertEqual(self.amounts(activity), (CHF75, CHF75))
        self.recompute.assert_not_called()
        self.assertTrue(cache.get(f"zz-area-country:{self.area.pk}"))  # asked again once this expires

    def test_a_service_timing_out_is_asked_once(self):
        self.lookup.side_effect = get_country_code
        activity = self.day()

        with mock.patch("osm.osm_interface.requests.post", side_effect=requests.Timeout) as post:
            with self.assertLogs("core", level="WARNING") as logs:
                self.price(activity)

        self.assertEqual(len(logs.records), 1)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.kwargs["timeout"], OVERPASS_CLIENT_TIMEOUT)
        self.recompute.assert_not_called()
        self.assertEqual(self.amounts(activity), (CHF75, CHF75))
        self.assertLessEqual(fill_area_country.time_limit, 420)

    def test_a_fan_out_that_stops_halfway_is_retried_for_everyone(self):
        skiers = [self.user] + [self.make_user(f"skier{i}") for i in range(3)]
        days = [self.day(user=skier, cost=CHF75) for skier in skiers]
        queued = []

        def queue(user_id):
            queued.append(user_id)
            if len(queued) == 2:
                raise OSError("broker away")
            recompute_activity_costs(user_id)

        self.recompute.side_effect = queue

        fill_area_country.apply(args=[self.area.pk])

        self.assertEqual(self.lookup.call_count, 1)
        self.assertEqual(len(queued), 2 + 4)
        self.assertEqual({self.amounts(day) for day in days}, {(EUR60, EUR60)})

    def test_the_retries_end(self):
        self.day(cost=CHF75)
        self.recompute.side_effect = OSError("broker away")

        result = fill_area_country.apply(args=[self.area.pk])

        self.assertTrue(result.failed())
        self.assertEqual(self.recompute.call_count, 1 + fill_area_country.max_retries)
        self.assertEqual(self.lookup.call_count, 1)
        # The main process leaves a task it has not finished with the broker
        self.assertTrue(fill_area_country.acks_late)

    def test_a_country_arriving_before_the_commit_is_used(self):
        activity = self.day()
        activity.ski_area  # loaded without a country

        with transaction.atomic():
            ActivityParser().assign_cost(activity)
            # What the task does in another process meanwhile, before this day could be seen
            SkiArea.objects.filter(pk=self.area.pk).update(country="at")

        self.fill.assert_not_called()
        self.recompute.assert_called_once_with(self.user.pk)
        self.assertEqual(self.amounts(activity), (EUR60, EUR60))

    def test_the_letter_case_of_a_stored_country_changes_no_cost(self):
        for osm_id, (code, price) in enumerate((("ch", CHF75), ("at", EUR60)), start=2):
            for stored in (code, code.upper()):
                with self.subTest(stored=stored):
                    area = SkiArea.objects.create(osm_id=osm_id * 10 + stored.isupper(), name=stored)
                    # update() stores the letters as they are; create() would turn them into capitals
                    SkiArea.objects.filter(pk=area.pk).update(country=stored)
                    area.refresh_from_db()
                    activity = self.day(area=area)
                    self.price(activity)
                    self.assertEqual(self.amounts(activity), (price, price))
        self.lookup.assert_not_called()

    def test_a_ticket_price_or_a_known_country_needs_no_lookup(self):
        TicketPrice.objects.create(
            skiarea=self.area, price=Money(81, "CHF"), valid_from=date(2026, 1, 1), valid_until=date(2026, 3, 31)
        )
        known = SkiArea.objects.create(osm_id=2, name="Known", country="AT")
        unlisted = SkiArea.objects.create(osm_id=3, name="Unlisted", country="JP")

        for area in (self.area, known, unlisted):
            self.price(self.day(area=area))

        self.fill.assert_not_called()
        self.recompute.assert_not_called()
        self.lookup.assert_not_called()

    def test_a_recompute_asks_once_per_area_and_ends(self):
        other_area = SkiArea.objects.create(osm_id=2, name="Other")
        for area in (self.area, other_area):
            for day in (20, 21, 22):
                self.day(area=area, day=day)

        for country in (None, "at"):
            with self.subTest(country=country):
                cache.clear()
                SkiArea.objects.update(country=None)
                Activity.objects.update(cost=None, value=None)
                self.country = country
                self.lookup.reset_mock()
                self.recompute.reset_mock()

                with self.assertLogs("core", level="INFO"):
                    recompute_activity_costs(self.user.pk)

                self.assertEqual(self.lookup.call_count, 2)
                # Here the tasks run in place: one per area, and one for the second area's older price
                self.assertEqual(self.recompute.call_count, 3 if country else 0)
                # Also with the recompute that read "no country" writing its amounts
                self.assertEqual({a.cost for a in Activity.objects.all()}, {EUR60 if country else CHF75})

    def test_a_country_set_meanwhile_is_not_overwritten(self):
        def set_by_hand(osm_id, osm_type):
            SkiArea.objects.filter(pk=self.area.pk).update(country="CH")
            return "at"

        self.lookup.side_effect = set_by_hand
        activity = self.day()

        self.price(activity)

        self.assertEqual(self.stored_country(), "CH")
        self.assertEqual(self.amounts(activity), (CHF75, CHF75))

    def test_the_lookup_writes_only_the_country(self):
        def rename(osm_id, osm_type):
            SkiArea.objects.filter(pk=self.area.pk).update(name="New name")
            return "at"

        self.lookup.side_effect = rename

        fill_area_country(self.area.pk)

        self.area.refresh_from_db()
        self.assertEqual((self.area.name, self.area.country.code), ("New name", "AT"))

    def test_rolled_back_queues_nothing(self):
        activity = self.day()

        with transaction.atomic():
            ActivityParser().assign_cost(activity)
            transaction.set_rollback(True)

        self.fill.assert_not_called()
        self.recompute.assert_not_called()
        self.assertIsNone(cache.get(f"zz-area-country:{self.area.pk}"))

    def test_a_failed_queuing_is_tried_again(self):
        self.fill.side_effect = OSError("broker down")
        activity = self.day()

        with self.assertLogs("django", level="ERROR"):
            self.price(activity)
        self.assertIsNone(cache.get(f"zz-area-country:{self.area.pk}"))

        self.fill.side_effect = fill_area_country
        self.price(activity)
        self.assertEqual(self.amounts(activity), (EUR60, EUR60))

    def test_a_deleted_area_is_ignored(self):
        fill_area_country(0)
        self.lookup.assert_not_called()
