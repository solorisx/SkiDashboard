"""Badges for an area's lifts, pistes and colours, on invented areas."""

import itertools
import threading
import time
from contextlib import contextmanager
from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon, Point, Polygon
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from activities import area_backfill, area_badges, badges, reprocess_campaign, ride_edits, tasks
from activities.badges import assign_badges, reassign_all_badges, refresh_badges, schedule_badge_refresh
from activities.models import Activity, ActivityBadge, Badge, Lap, LiftRide, PisteRide
from api.tests.test_areas import at, make_covered_area, make_lift, make_pass, make_piste, name_apart, ride
from api.tests.test_gone import LAST_SEEN, import_without, run
from core.models import UserProfile
from osm import area_map, piste_groups, topology
from osm.models import Aerialway, Node, Piste, Region, SkiArea, SkiAreaNetwork, SkiAreaNetworkMember

QUERIES_OF_A_DAY = 12  # the most that the area badges of one day in one area may add


def on_the_map(*lines):
    """As stored long before every award, and visible to the kept lines."""
    for line in lines:
        type(line).objects.filter(pk=line.pk).update(created_on=at(2020, 1, 1))
    topology.bump()


def redrawn(*gone, seen=LAST_SEEN):
    """As an import after the awards leaves the database: ``gone`` was not in the file, last seen at ``seen``."""
    for model in (Aerialway, Piste):
        model.objects.update(verified_on=timezone.now())
        model.objects.filter(pk__in=[line.pk for line in gone if isinstance(line, model)]).update(verified_on=seen)
    topology.bump()


class AreaBadgesTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("u")
        UserProfile.objects.create(user=self.user)
        self.area = make_covered_area()

    def lifts(self, number, area=None):
        found = [make_lift(area or self.area) for _ in range(number)]
        on_the_map(*found)
        return found

    def pistes(self, number, difficulty="easy"):
        found = [make_piste(self.area) for _ in range(number)]
        name_apart(*found)
        Piste.objects.filter(pk__in=[piste.pk for piste in found]).update(piste_difficulty=difficulty)
        on_the_map(*found)
        return found

    def day(self, when, lines, area=None):
        activity = ride(self.user, area or self.area, lines, when)
        activity.set_num_lift_rides()
        return activity

    def judge(self, *areas, removing=False, before=None):
        area_badges.refresh(self.user, {area.pk: removing for area in areas or [self.area]}, before=before)

    def rides_of(self, *days):
        """The rides of the days as a change carries them: read before they are taken away."""
        return [(day.start_time, *badges.ridden_lines(day.pk)) for day in days]

    def held(self, area=None):
        """{"LIFTS:25": the day that holds it} of the area."""
        prefix = f"AREA:{(area or self.area).osm_id}:"
        rows = ActivityBadge.objects.filter(activity__user=self.user, badge__natural_key__startswith=prefix)
        found = {key.removeprefix(prefix): day for key, day in rows.values_list("badge__natural_key", "activity_id")}
        self.assertEqual(len(found), rows.count(), "one award per user and step")
        return found

    def rarities(self):
        rows = ActivityBadge.objects.filter(badge__natural_key__startswith="AREA:")
        prefix = f"AREA:{self.area.osm_id}:"
        return {
            key.removeprefix(prefix): rarity for key, rarity in rows.values_list("badge__natural_key", "badge__rarity")
        }


class Steps(AreaBadgesTestCase):
    def test_each_step_on_the_day_that_reached_it_by_the_count_of_the_area_page(self):
        lifts, pistes = self.lifts(8), self.pistes(4, "intermediate")
        first = self.day(at(2026, 1, 10), [*lifts[:2], pistes[0]])
        second = self.day(at(2026, 1, 11), [*lifts[2:6], pistes[1]])
        third = self.day(at(2026, 1, 12), [*lifts[6:], *pistes[2:]])

        self.judge()

        self.assertEqual(
            self.held(),
            {
                "LIFTS:25": first.pk,
                "LIFTS:50": second.pk,
                "LIFTS:75": second.pk,
                "LIFTS:100": third.pk,
                "PISTES:25": first.pk,
                "PISTES:50": second.pk,
                "PISTES:75": third.pk,
                "PISTES:100": third.pk,
                "RED": third.pk,
            },
        )
        rarities = self.rarities()
        self.assertEqual(
            [rarities[f"LIFTS:{step}"] for step in (25, 50, 75, 100)], ["bronze", "silver", "gold", "platinum"]
        )
        self.assertEqual((rarities["RED"], rarities["PISTES:100"]), ("silver", "silver"))  # 4 pistes: small
        with override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({self.user.pk})):
            self.client.force_login(self.user)
            page = self.client.get(f"/api/v1/areas/{self.area.pk}/ridden").json()
        self.assertEqual(len(page["lifts"]), 8)
        self.assertEqual(len([piste for piste in page["pistes"] if piste["first_ridden"]]), 4)

    def test_areas_with_few_lifts(self):
        for number, steps in ((1, {"100"}), (2, {"50", "100"}), (3, {"25", "50", "100"})):
            with self.subTest(lifts=number):
                area = make_covered_area()
                self.day(at(2026, 1, number), self.lifts(number, area), area)
                self.judge(area)
                self.assertEqual(set(self.held(area)), {f"LIFTS:{step}" for step in steps})
        rows = Badge.objects.filter(natural_key__startswith="AREA:")
        self.assertEqual(set(rows.values_list("rarity", flat=True)), {"bronze", "silver"})

    def test_two_black_pistes_give_no_colour_three_do(self):
        pistes = self.pistes(2, "advanced")
        self.day(at(2026, 1, 1), pistes)
        self.judge()
        self.assertNotIn("BLACK", self.held())
        self.assertNotIn("LIFTS:100", self.held())  # an area without lifts has no such family

        third = self.pistes(1, "expert")
        day = self.day(at(2026, 1, 2), third)
        self.judge()
        self.assertEqual(self.held()["BLACK"], day.pk)

    def test_an_area_without_pistes_has_no_piste_badges(self):
        self.day(at(2026, 1, 1), self.lifts(4))
        self.judge()
        self.assertEqual({key.split(":")[0] for key in self.held()}, {"LIFTS"})

    def test_colours_go_by_the_place(self):
        self.assertEqual(area_badges._colours_at(7, 46)["easy"], "blue")
        self.assertEqual(area_badges._colours_at(-106, 39)["intermediate"], "blue")
        self.assertNotIn("red", area_badges._colours_at(-106, 39).values())
        self.assertEqual(area_badges._colours_at(138, 36)["intermediate"], "red")
        self.assertEqual(area_badges._colours_at(138, 36)["easy"], "green")
        self.assertEqual(area_badges._colours_at(86, 28)["easy"], "blue")  # the Himalaya
        self.assertEqual(area_badges._colours_at(170, -44)["easy"], "green")

    def test_one_day_completes_two_neighbouring_areas(self):
        neighbour = make_covered_area("Next")
        day = self.day(at(2026, 1, 1), [*self.lifts(1), *self.lifts(1, neighbour)])
        self.judge(self.area, neighbour)
        self.assertEqual(self.held(), {"LIFTS:100": day.pk})
        self.assertEqual(self.held(neighbour), {"LIFTS:100": day.pk})

    def test_rides_count_whichever_area_the_day_belongs_to_and_only_the_users(self):
        lifts = self.lifts(2)
        ride(User.objects.create_user("o"), self.area, lifts, at(2025, 1, 1))
        day = self.day(at(2026, 1, 1), lifts, make_covered_area("Next"))
        self.judge()
        self.assertEqual(self.held(), {"LIFTS:50": day.pk, "LIFTS:100": day.pk})


