"""After a map import the days of an area without a boundary move to the polygon of the same place. Invented rows."""

from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from djmoney.money import Money

from activities import area_moves
from activities.activity_parser import ActivityParser
from activities.badges import assign_badges, reassign_all_badges, refresh_badges
from activities.models import Activity, ActivityBadge, LiftRide, RideCorrection, Trip
from activities.tests.regression.resort import lonlat
from activities.trips import cluster_activities_into_trips
from api.tests.support import make_activity, make_lap
from api.tests.test_areas import make_covered_area, make_lift as make_covered_lift, ride
from cost.models import SeasonPass, TicketPrice
from osm import topology
from osm.models import SkiArea, SkiAreaNetwork, SkiAreaNetworkMember
from osm.same_areas import cached_polygon_of
from osm.tests_area_map import make_lift
from osm.tests_same_areas import IMPORT, LONG_AGO, around, make_polygon, make_relation, seen

FIRST = datetime(2026, 1, 15, 9, tzinfo=timezone.utc)


def day(number):
    return FIRST + timedelta(days=number)


class MovesMixin:
    """A relation with 20 lifts and a polygon around the first 12."""

    def setUp(self):
        cache.clear()
        super().setUp()
        for target in (
            "activities.tasks.refresh_badges_task.delay",
            "cost.tasks.recompute_activity_costs.delay",
        ):
            patcher = patch(target)
            mock = patcher.start()
            self.addCleanup(patcher.stop)
            setattr(self, target.split(".")[-2], mock)
        self.old, self.lifts = make_relation(20)
        self.new = around(12)
        topology.bump()
        self.user = User.objects.create_user("skier", "skier@example.com")

    def skied(self, number, lifts=(0,), area=None, **fields):
        start = day(number)
        activity = make_activity(
            self.user,
            start_time=start,
            timestamp=start,
            ski_area=area or self.old,
            num_lift_rides=len(lifts),
            **fields,
        )
        lap = make_lap(activity)
        for index in lifts:
            LiftRide.objects.create(lap=lap, aerialway=self.lifts[index], uphill=True, timestamp=start)
        return activity

    def area_of(self, activity):
        return Activity.objects.get(pk=activity.pk).ski_area_id

    def season_pass(self, **fields):
        dates = {"valid_from": date(2025, 11, 1), "valid_until": date(2026, 5, 1)}
        return SeasonPass.objects.create(user=self.user, price=100, **{**dates, **fields})

    def area_badges(self, area):
        """{"LIFTS:25": the day that holds it} of the area."""
        prefix = f"AREA:{area.osm_id}:"
        rows = ActivityBadge.objects.filter(badge__natural_key__startswith=prefix)
        return {key.removeprefix(prefix): day for key, day in rows.values_list("badge__natural_key", "activity_id")}


