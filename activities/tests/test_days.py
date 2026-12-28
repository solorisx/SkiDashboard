"""What was new on a day, which rides the track shows, and the track of the map. Invented rows."""

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from itertools import count
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, Point
from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext

from activities import days
from activities.models import Activity, LiftRide, PisteRide, RideCorrection
from api.base import Scope
from api.tests.support import make_activity, make_lap
from core.models import UserProfile
from osm import area_map, piste_groups
from osm.models import Aerialway, Node, Piste, Way, WayNode
from osm.piste_groups import PARTS_SQL

_ids = count(7_000_000_001)


def at(year, month, day, hour=9):
    return datetime(year, month, day, hour, tzinfo=timezone.utc)


def make_lift(name="Chair", kind="chair_lift", points=((7.0, 46.0), (7.0, 46.01))):
    way = Way.objects.create(osm_id=next(_ids))
    for sequence, (x, y) in enumerate(points):
        node = Node.objects.create(osm_id=next(_ids), geom=Point(x, y, srid=4326))
        WayNode.objects.create(way=way, node=node, sequence=sequence)
    return Aerialway.objects.create(way=way, aerialway=kind, name=name, aerialway_duration=5)


def make_piste(name=None, ref=None, difficulty="easy", kind="downhill", length=500, grooming=None, north=0, line=None):
    """A short piste, ``north`` degrees of latitude (about 111 km each) from the others; ``line`` replaces it."""
    way = Way.objects.create(osm_id=next(_ids))
    geom = LineString(*(line or ((7.0, 46.0 + north), (7.001, 46.001 + north))), srid=4326)
    piste = Piste.objects.create(
        way=way, geom=geom, name=name, ref=ref, piste_difficulty=difficulty, piste_type=kind, piste_grooming=grooming
    )
    Piste.objects.filter(pk=piste.pk).update(length=length)  # save() calculates it from the line
    return piste


class DayRidesTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("u")
        self.scope = Scope(self.user)

    def ride(self, start, *lines, user=None):
        activity = make_activity(user or self.user, start_time=start)
        lap = make_lap(activity)
        for offset, line in enumerate(lines):
            model, field = (LiftRide, "aerialway") if isinstance(line, Aerialway) else (PisteRide, "piste")
            model.objects.create(lap=lap, timestamp=start + timedelta(minutes=offset), **{field: line})
        return activity

    def day(self, activity, season=True):
        """(lifts, pistes) of the day's only lap."""
        bounds = days.season_of(activity)[1] if season else None
        laps = days.day_rides(self.scope, self.user, [activity.pk], bounds)[activity.pk]
        lap = next(iter(laps.values()))
        return lap["lifts"], lap["pistes"]

    def counts(self, activity, flag="is_new_ever"):
        laps = days.day_rides(self.scope, self.user, [activity.pk], days.season_of(activity)[1])
        return days.new_counts(laps[activity.pk].values(), flag)


class NewByActivity(DayRidesTestCase):
    def test_the_same_counts_as_day_rides_over_all_days(self):
        lift, again, carpet = make_lift(), make_lift("T"), make_lift("Carpet", "magic_carpet")
        named, borrower, unnamed = make_piste("A"), make_piste(ref="7", north=0.1), make_piste(north=0.2)
        blank = make_piste("  ", north=0.3)
        connection_way = make_piste("C", kind="connection", north=0.4)
        short = make_piste("S", length=60, north=0.5)
        gone = make_piste("G", north=0.6)
        Piste.objects.filter(pk=gone.pk).update(verified_on=at(2000, 1, 1))
        # One piste of two ways, the label only on the one that is not ridden first
        long_part = make_piste("L", length=900, line=((7.2, 46.0), (7.2, 46.01)))
        bare_part = make_piste(length=800, line=((7.2, 46.01), (7.2, 46.02)))
        self.ride(at(2024, 12, 1), carpet, lift, named, unnamed, blank, connection_way, short, gone)
        self.ride(at(2025, 1, 1), lift, bare_part)
        self.ride(at(2025, 12, 1), again, named, borrower, long_part, carpet)
        self.ride(at(2025, 12, 1, 14), lift, long_part, bare_part)
        self.ride(at(2024, 1, 1), lift, named, user=User.objects.create_user("other"))

        for cutoff in (None, at(2020, 1, 1)):
            with self.subTest(cutoff=cutoff), mock.patch("osm.history.cutoff", return_value=cutoff):
                scope = Scope(self.user)
                ids = list(scope.mine(Activity).values_list("pk", flat=True))
                rides = days.day_rides(scope, self.user, ids)
                expected = {pk: days.new_counts(laps.values()) for pk, laps in rides.items()}
                expected = {pk: counts for pk, counts in expected.items() if any(counts.values())}
                self.assertEqual(days.new_by_activity(Scope(self.user), self.user), expected)
                self.assertTrue(expected)

    def test_without_a_ride(self):
        self.assertEqual(days.new_by_activity(self.scope, self.user), {})