class Keeping(AreaBadgesTestCase):
    def test_a_later_way_that_joins_two_pistes_takes_nothing_away(self):
        def piste(name, start, end):
            return run(self.area, name, start, end, piste_difficulty="advanced")

        pistes = [piste("Long", (0, 0), (2, 2)), piste("Long", (0, 30), (2, 32))]
        pistes += [piste("C", (40, 0), (42, 2)), piste("D", (40, 30), (42, 32))]
        on_the_map(*pistes)
        day = self.day(at(2026, 1, 1), pistes[:3])
        self.judge()
        self.assertEqual(self.held()["PISTES:75"], day.pk)
        before = self.held()

        piste("Long", (0, 15), (2, 17))  # the two are one piste now: 2 of 3 are ridden
        topology.bump()
        with patch.object(piste_groups, "as_if_only", wraps=piste_groups.as_if_only) as again:
            self.judge(removing=True)
        # Not C and D, which no later way is part of
        self.assertEqual(
            {frozenset(call.args[0]) for call in again.call_args_list}, {frozenset(p.pk for p in pistes[:2])}
        )
        self.judge(removing=False)
        self.assertEqual(self.held(), before)
        self.judge(removing=True)
        self.assertEqual(self.held(), before)

        # Ridden on a day before the award, as after a re-read: with it too few, without it enough
        self.day(at(2025, 12, 1), [Piste.objects.latest("pk")])
        self.judge(removing=True)
        self.assertEqual(self.held()["PISTES:75"], before["PISTES:75"])

    def test_a_new_lift_takes_nothing_away(self):
        lifts = self.lifts(4)
        first = self.day(at(2026, 1, 1), lifts)
        other = make_covered_area("Next")
        elsewhere = self.day(at(2026, 1, 2), self.lifts(2, other), other)
        self.judge(self.area, other)
        before = self.held()

        make_lift(self.area)  # stored now, after the awards
        topology.bump()
        self.day(at(2026, 2, 1), lifts[:1])
        self.judge(removing=False)
        self.assertEqual(self.held(), before)
        self.judge(removing=True)
        self.assertEqual(self.held(), before)
        ride_edits.delete_lift_ride(self.user, elsewhere.pk, LiftRide.objects.filter(lap__activity=elsewhere)[0].pk)
        refresh_badges(self.user.pk, [["2026-01-02T12:00:00+00:00", "", [other.pk, -(2 * self.area.pk + 1)]]])
        self.assertEqual(self.held(), before)
        self.assertEqual(before["LIFTS:100"], first.pk)

    def test_correcting_the_last_lift_away_removes_it_and_adding_it_gives_one(self):
        lifts = self.lifts(4)
        day = self.day(at(2026, 1, 1), lifts)
        self.judge()
        ride_ = LiftRide.objects.get(lap__activity=day, aerialway=lifts[3])
        lap, when = ride_.lap, ride_.lap.start_time.time()
        ride_edits.delete_lift_ride(self.user, day.pk, ride_.pk)
        self.judge(removing=False)
        self.assertIn("LIFTS:100", self.held())  # a new day removes nothing
        self.judge(removing=True)
        self.assertEqual(set(self.held()), {"LIFTS:25", "LIFTS:50", "LIFTS:75"})

        ride_edits.add_lift_ride(self.user, day.pk, lap.pk, lifts[3], when, True)
        self.judge(removing=True)
        self.judge(removing=True)
        self.assertEqual(self.held()["LIFTS:100"], day.pk)

    def test_a_later_day_takes_over_only_when_the_holder_lost_its_rides(self):
        lifts = self.lifts(2)
        first = self.day(at(2026, 1, 1), lifts)
        second = self.day(at(2026, 1, 2), lifts)
        self.judge()
        LiftRide.objects.filter(lap__activity=first).delete()
        self.judge(removing=False)
        self.assertEqual(self.held()["LIFTS:100"], first.pk)
        self.judge(removing=True)
        self.assertEqual(self.held()["LIFTS:100"], second.pk)

    def test_an_older_day_imported_later_takes_the_award_with_its_age(self):
        lifts = self.lifts(4)
        self.day(at(2026, 1, 10), lifts)
        self.judge()
        rows = ActivityBadge.objects.filter(badge__natural_key__startswith="AREA:")
        before = dict(rows.values_list("pk", "created_on"))

        older = self.day(at(2025, 1, 10), lifts)
        self.judge()

        self.assertEqual(set(self.held().values()), {older.pk})
        self.assertEqual(dict(rows.values_list("pk", "created_on")), before)
        self.assertEqual(set(rows.values_list("achieved_on", flat=True)), {older.start_time})

    def test_a_deleted_day_takes_its_award_and_the_step_is_judged_on_todays_map(self):
        lifts = self.lifts(2)
        first = self.day(at(2026, 1, 1), lifts)
        second = self.day(at(2026, 1, 2), lifts)
        self.judge()
        first.delete()
        self.judge(removing=True)
        self.assertEqual(self.held()["LIFTS:100"], second.pk)

    def test_changed_lift_types(self):
        chairs = self.lifts(2)
        tow = make_lift(self.area, "platter")
        on_the_map(tow)
        day = self.day(at(2026, 1, 1), chairs)
        self.judge()
        self.assertNotIn("LIFTS:100", self.held())
        UserProfile.objects.filter(user=self.user).update(excluded_lift_types=["platter"])
        reassign_all_badges(User.objects.get(pk=self.user.pk))
        self.assertEqual(self.held()["LIFTS:100"], day.pk)
        UserProfile.objects.filter(user=self.user).update(excluded_lift_types=[])
        reassign_all_badges(User.objects.get(pk=self.user.pk))
        self.assertNotIn("LIFTS:100", self.held())

    def test_a_gone_lift_counts_if_ridden_when_judged_without_the_later_ones(self):
        lifts = self.lifts(4)
        day = self.day(at(2026, 1, 1), lifts)
        self.judge()
        make_lift(self.area)
        import_without(lifts[0])
        self.judge(removing=True)
        self.assertEqual(self.held()["LIFTS:100"], day.pk)

    def test_a_later_piste_takes_nothing_away(self):
        pistes = self.pistes(3, "advanced")
        day = self.day(at(2026, 1, 1), pistes)
        self.judge()
        later = make_piste(self.area)
        name_apart(later)
        Piste.objects.filter(pk=later.pk).update(piste_difficulty="advanced")
        topology.bump()
        self.judge(removing=True)
        self.assertEqual({self.held()["PISTES:100"], self.held()["BLACK"]}, {day.pk})


class SplitLater(AreaBadgesTestCase):
    def setUp(self):
        super().setUp()
        # Without a name: a way that goes on straight and a branch off it, which were one piste before the split
        self.top, self.on = run(self.area, None, (0, 0), (10, 0)), run(self.area, None, (10, 0), (20, 0))
        self.branch = run(self.area, None, (10, 0), (10, 10))
        on_the_map(self.top, self.on, self.branch)

    @contextmanager
    def old_rule(self):
        with patch.object(area_map, "split_unnamed", lambda piste_of, *_: piste_of):
            with patch.object(piste_groups, "RULE", piste_groups.RULE - 1):
                yield

    def test_an_awarded_badge_stays_and_no_ride_is_written_when_unnamed_ways_are_split(self):
        day = self.day(at(2026, 1, 1), [self.top, self.on])
        with self.old_rule():
            self.judge()
        before = self.held()
        self.assertEqual(before["PISTES:100"], day.pk)
        rides = list(PisteRide.objects.values_list("pk", "piste", "lap").order_by("pk"))

        self.assertNotEqual(piste_groups._group(None)[self.branch.pk], self.top.pk)
        self.day(at(2026, 2, 1), [self.top])
        self.judge()
        self.assertLessEqual(before.items(), self.held().items())
        self.assertEqual(list(PisteRide.objects.values_list("pk", "piste", "lap").order_by("pk"))[: len(rides)], rides)

    def test_an_area_kept_under_the_old_rule_is_read_again(self):
        with self.old_rule():
            area_badges._areas([self.area.pk])
        # The same map: only the rule is new, and one of the two pistes is ridden
        day = self.day(at(2026, 1, 1), [self.top, self.on])
        self.judge()
        self.assertEqual(self.held(), {"PISTES:50": day.pk})


class DrawnAnew(AreaBadgesTestCase):
    """A ridden line is drawn anew after the award, with the rides on the new one, and the map grows."""

    def redraw(self, old, make, rides, field):
        new = make(self.area)  # stored now, after the awards
        rides.objects.filter(**{field: old}).update(**{field: new})
        import_without(old)
        return new

    def test_a_redrawn_lift_stays_counted_at_a_correction_elsewhere(self):
        lifts = self.lifts(4)
        self.day(at(2026, 1, 1), lifts[:2])
        other = self.day(at(2026, 1, 2), lifts[:1])
        self.judge()
        self.assertIn("LIFTS:50", self.held())
        self.redraw(lifts[1], make_lift, LiftRide, "aerialway")
        make_lift(self.area)
        make_lift(self.area)
        topology.bump()
        other.delete()
        self.judge(removing=True)
        self.assertIn("LIFTS:50", self.held())

    def test_a_redrawn_piste_stays_counted_at_a_correction_elsewhere(self):
        self.lifts(1)  # what is gone is told by the lifts that the latest import confirmed
        pistes = self.pistes(4)
        self.day(at(2026, 1, 1), pistes[:2])
        other = self.day(at(2026, 1, 2), pistes[:1])
        self.judge()
        self.assertIn("PISTES:50", self.held())
        new = self.redraw(pistes[1], make_piste, PisteRide, "piste")
        name_apart(new, make_piste(self.area), make_piste(self.area))
        topology.bump()
        other.delete()
        self.judge(removing=True)
        self.assertIn("PISTES:50", self.held())


class RedrawnTogether(AreaBadgesTestCase):
    """Lines that others take the place of after the award are judged as the old ones that were there."""

    def test_two_pistes_redrawn_as_one_and_read_again_keep_the_badge(self):
        self.lifts(1)  # what is gone is told by the lifts that the latest import confirmed
        first = run(self.area, "Ahorn", (0, 0), (5, 0))
        second = run(self.area, "Birke", (5, 0), (10, 0))
        third, unridden = run(self.area, "Cembra", (0, 3), (5, 3)), run(self.area, "Dachs", (0, 6), (5, 6))
        on_the_map(first, second, third, unridden)
        day = self.day(at(2026, 1, 1), [first, second, third])
        other = self.day(at(2026, 1, 2), [third])
        self.judge()
        self.assertIn("PISTES:75", self.held())
        joined = run(self.area, "Ahorn", (0, 0), (10, 0))  # stored now, after the awards
        PisteRide.objects.filter(lap__activity=day, piste=second).delete()
        PisteRide.objects.filter(piste=first).update(piste=joined)
        redrawn(first, second)

        self.judge(removing=True)
        self.assertIn("PISTES:75", self.held())

        before = self.rides_of(day, other)
        PisteRide.objects.filter(lap__activity=day, piste=joined).delete()
        other.delete()
        self.judge(removing=True, before=before)
        self.assertNotIn("PISTES:75", self.held())

    def test_unridden_lifts_drawn_anew_still_count_at_a_correction(self):
        lifts = []
        for number in range(4):  # each in a place of its own, so that each has one successor
            lifts.append(self.apart(number))
        on_the_map(*lifts)
        self.day(at(2026, 1, 1), lifts[:1])
        second = self.day(at(2026, 1, 2), lifts[1:2])
        self.judge()
        self.assertIn("LIFTS:50", self.held())
        for number in (2, 3):
            self.apart(number)
        redrawn(*lifts[2:])

        LiftRide.objects.filter(lap__activity=second).delete()
        self.judge(removing=True)

        self.assertEqual(set(self.held()), {"LIFTS:25"})

    def test_a_lift_taken_down_before_the_award_and_built_again_does_not_count_then(self):
        self.lifts_taken_down(self.assertIn, weeks_without_import=0)

    def test_so_too_with_no_import_for_weeks(self):
        self.lifts_taken_down(self.assertIn, weeks_without_import=8)

    def lifts_taken_down(self, expect, weeks_without_import):
        """Three of the three lifts there are ridden, the fourth is gone; a new one is built in its place later."""
        lifts = [self.apart(number) for number in range(4)]
        on_the_map(*lifts)
        self.day(at(2026, 1, 1), lifts[:2])
        other = self.day(at(2026, 1, 2), lifts[:1])
        now = timezone.now()
        last = now - timedelta(weeks=weeks_without_import, days=1)
        newer = self.apart(4)  # the last import before the award stored it, and saw the fourth no more
        Aerialway.objects.filter(pk=newer.pk).update(created_on=last)
        topology.bump()
        LiftRide.objects.create(lap=Lap.objects.get(activity=other), aerialway=newer, timestamp=other.start_time)
        seen = last - timedelta(weeks=1)
        redrawn(lifts[3], seen=seen)
        self.judge()
        self.assertIn("LIFTS:75", self.held())
        self.apart(3)  # in the place of the fourth, stored now
        redrawn(lifts[3], seen=seen)
        third = self.day(at(2026, 1, 3), lifts[:1])
        self.judge()

        third.delete()
        self.judge(removing=True)

        expect("LIFTS:75", self.held())

    def apart(self, number):
        lift = make_lift(self.area)
        for station in lift.station_nodes.select_related("node"):
            x, y = station.node.geom.coords
            Node.objects.filter(pk=station.node_id).update(geom=Point(x + number / 100, y, srid=4326))
        return lift