class AreaMoveTests(MovesMixin, TestCase):
    def move(self):
        with self.captureOnCommitCallbacks(execute=True):
            area_moves.move_days()

    def new_day_at(self, x, y):
        topology.bump()
        return ActivityParser()._find_ski_area(Point(*lonlat(x, y), srid=4326), "test").pk

    def test_old_days_move_and_a_new_day_goes_there_too(self):
        made = [self.skied(0), self.skied(1, lifts=(15,))]
        # Inside the polygon, and outside it beside a lift of the relation
        self.assertEqual(self.new_day_at(0, 0), self.new.pk)
        self.assertEqual(self.new_day_at(1500, -100), self.new.pk)

        self.move()

        self.assertEqual([self.area_of(activity) for activity in made], [self.new.pk] * 2)

    def test_a_polygon_that_is_not_the_same_place_changes_nothing(self):
        for name, case in {"9 of 20": {"east": 850}, "no name": {"name": None}}.items():
            with self.subTest(name):
                SkiArea.objects.filter(pk=self.new.pk).delete()
                self.new = make_polygon(101, -50, case.get("east", 1150), name=case.get("name", "Resort"))
                activity = self.skied(0)

                self.move()

                self.assertEqual(self.area_of(activity), self.old.pk)
                self.assertEqual(self.new_day_at(1500, -100), self.old.pk)

    def test_a_day_stays_on_a_small_area_that_only_the_lists_pair(self):
        small = SkiArea.objects.create(osm_id=2, name="Little Peak")
        lift = make_lift("Little", [(5000, 0), (5000, 1000)], verified_on=IMPORT)
        small.ways.add(lift.way)
        polygon = make_polygon(101, 4950, 5050, name="Little Peak")
        topology.bump()
        activity = self.skied(0, lifts=(), area=small)

        self.move()

        self.assertEqual(self.area_of(activity), small.pk)
        self.assertEqual(cached_polygon_of([small.pk]), {small.pk: polygon.pk})

    def test_a_day_with_a_pass_only_for_the_old_area_stays(self):
        self.season_pass(skiarea=self.old, valid_until=day(0).date())
        kept, moved = self.skied(0), self.skied(1)

        with self.assertLogs(area_moves.logger, "INFO") as log:
            self.move()

        self.assertEqual((self.area_of(kept), self.area_of(moved)), (self.old.pk, self.new.pk))
        self.assertIn("1 days of 1 areas moved, 1 days kept for a pass, 0 days skipped", log.output[-1])
        self.assertTrue(log.output[-1].endswith(f"; {self.old.pk}->{self.new.pk}"), log.output[-1])

    def test_a_day_covered_at_the_polygon_too_moves(self):
        network = SkiAreaNetwork.objects.create(name="Both")
        for area in (self.old, self.new):
            SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area)
        self.season_pass(skiarea_network=network)
        by_network = self.skied(0)

        self.move()

        self.assertEqual(self.area_of(by_network), self.new.pk)

    def test_two_passes_that_cover_both_let_the_day_move(self):
        self.season_pass(skiarea=self.old)
        self.season_pass(skiarea=self.new)
        activity = self.skied(0)

        self.move()

        self.assertEqual(self.area_of(activity), self.new.pk)

    def badges(self, activity):
        return set(ActivityBadge.objects.filter(activity=activity).values_list("badge__natural_key", flat=True))

    def test_badges_are_right_for_both_areas(self):
        self.season_pass(skiarea=self.old, valid_until=day(0).date())
        kept = self.skied(0)
        first = self.skied(1, lifts=(0, 1, 2))
        second = self.skied(2, lifts=(3, 4, 5))
        there = self.skied(3, area=self.new)
        for activity in (kept, first, second, there):
            assign_badges(activity)
        self.assertIn("FIRST_SKI_AREA", self.badges(there))
        self.assertNotIn("FIRST_SKI_AREA", self.badges(first))
        self.assertEqual(self.area_badges(self.new), {})
        self.refresh_badges_task.side_effect = refresh_badges

        self.move()

        firsts = [a for a in (kept, first, second, there) if "FIRST_SKI_AREA" in self.badges(a)]
        self.assertEqual(firsts, [kept, first])
        # 3 and 6 of the polygon's 12 lifts
        self.assertEqual(self.area_badges(self.new), {"LIFTS:25": first.pk, "LIFTS:50": second.pk})

    def test_a_day_that_stays_becomes_the_first_of_the_old_area(self):
        self.season_pass(skiarea=self.old, valid_from=day(5).date())
        # Days apart, so that no streak has the later one judged anyway
        moved, kept = self.skied(0), self.skied(5)
        for activity in (moved, kept):
            assign_badges(activity)
        self.assertNotIn("FIRST_SKI_AREA", self.badges(kept))
        self.refresh_badges_task.side_effect = refresh_badges

        self.move()

        self.assertIn("FIRST_SKI_AREA", self.badges(moved))
        self.assertIn("FIRST_SKI_AREA", self.badges(kept))

    def test_only_the_area_changes_also_on_a_corrected_day(self):
        made = [self.skied(0, version=3), self.skied(1, version=3, manually_modified=True, processed_on=day(2))]
        RideCorrection.objects.create(activity=made[1], kind="lift_add", ride_id=1, activity_version=3)
        fields = ("version", "processed_on", "manually_modified")
        rows = list(Activity.objects.order_by("pk").values(*fields))
        rides = list(LiftRide.objects.order_by("pk").values())

        self.move()

        self.assertEqual([self.area_of(activity) for activity in made], [self.new.pk] * 2)
        self.assertEqual(list(Activity.objects.order_by("pk").values(*fields)), rows)
        self.assertEqual(list(LiftRide.objects.order_by("pk").values()), rides)
        self.assertEqual(RideCorrection.objects.count(), 1)

    def test_trips_take_the_name_of_the_polygon(self):
        # Run what the saves leave for the commit, or the move would only join that
        with self.captureOnCommitCallbacks(execute=True):
            self.skied(0)
            self.skied(1)
        cluster_activities_into_trips(self.user)
        self.assertNotIn(self.new.name, Trip.objects.get().name)

        self.move()

        self.assertIn(self.new.name, Trip.objects.get().name)

    def test_a_moved_day_has_its_new_cost_even_if_the_run_is_killed_and_no_task_can_be_queued(self):
        for area, price in ((self.old, 50), (self.new, 60)):
            TicketPrice.objects.create(skiarea=area, price=price, valid_from=date(2025, 11, 1), valid_until=day(90))
        first, second = self.skied(0, cost=Money(50, "CHF")), self.skied(1, cost=Money(50, "CHF"))
        self.recompute_activity_costs.side_effect = OSError

        class Killed(BaseException):
            pass

        def killed(activity):
            if activity.pk == second.pk:
                raise Killed

        with patch.object(area_moves, "assign_badges", killed), self.assertRaises(Killed):
            self.move()

        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((first.ski_area, first.cost, first.value), (self.new, Money(60, "CHF"), Money(60, "CHF")))
        self.assertEqual((second.ski_area, second.cost), (self.old, Money(50, "CHF")))

    def test_a_moved_day_that_a_pass_covers_costs_nothing(self):
        for area in (self.old, self.new):
            self.season_pass(skiarea=area)
        activity = self.skied(0, cost=Money(50, "CHF"))

        self.move()

        activity.refresh_from_db()
        self.assertEqual(activity.cost.amount, 0)
        self.assertGreater(activity.value.amount, 0)

    def test_a_second_run_writes_nothing(self):
        self.season_pass(skiarea=self.old, valid_until=day(0).date())
        self.skied(0)
        self.skied(1)
        self.move()

        with CaptureQueriesContext(connection) as queries:
            self.move()

        self.assertEqual(self.written(queries), [])

    def test_without_days_to_move_nothing_is_written(self):
        self.skied(0, area=self.new)

        with CaptureQueriesContext(connection) as queries:
            self.move()

        self.assertEqual(self.written(queries), [])

    def written(self, queries):
        written = [q["sql"] for q in queries if q["sql"].startswith(("INSERT", "UPDATE", "DELETE"))]
        return [sql for sql in written if "django_cache_table" not in sql]

    def test_an_area_given_before_the_day_is_locked_stays(self):
        activity = self.skied(0)
        other = make_polygon(200, 3000, 4000, name="Elsewhere")
        lock = area_moves._lock_activity

        def parsed_first(*args):
            Activity.objects.filter(pk=activity.pk).update(ski_area=other)
            return lock(*args)

        with patch.object(area_moves, "_lock_activity", parsed_first):
            self.move()

        self.assertEqual(self.area_of(activity), other.pk)

    def test_an_error_on_one_day_leaves_the_others(self):
        first, second = self.skied(0), self.skied(1)

        def failing(activity):
            if activity.pk == first.pk:
                raise ValueError("private detail")

        with patch.object(area_moves, "assign_badges", failing), self.assertLogs(area_moves.logger, "INFO") as log:
            self.move()

        self.assertEqual((self.area_of(first), self.area_of(second)), (self.old.pk, self.new.pk))
        self.assertIn(f"A day of ski area {self.old.pk} not moved: ValueError", log.output[0])
        self.assertNotIn("private detail", "".join(log.output))
        self.assertIn("1 days of 1 areas moved, 0 days kept for a pass, 1 days skipped", log.output[-1])

    def test_the_days_beyond_the_time_budget_wait(self):
        activity = self.skied(0)

        with patch.object(area_moves, "BUDGET_SECONDS", 0):
            self.move()

        self.assertEqual(self.area_of(activity), self.old.pk)