class NewRides(DayRidesTestCase):
    def test_older_day_imported_later_takes_over(self):
        lift, piste = make_lift(), make_piste("A")
        newer = self.ride(at(2026, 1, 20), lift, piste)
        self.ride(at(2025, 1, 1), lift, piste, user=User.objects.create_user("other"))
        self.assertEqual(self.counts(newer), {"lifts": 1, "pistes": 1})
        older = self.ride(at(2025, 1, 20), lift, piste)
        self.assertEqual(self.counts(newer), {"lifts": 0, "pistes": 0})
        self.assertEqual(self.counts(older), {"lifts": 1, "pistes": 1})
        # Another season, so both stay new in theirs
        self.assertEqual(self.counts(newer, "is_new_season"), {"lifts": 1, "pistes": 1})

    def test_same_start_the_lower_id_has_it(self):
        lift = make_lift()
        first, second = self.ride(at(2026, 1, 20), lift), self.ride(at(2026, 1, 20), lift)
        self.assertEqual([self.day(first)[0][0]["is_new_ever"], self.day(second)[0][0]["is_new_ever"]], [True, False])

    def test_only_the_first_ride_of_a_day(self):
        lift = make_lift()
        activity = self.ride(at(2026, 1, 20), lift, lift)
        self.assertEqual([x["is_new_ever"] for x in self.day(activity)[0]], [True, False])
        self.assertEqual(self.counts(activity)["lifts"], 1)

    def test_parts_of_a_piste_are_one_item(self):
        upper, lower = make_piste("Run"), make_piste("Run")
        first = self.ride(at(2026, 1, 10), upper, lower)
        (item,) = self.day(first)[1]
        self.assertEqual(item["piste_ids"], [upper.pk, lower.pk])
        self.assertTrue(item["is_new_ever"])
        self.assertEqual(self.counts(first)["pistes"], 1)

    def test_recut_piste_is_not_new(self):
        old = make_piste("Run", length=600)
        self.ride(at(2026, 1, 10), old)
        cut = make_piste("Run")
        later = self.ride(at(2026, 1, 11), old, cut)
        self.assertFalse(self.day(later)[1][0]["is_new_ever"])
        self.assertEqual(self.counts(later), {"lifts": 0, "pistes": 0})

    def test_more_than_half_ridden_on_an_earlier_day(self):
        upper, lower = make_piste("Run", length=600), make_piste("Run", north=0.005)
        self.ride(at(2026, 1, 10), upper)
        later = self.ride(at(2026, 1, 11), lower)
        self.assertEqual(self.counts(later), {"lifts": 0, "pistes": 0})
        self.assertEqual(self.counts(later, "is_new_season"), {"lifts": 0, "pistes": 0})

    def test_two_halves_in_two_runs_are_new_in_the_second(self):
        upper, lower = make_piste("Run"), make_piste("Run", north=0.005)
        activity = self.ride(at(2026, 1, 10), upper)
        PisteRide.objects.create(lap=make_lap(activity, 2), piste=lower, timestamp=at(2026, 1, 10, 10))
        laps = days.day_rides(self.scope, self.user, [activity.pk])[activity.pk].values()
        self.assertEqual([item["is_new_ever"] for lap in laps for item in lap["pistes"]], [False, True])
        self.assertEqual(days.new_counts(laps)["pistes"], 1)

    def test_same_ref_far_apart_is_two_pistes(self):
        activity = self.ride(at(2026, 1, 10), make_piste(ref="1"), make_piste(ref="1", north=0.05))
        self.assertEqual([item["is_new_ever"] for item in self.day(activity)[1]], [True, True])
        self.assertEqual(self.counts(activity)["pistes"], 2)

    def test_parts_are_chained_also_by_a_part_nobody_rode(self):
        # 3.3 km apart: only the part between them, which no day has, makes them one piste
        low, high = make_piste("Long", length=1000), make_piste("Long", north=0.03)
        self.ride(at(2026, 1, 10), low)
        later = self.ride(at(2026, 1, 11), high)
        self.assertEqual(self.counts(later)["pistes"], 1)
        make_piste("Long", north=0.015, length=400)
        self.assertEqual(self.counts(later)["pistes"], 0)

    def test_another_users_ride_does_not_decide(self):
        upper, _ = make_piste("Run", length=600), make_piste("Run", north=0.005)
        self.ride(at(2025, 1, 10), upper, user=User.objects.create_user("other"))
        self.assertEqual(self.counts(self.ride(at(2026, 1, 10), upper))["pistes"], 1)

    def test_same_name_another_difficulty_is_another_piste(self):
        # Ten metres beside it: two that touch are one piste (TwoGrades)
        other = make_piste("Run", difficulty="advanced", line=((7.0002, 46.0), (7.0012, 46.001)))
        activity = self.ride(at(2026, 1, 10), make_piste("Run"), other)
        self.assertEqual(len(self.day(activity)[1]), 2)
        self.assertEqual(self.counts(activity)["pistes"], 2)

    def test_ref_stands_in_for_the_name(self):
        activity = self.ride(at(2026, 1, 10), make_piste(ref="7"), make_piste(ref="7"))
        (item,) = self.day(activity)[1]
        self.assertEqual((item["name"], item["ref"]), (None, "7"))

    def part(self, south, north, **fields):
        """A part running north, from ``south`` to ``north`` metres."""
        return make_piste(line=((7.0, 46.0 + south / 111_200), (7.0, 46.0 + north / 111_200)), **fields)

    def test_a_ref_only_part_joins_a_named_one_within_50_metres(self):
        for number, (gap, pistes) in enumerate(((40, 1), (60, 2))):
            for bare_first in (False, True):
                with self.subTest(gap=gap, bare_first=bare_first):
                    ref = f"{number}{int(bare_first)}"
                    south = 10_000 * number + 5_000 * bare_first
                    named = self.part(south, south + 200, name=f"Run {ref}", ref=ref)
                    bare = self.part(south + 200 + gap, south + 400, ref=ref)
                    first, second = (bare, named) if bare_first else (named, bare)
                    one = self.ride(at(2026, 1, 10), first)
                    two = self.ride(at(2026, 1, 11), second)
                    # One piste of two equal halves is ridden with the second, two pistes with each
                    self.assertEqual(self.counts(one)["pistes"], pistes - 1)
                    self.assertEqual(self.counts(two)["pistes"], 1)

    def test_case_and_spaces_do_not_matter(self):
        for spellings in (
            [{"name": "Blue Run"}, {"name": "blue run"}, {"name": "BlueRun", "difficulty": "Easy"}],
            [{"ref": "7a"}, {"ref": "7 A", "name": "  "}],
        ):
            with self.subTest(spellings=spellings):
                parts = [make_piste(**fields) for fields in spellings]
                activity = self.ride(at(2026, 1, 10), *parts)
                (item,) = self.day(activity)[1]
                self.assertEqual(item["piste_ids"], [part.pk for part in parts])

    def test_a_name_of_only_spaces_is_no_name(self):
        parts = [make_piste(" "), make_piste(" ", north=1), make_piste("  ", kind="connection", north=2)]
        activity = self.ride(at(2026, 1, 10), *parts)
        items = self.day(activity)[1]
        # Two pistes of their own; the connection without a name is left out
        self.assertEqual([(x["piste_ids"], x["name"]) for x in items], [([p.pk], None) for p in parts[:2]])

    def test_different_names_with_one_ref_and_different_grades_stay_apart(self):
        for fields in (
            [{"name": "One", "ref": "1"}, {"name": "Two", "ref": "1", "north": 1}],
            [{"name": "Red", "ref": "2"}, {"ref": "2", "difficulty": "advanced"}],
        ):
            with self.subTest(fields=fields):
                activity = self.ride(at(2026, 1, 10), *[make_piste(**x) for x in fields])
                self.assertEqual(len(self.day(activity)[1]), 2)

    def test_the_item_has_name_and_ref_of_its_parts(self):
        for hour, bare_first in ((9, False), (10, True)):
            with self.subTest(bare_first=bare_first):
                parts = [make_piste(" ", ref=f"{hour}"), make_piste(f"Run {hour}", ref=f"{hour}")]
                activity = self.ride(at(2026, 1, 10, hour), *(parts if bare_first else parts[::-1]))
                (item,) = self.day(activity)[1]
                self.assertEqual((item["name"], item["ref"]), (f"Run {hour}", f"{hour}"))

    def test_the_ref_can_come_from_a_later_part(self):
        parts = [make_piste("Run"), make_piste("Run", ref="4")]
        (item,) = self.day(self.ride(at(2026, 1, 10), *parts))[1]
        self.assertEqual((item["name"], item["ref"]), ("Run", "4"))

    def test_unnamed_pistes_apart_stay_single_and_uncounted_ones_are_left_out(self):
        counted = [make_piste(), make_piste(north=1)]
        uncounted = [
            make_piste(length=80, north=2),
            make_piste(kind="connection", north=3),
            make_piste(difficulty="freeride", north=4),
            make_piste(grooming="backcountry", north=5),
        ]
        activity = self.ride(at(2026, 1, 10), *counted, *uncounted)
        self.assertEqual([x["piste_ids"] for x in self.day(activity)[1]], [[p.pk] for p in counted])

    def test_uncounted_named_piste_is_listed_and_never_new(self):
        activity = self.ride(at(2026, 1, 10), make_piste("Link", kind="connection"))
        (item,) = self.day(activity)[1]
        self.assertEqual((item["name"], item["is_new_ever"], item["is_new_season"]), ("Link", False, False))

    def test_excluded_lift_type_is_listed_and_never_new(self):
        UserProfile.objects.create(user=self.user, excluded_lift_types=["chair_lift"])
        activity = self.ride(at(2026, 1, 10), make_lift())
        (lift,) = self.day(activity)[0]
        self.assertEqual((lift["name"], lift["is_new_ever"], lift["is_new_season"]), ("Chair", False, False))

    def test_placeholder_name(self):
        activity = self.ride(at(2026, 1, 10), make_lift(f"{area_map.NO_NAME}12"))
        self.assertIsNone(self.day(activity)[0][0]["name"])

    def test_without_season_bounds_nothing_is_new_this_season(self):
        activity = self.ride(at(2026, 1, 10), make_lift())
        self.assertFalse(self.day(activity, season=False)[0][0]["is_new_season"])