class Running(AreaBadgesTestCase):
    def line_through(self, area):
        x, y = area.geom.extent[:2]
        return LineString((x + 0.01, y + 0.01), (x + 0.05, y + 0.05), srid=4326)

    def test_the_change_carries_the_areas_on_the_days_line(self):
        with (
            patch.object(tasks.refresh_badges_task, "delay") as delay,
            self.captureOnCommitCallbacks(execute=True),
        ):
            schedule_badge_refresh(
                self.user.pk, at(2026, 1, 1), "UTC", [None], self.line_through(self.area), removing=True
            )
        (_, changes), _ = delay.call_args
        self.assertEqual(changes, [["2026-01-01T12:00:00+00:00", "UTC", [-(2 * self.area.pk + 1)]]])
        # A worker with older code takes each change apart like this and looks for days of the ids
        for _, _, area_ids in changes:
            self.assertFalse(Activity.objects.filter(ski_area_id__in=area_ids).exists())

    def test_the_rides_of_a_change_go_where_the_time_zone_was(self):
        with (
            patch.object(tasks.refresh_badges_task, "delay") as delay,
            self.captureOnCommitCallbacks(execute=True),
        ):
            schedule_badge_refresh(self.user.pk, at(2026, 1, 1), "UTC", [self.area.pk], ridden=[[1], [2]])
        (_, changes), _ = delay.call_args
        self.assertEqual(changes, [["2026-01-01T12:00:00+00:00", [[1], [2]], [self.area.pk, -2 * self.area.pk]]])
        for _, _, area_ids in changes:  # as an older worker takes them apart
            self.assertEqual(area_ids[0], self.area.pk)

    def test_the_task_and_one_queued_before_these_badges(self):
        day = self.day(at(2026, 1, 1), self.lifts(1))
        tasks.refresh_badges_task(self.user.pk, [["2026-01-01T12:00:00+00:00", "UTC", [self.area.pk]]])
        self.assertEqual(self.held(), {"LIFTS:100": day.pk})
        ActivityBadge.objects.all().delete()
        tasks.refresh_badges_task(self.user.pk, [["2026-01-01T12:00:00+00:00", "UTC", [-2 * self.area.pk]]])
        self.assertEqual(self.held(), {"LIFTS:100": day.pk})

    def test_an_older_day_takes_over_through_the_task_also_after_the_map_grew(self):
        lifts = self.lifts(2)
        newer = self.day(at(2026, 1, 10), lifts)
        self.judge()
        make_lift(self.area)  # not on the map when the award was made
        topology.bump()
        later = self.day(at(2026, 2, 1), lifts)
        change = [later.start_time.isoformat(), "UTC", [-2 * self.area.pk]]
        tasks.refresh_badges_task(self.user.pk, [change])
        self.assertEqual(self.held()["LIFTS:100"], newer.pk)

        older = self.day(at(2025, 1, 10), lifts)
        change = [older.start_time.isoformat(), "UTC", [-2 * self.area.pk]]
        tasks.refresh_badges_task(self.user.pk, [change])
        self.assertEqual(self.held()["LIFTS:100"], older.pk)

    def test_the_import_awards_nothing_itself(self):
        day = self.day(at(2026, 1, 1), self.lifts(1))
        assign_badges(day)
        self.assertEqual(self.held(), {})

    def test_a_deleted_day_queues_a_removal_for_its_areas(self):
        day = self.day(at(2026, 1, 1), self.lifts(1))
        Activity.objects.filter(pk=day.pk).update(geom=self.line_through(self.area), ski_area=None)
        with (
            patch.object(tasks.refresh_badges_task, "delay") as delay,
            self.captureOnCommitCallbacks(execute=True),
        ):
            Activity.objects.filter(pk=day.pk).delete()
        (_, changes), _ = delay.call_args
        self.assertEqual(changes[0][2], [-(2 * self.area.pk + 1)])

    def test_one_day_in_one_area_adds_few_queries_and_reads_no_nodes(self):
        lifts, pistes = self.lifts(8), self.pistes(4, "intermediate")
        self.day(at(2026, 1, 1), [*lifts[:6], *pistes[:2]])
        self.judge()
        self.day(at(2026, 1, 2), [*lifts[:6], *pistes[:2]])
        change = ["2026-01-02T12:00:00+00:00", "UTC", [self.area.pk]]

        def queries(entry):
            with CaptureQueriesContext(connection) as context:
                refresh_badges(self.user.pk, [entry])
            return [query["sql"] for query in context.captured_queries]

        queries(change)
        without = queries([*change[:2], []])
        area_only = queries([*change[:2], [-2 * self.area.pk]])
        self.assertLessEqual(len(area_only) - len(without), QUERIES_OF_A_DAY - 1)  # one finds the areas on the line
        self.assertNotIn("osm_node", " ".join(area_only))

        topology.bump_map()
        self.assertIn("osm_node", " ".join(queries([*change[:2], [-2 * self.area.pk]])))


# Where only two ways meet, one going on from the other, any grouping rule takes them for one piste
CHAIN = [((0, 0), (30, 0)), ((30, 0), (35, 0)), ((35, 0), (35, 5)), ((35, 5), (30, 5))]


class RegroupedPistes(AreaBadgesTestCase):
    """Pistes get names after an award: only a change of a day's rides takes a badge of counted pistes away."""

    def setUp(self):
        super().setUp()
        # Four unnamed ways, each going on from the one before, are one piste; the long one is more than half of it
        self.ways = [run(self.area, None, start, end, piste_difficulty="easy") for start, end in CHAIN]
        on_the_map(*self.ways)

    def name_them(self):
        for way in self.ways:
            Piste.objects.filter(pk=way.pk).update(name=f"Piste {way.pk}")
        topology.bump_map()

    def test_names_take_nothing_away_at_a_refresh_with_no_ride_changed(self):
        day = self.day(at(2026, 1, 1), self.ways[:1])
        self.judge()
        self.assertEqual(self.held()["PISTES:100"], day.pk)

        self.name_them()
        self.judge(removing=True)

        self.assertEqual(self.held()["PISTES:100"], day.pk)

    def test_a_grouping_that_splits_them_takes_nothing_away(self):
        day = self.day(at(2026, 1, 1), self.ways[:1])
        self.judge()
        before = self.rides_of(day)
        with patch.object(area_map, "join_pistes", lambda *args: {}):  # every way a piste of its own
            topology.bump_map()
            self.judge(removing=True, before=before)
        self.assertEqual(self.held()["PISTES:100"], day.pk)


class GradeFilledIn(AreaBadgesTestCase):
    def test_takes_no_colour_badge_away(self):
        ridden = self.pistes(3)
        (unknown,) = self.pistes(1, None)
        day = self.day(at(2026, 1, 1), ridden)
        self.judge()
        self.assertEqual(self.held()["BLUE"], day.pk)

        Piste.objects.filter(pk=unknown.pk).update(piste_difficulty="easy")
        topology.bump_map()
        self.judge(removing=True, before=self.rides_of(day))

        self.assertEqual(self.held()["BLUE"], day.pk)


class HairpinAndALaterWay(AreaBadgesTestCase):
    """Two unnamed ways in a hairpin are one piste, ridden on the longer one. A third way stored later ends at the bend.
    What was there at the award is then judged without the third way, but the two may stay apart.
    """

    def setUp(self):
        super().setUp()
        self.ways = [run(self.area, None, start, end, piste_difficulty="easy") for start, end in self.hairpin]
        on_the_map(*self.ways)
        self.holder = self.day(at(2026, 1, 1), self.ways[:1])
        self.judge()
        self.assertEqual(self.held()["PISTES:100"], self.holder.pk)
        self.ways.append(run(self.area, None, (20, 10), (20, 0), piste_difficulty="easy"))
        topology.bump_map()

    hairpin = [((0, 0), (20, 0)), ((20, 0), (10, 2))]

    def assert_stays(self):
        self.judge(removing=True, before=self.rides_of(self.holder))
        self.assertEqual(self.held()["PISTES:100"], self.holder.pk)

    def test_the_ways_alone_take_nothing_away(self):
        self.assert_stays()

    def test_nor_with_names_that_keep_the_two_apart(self):
        for way in self.ways:
            Piste.objects.filter(pk=way.pk).update(name=f"Piste {way.pk}")
        topology.bump_map()
        self.assert_stays()