class GoneOutlineDayTests(MovesMixin, TestCase):
    """``self.gone`` is around all 20 lifts and ``self.new``, on the map, around 12 of them."""

    def setUp(self):
        super().setUp()
        seen(self.new, IMPORT)
        self.gone = seen(around(20, osm_id=300, name="Fictive Peak Former"), LONG_AGO)

    move = AreaMoveTests.move
    new_day_at = AreaMoveTests.new_day_at
    written = AreaMoveTests.written

    def far(self, osm_id, when, **fields):
        """An outline away from all lifts."""
        return seen(make_polygon(osm_id, 3000, 4000, **fields), when)

    def test_a_new_day_takes_the_outline_on_the_map_also_with_the_higher_id(self):
        gone, living = self.far(400, LONG_AGO), self.far(401, IMPORT)
        self.assertLess(gone.pk, living.pk)

        self.assertEqual(self.new_day_at(3500, 500), living.pk)

    def test_a_new_day_in_a_gone_outline_takes_its_successor(self):
        # Outside ``self.new``, inside the gone one
        self.assertEqual(self.new_day_at(1800, 500), self.new.pk)

    def test_a_new_day_beside_a_lift_is_not_stored_on_a_gone_outline_with_a_successor(self):
        # The gone outline around 12 lifts has a successor around 7, too few for the 20 of the relation
        SkiArea.objects.filter(pk__in=[self.new.pk, self.gone.pk]).delete()
        gone = seen(around(12, osm_id=301), LONG_AGO)
        successor = seen(around(7, osm_id=302), IMPORT)
        self.assertEqual(self.new_day_at(0, 0), successor.pk)

        # Beside a lift of the relation, outside all outlines
        day_outside = self.new_day_at(1500, -100)
        self.assertNotEqual(day_outside, gone.pk)
        self.assertEqual(day_outside, self.old.pk)

    def test_a_new_day_in_a_gone_outline_without_a_successor_takes_it(self):
        gone = self.far(400, LONG_AGO)
        self.far(401, IMPORT, name="Elsewhere", north=-10)

        self.assertEqual(self.new_day_at(3500, 500), gone.pk)

    def test_two_outlines_on_the_map_the_lowest_id_for_a_new_and_a_moved_day(self):
        second = seen(around(20, osm_id=301), IMPORT)
        self.assertLess(self.new.pk, second.pk)
        activity = self.skied(0, area=self.gone)

        self.assertEqual(self.new_day_at(0, 0), self.new.pk)
        self.move()

        self.assertEqual(self.area_of(activity), self.new.pk)

    def test_a_named_outline_before_an_unnamed_one_for_a_new_day(self):
        unnamed = self.far(400, IMPORT, name=None)
        named = self.far(401, IMPORT)
        self.assertLess(unnamed.pk, named.pk)

        self.assertEqual(self.new_day_at(3500, 500), named.pk)

    def test_days_move_from_a_gone_outline_to_its_successor(self):
        activity = self.skied(0, area=self.gone, cost=Money(50, "CHF"))
        TicketPrice.objects.create(skiarea=self.new, price=60, valid_from=date(2025, 11, 1), valid_until=day(90))

        self.move()

        activity.refresh_from_db()
        self.assertEqual((activity.ski_area_id, activity.cost), (self.new.pk, Money(60, "CHF")))

    def judge(self, activity, area):
        refresh_badges(self.user.pk, [[activity.start_time.isoformat(), "UTC", [area.pk]]])

    def test_the_badges_of_both_outlines_are_right_after_the_move(self):
        first = self.skied(0, lifts=(0, 1, 2), area=self.gone)
        second = self.skied(1, lifts=(3, 4, 5), area=self.gone)
        self.judge(second, self.gone)
        former = self.area_badges(self.gone)
        self.assertEqual(former, {"LIFTS:25": second.pk})  # 5 of 20
        self.assertEqual(self.area_badges(self.new), {})
        self.refresh_badges_task.side_effect = refresh_badges

        self.move()

        self.assertEqual(self.area_of(first), self.new.pk)
        self.assertEqual(self.area_badges(self.new), {"LIFTS:25": first.pk, "LIFTS:50": second.pk})  # 3 and 6 of 12
        self.assertEqual(self.area_badges(self.gone), former)

    def network(self, name, member):
        """A network of ``member`` and two other areas, each with a lift and a day that rode it."""
        network = SkiAreaNetwork.objects.create(name=name)
        SkiAreaNetworkMember.objects.create(ski_area_network=network, member=member)
        for number in range(2):
            area = make_covered_area(f"{name} {number}")
            lift = make_covered_lift(area)
            SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area)
            ride(self.user, area, [lift], day(10 + number))
        topology.bump()
        return network

    def network_days(self, network):
        rows = ActivityBadge.objects.filter(badge__natural_key__startswith=f"NETWORK:{network.pk}:")
        return dict(rows.values_list("badge__natural_key", "activity_id"))

    def test_the_network_badges_are_right_after_the_move(self):
        former, successor = self.network("Former", self.gone), self.network("Successor", self.new)
        # A day without a ride: only its area says where it was
        visit = self.skied(0, lifts=(), area=self.gone)
        self.judge(visit, self.gone)
        held = self.network_days(former)
        self.assertIn(f"NETWORK:{former.pk}:VISITED", held)
        self.assertEqual(self.network_days(successor), {})
        self.refresh_badges_task.side_effect = refresh_badges

        self.move()

        self.assertEqual(self.area_of(visit), self.new.pk)
        self.assertIn(f"NETWORK:{successor.pk}:VISITED", self.network_days(successor))
        self.assertEqual(self.network_days(former), held)
        reassign_all_badges(self.user)
        self.assertEqual(self.network_days(former), held)

    def test_days_stay_with_fewer_than_half_of_the_lifts(self):
        SkiArea.objects.filter(pk=self.new.pk).delete()
        seen(around(9, osm_id=301), IMPORT)
        activity = self.skied(0, area=self.gone)

        self.move()

        self.assertEqual(self.area_of(activity), self.gone.pk)

    def test_days_stay_for_a_pass_only_for_the_gone_outline(self):
        self.season_pass(skiarea=self.gone)
        activity = self.skied(0, area=self.gone)

        self.move()

        self.assertEqual(self.area_of(activity), self.gone.pk)

    def test_a_second_run_writes_nothing_and_an_outline_that_comes_back_takes_no_day_back(self):
        activity = self.skied(0, area=self.gone)
        self.move()
        with CaptureQueriesContext(connection) as queries:
            self.move()
        self.assertEqual(self.written(queries), [])

        seen(self.gone, IMPORT)
        self.move()

        self.assertEqual(self.area_of(activity), self.new.pk)

    def test_days_do_not_move_to_a_gone_outline(self):
        seen(self.new, LONG_AGO)
        self.far(400, IMPORT)
        self.far(401, IMPORT)
        self.far(402, IMPORT)
        activity = self.skied(0)

        self.move()

        self.assertEqual(self.area_of(activity), self.old.pk)

    def test_memberships_that_lack_the_outline_are_named(self):
        network = SkiAreaNetwork.objects.create(name="Some")
        for area in (self.old, self.gone):
            SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area)

        with self.assertLogs(area_moves.logger, "INFO") as log:
            self.move()

        named = [line for line in log.output if "memberships without" in line]
        self.assertEqual(len(named), 1)
        for area in (self.old, self.gone):
            self.assertIn(f"{network.pk}: {area.pk}->{self.new.pk}", named[0])
        self.assertNotIn("Some", named[0])
        self.assertEqual(SkiAreaNetworkMember.objects.count(), 2)

    def test_no_line_if_no_membership_lacks_it(self):
        network = SkiAreaNetwork.objects.create(name="Some")
        for area in (self.old, self.gone, self.new):
            SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area)

        with self.assertNoLogs(area_moves.logger, "INFO"):
            self.move()


class LockedDayTests(MovesMixin, TransactionTestCase):
    """Committed rows, so that another connection can hold one of them."""

    def test_a_locked_day_is_skipped_and_the_others_move(self):
        busy, free = self.skied(0), self.skied(1)
        other = connection.get_new_connection(connection.get_connection_params())
        try:
            other.execute("SELECT 1 FROM activities_activity WHERE id = %s FOR UPDATE", [busy.pk])
            with patch.object(area_moves, "LOCK_TIMEOUT", "100ms"):
                area_moves.move_days()
        finally:
            other.close()

        self.assertEqual((self.area_of(busy), self.area_of(free)), (self.old.pk, self.new.pk))