class UnnamedNew(DayRidesTestCase):
    """A piste without name and number is new like any other, if it is long enough and not an old one drawn again."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch("osm.history.cutoff", return_value=at(2025, 6, 1)))

    def way(self, south=0.0, north=0.004, east=0.0, **fields):
        """Without a name and number, running north from ``south`` to ``north`` degrees of latitude."""
        line = ((7.0 + east, 46.0 + south), (7.0 + east, 46.0 + north))
        return make_piste(line=line, **fields)

    def gone(self, *args, **fields):
        piste = self.way(*args, **fields)
        Piste.objects.filter(pk=piste.pk).update(created_on=at(2020, 1, 1), verified_on=at(2025, 1, 1))
        return piste

    def new(self, activity):
        """(new ever, new this season) pistes, by ``day_rides`` and, for ever, the same by ``new_by_activity``."""
        ever = self.counts(activity)["pistes"]
        found = days.new_by_activity(Scope(self.user), self.user)
        self.assertEqual(found.get(activity.pk, {"pistes": 0})["pistes"], ever)
        return ever, self.counts(activity, "is_new_season")["pistes"]

    def test_the_first_day_only(self):
        piste = self.way(length=250)
        first, second = self.ride(at(2026, 1, 10), piste), self.ride(at(2026, 1, 11), piste)
        self.assertEqual((self.new(first), self.new(second)), ((1, 1), (0, 0)))
        (item,) = self.day(first)[1]
        self.assertEqual((item["name"], item["is_new_ever"], item["listed"]), (None, True, True))

    def test_too_short_or_not_half(self):
        cases = {
            "249 m": ([self.way(length=249, east=0.1)], 0),
            "half": ([self.way(east=0.2, length=400), self.way(0.004, 0.008, east=0.2, length=400)], 0),
            # The connection is no part of the length
            "not counted": (
                [self.way(east=0.3, length=200), self.way(0.004, 0.008, east=0.3, kind="connection", length=400)],
                0,
            ),
        }
        for label, (ways, expected) in cases.items():
            with self.subTest(label):
                self.assertEqual(self.new(self.ride(at(2026, 1, 10), ways[0])), (expected, expected))

    def test_a_new_piste_is_listed_although_the_run_has_only_a_short_piece_of_it(self):
        upper, lower = self.way(length=200), self.way(0.004, 0.008, length=200)
        self.ride(at(2026, 1, 9), upper)
        second = self.ride(at(2026, 1, 10), lower, make_piste("Run", north=0.5))
        self.assertEqual(
            [(item["is_new_ever"], item["listed"]) for item in self.day(second)[1]], [(True, True), (True, True)]
        )

    def test_drawn_again_it_is_not_new(self):
        old, again = self.gone(), self.way()
        self.ride(at(2024, 12, 1), old)
        later = self.ride(at(2026, 1, 10), again)
        # Ridden in an earlier season, so first in this one
        self.assertEqual(self.new(later), (0, 1))
        self.ride(at(2025, 12, 1), old)
        self.assertEqual(self.new(later), (0, 0))

    def test_drawn_again_as_two_ways(self):
        old = self.gone()
        first, second = self.way(0, 0.0024, length=600), self.way(0.0024, 0.004, length=400)
        self.ride(at(2025, 12, 1), old)
        for hour, way in ((9, first), (10, second)):
            self.assertEqual(self.new(self.ride(at(2026, 1, 10, hour), way)), (0, 0))

    def test_half_was_ridden_in_parts_and_as_the_old_way(self):
        # 400 m ridden as it is, 300 m as the gone way: more than half of 1300 m
        old = self.gone(0.004, 0.008)
        low = self.way(0, 0.004, length=400)
        self.way(0.004, 0.008, length=300)
        high = self.way(0.008, 0.012, length=600)
        self.ride(at(2025, 11, 1), low)
        self.ride(at(2025, 12, 1), old)
        later = self.ride(at(2026, 1, 10), high)
        self.assertEqual(self.new(later), (0, 0))
        PisteRide.objects.filter(piste=old).delete()
        self.assertEqual(self.new(later), (1, 1))

    def test_new_if_not_more_than_half_was_ridden_before(self):
        old = self.gone()
        self.way(0, 0.004, length=300)
        rest = self.way(0.004, 0.008, length=900)
        self.ride(at(2025, 12, 1), old)
        self.assertEqual(self.new(self.ride(at(2026, 1, 10), rest)), (1, 1))

    def test_ground_elsewhere_or_of_another_type_or_shared_in_time_counts_for_nothing(self):
        cases = {
            "elsewhere": (self.gone(east=0.1), self.way(east=0.2)),
            "another type": (self.gone(east=0.3, kind="connection"), self.way(east=0.3)),
            "a freeride way": (self.gone(east=0.4, difficulty="freeride"), self.way(east=0.4)),
            "on the map together": (self.gone(east=0.5), self.way(east=0.5)),
        }
        Piste.objects.filter(pk=cases["on the map together"][1].pk).update(created_on=at(2021, 1, 1))
        for label, (old, new) in cases.items():
            with self.subTest(label):
                self.ride(at(2025, 12, 1), old)
                self.assertEqual(self.new(self.ride(at(2026, 1, 10), new)), (1, 1))

    def test_a_shorter_way_on_ridden_ground_is_not_new(self):
        old, part = self.gone(), self.way(0, 0.0015)
        self.ride(at(2025, 12, 1), old)
        self.assertEqual(self.new(self.ride(at(2026, 1, 10), part)), (0, 0))

    def test_only_an_earlier_ride_counts_and_only_without_a_name_and_number(self):
        old, again = self.gone(), self.way()
        later = self.ride(at(2026, 1, 10), again)
        after = self.ride(at(2026, 1, 11), old)
        self.assertEqual((self.new(later), self.new(after)), ((1, 1), (0, 0)))
        named = self.gone(east=0.1)
        Piste.objects.filter(pk=named.pk).update(name="Old Run")
        self.ride(at(2025, 12, 1), named)
        self.assertEqual(self.new(self.ride(at(2026, 1, 12), self.way(east=0.1))), (1, 1))

    def test_a_day_of_before_imported_later_is_the_new_one(self):
        old, again = self.gone(), self.way()
        on_gone, imported = self.ride(at(2025, 1, 10), old), self.ride(at(2023, 1, 10), again)
        for built in (False, True):
            with self.subTest(built=built):
                if built:
                    self.build()
                self.assertEqual((self.new(imported)[0], self.new(on_gone)[0]), (1, 0))

    def build(self):
        piste_groups.build()
        self.addCleanup(setattr, piste_groups, "_held", None)  # it outlives the rolled back ways
        self.assertIsNotNone(piste_groups.kept())

    def test_a_long_way_over_a_short_ridden_one_is_new(self):
        old = self.gone(0, 0.003, length=333)
        long = self.way(0, 0.027, length=3000)
        self.ride(at(2024, 1, 10), old)
        activity = self.ride(at(2026, 1, 10), long)
        self.assertEqual(self.new(activity), (1, 1))
        self.build()
        self.assertEqual(self.new(activity), (1, 1))

    def test_the_ground_of_several_ways_adds_up_in_each_season(self):
        for number in range(5):
            piste = self.gone(number * 0.003, (number + 1) * 0.003, length=333)
            self.ride(at(2024, 1, 10 + number), piste)
        long = self.way(0, 0.015, length=1665)
        self.assertEqual(self.new(self.ride(at(2026, 1, 10), long)), (0, 1))

    def test_gone_ways_on_the_same_ground_count_no_further_than_the_way(self):
        ridden = self.way(0, 0.003, length=300)
        rest = self.way(0.003, 0.012, length=900)
        for day in (1, 2, 3):
            self.ride(at(2024, 1, day), self.gone(0, 0.003, length=300))
        self.assertNotEqual(ridden.pk, rest.pk)
        self.assertEqual(self.new(self.ride(at(2026, 1, 10), rest)), (1, 1))

    def test_drawn_again_twice(self):
        first, second, third = self.gone(), self.gone(), self.way()
        Piste.objects.filter(pk=first.pk).update(verified_on=at(2022, 1, 1))
        Piste.objects.filter(pk=second.pk).update(created_on=at(2022, 6, 1))
        self.ride(at(2021, 1, 10), first)
        for year, way in ((2024, second), (2026, third)):
            self.assertEqual(self.new(self.ride(at(year, 1, 10), way))[0], 0)

    def test_what_the_rule_asks(self):
        old, again = self.gone(), self.way()
        ids = [self.ride(at(2026, 1, 10), again).pk]
        bounds = days.season_of(Activity.objects.get(pk=ids[0]))[1]

        def queries(rule=True):
            """(all queries, those for the ground, those for rides) of the list of days."""
            without = mock.patch.object(days, "_unnamed_not_new", lambda *args: [set() for _ in args[3]])
            with nullcontext() if rule else without:
                with CaptureQueriesContext(connection) as context:
                    days.day_rides(Scope(self.user), self.user, ids, bounds)
            sql = [query["sql"] for query in context.captured_queries]
            return (
                len(sql),
                sum("ST_Intersection" in q for q in sql),
                sum('FROM "activities_pisteride"' in q for q in sql),
            )

        def added():
            return tuple(a - b for a, b in zip(queries(), queries(rule=False)))

        # Without an entry the ground of the asked ways is read, and then the rides on it, per season too
        self.assertEqual(added()[1:], (1, 2))
        self.build()
        queries()
        self.assertEqual(added()[1:], (0, 2))
        self.ride(at(2025, 12, 1), old)
        with_entry = added()
        self.assertEqual(with_entry[1:], (0, 2))
        for number in range(11, 25):
            ids.append(self.ride(at(2026, 1, number), self.way(east=number / 100)).pk)
        self.build()
        queries()
        self.assertEqual(added(), with_entry)
        ids[:] = [self.ride(at(2026, 2, 1), again).pk]  # nothing became new on it
        self.assertEqual(added(), (0, 0, 0))


class UnlabelledPistes(DayRidesTestCase):
    def test_a_short_one_is_never_new_and_still_on_the_day(self):
        for name, ref in ((None, None), ("", ""), ("   ", None), (None, "  ")):
            with self.subTest(name=name, ref=ref):
                piste = make_piste(name, ref, length=200)
                activity = self.ride(at(2026, 1, 10), piste)
                (item,) = self.day(activity)[1]
                self.assertEqual((item["piste_ids"], item["name"], item["ref"]), ([piste.pk], None, None))
                self.assertEqual((item["is_new_ever"], item["is_new_season"]), (False, False))
                for flag in ("is_new_ever", "is_new_season"):
                    self.assertEqual(self.counts(activity, flag), {"lifts": 0, "pistes": 0})

    def test_a_number_or_a_name_is_enough(self):
        activity = self.ride(at(2026, 1, 10), make_piste(ref="5"), make_piste("Run"))
        self.assertEqual([(x["is_new_ever"], x["is_new_season"]) for x in self.day(activity)[1]], [(True, True)] * 2)


class ShortPieces(DayRidesTestCase):
    """A short piece is not listed if the run has another piste."""

    def listed(self, *lines):
        """``listed`` of the given pistes, ridden in one run, in the given order."""
        items = self.day(self.ride(at(2026, 1, 10), *lines))[1]
        found = {pk: item["listed"] for item in items for pk in item["piste_ids"]}
        return [found.get(line.pk) for line in lines]

    def test_without_a_name_and_number_under_250_m(self):
        for length, listed in ((249, False), (250, True)):
            with self.subTest(length=length):
                self.assertEqual(self.listed(make_piste("Run"), make_piste(length=length, north=1)), [True, listed])

    def test_a_connection_under_100_m(self):
        for name, ref in ((None, "7"), ("Link", None), ("Link", "7")):
            for length, listed in ((99, False), (100, True)):
                with self.subTest(name=name, ref=ref, length=length):
                    link = make_piste(name, ref, kind="connection", length=length, north=1)
                    self.assertEqual(self.listed(make_piste("Run"), link), [True, listed])
        # Without a name or number it is not even an item, as it doesn't count
        self.assertEqual(self.listed(make_piste("Run"), make_piste(kind="connection", length=99, north=2))[1], None)

    def test_a_short_downhill_piste_with_a_name_or_number_is_listed(self):
        for name, ref in (("Short", None), (None, "9")):
            with self.subTest(name=name, ref=ref):
                self.assertEqual(
                    self.listed(make_piste("Run"), make_piste(name, ref, length=40, north=1)), [True, True]
                )

    def test_a_run_with_only_short_pieces_lists_all(self):
        link = make_piste("Link", kind="connection", length=50)
        self.assertEqual(self.listed(link, make_piste(length=200, north=1)), [True, True])

    def test_a_way_without_a_length_is_not_short(self):
        unknown = make_piste(kind="connection", ref="7", length=None, north=1)
        self.assertEqual(self.listed(make_piste("Run"), unknown), [True, True])

    def test_the_length_is_that_of_the_ways_ridden_in_the_run(self):
        first = make_piste("Link", kind="connection", length=60, line=((7.0, 46.0), (7.0, 46.001)))
        second = make_piste("Link", kind="connection", length=60, line=((7.0, 46.001), (7.0, 46.002)))
        run = make_piste("Run", north=1)
        self.assertEqual(self.listed(run, first), [True, False])
        self.assertEqual(self.listed(run, first, second), [True, True, True])

    def test_a_piece_added_or_changed_by_hand_is_listed(self):
        run, piece = make_piste("Run"), make_piste(length=150, north=1)
        activity = self.ride(at(2026, 1, 10), run, piece)
        ride = PisteRide.objects.get(lap__activity=activity, piste=piece)
        other = self.ride(at(2026, 1, 11), user=User.objects.create_user("o"))
        kinds = RideCorrection.Kind
        for day, kind, listed in (
            (activity, kinds.PISTE_ADD, True),
            (activity, kinds.PISTE_EDIT, True),
            (activity, kinds.PISTE_DELETE, False),  # ids of different tables: only the piste kinds that keep a ride
            (activity, kinds.LIFT_ADD, False),
            (other, kinds.PISTE_ADD, False),
        ):
            with self.subTest(kind=kind, own=day == activity):
                RideCorrection.objects.all().delete()
                RideCorrection.objects.create(activity=day, kind=kind, ride_id=ride.pk, activity_version=1)
                # Also asked for with another user's day, a correction there is not read
                laps = days.day_rides(self.scope, self.user, [activity.pk, other.pk])[activity.pk]
                found = {tuple(x["piste_ids"]): x["listed"] for lap in laps.values() for x in lap["pistes"]}
                self.assertEqual(found[(piece.pk,)], listed)

    def test_an_unlisted_piece_changes_no_count(self):
        activity = self.ride(
            at(2026, 1, 10), make_piste("Run"), make_piste("Link", kind="connection", length=50, north=1)
        )
        self.assertEqual([x["listed"] for x in self.day(activity)[1]], [True, False])
        for flag in ("is_new_ever", "is_new_season"):
            self.assertEqual(self.counts(activity, flag), {"lifts": 0, "pistes": 1})


class TwoGrades(DayRidesTestCase):
    """One name in two grades, touching, is one piste."""

    def parts(self, gap=0.0, name="Long Run", kind="downhill", lengths=(300, 200)):
        first = make_piste(
            name, difficulty="intermediate", kind=kind, length=lengths[0], line=((7.0, 46.0), (7.0, 46.002))
        )
        south = 46.002 + gap / 111_200
        second = make_piste(name, difficulty="easy", kind=kind, length=lengths[1], line=((7.0, south), (7.0, 46.004)))
        return first, second

    def test_one_on_the_day_and_in_the_totals_in_the_grade_of_what_was_ridden(self):
        first, second = self.parts()
        activity = self.ride(at(2026, 1, 10), first, second)
        (item,) = self.day(activity)[1]
        self.assertEqual((item["piste_ids"], item["difficulty"]), ([first.pk, second.pk], "intermediate"))
        self.assertEqual(self.counts(activity)["pistes"], 1)
        (progress,) = days.piste_progress(self.scope.mine(PisteRide)).values()
        self.assertEqual((progress.share, progress.ways), (1, {first.pk, second.pk}))
        # The longest part's grade, not that of the first ridden
        (item,) = self.day(self.ride(at(2026, 1, 12), second, first))[1]
        self.assertEqual(item["difficulty"], "intermediate")
        (item,) = self.day(self.ride(at(2026, 1, 11), second))[1]
        self.assertEqual(item["difficulty"], "easy")

    def test_six_metres_apart_or_named_by_a_number_they_are_two(self):
        for gap, name in ((6, "Long Run"), (0, "4")):
            with self.subTest(gap=gap, name=name):
                PisteRide.objects.all().delete()
                Piste.objects.all().delete()
                activity = self.ride(at(2026, 1, 10), *self.parts(gap, name))
                self.assertEqual(len(self.day(activity)[1]), 2)

    def test_the_short_rule_takes_both_parts_together(self):
        first, second = self.parts(kind="connection", lengths=(60, 60))
        run = make_piste("Run", north=1)
        for lines, listed in (((run, first), [True, False]), ((run, first, second), [True, True])):
            with self.subTest(parts=len(lines) - 1):
                items = self.day(self.ride(at(2026, 1, 10), *lines))[1]
                self.assertEqual([item["listed"] for item in items], listed)


class UnlabelledParts(DayRidesTestCase):
    def red4(self):
        """Red 4: 300 m with a name and 150 m without, which touch."""
        main = make_piste("Red 4", "4", length=300, line=((7.0, 46.0), (7.0, 46.003)))
        first = make_piste(length=80, line=((7.0, 46.003), (7.0, 46.004)))
        second = make_piste(length=70, line=((7.0, 46.004), (7.0, 46.005)))
        return main, first, second

    def test_the_ends_alone_show_the_piste_and_count_their_length(self):
        _, first, second = self.red4()
        activity = self.ride(at(2026, 1, 10), first, second)
        (item,) = self.day(activity)[1]
        self.assertEqual((item["name"], item["ref"]), ("Red 4", "4"))
        self.assertEqual(item["piste_ids"], [first.pk, second.pk])
        # Both are too short to count, so nothing is ridden yet
        self.assertEqual(days.piste_progress(self.scope.mine(PisteRide)), {})

    def test_a_counted_end_adds_to_the_share_and_can_be_new(self):
        main = make_piste("Red 4", length=110, line=((7.0, 46.0), (7.0, 46.001)))
        end = make_piste(length=150, line=((7.0, 46.001), (7.0, 46.002)))
        activity = self.ride(at(2026, 1, 10), end)
        (progress,) = days.piste_progress(self.scope.mine(PisteRide)).values()
        self.assertAlmostEqual(progress.share, 150 / 260)
        self.assertEqual(progress.ways, {main.pk, end.pk})
        (item,) = self.day(activity)[1]
        self.assertEqual((item["name"], item["is_new_ever"], item["is_new_season"]), ("Red 4", True, True))

    def test_the_label_is_that_of_the_longest_part_then_of_the_lowest_id(self):
        make_piste("Red 4", "4", length=200, line=((7.0, 46.0), (7.0, 46.001)))
        make_piste(None, "4", length=300, line=((7.0, 46.001), (7.0, 46.002)))
        last = make_piste("Red 4", "4b", length=300, line=((7.0, 46.002), (7.0, 46.003)))
        end = make_piste(length=150, line=((7.0, 46.003), (7.0, 46.004)))
        activity = self.ride(at(2026, 1, 10), end)
        (item,) = self.day(activity)[1]
        self.assertEqual((item["name"], item["ref"]), (None, "4"))
        Piste.objects.filter(pk=last.pk).update(length=301)
        (item,) = self.day(activity)[1]
        self.assertEqual((item["name"], item["ref"]), ("Red 4", "4b"))

    def test_one_more_query_only_for_a_ridden_part_without_a_label(self):
        main, first, _ = self.red4()
        lone = make_piste(length=150, north=1)
        piste_groups.build()  # as a rule it is kept: a walk has a query of its own for pistes mostly without a label
        self.addCleanup(setattr, piste_groups, "_held", None)  # it outlives the rolled back ways
        queries = {}
        for name, line in (("named", main), ("end", first), ("lone", lone)):
            activity = self.ride(at(2026, 1, 10), line)
            bounds = days.season_of(activity)[1]
            days.day_rides(self.scope, self.user, [activity.pk], bounds)  # what is read once
            with CaptureQueriesContext(connection) as found:
                days.day_rides(self.scope, self.user, [activity.pk], bounds)
            queries[name] = len(found)
        self.assertEqual((queries["end"], queries["lone"]), (queries["named"] + 1, queries["named"]))

    def test_a_neighbour_that_only_decides_has_no_line_and_no_share(self):
        red = make_piste("Red", length=300, line=((7.0, 46.0), (7.0, 46.003)))
        between = make_piste(length=150, line=((7.0, 46.003), (7.0, 46.004)))
        # Blue is two ways; the walk sees the one that touches, which alone would be all of it
        near = make_piste("Blue", length=200, line=((7.0, 46.004), (7.0, 46.005)))
        make_piste("Blue", length=500, line=((7.0, 46.006), (7.0, 46.01)))
        self.ride(at(2026, 1, 10), near, red)
        whole = days._whole_pistes([red.pk])
        self.assertEqual(set(whole), {red.pk, between.pk})
        self.assertEqual(set(days.piste_progress(self.scope.mine(PisteRide), whole)), {red.pk})

    def test_a_gone_way_joins_nothing_by_touching(self):
        main, first, _ = self.red4()
        cutoff = at(2025, 6, 1)
        for gone in (main, first):
            with self.subTest(gone=gone.pk):
                Piste.objects.update(verified_on=at(2025, 12, 1))
                Piste.objects.filter(pk=gone.pk).update(verified_on=at(2025, 1, 1))
                found = days._whole_pistes([main.pk, first.pk], cutoff)
                self.assertNotEqual(found[main.pk], found[first.pk])


class OneNumberTwoNames(DayRidesTestCase):
    def test_the_longest_part_ridden_names_the_piste_whatever_the_order(self):
        upper = make_piste("Upper", "5", length=200, line=((7.0, 46.0), (7.0, 46.002)))
        lower = make_piste("Lower", "5", length=300, line=((7.0, 46.002), (7.0, 46.005)))
        for hour, rides in ((9, (upper, lower)), (10, (lower, upper))):
            with self.subTest(hour=hour):
                (item,) = self.day(self.ride(at(2026, 1, 10, hour), *rides))[1]
                self.assertEqual((item["name"], item["ref"]), ("Lower", "5"))
                self.assertEqual(item["piste_ids"], [upper.pk, lower.pk])
        (item,) = self.day(self.ride(at(2026, 1, 11), upper))[1]
        self.assertEqual(item["name"], "Upper")
        # Half of all its parts together
        (progress,) = days.piste_progress(self.scope.mine(PisteRide)).values()
        self.assertEqual(progress.ways, {upper.pk, lower.pk})

    def test_of_two_as_long_the_lowest_way(self):
        first = make_piste("First", "5", line=((7.0, 46.0), (7.0, 46.002)))
        second = make_piste("Second", "5", line=((7.0, 46.002), (7.0, 46.004)))
        (item,) = self.day(self.ride(at(2026, 1, 10), second, first))[1]
        self.assertEqual(item["name"], "First")


class HalfOfThePiste(DayRidesTestCase):
    """A whole piste is ridden once more than half of the length of its counted ways was."""

    def new(self, activity):
        return self.counts(activity)["pistes"]

    def progress(self):
        (found,) = days.piste_progress(self.scope.mine(PisteRide)).values()
        return found

    def test_more_than_half_of_the_length(self):
        for long, short, alone in ((600, 400, (1, 0)), (500, 500, (0, 0))):
            with self.subTest(long=long, short=short):
                ways = [make_piste(f"Run {long}", length=long), make_piste(f"Run {long}", length=short)]
                found = []
                for way in ways:
                    PisteRide.objects.all().delete()
                    found.append(self.new(self.ride(at(2026, 1, 10), way)))
                self.assertEqual(tuple(found), alone)
                PisteRide.objects.all().delete()
                self.assertEqual(self.new(self.ride(at(2026, 1, 10), *ways)), 1)

    def test_halves_on_two_days(self):
        # The way with the higher id is ridden first
        upper, lower = make_piste("Run"), make_piste("Run")
        first, second = self.ride(at(2026, 1, 10), lower), self.ride(at(2026, 1, 11), upper)
        self.assertEqual((self.new(first), self.new(second)), (0, 1))
        self.assertEqual(self.progress().started, first.pk)
        again = self.ride(at(2026, 1, 12), upper, lower)
        self.assertEqual((self.new(second), self.new(again), self.progress().share), (1, 0, 1.0))
        # An older day, imported later: it has the first half, so the piste is ridden a day earlier
        older = self.ride(at(2025, 12, 1), upper)
        self.assertEqual([self.new(x) for x in (older, first, second)], [0, 1, 0])

    def test_halves_in_two_seasons(self):
        upper, lower = make_piste("Run"), make_piste("Run")
        first, second = self.ride(at(2025, 1, 10), upper), self.ride(at(2026, 1, 10), lower)
        self.assertEqual((self.new(first), self.new(second)), (0, 1))
        for activity in (first, second):
            self.assertEqual(self.counts(activity, "is_new_season")["pistes"], 0)

    def test_short_links_do_not_weigh(self):
        long = make_piste("Run", length=1000)
        links = [make_piste("Run", length=90) for _ in range(30)]
        self.assertEqual(self.new(self.ride(at(2026, 1, 10), *links)), 0)
        self.assertEqual(days.piste_progress(self.scope.mine(PisteRide)), {})
        self.assertEqual(self.new(self.ride(at(2026, 1, 11), long)), 1)
        self.assertEqual((self.progress().share, self.progress().ways), (1.0, frozenset({long.pk})))

    def test_ways_that_do_not_count_do_not_weigh(self):
        ridden = make_piste("Run")
        make_piste("Run", length=400)
        for fields in ({"kind": "connection"}, {"grooming": "backcountry"}):
            make_piste("Run", length=5000, **fields)
        self.ride(at(2026, 1, 10), ridden)
        self.assertEqual(self.progress().share, 500 / 900)


class WholePisteJit(TransactionTestCase):
    """Without an outer test transaction, so the setting has to end with the lookup's own."""

    def test_jit_is_off_for_the_lookup_only(self):
        def jit():
            with connection.cursor() as cursor:
                cursor.execute("SHOW jit")
                return cursor.fetchone()[0]

        piste = make_piste("Run")
        during = []

        def watch(execute, sql, params, many, context):
            if sql == PARTS_SQL:
                during.append(jit())
            return execute(sql, params, many, context)

        before = jit()
        with connection.execute_wrapper(watch):
            days._whole_pistes([piste.pk])

        self.assertEqual((before, during, jit()), ("on", ["off"], "on"))