class TakingOver(AreaBadgesTestCase):
    def old(self, activity, step, created):
        badge, _ = Badge.objects.get_or_create(
            natural_key=f"COMPLETENESS_{step}", defaults={"name": "old", "rarity": "gold"}
        )
        row = ActivityBadge.objects.create(activity=activity, badge=badge, achieved_on=activity.start_time)
        ActivityBadge.objects.filter(pk=row.pk).update(created_on=created, modified_on=created)

    def migrate(self):
        """The backfill after the migration, run to its end."""
        cache.delete_many([area_backfill.DONE, area_backfill.STATE, area_backfill.LEASE])
        later = timezone.now() + timedelta(days=1)
        with (
            patch.object(area_backfill.timezone, "now", return_value=later),
            patch.object(reprocess_campaign, "running", return_value=False),
            patch.object(tasks.area_backfill_step_task, "apply_async") as queued,
        ):
            area_backfill.kick()
            run_steps = 0
            while queued.call_count > run_steps:
                run_steps += 1
                tasks.area_backfill_step_task()

    def awards(self):
        rows = ActivityBadge.objects.order_by("pk")
        return list(rows.values_list("pk", "activity_id", "badge__natural_key", "achieved_on", "created_on"))

    def test_every_old_award_has_a_successor_and_running_twice_adds_none(self):
        lifts = self.lifts(4)
        first = self.day(at(2026, 1, 1), lifts[:1])
        second = self.day(at(2026, 1, 2), lifts[1:2])
        self.old(first, 25, at(2026, 1, 1))
        # The new count gives neither: two of four lifts
        self.old(second, 75, at(2026, 1, 2))
        self.old(second, 100, at(2026, 1, 3))

        self.migrate()
        self.assertEqual(
            self.held(), {"LIFTS:25": first.pk, "LIFTS:50": second.pk, "LIFTS:75": second.pk, "LIFTS:100": second.pk}
        )
        successor = ActivityBadge.objects.get(badge__natural_key=f"AREA:{self.area.osm_id}:LIFTS:100")
        self.assertEqual(successor.created_on, at(2026, 1, 3))
        self.assertEqual(ActivityBadge.objects.filter(badge__natural_key__startswith="COMPLETENESS_").count(), 3)
        before = self.awards()
        self.migrate()
        self.assertEqual(self.awards(), before)

    def test_a_removed_badge_does_not_come_back_when_the_cache_was_cleared(self):
        day = self.day(at(2026, 1, 1), self.lifts(2))
        self.old(day, 100, at(2026, 1, 1))
        self.migrate()
        self.assertIn("LIFTS:100", self.held())
        LiftRide.objects.filter(lap__activity=day).delete()
        self.judge(removing=True)
        self.assertEqual(self.held(), {})

        cache.clear()
        self.migrate()
        self.assertEqual(self.held(), {})

    def test_an_area_no_longer_covered_keeps_its_badges(self):
        day = self.day(at(2026, 1, 1), self.lifts(2))
        self.old(day, 50, at(2026, 1, 1))
        SkiArea.objects.filter(pk=self.area.pk).update(name="Unnamed area")
        topology.bump()
        self.migrate()
        self.assertEqual(self.held(), {"LIFTS:50": day.pk})

    def test_an_old_award_stays_on_its_day_when_that_day_still_rode_there(self):
        lifts = self.lifts(4)
        first = self.day(at(2026, 1, 1), lifts[:1])
        self.day(at(2026, 1, 2), lifts[1:])
        self.old(first, 75, at(2026, 1, 1))
        self.migrate()
        self.judge(removing=True)
        self.assertEqual(self.held()["LIFTS:75"], first.pk)

    def test_an_award_made_before_the_backfill_takes_the_old_age(self):
        lifts = self.lifts(2)
        first = self.day(at(2026, 1, 1), lifts)
        self.judge()
        self.old(first, 100, at(2025, 3, 1))
        self.migrate()
        successor = ActivityBadge.objects.get(badge__natural_key=f"AREA:{self.area.osm_id}:LIFTS:100")
        self.assertEqual(successor.created_on, at(2025, 3, 1))
        self.assertEqual(self.held()["LIFTS:100"], first.pk)

    def test_the_first_visit_is_bronze_now(self):
        day = self.day(at(2026, 1, 1), self.lifts(1))
        assign_badges(day)
        Badge.objects.filter(natural_key="FIRST_SKI_AREA").update(rarity="silver")
        self.migrate()
        self.assertEqual(Badge.objects.get(natural_key="FIRST_SKI_AREA").rarity, "bronze")


class Backfill(AreaBadgesTestCase):
    def setUp(self):
        super().setUp()
        self.day(at(2026, 1, 1), self.lifts(1))
        self.other = User.objects.create_user("o")
        ride(self.other, self.area, [], at(2026, 1, 1))
        self.now = timezone.now() + timedelta(days=1)
        clock = patch.object(area_backfill.timezone, "now", side_effect=lambda: self.now)
        self.campaign = patch.object(reprocess_campaign, "running", return_value=False)
        self.queue = patch.object(tasks.area_backfill_step_task, "apply_async")
        clock.start()
        self.running = self.campaign.start()
        self.queued = self.queue.start()
        self.addCleanup(patch.stopall)

    def test_the_tick_starts_it_once_after_the_rollout_and_not_beside_the_campaign(self):
        self.now = area_backfill.marker() - timedelta(seconds=1)
        area_backfill.kick()
        self.now = timezone.now() + timedelta(days=1)
        self.running.return_value = True
        area_backfill.kick()
        self.queued.assert_not_called()
        self.running.return_value = False
        area_backfill.kick()
        area_backfill.kick()  # a chain is alive
        self.assertEqual(self.queued.call_count, 1)

    def test_a_broker_that_is_away_is_asked_again(self):
        self.queued.side_effect = OSError
        with self.assertRaises(OSError):
            area_backfill.kick()
        self.queued.side_effect = None
        area_backfill.kick()
        self.assertEqual(self.queued.call_count, 2)

    def test_user_by_user_and_a_failed_one_again_until_done(self):
        real = area_badges.backfill
        fail = [True]

        def backfill(user):
            if user == self.user and fail:
                fail.pop()
                raise RuntimeError
            real(user)

        with patch.object(area_badges, "backfill", side_effect=backfill) as called:
            area_backfill.kick()
            for _ in range(3):
                area_backfill.step()
            self.assertEqual(self.held(), {})
            self.assertFalse(cache.get(area_backfill.DONE))
            self.now += area_backfill.FIRST_PAUSE
            area_backfill.kick()  # a tick after the pause
            for _ in range(2):
                area_backfill.step()
        self.assertEqual([c.args[0] for c in called.call_args_list], [self.user, self.other, self.user])
        self.assertIn("LIFTS:100", self.held())
        self.assertTrue(cache.get(area_backfill.DONE))
        calls = self.queued.call_count
        area_backfill.kick()
        self.assertEqual(self.queued.call_count, calls)

    def test_a_user_who_always_fails_is_tried_after_growing_pauses(self):
        def backfill(user):
            if user == self.user:
                raise RuntimeError

        pauses = []
        with (
            patch.object(area_badges, "backfill", side_effect=backfill),
            self.assertLogs(area_backfill.logger, "INFO") as logs,
        ):
            area_backfill.kick()
            for _ in range(3):
                area_backfill.step()
            for _ in range(5):
                failed_at, queued = self.now, self.queued.call_count
                for _ in range(48):  # every tick asks, here every half hour
                    self.now += timedelta(minutes=30)
                    area_backfill.kick()
                    if self.queued.call_count > queued:
                        break
                pauses.append((self.now - failed_at) // timedelta(hours=1))
                for _ in range(2):
                    area_backfill.step()
        self.assertEqual(pauses, [1, 2, 4, 8, 8])
        self.assertEqual(len(logs.records), 6, "one line for each round")

    def test_a_lost_step_is_queued_again(self):
        area_backfill.kick()
        cache.delete(area_backfill.LEASE)  # as when it expires
        area_backfill.kick()
        self.assertEqual(self.queued.call_count, 2)


def join(network, area, valid_from=None, valid_to=None, season="all", stored=None):
    """A period of the area in the network, as stored long before every award."""
    row = SkiAreaNetworkMember.objects.create(
        ski_area_network=network, member=area, valid_from=valid_from, valid_to=valid_to, valid_during=season
    )
    SkiAreaNetworkMember.objects.filter(pk=row.pk).update(created_on=stored or at(2020, 1, 1))
    return row


class NetworkTestCase(AreaBadgesTestCase):
    def setUp(self):
        super().setUp()
        self.network = SkiAreaNetwork.objects.create(name="Pass")
        self.areas = [self.area, make_covered_area("B"), make_covered_area("C")]
        for area in self.areas:
            join(self.network, area)
        # Two lifts each, so that one ride is half
        self.of = {area.pk: self.lifts(2, area) for area in self.areas}

    def visit(self, number, when, rides=1):
        area = self.areas[number]
        return self.day(when, self.of[area.pk][:rides], area)

    def visit_all(self, rides=1):
        return [self.visit(number, at(2026, 1, 1 + number), rides) for number in range(3)]

    def judge_all(self, removing=False, before=None):
        self.judge(*self.areas, removing=removing, before=before)

    def network_held(self):
        """{"VISITED": the day that holds it} of the network."""
        prefix = f"NETWORK:{self.network.pk}:"
        rows = ActivityBadge.objects.filter(activity__user=self.user, badge__natural_key__startswith=prefix)
        found = {key.removeprefix(prefix): day for key, day in rows.values_list("badge__natural_key", "activity_id")}
        self.assertEqual(len(found), rows.count(), "one award per user and badge")
        return found

    def unride(self, day):
        """Correct the day's rides away and leave it in no area."""
        LiftRide.objects.filter(lap__activity=day).delete()
        Activity.objects.filter(pk=day.pk).update(ski_area=None)


class Networks(NetworkTestCase):
    def test_the_third_area_gives_it_on_that_day(self):
        self.visit(0, at(2026, 1, 1))
        self.visit(1, at(2026, 1, 2))
        self.judge_all()
        self.assertEqual(self.network_held(), {})

        third = self.visit(2, at(2026, 1, 3))
        self.visit(0, at(2026, 1, 4))
        self.judge(self.areas[2])  # one area of the network is enough
        self.assertEqual(self.network_held(), {"VISITED": third.pk, "HALF": third.pk})
        rows = Badge.objects.filter(natural_key__startswith="NETWORK:").order_by("sort_key")
        self.assertEqual(
            list(rows.values_list("name", "rarity")),
            [("Pass: every area", "platinum"), ("Pass: every area half ridden", "legendary")],
        )
        row = ActivityBadge.objects.get(badge__natural_key=f"NETWORK:{self.network.pk}:VISITED")
        self.assertEqual(row.achieved_on, third.start_time)

    def test_a_lift_ridden_from_next_door_is_a_visit_and_so_is_a_day_without_rides(self):
        self.visit(0, at(2026, 1, 1))
        self.visit(1, at(2026, 1, 2), rides=0)
        neighbour = self.day(at(2026, 1, 3), self.of[self.areas[2].pk][:1], self.areas[0])
        self.judge(self.areas[2])
        self.assertEqual(self.network_held(), {"VISITED": neighbour.pk})  # nothing of B is ridden

    def test_a_piste_ridden_from_next_door_is_a_visit(self):
        piste = make_piste(self.areas[2])
        on_the_map(piste)
        self.visit(0, at(2026, 1, 1))
        self.visit(1, at(2026, 1, 2))
        neighbour = self.day(at(2026, 1, 3), [piste], self.areas[0])
        self.judge(self.areas[2])
        self.assertEqual(self.network_held(), {"VISITED": neighbour.pk})

    def test_half_of_lifts_and_pistes_together_in_every_area(self):
        def pistes(area, number):
            found = [make_piste(area) for _ in range(number)]
            name_apart(*found)
            on_the_map(*found)
            return found

        two = pistes(self.areas[2], 2)  # 2 lifts and 2 pistes
        self.visit(0, at(2026, 1, 1))
        self.visit(1, at(2026, 1, 2))
        self.visit(2, at(2026, 1, 3))
        self.judge_all()
        self.assertEqual(set(self.network_held()), {"VISITED"})  # 1 of 4

        half = self.day(at(2026, 1, 4), two[:1], self.areas[2])
        pistes(self.areas[1], 3)  # 2 lifts and 3 pistes there: 1 of 5
        self.judge_all()
        self.assertEqual(set(self.network_held()), {"VISITED"})
        self.day(at(2026, 1, 5), self.of[self.areas[1].pk], self.areas[1])  # 2 of 5
        self.judge_all()
        self.assertEqual(set(self.network_held()), {"VISITED"})
        third = Piste.objects.filter(geom__intersects=self.areas[1].geom).first()
        last = self.day(at(2026, 1, 6), [third], self.areas[1])  # 3 of 5
        self.judge_all()
        self.assertEqual(self.network_held()["HALF"], last.pk)
        self.assertNotEqual(half.pk, last.pk)

    def test_members_that_do_not_count(self):
        extra = [make_covered_area(name) for name in ("Uncovered", "No lift", "Summer", "Left", "Later")]
        for area in extra[2:]:
            self.lifts(1, area)
        self.lifts(1, extra[0])
        SkiArea.objects.filter(pk=extra[0].pk).update(name="Unnamed area")
        topology.bump()
        join(self.network, extra[0])
        join(self.network, extra[1])
        join(self.network, extra[2], season="summer")
        join(self.network, extra[3], valid_to=date(2025, 12, 31))
        join(self.network, extra[4], valid_from=date(2999, 1, 1))
        self.visit_all()
        self.judge_all()
        self.assertEqual(set(self.network_held()), {"VISITED", "HALF"})

    def test_fewer_than_three_areas_that_count_give_nothing(self):
        SkiAreaNetworkMember.objects.filter(member=self.areas[2]).update(valid_during="summer")
        self.visit_all()
        self.judge_all()
        self.assertEqual(self.network_held(), {})

    def test_a_member_that_left_can_complete_it_on_the_day_of_the_last_area(self):
        self.visit(0, at(2026, 1, 1))
        fourth = make_covered_area("D")
        self.lifts(1, fourth)
        join(self.network, fourth)
        self.visit(1, at(2026, 1, 2))
        last = self.visit(2, at(2026, 1, 3))
        self.judge_all()
        self.assertEqual(self.network_held(), {})
        SkiAreaNetworkMember.objects.filter(member=fourth).update(valid_to=date(2026, 2, 1))
        self.judge(self.areas[0])
        self.assertEqual(self.network_held()["VISITED"], last.pk)

    def test_an_area_that_returned_is_not_new_if_it_was_visited(self):
        SkiAreaNetworkMember.objects.filter(member=self.areas[2]).update(valid_to=date(2024, 1, 1))
        join(self.network, self.areas[2], valid_from=date(2026, 1, 1), stored=timezone.now())
        old = self.visit(2, at(2023, 1, 1))  # before it left
        self.visit(0, at(2026, 1, 1))
        last = self.visit(1, at(2026, 1, 2))
        self.judge_all()
        self.assertEqual(self.network_held()["VISITED"], last.pk)
        self.assertNotEqual(old.pk, last.pk)

    def test_no_pass_and_a_deleted_pass_change_nothing(self):
        season_pass = make_pass(self.user, skiarea_network=self.network)
        self.visit_all()
        self.judge_all()
        before = self.network_held()
        season_pass.delete()
        self.judge_all(removing=True)
        self.assertEqual(self.network_held(), before)
        self.assertEqual(set(before), {"VISITED", "HALF"})

    def test_correcting_away_the_only_day_in_an_area_removes_it(self):
        days = self.visit_all()
        self.judge_all()
        before = self.rides_of(days[0])
        self.unride(days[0])
        self.judge(self.area, removing=False, before=before)
        self.assertEqual(set(self.network_held()), {"VISITED", "HALF"})  # a new day removes nothing
        self.judge(self.area, removing=True, before=before)
        self.assertEqual(self.network_held(), {})

    def test_a_later_day_takes_over_from_a_holder_without_rides(self):
        days = self.visit_all()
        later = self.visit(2, at(2026, 1, 9))
        self.judge_all()
        self.unride(days[2])
        self.judge_all(removing=True)
        self.assertEqual(self.network_held(), {"VISITED": later.pk, "HALF": later.pk})

    def test_a_new_member_after_the_award_takes_nothing_away(self):
        self.visit_all()
        other = self.visit(0, at(2026, 1, 9))
        self.judge_all()
        before = self.network_held()

        fourth = make_covered_area("D")
        self.lifts(1, fourth)
        join(self.network, fourth, stored=timezone.now())
        self.judge_all(removing=True)
        self.assertEqual(self.network_held(), before)
        self.unride(other)  # a correction in another area
        self.judge(self.area, removing=True)
        self.assertEqual(self.network_held(), before)

    def test_an_area_back_after_the_award_takes_nothing_away(self):
        fourth = make_covered_area("D")
        self.lifts(1, fourth)
        join(self.network, fourth, valid_to=date(2025, 1, 1))
        self.visit_all()
        self.judge_all()
        before = self.network_held()
        join(self.network, fourth, valid_from=timezone.localdate(), stored=timezone.now())
        self.judge_all(removing=True)
        self.assertEqual(self.network_held(), before)

    def test_rows_made_anew_by_an_upload_take_nothing_away(self):
        days = self.visit_all()
        self.judge_all()
        before = self.network_held()
        fourth = make_covered_area("D")
        self.lifts(1, fourth)
        SkiAreaNetworkMember.objects.filter(ski_area_network=self.network).delete()
        for area in [*self.areas, fourth]:
            join(self.network, area, stored=timezone.now())
        self.judge_all(removing=True)
        self.unride(days[0])
        self.judge_all(removing=True)
        self.assertEqual(self.network_held(), before)

    def test_what_came_later_in_a_member_takes_nothing_away(self):
        """A new lift in an area, a new area with its first lift, and a correction elsewhere."""
        fourth = make_covered_area("D")
        join(self.network, fourth)  # a member without lifts
        self.visit_all()
        other = self.visit(0, at(2026, 1, 9))
        self.judge_all()
        before = self.network_held()
        make_lift(fourth)
        for _ in range(3):
            make_lift(self.areas[1])
        topology.bump()
        self.unride(other)
        self.judge_all(removing=True)
        self.assertEqual(self.network_held(), before)

    def test_a_deleted_network_keeps_its_badges(self):
        self.visit_all()
        self.judge_all()
        before = self.network_held()
        network = self.network.pk
        self.network.delete()
        self.network.pk = network
        self.judge_all(removing=True)
        self.assertEqual(self.network_held(), before)

    def test_an_incomplete_network_costs_at_most_two_queries_more(self):
        self.visit(0, at(2026, 1, 1))
        self.visit(1, at(2026, 1, 2))
        change = ["2026-01-02T12:00:00+00:00", "UTC", [-2 * self.areas[1].pk]]

        def queries():
            refresh_badges(self.user.pk, [change])
            with CaptureQueriesContext(connection) as context:
                refresh_badges(self.user.pk, [change])
            return len(context.captured_queries)

        with_networks = queries()
        with patch.object(area_badges, "_networks", return_value={}):
            without = queries()
        self.assertLessEqual(with_networks - without, 2)

    def award_with_an_area_outside(self, **period):
        """A fourth area with a lift and no visit, the badges, and a second day in the first area to correct."""
        fourth = make_covered_area("D")
        self.lifts(1, fourth)
        join(self.network, fourth, **period)
        return fourth

    def award(self):
        self.visit_all()
        other = self.visit(0, at(2026, 1, 9))
        self.judge_all()
        self.assertEqual(set(self.network_held()), {"VISITED", "HALF"})
        return other

    def assert_kept_after_a_correction(self, other):
        before = self.network_held()
        self.unride(other)
        self.judge(self.area, removing=True)
        self.assertEqual(self.network_held(), before)

    def test_an_area_covered_after_the_award_takes_nothing_away(self):
        fourth = self.award_with_an_area_outside()
        SkiArea.objects.filter(pk=fourth.pk).update(name="")
        topology.bump()
        other = self.award()
        SkiArea.objects.filter(pk=fourth.pk).update(name="D")
        topology.bump()
        self.assert_kept_after_a_correction(other)

    def test_an_area_covered_after_the_award_survives_a_reassignment(self):
        fourth = self.award_with_an_area_outside()
        SkiArea.objects.filter(pk=fourth.pk).update(name="")
        topology.bump()
        self.award()
        before = self.network_held()
        SkiArea.objects.filter(pk=fourth.pk).update(name="D")
        topology.bump()
        reassign_all_badges(self.user)
        self.assertEqual(self.network_held(), before)

    def cross(self, area, day):
        """Lay the day's line through the area, without a ride there."""
        x0, y0, x1, _ = area.geom.extent
        line = LineString((x0 - 0.01, y0 + 0.05), (x1 + 0.01, y0 + 0.05), srid=4326)
        Activity.objects.filter(pk=day.pk).update(geom=line)

    def test_a_reassignment_keeps_them_when_a_member_counts_only_later(self):
        """Every area visited and half ridden: no day was corrected, so neither goes."""
        for visit, change in itertools.product(("crossed", "under half"), ("covered", "end cleared")):
            with self.subTest(visit=visit, change=change):
                Activity.objects.filter(user=self.user).delete()
                SkiAreaNetworkMember.objects.exclude(member__in=self.areas).delete()
                fourth = make_covered_area("D")
                lifts = self.lifts(3, fourth)
                join(self.network, fourth, valid_to=date(2025, 1, 1) if change == "end cleared" else None)
                if change == "covered":
                    SkiArea.objects.filter(pk=fourth.pk).update(name="")
                    topology.bump()
                if visit == "under half":
                    self.day(at(2025, 12, 1), lifts[:1], fourth)
                self.visit_all()
                other = self.visit(0, at(2026, 1, 9))
                if visit == "crossed":
                    self.cross(fourth, other)
                self.judge_all()
                before = self.network_held()
                self.assertEqual(set(before), {"VISITED", "HALF"})

                SkiArea.objects.filter(pk=fourth.pk).update(name="D")
                SkiAreaNetworkMember.objects.filter(member=fourth).update(valid_to=None)
                topology.bump()
                reassign_all_badges(self.user)
                self.assertEqual(self.network_held(), before)

    def test_an_end_date_cleared_after_the_award_takes_nothing_away(self):
        fourth = self.award_with_an_area_outside(valid_to=date(2025, 1, 1))
        other = self.award()
        SkiAreaNetworkMember.objects.filter(member=fourth).update(valid_to=None)
        self.assert_kept_after_a_correction(other)

    def test_a_summer_period_made_all_year_takes_nothing_away(self):
        fourth = self.award_with_an_area_outside(season="summer")
        other = self.award()
        SkiAreaNetworkMember.objects.filter(member=fourth).update(valid_during="all")
        self.assert_kept_after_a_correction(other)

    def test_a_period_ended_after_the_award_takes_nothing_away(self):
        for end in (timezone.localdate(), date(2025, 5, 1)):  # the second leaves two areas
            with self.subTest(end=end):
                Activity.objects.all().delete()
                SkiAreaNetworkMember.objects.filter(member=self.areas[2]).update(valid_to=None)
                other = self.award()
                SkiAreaNetworkMember.objects.filter(member=self.areas[2]).update(valid_to=end)
                self.unride(other)
                self.judge(self.area, removing=True)
                # Kept, though it can be on the day of the last of the areas that are left
                self.assertEqual(set(self.network_held()), {"VISITED", "HALF"})

    def test_the_lines_of_the_other_areas_are_read_only_once_all_are_visited(self):
        self.visit(0, at(2026, 1, 1))
        self.visit(1, at(2026, 1, 2))

        def read(area):
            topology.bump_map()
            with patch.object(area_badges, "_build", wraps=area_badges._build) as build:
                self.judge(area)
            return {pk for call in build.call_args_list for pk in call.args[0]}

        self.assertEqual(read(self.areas[1]), {self.areas[1].pk})
        self.assertEqual(self.network_held(), {})
        self.visit(2, at(2026, 1, 3))
        self.assertEqual(read(self.areas[2]), {area.pk for area in self.areas})
        self.assertEqual(set(self.network_held()), {"VISITED", "HALF"})

    def test_a_redrawn_lift_takes_no_network_badge_away(self):
        self.visit_all()
        other = self.visit(1, at(2026, 1, 9))
        self.judge_all()
        self.assertIn("HALF", self.network_held())
        area = self.areas[1]
        old = self.of[area.pk][0]
        new = make_lift(area)  # stored now, after the awards
        LiftRide.objects.filter(aerialway=old).update(aerialway=new)
        import_without(old)
        for _ in range(2):
            make_lift(area)
        topology.bump()
        other.delete()
        self.judge(area, removing=True)
        self.assertEqual(set(self.network_held()), {"VISITED", "HALF"})

    def test_a_replaced_outline_is_visited_by_a_day_in_the_one_that_took_its_place(self):
        self.lifts(1, self.areas[0])  # three: fewer don't say where an outline went
        days = [self.visit(number, at(2026, 1, 1 + number), rides=0) for number in range(3)]
        second = self.day(at(2026, 1, 9), [], self.areas[0])
        self.judge_all()
        self.assertEqual(set(self.network_held()), {"VISITED"})
        old = self.areas[0]
        new = SkiArea.objects.create(osm_id=old.osm_id + 900_000, name="Alp", geom=old.geom)
        join(self.network, new, stored=timezone.now())
        Activity.objects.filter(ski_area=old).update(ski_area=new)
        SkiArea.objects.filter(pk=old.pk).update(verified_on=timezone.now() - timedelta(days=30))
        SkiArea.objects.exclude(pk=old.pk).update(verified_on=timezone.now())
        topology.bump()

        second.delete()
        self.judge(old, new, removing=True)
        self.assertEqual(set(self.network_held()), {"VISITED"})

        days[0].delete()
        self.judge(old, new, removing=True)
        self.assertEqual(self.network_held(), {})

    def test_the_badges_are_shown(self):
        self.visit_all()
        self.judge_all()
        rows = ActivityBadge.objects.filter(badges.shown(), badge__natural_key__startswith="NETWORK:")
        self.assertEqual(rows.count(), 2)
        self.assertFalse(any(badges.is_retired(row.badge.natural_key) for row in rows.select_related("badge")))

    def test_the_backfill_awards_once(self):
        self.visit_all()
        area_badges.backfill(self.user)
        rows = ActivityBadge.objects.order_by("pk")
        before = list(rows.values_list("pk", "activity_id", "created_on"))
        self.assertEqual(set(self.network_held()), {"VISITED", "HALF"})
        area_badges.backfill(self.user)
        self.assertEqual(list(rows.values_list("pk", "activity_id", "created_on")), before)


# (name, name_de) of the countries and regions of the tests; French and English are as ``name``
PLACE_NAMES = {
    "CH": ("Switzerland", "Schweiz"),
    "CH-VS": ("Valais", "Wallis"),
    "CH-GR": ("Grisons", "Graubünden"),
    "FR": ("France", "Frankreich"),
    "FR-73": ("Savoie", "Savoyen"),
}


def region_row(code):
    """The row of the country or region, with a made-up outline. Other tests empty the table."""
    name, german = PLACE_NAMES[code]
    geom = MultiPolygon(Polygon.from_bbox((0, 0, 1, 1)), srid=4326)
    names = {"country": code[:2], "name": name, "name_en": name, "name_de": german, "name_fr": name, "geom": geom}
    return Region.objects.defer("geom").get_or_create(code=code, defaults=names)[0]


def place(area, region="CH-VS", since=date(2020, 1, 1)):
    """Count the area in the country and region, as ``osm.places`` would."""
    region_row(region[:2])
    found = region_row(region)
    SkiArea.objects.filter(pk=area.pk).update(region=found, country=found.country, counted_since=since, lift_count=3)


class NetworkHalfRegrouped(NetworkTestCase):
    """In each area a lift, ridden nowhere, and four unnamed ways that are one piste until they get names."""

    def setUp(self):
        super().setUp()
        Aerialway.objects.exclude(pk__in=[self.of[area.pk][0].pk for area in self.areas]).delete()
        topology.bump()
        self.ways = {}
        for area in self.areas:
            self.ways[area.pk] = [run(area, None, start, end, piste_difficulty="easy") for start, end in CHAIN]
            on_the_map(*self.ways[area.pk])
        self.days = [self.day(at(2026, 1, 1 + n), self.ways[a.pk][:1], a) for n, a in enumerate(self.areas)]
        self.judge_all()
        self.assertEqual(self.network_held()["HALF"], self.days[2].pk)

    def name_them(self):
        for way in Piste.objects.all():
            Piste.objects.filter(pk=way.pk).update(name=f"Piste {way.pk}")
        topology.bump_map()

    def test_names_take_nothing_away(self):
        self.name_them()
        self.judge_all(removing=True, before=self.rides_of(self.days[0]))
        self.assertEqual(self.network_held()["HALF"], self.days[2].pk)
        reassign_all_badges(self.user)
        self.assertEqual(self.network_held()["HALF"], self.days[2].pk)

    def test_the_ride_on_the_needed_piste_takes_it_along_also_if_the_map_grew(self):
        make_lift(self.area)
        make_lift(self.area)
        topology.bump()
        before = self.rides_of(self.days[0])
        PisteRide.objects.filter(lap__activity=self.days[0]).delete()
        self.judge(self.area, removing=True, before=before)
        self.assertNotIn("HALF", self.network_held())


class NetworkHalfJoinedSince(NetworkTestCase):
    """A later way joins two pistes of the first area. Only as judged without it, although it was ridden by then, is
    that area's half reached with the ride that is corrected away.
    """

    def test_the_second_view_is_asked_too(self):
        Aerialway.objects.filter(pk=self.of[self.area.pk][1].pk).delete()
        topology.bump()
        ways = [run(self.area, None, (0, 0), (3, 0), piste_difficulty="easy")]
        ways.append(run(self.area, None, (6, 0), (16, 0), piste_difficulty="easy"))
        other = run(self.area, "Other", (0, 8), (5, 8), piste_difficulty="easy")
        on_the_map(*ways, other)
        lost = self.day(at(2026, 1, 1), ways[1:])
        kept = self.day(at(2026, 1, 2), ways[:1])
        self.visit(1, at(2026, 1, 3))
        self.visit(2, at(2026, 1, 4))
        self.judge_all()
        self.assertIn("HALF", self.network_held())

        joining = run(self.area, None, (3, 0), (6, 0), piste_difficulty="easy")  # stored after the award
        topology.bump_map()
        PisteRide.objects.create(lap=kept.laps.get(), piste=joining, timestamp=kept.start_time)
        before = self.rides_of(lost)
        PisteRide.objects.filter(lap__activity=lost).delete()
        self.judge(self.area, removing=True, before=before)

        self.assertNotIn("HALF", self.network_held())


class PlaceTestCase(AreaBadgesTestCase):
    """Areas of one lift each in the Valais; a visit is all that counts."""

    def places(self, number, region="CH-VS"):
        found = [make_covered_area(f"Area {region} {i}") for i in range(number)]
        for area in found:
            place(area, region)
            self.of[area.pk] = self.lifts(1, area)
        return found

    def setUp(self):
        super().setUp()
        Region.objects.all().delete()
        self.of = {}

    def go(self, area, day, month=1):
        return self.day(at(2026, month, day), self.of[area.pk], area)

    def place_held(self, code="CH-VS"):
        """{step: the day that holds it} of the country or region."""
        prefix = f"{'REGION' if '-' in code else 'COUNTRY'}:{code}:VISITED:"
        rows = ActivityBadge.objects.filter(activity__user=self.user, badge__natural_key__startswith=prefix)
        found = {
            int(key.removeprefix(prefix)): day for key, day in rows.values_list("badge__natural_key", "activity_id")
        }
        self.assertEqual(len(found), rows.count(), "one award per user and step")
        return found

    def unride(self, day):
        """Correct the day's rides away and leave it in no area."""
        LiftRide.objects.filter(lap__activity=day).delete()
        Activity.objects.filter(pk=day.pk).update(ski_area=None)

    def correct(self, area, day):
        """As after a correction of ``day``, which touches ``area``."""
        start = Activity.objects.values_list("start_time", flat=True).get(pk=day.pk)
        area_badges.refresh(self.user, {area.pk: True}, since=start)

    def three_visited(self):
        areas = self.places(3)
        days = [self.go(area, number + 1) for number, area in enumerate(areas)]
        self.judge(*areas)
        return areas, days


class Places(PlaceTestCase):
    def test_the_steps_with_2_3_7_and_8_areas(self):
        for number, steps in ((2, {}), (3, {50: 2, 100: 3}), (7, {50: 4, 100: 7}), (8, {25: 2, 50: 4, 100: 8})):
            with self.subTest(areas=number):
                ActivityBadge.objects.all().delete()
                Activity.objects.all().delete()
                SkiArea.objects.update(counted_since=None)
                areas = self.places(number)
                days = []
                for count, area in enumerate(areas, 1):
                    days.append(self.go(area, count))
                    self.judge(area)
                expected = {step: days[needed - 1].pk for step, needed in steps.items()}
                self.assertEqual(self.place_held("CH-VS"), expected)
                self.assertEqual(self.place_held("CH"), expected)
        rows = dict(Badge.objects.filter(natural_key__contains=":VISITED:").values_list("natural_key", "rarity"))
        self.assertEqual(
            [rows[f"REGION:CH-VS:VISITED:{step}"] for step in (25, 50, 100)], ["bronze", "silver", "platinum"]
        )
        self.assertEqual(
            [rows[f"COUNTRY:CH:VISITED:{step}"] for step in (25, 50, 100)], ["silver", "gold", "legendary"]
        )
        badge = Badge.objects.get(natural_key="REGION:CH-VS:VISITED:100")
        self.assertEqual(
            (badge.name, badge.description), ("Valais: every area", "You visited every ski area of Valais!")
        )

    def test_a_country_counts_the_areas_of_all_its_regions(self):
        valais, grisons = self.places(3), self.places(3, "CH-GR")
        days = [self.go(area, number) for number, area in enumerate([*valais, *grisons], 1)]
        self.judge(*valais, *grisons)
        self.assertEqual(self.place_held("CH"), {50: days[2].pk, 100: days[5].pk})
        self.assertEqual(self.place_held("CH-VS"), {50: days[1].pk, 100: days[2].pk})
        self.assertEqual(self.place_held("CH-GR"), {50: days[4].pk, 100: days[5].pk})

    def test_only_areas_that_count_are_needed_and_a_gone_one_completes_it(self):
        areas = self.places(4)
        days = [self.go(area, number) for number, area in enumerate(areas[:3], 1)]
        self.judge(*areas[:3])
        self.assertEqual(self.place_held(), {50: days[1].pk})
        SkiArea.objects.filter(pk=areas[3].pk).update(counted_since=None)
        self.judge(areas[0])
        self.assertEqual(self.place_held(), {50: days[1].pk, 100: days[2].pk})

    def test_lifts_only_on_a_day_of_a_collection_visit_the_area_inside(self):
        areas = self.places(3)
        collection = make_covered_area("All of them")
        days = [self.day(at(2026, 1, number), self.of[area.pk], collection) for number, area in enumerate(areas, 1)]
        self.judge(*areas)
        self.assertEqual(self.place_held(), {50: days[1].pk, 100: days[2].pk})

    def test_a_piste_met_from_next_door_and_a_day_without_rides_are_visits(self):
        areas = self.places(3)
        piste = make_piste(areas[0])
        next_door = make_covered_area("Next")
        first = self.day(at(2026, 1, 1), [piste], next_door)
        second = self.day(at(2026, 1, 2), [], areas[1])
        self.judge(*areas)
        self.assertEqual(self.place_held(), {50: second.pk})
        self.assertLess(first.start_time, second.start_time)

    def test_another_users_days_count_for_nothing(self):
        areas = self.places(3)
        other = User.objects.create_user("o")
        for number, area in enumerate(areas, 1):
            ride(other, area, self.of[area.pk], at(2025, 1, number))
        self.go(areas[0], 1)
        self.judge(*areas)
        self.assertEqual(self.place_held(), {})

    def test_an_older_day_imported_later_takes_the_award_with_its_age(self):
        areas, days = self.three_visited()
        made = ActivityBadge.objects.get(badge__natural_key="REGION:CH-VS:VISITED:100").created_on
        older = self.day(at(2025, 1, 1), self.of[areas[2].pk], areas[2])
        self.judge(areas[2])
        self.assertEqual(self.place_held(), {50: days[0].pk, 100: days[1].pk})
        self.assertLess(older.start_time, days[0].start_time)
        self.assertEqual(ActivityBadge.objects.get(badge__natural_key="REGION:CH-VS:VISITED:100").created_on, made)

    def test_run_twice_and_on_a_reassignment_nothing_changes(self):
        areas, _ = self.three_visited()
        reassign_all_badges(self.user)  # adds the first visits

        def rows():
            return list(ActivityBadge.objects.order_by("pk").values())

        before = rows()
        self.judge(*areas)
        self.judge(*areas, removing=True)
        with CaptureQueriesContext(connection) as context:
            area_badges.refresh(self.user, {areas[0].pk: True})
        self.assertEqual([q for q in context if q["sql"].startswith(("INSERT", "UPDATE", "DELETE"))], [])
        reassign_all_badges(self.user)
        self.assertEqual(rows(), before)

    def test_a_day_adds_at_most_two_queries_and_none_searches_nodes_by_area(self):
        areas, days = self.three_visited()
        change = [days[0].start_time.isoformat(), "UTC", [-2 * areas[0].pk]]

        def queries():
            refresh_badges(self.user.pk, [change])
            with CaptureQueriesContext(connection) as context:
                refresh_badges(self.user.pk, [change])
            return [query["sql"] for query in context.captured_queries]

        with_places = queries()
        with patch.object(area_badges, "_places", return_value={}):
            without = queries()
        self.assertEqual(len(with_places) - len(without), 2)
        # From cold, lines and all: whatever reads nodes for a place reads those of ridden lifts, by key
        cache.clear()
        with patch.object(area_badges, "_areas", return_value={}), CaptureQueriesContext(connection) as context:
            area_badges.refresh(self.user, {areas[0].pk: True})
            area_badges.progress(self.user, {"REGION:CH-VS:VISITED:100": timezone.now()}, set())
        reading = [query["sql"] for query in context.captured_queries if "osm_node" in query["sql"]]
        self.assertTrue(reading)
        for sql in reading:
            self.assertNotRegex(sql, r"(?i)join osm_node \w+ on st_")
            self.assertIn("JOIN osm_node node ON node.id = station.node_id", sql)


class PlacesKept(PlaceTestCase):
    """An earned badge stays unless a day was corrected or deleted."""

    def assert_kept(self, areas, *other):
        """After a new day, a correction of a day somewhere else, and a reassignment."""
        before = self.place_held(), self.place_held("CH")
        self.assertEqual(before[0].keys(), {50, 100})
        self.judge(*areas, *other)
        # As after a correction of an older day somewhere in these areas
        area_badges.refresh(self.user, {area.pk: True for area in [areas[0], *other]}, since=at(2000, 1, 1))
        reassign_all_badges(self.user)
        self.assertEqual((self.place_held(), self.place_held("CH")), before)

    def elsewhere(self):
        """A fourth area of the Valais that is counted and never visited, with a day before all others next to it."""
        area = self.places(1)[0]
        day = self.day(at(2025, 1, 1), [], make_covered_area("Next"))
        return area, day

    def test_a_new_area(self):
        areas, _ = self.three_visited()
        new, day = self.elsewhere()
        place(new, since=timezone.now().date() + timedelta(days=1))
        self.assert_kept(areas, new)
        self.correct(new, day)
        self.assertEqual(self.place_held().keys(), {50, 100})

    def test_an_outline_moved_off_the_rides(self):
        areas, _ = self.three_visited()
        day = self.day(at(2025, 1, 1), [], make_covered_area("Next"))
        # The area's days were linked elsewhere all along: its rides are what made it visited
        Activity.objects.filter(ski_area=areas[0]).update(ski_area=None)
        moved = make_covered_area("Elsewhere").geom
        SkiArea.objects.filter(pk=areas[0].pk).update(geom=moved)
        self.assert_kept(areas[1:])
        other = self.places(1, "CH-GR")[0]
        self.correct(other, day)
        self.correct(areas[1], day)
        self.assertEqual(self.place_held().keys(), {50, 100})

    def test_an_area_that_stops_counting_or_returns(self):
        areas, days = self.three_visited()
        SkiArea.objects.filter(pk=areas[0].pk).update(counted_since=None)
        self.assert_kept(areas)
        place(areas[0], since=timezone.now().date() + timedelta(days=1))  # counts again, as new
        self.assert_kept(areas)
        self.correct(areas[1], days[0])
        self.assertEqual(self.place_held().keys(), {50, 100})

    def test_a_country_or_region_corrected_by_staff(self):
        areas, days = self.three_visited()
        place(areas[0], "FR-73", since=timezone.now().date())
        self.assert_kept(areas)
        SkiArea.objects.filter(pk=areas[1].pk).update(country="FR")
        self.assert_kept(areas)

    def test_a_shrunk_region_and_a_correction_of_a_later_day(self):
        areas = self.places(4)
        days = [self.go(area, number + 1) for number, area in enumerate(areas[:2])]
        self.judge(*areas)
        self.assertEqual(self.place_held(), {50: days[1].pk})
        moved = make_covered_area("Elsewhere").geom
        SkiArea.objects.filter(pk=areas[0].pk).update(geom=moved)
        Activity.objects.filter(pk=days[0].pk).update(ski_area=None)
        later = self.day(at(2026, 6, 1), [], make_covered_area("Next"))
        self.correct(areas[2], later)
        self.assertEqual(self.place_held(), {50: days[1].pk})

    def test_changed_lift_types_and_edited_periods(self):
        areas, _ = self.three_visited()
        network = SkiAreaNetwork.objects.create(name="Pass")
        for area in areas:
            join(network, area, valid_to=date(2020, 1, 1))
        self.user.userprofile.excluded_lift_types = ["chair_lift"]
        self.user.userprofile.save()
        self.assert_kept(areas)

    def test_correcting_away_the_only_day_in_an_area_removes_it(self):
        areas, days = self.three_visited()
        self.unride(days[2])
        self.judge(areas[2])  # a new day takes nothing away
        self.assertEqual(self.place_held(), {50: days[1].pk, 100: days[2].pk})
        self.correct(areas[2], days[2])
        self.assertEqual(self.place_held(), {50: days[1].pk})
        self.assertEqual(self.place_held("CH"), {50: days[1].pk})

    def test_a_visit_of_an_area_that_no_longer_counts_still_keeps_it(self):
        areas = self.places(4)
        days = [self.go(area, number + 1) for number, area in enumerate(areas[:2])]
        self.judge(*areas)
        SkiArea.objects.filter(pk=areas[0].pk).update(counted_since=None)
        self.correct(areas[2], days[0])
        self.assertEqual(self.place_held(), {50: days[1].pk})

    def test_an_area_that_never_counted_does_not_keep_it(self):
        areas = self.places(3)
        small = self.places(1)[0]
        SkiArea.objects.filter(pk=small.pk).update(counted_since=None, lift_count=2)
        days = [self.go(area, number + 1) for number, area in enumerate([*areas[:2], small])]
        self.judge(*areas, small)
        self.assertEqual(self.place_held(), {50: days[1].pk})
        self.unride(days[1])
        self.correct(areas[1], days[1])
        self.assertEqual((self.place_held(), self.place_held("CH")), ({}, {}))

    def test_a_later_day_takes_over_when_the_holder_lost_its_rides(self):
        areas, days = self.three_visited()
        again = self.go(areas[2], 1, month=2)
        self.judge(areas[2])
        self.assertEqual(self.place_held()[100], days[2].pk)
        self.unride(days[2])
        self.correct(areas[2], days[2])
        self.assertEqual(self.place_held()[100], again.pk)

    def test_a_correction_that_makes_it_later_moves_it_and_then_that_day_can_take_it(self):
        areas = self.places(4)
        days = [self.go(area, number + 1) for number, area in enumerate(areas[:3])]
        self.judge(*areas)
        self.assertEqual(self.place_held(), {50: days[1].pk})
        self.unride(days[0])
        self.correct(areas[0], days[0])
        self.assertEqual(self.place_held(), {50: days[2].pk})
        self.unride(days[2])
        self.correct(areas[2], days[2])
        self.assertEqual(self.place_held(), {})

    def test_a_correction_that_alone_would_not_have_cost_it_takes_nothing(self):
        areas = self.places(4)
        days = [self.go(area, number + 1) for number, area in enumerate(areas[:2])]
        self.judge(*areas)
        SkiArea.objects.filter(pk=areas[0].pk).update(geom=make_covered_area("Elsewhere").geom)
        Activity.objects.filter(pk=days[0].pk).update(ski_area=None)  # the map leaves it unvisited
        self.unride(days[1])
        self.correct(areas[1], days[1])
        self.assertEqual(self.place_held(), {50: days[1].pk})

    def test_deleting_the_only_day_takes_the_badges_with_it(self):
        areas = self.places(3)
        days = [self.go(area, number + 1) for number, area in enumerate(areas)]
        self.judge(*areas)
        for day in days:
            with self.captureOnCommitCallbacks() as callbacks:
                day.delete()
            del callbacks
        self.judge(*areas, removing=True)
        self.assertEqual((self.place_held(), self.place_held("CH")), ({}, {}))


class PlaceBackfill(PlaceTestCase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now() + timedelta(days=1)
        patch.object(timezone, "now", side_effect=lambda: self.now).start()
        patch.object(reprocess_campaign, "running", return_value=False).start()
        self.queued = patch.object(tasks.place_backfill_step_task, "apply_async").start()
        self.addCleanup(patch.stopall)

    def test_it_waits_for_the_first_places_and_runs_although_the_area_backfill_is_done(self):
        cache.set(area_backfill.DONE, True, None)
        areas = self.places(3)
        days = [self.go(area, number + 1) for number, area in enumerate(areas)]
        SkiArea.objects.update(counted_since=None)
        area_backfill.kick(area_backfill.PLACES)
        self.queued.assert_not_called()
        for area in areas:
            place(area)

        area_backfill.kick(area_backfill.PLACES)
        self.assertEqual(self.queued.call_count, 1)
        for _ in range(2):
            area_backfill.step(area_backfill.PLACES)

        self.assertEqual(self.place_held(), {50: days[1].pk, 100: days[2].pk})
        self.assertEqual(self.held(areas[0]), {}, "the round of the countries and regions only")
        self.assertTrue(cache.get(area_backfill.PLACES.done))
        calls = self.queued.call_count
        area_backfill.kick(area_backfill.PLACES)
        self.assertEqual(self.queued.call_count, calls)

    def test_the_tick_kicks_both_rounds(self):
        with patch.object(area_backfill, "kick") as kick, patch.object(tasks, "run_scheduled_strava_sync"):
            tasks.scheduled_strava_sync()
        self.assertEqual([call.args for call in kick.call_args_list], [(), (area_backfill.PLACES,)])


class TwoUsersAtOnce(TransactionTestCase):
    """Two users whose days reach the same new badges in the opposite order."""

    def test_their_backfills_do_not_deadlock(self):
        cache.clear()
        areas = [make_covered_area("A"), make_covered_area("B")]
        lifts = [make_lift(area) for area in areas]
        on_the_map(*lifts)
        old = Badge.objects.create(natural_key="COMPLETENESS_100", name="old")
        users = []
        for number, order in enumerate(((0, 1), (1, 0))):
            users.append(User.objects.create_user(f"u{number}"))
            UserProfile.objects.create(user=users[-1])
            for offset, index in enumerate(order):
                activity = ride(users[-1], areas[index], [lifts[index]], at(2026, 1, 1 + offset))
                ActivityBadge.objects.create(activity=activity, badge=old, achieved_on=activity.start_time)
        area_badges._areas([area.pk for area in areas])
        errors = []
        real = badges.get_or_create_badge_by_natural_key

        def slow(*args, **kwargs):
            found = real(*args, **kwargs)
            time.sleep(0.3)  # both hold a row before either asks for the next
            return found

        def task(user):
            try:
                area_badges.backfill(user)
            except Exception as error:
                errors.append(error)
            finally:
                connection.close()

        with patch.object(area_badges, "get_or_create_badge_by_natural_key", slow):
            threads = [threading.Thread(target=task, args=(user,)) for user in users]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(60)

        self.assertEqual(errors, [])
        self.assertEqual(ActivityBadge.objects.filter(badge__natural_key__startswith="AREA:").count(), 4)


class AtOnce(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("u")
        UserProfile.objects.create(user=self.user)
        self.area = make_covered_area()
        ride(self.user, self.area, [make_lift(self.area)], at(2026, 1, 1))
        topology.bump()
        area_badges._areas([self.area.pk])  # kept already: writing it would make one task wait for the other

    def test_two_tasks_make_one_award(self):
        errors = []
        real = badges.get_or_create_badge_by_natural_key

        def slow(*args, **kwargs):
            time.sleep(0.5)  # the other task has time to find no award
            return real(*args, **kwargs)

        def task():
            try:
                area_badges.refresh(User.objects.get(pk=self.user.pk), {self.area.pk: False})
            except Exception as error:
                errors.append(error)
            finally:
                connection.close()

        with patch.object(area_badges, "get_or_create_badge_by_natural_key", slow):
            threads = [threading.Thread(target=task) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)

        self.assertEqual(errors, [])
        self.assertEqual(ActivityBadge.objects.count(), 1)


class PlaceBackfillAtOnce(TransactionTestCase):
    def test_two_runs_make_one_award(self):
        cache.clear()
        user = User.objects.create_user("u")
        UserProfile.objects.create(user=user)
        for number in range(3):
            area = make_covered_area(f"Area {number}")
            place(area)
            ride(user, area, [make_lift(area)], at(2026, 1, 1 + number))
        errors = []
        real = area_badges._held

        def slow(*args):
            found = real(*args)
            time.sleep(0.5)  # the other run has time to find no award
            return found

        def task():
            try:
                area_badges.backfill_places(User.objects.select_related("userprofile").get(pk=user.pk))
            except Exception as error:
                errors.append(error)
            finally:
                connection.close()

        with patch.object(area_badges, "_held", slow):
            threads = [threading.Thread(target=task) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)

        self.assertEqual(errors, [])
        keys = list(ActivityBadge.objects.values_list("badge__natural_key", flat=True))
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(keys), 4)  # half and all, of the region and the country


class NetworkAtOnce(TransactionTestCase):
    def test_two_tasks_make_one_award(self):
        cache.clear()
        user = User.objects.create_user("u")
        UserProfile.objects.create(user=user)
        network = SkiAreaNetwork.objects.create(name="Pass")
        areas = [make_covered_area(name) for name in "ABC"]
        for number, area in enumerate(areas):
            join(network, area)
            ride(user, area, [make_lift(area)], at(2026, 1, 1 + number))
        topology.bump()
        area_badges._areas([area.pk for area in areas])
        errors = []
        real = badges.get_or_create_badge_by_natural_key

        def slow(*args, **kwargs):
            time.sleep(0.2)
            return real(*args, **kwargs)

        def task():
            try:
                area_badges.refresh(User.objects.get(pk=user.pk), {areas[0].pk: False})
            except Exception as error:
                errors.append(error)
            finally:
                connection.close()

        with patch.object(area_badges, "get_or_create_badge_by_natural_key", slow):
            threads = [threading.Thread(target=task) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)

        self.assertEqual(errors, [])
        keys = ActivityBadge.objects.filter(badge__natural_key__startswith="NETWORK:")
        self.assertEqual(keys.count(), 2)