class Recorded(DayRidesTestCase):
    def unrecorded(self, lift, track):
        activity = make_activity(self.user, geom=LineString(track, srid=4326))
        last = len(track) - 1
        laps = [{"id": 1, "start_index_stream": last, "end_index_stream": last}]
        return days.unrecorded_lifts(activity, laps, {1: [lift.pk]})

    def test_a_point_near_a_quarter_mark_is_enough(self):
        lift = make_lift()
        self.assertEqual(self.unrecorded(lift, [(7.0, 46.0), (7.0005, 46.0025)]), set())

    def test_points_only_at_the_stations_are_not(self):
        lift = make_lift()
        self.assertEqual(self.unrecorded(lift, [(7.0, 46.0), (7.0, 46.01)]), {(1, lift.pk)})

    def test_no_track_between_the_runs_counts_as_recorded(self):
        lift = make_lift()
        activity = make_activity(self.user, geom=LineString((8.0, 47.0), (8.0, 47.1), (8.0, 47.2), srid=4326))
        # The next start lies before the previous end, or past the track
        for previous_end, start in ((2, 0), (0, 7)):
            laps = [
                {"id": 1, "start_index_stream": 0, "end_index_stream": previous_end},
                {"id": 2, "start_index_stream": start, "end_index_stream": 8},
            ]
            self.assertEqual(days.unrecorded_lifts(activity, laps, {2: [lift.pk]}), set())

    def test_a_day_without_a_track(self):
        activity = make_activity(self.user)
        self.assertEqual(days.unrecorded_lifts(activity, [], {}), set())


class Track(TestCase):
    def test_cut_at_gaps_and_simplified(self):
        points = [(7.0, 46.0), (7.0, 46.001), (7.0, 46.002), (7.1, 46.0), (7.1, 46.001), (7.2, 46.0)]
        activity = make_activity(User.objects.create_user("u"), geom=LineString(points, srid=4326))
        self.assertEqual(days.track_parts(activity), [[[7.0, 46.0], [7.0, 46.002]], [[7.1, 46.0], [7.1, 46.001]]])

    def test_no_track(self):
        self.assertEqual(days.track_parts(make_activity(User.objects.create_user("u"))), [])
