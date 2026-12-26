"""The most ridden lifts and pistes over HTTP, on invented areas."""

import random
from datetime import timedelta
from itertools import count
from unittest.mock import patch

from django.contrib.gis.geos import LineString, MultiPolygon, Polygon
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from activities.models import Lap, LiftRide, PisteRide
from osm import history, piste_groups, topology
from osm.models import Aerialway, Piste, SkiArea, Way

from .support import make_lap
from .test_areas import (
    AreasTestCase,
    _corner,
    at,
    make_covered_area,
    make_lift,
    piste_groups_queued,
    ride,
)
from .test_gone import import_without

URL = "/api/v1/areas/most-ridden"
_ids = count(8_700_000_001)


class MostRiddenTestCase(AreasTestCase):
    def setUp(self):
        super().setUp()
        piste_groups_queued()
        self.area = make_covered_area()
        self.days = 0

    def most(self, **params):
        return self.get(URL, **params)

    def lifts(self, **params):
        return self.most(**params)["lifts"]["items"]

    def pistes(self, **params):
        return self.most(**params)["pistes"]["items"]

    def metres(self, **params):
        return [(row["id"], row["metres"], row["count"]) for row in self.pistes(**params)]

    def figures(self, rows):
        return [(row["id"], row["count"], row["days"]) for row in rows]

    def lift(self, area=None, name="Lift", **fields):
        lift = make_lift(area or self.area, **fields)
        Aerialway.objects.filter(pk=lift.pk).update(name=name)
        return lift

    def piste(self, name="Run", area=None, lane=None, length=500, **fields):
        """A way of its own, 0.0005 degrees (some 50 m) long, at ``lane`` from the area's corner; ``length`` for
        figures.
        """
        area = area or self.area
        x, y = _corner(area)
        self.days += 1
        lane = self.days if lane is None else lane
        x, y = x + 0.01 + lane * 0.002, y + 0.05
        way = Way.objects.create(osm_id=next(_ids))
        geom = LineString((x, y), (x, y + 0.0005), srid=4326)
        piste = Piste.objects.create(way=way, geom=geom, name=name, **{"piste_type": "downhill", **fields})
        Piste.objects.filter(pk=piste.pk).update(length=length)
        return piste

    def day(self, start, *runs, user=None, area=None):
        """One day with a lap for each of the ``runs``, a list of the lines of each."""
        user = user or self.user
        activity = ride(user, area or self.area, runs[0], start)
        for index, lines in enumerate(runs[1:], 2):
            lap = make_lap(activity, index)
            for line in lines:
                model, field = (LiftRide, "aerialway") if isinstance(line, Aerialway) else (PisteRide, "piste")
                model.objects.create(lap=lap, timestamp=start, **{field: line})
        return activity


class Counting(MostRiddenTestCase):
    def test_a_run_counts_once_over_all_its_ways_and_rows(self):
        ways = [self.piste("Long", lane=0) for _ in range(3)]
        self.day(at(2026, 1, 3), [*ways, ways[0]])
        (row,) = self.pistes()
        self.assertEqual((row["count"], row["days"], row["id"]), (1, 1, ways[0].pk))
        self.day(at(2026, 1, 4), [ways[1]], [ways[2], ways[2]])
        self.assertEqual(self.figures(self.pistes()), [(ways[0].pk, 3, 2)])

    def test_lifts_have_the_figures_of_their_own_page(self):
        lift = self.lift()
        self.day(at(2026, 1, 3), [lift], [lift, lift])
        self.day(at(2026, 1, 3, 15), [lift])  # a second recording on that date
        self.day(at(2025, 1, 3), [lift])
        (row,) = self.lifts()
        (line,) = self.ridden(self.area)["lifts"]
        self.assertEqual(
            (row["count"], row["days"]), (line["rides"], self.get("/api/v1/days", lift_id=lift.pk)["count"])
        )
        self.assertEqual((row["count"], row["days"]), (5, 3))
        self.assertEqual((row["name"], row["type"], row["gone"]), ("Lift", "chair_lift", False))
        self.assertEqual(row["area"], {"id": self.area.pk, "name": "Alp"})

    def test_a_piste_has_the_days_of_its_own_page(self):
        first, second = self.piste("Long", lane=0), self.piste("Long", lane=0)
        self.day(at(2026, 1, 3), [first])
        self.day(at(2026, 1, 4), [second])
        (row,) = self.pistes()
        self.assertEqual(row["days"], self.get("/api/v1/days", piste_id=row["id"])["count"])

    def test_a_long_piste_ridden_rarely_comes_before_a_short_one_ridden_often(self):
        short, long = self.piste("Short", length=130), self.piste("Long", length=3000)
        self.day(at(2026, 1, 3), *[[short]] * 60)
        self.day(at(2026, 1, 4), *[[long]] * 5)
        self.assertEqual(self.metres(), [(long.pk, 15000, 5), (short.pk, 7800, 60)])

    def test_metres_are_those_of_the_different_ridden_ways_of_a_run(self):
        first, second, third = (self.piste("Long", lane=0, length=length) for length in (300, 500, 2000))
        activity = self.day(at(2026, 1, 3), [first, second, first])
        self.assertEqual(self.metres()[0][1:], (800, 1))
        # Also a second row of a way in the same lap, at another time
        PisteRide.objects.create(lap=Lap.objects.get(activity=activity), piste=second, timestamp=at(2026, 1, 3, 13))
        self.assertEqual(self.metres()[0][1:], (800, 1))
        self.day(at(2026, 1, 4), [third], [first])
        self.assertEqual(self.metres()[0][1:], (3100, 3))

    def test_ways_that_do_not_count_add_no_metres(self):
        way = self.piste("Long", lane=0, length=700)
        others = [
            self.piste("Long", lane=0, length=100),
            self.piste("Long", lane=0, piste_type="connection"),
            self.piste("Long", lane=0, piste_difficulty="freeride"),
            self.piste("Long", lane=0, piste_grooming="backcountry"),
        ]
        self.day(at(2026, 1, 3), [way, *others])
        self.assertEqual(self.metres()[0][1:], (700, 1))

    def test_metres_are_whole_and_equal_ones_go_by_runs(self):
        once = self.piste("Once", length=1000.3)
        twice = self.piste("Twice", length=499.9)
        self.day(at(2026, 1, 3), [once])
        self.day(at(2026, 1, 4), [twice], [twice])
        self.assertEqual(self.metres(), [(twice.pk, 1000, 2), (once.pk, 1000, 1)])

    def test_order_by_metres_runs_days_and_id_and_an_eleventh_is_left_out(self):
        pistes = [self.piste(f"Run {n}", length=600) for n in range(11)]
        longer = self.piste("Longer", length=1800)  # as far in one run as three of the others
        self.day(at(2026, 1, 1), *[[pistes[-1]]] * 3)
        self.day(at(2026, 1, 2), [pistes[-2]], [pistes[-2]])
        self.day(at(2026, 1, 3), [pistes[-2]])
        self.day(at(2026, 1, 4), *[[one] for one in pistes[:-2]], [longer])
        expected = [pistes[-2], pistes[-1], longer, *pistes[:7]]
        self.assertEqual([row["id"] for row in self.pistes()], [one.pk for one in expected])
        self.assertEqual([row["metres"] for row in self.pistes()], [1800] * 3 + [600] * 7)

    def test_order_by_count_days_and_id_and_an_eleventh_is_left_out(self):
        lifts = [self.lift() for _ in range(11)]
        pistes = [self.piste(f"Run {n}") for n in range(11)]
        # Three rides: the last on one day, the one before it on two
        for line in (lifts, pistes):
            self.day(at(2026, 1, 1), *[[line[-1]]] * 3)
            self.day(at(2026, 1, 2), [line[-2]], [line[-2]])
            self.day(at(2026, 1, 3), [line[-2]])
            self.day(at(2026, 1, 4), *[[one] for one in line[:-2]])
        for rows, line in ((self.lifts(), lifts), (self.pistes(), pistes)):
            expected = [line[-2].pk, line[-1].pk, *[one.pk for one in line[:8]]]
            self.assertEqual([row["id"] for row in rows], expected)
            self.assertEqual([row["count"] for row in rows], [3, 3] + [1] * 8)
        LiftRide.objects.filter(aerialway=lifts[8]).delete()
        self.assertEqual(len(self.lifts()), 10)

    def test_nothing_ridden(self):
        self.lift(), self.piste()
        nothing = {"items": [], "unnamed": False}
        self.assertEqual(self.most(), {"lifts": nothing, "pistes": nothing})
        self.day(at(2025, 1, 3), [self.lift()])
        self.assertEqual(self.most(season="2025-2026"), {"lifts": nothing, "pistes": nothing})

    def test_connections_alone_and_short_or_freeride_ways_are_no_runs(self):
        ways = [
            self.piste("Link", piste_type="connection"),
            self.piste("Powder", piste_difficulty="freeride"),
            self.piste("Back", piste_grooming="backcountry"),
        ]
        short = self.piste("Short")
        Piste.objects.filter(pk=short.pk).update(length=100)
        self.day(at(2026, 1, 3), [*ways, short])
        self.assertEqual(self.pistes(), [])


class Labels(MostRiddenTestCase):
    def test_lines_without_a_name_are_left_out_and_said_so(self):
        unnamed_lift = self.lift(name="Unnamed aerialway 5")
        unnamed = self.piste(None)
        numbered = self.piste(None, ref="7a")
        self.day(at(2026, 1, 3), [unnamed_lift, unnamed], [unnamed_lift, unnamed], [numbered])
        # One without a name that is further than the numbered one, in fewer runs
        self.day(at(2026, 1, 4), [self.piste(None, length=900)])
        found = self.most()
        self.assertEqual(found["lifts"], {"items": [], "unnamed": True})
        self.assertTrue(found["pistes"]["unnamed"])
        self.assertEqual([(row["name"], row["ref"]) for row in found["pistes"]["items"]], [(None, "7a")])

    def test_one_that_would_not_have_been_among_the_ten_is_not_mentioned(self):
        pistes = [self.piste(f"Run {n}") for n in range(10)]
        self.day(at(2026, 1, 1), pistes, pistes)
        self.day(at(2026, 1, 2), [self.piste(None)])
        self.assertFalse(self.most()["pistes"]["unnamed"])

    def test_left_out_types_are_left_out(self):
        lift, carpet = self.lift(), self.lift(kind="magic_carpet", name="Carpet")
        self.day(at(2026, 1, 3), [lift], [carpet], [carpet])
        self.exclude("magic_carpet")
        found = self.most()["lifts"]
        self.assertEqual(([row["id"] for row in found["items"]], found["unnamed"]), ([lift.pk], False))
        self.exclude()
        self.assertEqual([row["id"] for row in self.lifts()], [carpet.pk, lift.pk])

    def test_name_and_grade_of_the_whole_piste(self):
        named = self.piste("Long", lane=0, piste_difficulty="easy", ref="3")
        bare = self.piste("Long", lane=0, piste_difficulty="easy")
        self.day(at(2026, 1, 3), [bare])
        (row,) = self.pistes()
        self.assertEqual((row["id"], row["name"], row["ref"], row["difficulty"]), (named.pk, "Long", "3", "easy"))
        x, y = _corner(self.area)
        self.assertAlmostEqual(row["lon"], round(x + 0.01, 1))
        self.assertAlmostEqual(row["lat"], round(y + 0.05, 1))


class Areas(MostRiddenTestCase):
    def beside(self):
        """An area with a common edge to the east."""
        x1, y1, x2, y2 = self.area.geom.extent
        geom = MultiPolygon(Polygon.from_bbox((x2, y1, x2 + 0.1, y2)), srid=4326)
        return SkiArea.objects.create(osm_id=next(_ids), name="Beside", geom=geom)

    def across(self, beside):
        """One piste with a way on each side of the common edge."""
        west, east = self.piste("Over"), self.piste("Over", beside)
        x, y = self.area.geom.extent[2], _corner(self.area)[1] + 0.05
        for way, start, end in ((west, x - 0.01, x - 0.001), (east, x + 0.001, x + 0.01)):
            Piste.objects.filter(pk=way.pk).update(geom=LineString((start, y), (end, y), srid=4326))
        topology.bump_map()
        return west, east

    def test_a_piste_in_two_areas_is_one_row_of_the_area_with_most_days(self):
        beside = self.beside()
        west, east = self.across(beside)
        self.day(at(2026, 1, 3), [west, east])
        (row,) = self.pistes()
        # Both have no day of their own yet but the one: the day is assigned to the first
        self.assertEqual((row["count"], row["area"]["name"], row["id"]), (1, "Alp", west.pk))
        self.day(at(2026, 1, 4), [west], area=beside)
        self.day(at(2026, 1, 5), [east], area=beside)
        (row,) = self.pistes()
        self.assertEqual((row["count"], row["area"]["name"], row["id"]), (3, "Beside", east.pk))
        # The link opens its page
        self.assertEqual([line["id"] for line in self.ridden(beside)["pistes"]], [row["id"]])
        document = self.get(f"/api/v1/areas/{beside.pk}/map")
        self.assertIn(row["id"], [way["id"] for way in document["pistes"]["features"]])

    def test_an_area_where_no_way_of_the_piste_counts_is_not_chosen(self):
        beside = self.beside()
        west, east = self.across(beside)
        Piste.objects.filter(pk=west.pk).update(length=700)
        Piste.objects.filter(pk=east.pk).update(length=80)
        topology.bump_map()
        self.day(at(2026, 1, 3), [west], area=beside)
        (row,) = self.pistes()
        self.assertEqual((row["area"]["name"], row["id"]), ("Alp", west.pk))
        self.assertEqual([line["id"] for line in self.ridden(self.area)["pistes"]], [row["id"]])

    def test_name_and_number_are_those_of_the_ways_in_the_area(self):
        beside = self.beside()
        west, east = self.across(beside)
        Piste.objects.filter(pk=east.pk).update(ref="7", length=900)
        topology.bump_map()
        self.day(at(2026, 1, 3), [west])
        (row,) = self.pistes()
        self.assertEqual((row["area"]["name"], row["name"], row["ref"]), ("Alp", "Over", None))
        self.day(at(2026, 1, 4), [east], area=beside)
        self.day(at(2026, 1, 5), [east], area=beside)
        (row,) = self.pistes()
        self.assertEqual((row["area"]["name"], row["name"], row["ref"]), ("Beside", "Over", "7"))

    def test_equal_days_take_the_lowest_id(self):
        beside = self.beside()
        west, east = self.across(beside)
        self.day(at(2026, 1, 3), [east], area=beside)
        self.day(at(2026, 1, 4), [west])
        self.assertEqual(self.pistes()[0]["area"]["id"], min(self.area.pk, beside.pk))

    def test_a_line_outside_every_covered_area_has_none(self):
        lift, piste = self.lift(), self.piste()
        self.day(at(2026, 1, 3), [lift, piste])
        SkiArea.objects.filter(pk=self.area.pk).update(name="")
        self.assertEqual([self.lifts()[0]["area"], self.pistes()[0]["area"]], [None, None])
        self.assertFalse(self.lifts()[0]["gone"])


class Gone(MostRiddenTestCase):
    def setUp(self):
        super().setUp()
        self.kept_lift = self.lift()  # the cutoff is read from the lifts

    def test_a_gone_lift_stays_with_the_area_of_most_of_its_days(self):
        old = self.lift(name="Old")
        elsewhere = make_covered_area("Elsewhere")
        self.day(at(2026, 1, 3), [old])
        self.day(at(2026, 1, 4), [old], area=elsewhere)
        self.day(at(2026, 1, 5), [old], area=elsewhere)
        import_without(old)
        (row,) = self.lifts()
        self.assertEqual((row["name"], row["gone"], row["count"], row["area"]["name"]), ("Old", True, 3, "Elsewhere"))

    def test_a_piste_with_a_gone_and_a_living_part(self):
        living, gone = self.piste("Long", lane=0), self.piste("Long", lane=0)
        self.day(at(2026, 1, 3), [gone], [gone])
        self.day(at(2026, 1, 4), [living])
        import_without(gone)
        (row,) = self.pistes()
        self.assertEqual((row["id"], row["gone"], row["count"], row["days"]), (living.pk, False, 3, 2))
        self.assertEqual(row["metres"], 1500)
        self.assertEqual(row["area"]["id"], self.area.pk)

    def test_a_piste_wholly_gone(self):
        first, second = self.piste("Old", lane=0), self.piste("Old", lane=0)
        self.day(at(2026, 1, 3), [first, second])
        import_without(first, second)
        (row,) = self.pistes()
        self.assertEqual((row["id"], row["name"], row["gone"], row["count"]), (first.pk, "Old", True, 1))
        self.assertEqual(row["metres"], 1000)  # the stored lengths
        self.assertEqual(row["area"]["id"], self.area.pk)


class Periods(MostRiddenTestCase):
    def test_a_season_and_another_users_rides(self):
        lift, piste = self.lift(), self.piste()
        self.day(at(2025, 1, 3), [lift, piste])
        self.day(at(2026, 1, 3), [lift, piste], [lift])
        self.day(at(2026, 1, 4), [lift, piste], [lift, piste], user=self.other)
        self.assertEqual(self.figures(self.lifts()), [(lift.pk, 3, 2)])
        self.assertEqual(self.figures(self.pistes()), [(piste.pk, 2, 2)])
        self.assertEqual(self.figures(self.lifts(season="2025-2026")), [(lift.pk, 2, 1)])
        self.assertEqual(self.figures(self.pistes(season="2025-2026")), [(piste.pk, 1, 1)])
        self.assertEqual(self.metres(), [(piste.pk, 1000, 2)])
        self.assertEqual(self.metres(season="2025-2026"), [(piste.pk, 500, 1)])
        self.get(URL, 404, season="x")

    @override_settings(PREMIUM_ENABLED=True)
    def test_plan_limit(self):
        for season in ("", "2024-2025"):
            self.assertEqual(self.get(URL, 403, season=season)["error"]["code"], "plan_limit")


class Queries(MostRiddenTestCase):
    def queries(self):
        with CaptureQueriesContext(connection) as captured:
            self.most()
        return len(captured)

    def test_independent_of_the_number_of_areas_lines_and_days(self):
        def more():
            area = make_covered_area()
            gone_lift, gone_piste = self.lift(area, name="Gone"), self.piste(f"Gone {area.pk}", area)
            gone.extend([gone_lift, gone_piste])
            lines = [self.lift(area), self.piste(f"Run {area.pk}", area), gone_lift, gone_piste]
            self.day(at(2026, 1, 3), lines, lines, area=area)

        gone = []
        more()
        import_without(*gone)
        history.cutoff()
        one = self.queries()
        for _ in range(12):
            more()
        import_without(*gone)
        history.cutoff()
        self.assertEqual(self.queries(), one)
        self.assertLessEqual(one, 25)


class Random(MostRiddenTestCase):
    """Against a count of its own: random days of two users over pistes of several ways."""

    def test_random_rides(self):
        rng = random.Random(522)
        lifts = [self.lift(name=None if n % 7 == 0 else f"Lift {n}") for n in range(16)]
        pistes, piste_of, lengths = [], {}, {}
        for lane in range(16):
            ways = []
            for _ in range(1 + lane % 3):
                length = rng.choice((130, 400, 900, 2500))
                ways.append(self.piste(None if lane % 7 == 0 else f"Run {lane}", lane=lane * 2, length=length))
                lengths[ways[-1].pk] = length
            pistes += ways
            piste_of.update({way.pk: ways[0].pk for way in ways})
        topology.bump_map()
        lift_names = dict(Aerialway.objects.values_list("pk", "name"))
        names = dict(Piste.objects.values_list("pk", "name"))
        rides = []  # (user, season, day, lap, line)
        for number in range(60):
            user = rng.choice((self.user, self.user, self.other))
            year = rng.choice((2025, 2026))
            laps = [
                rng.choices(lifts, k=rng.randint(0, 2)) + rng.choices(pistes, k=rng.randint(1, 4)) for _ in range(3)
            ]
            start = at(year, 1, 1) + timedelta(days=number % 25, hours=number % 5)
            self.day(start, *laps, user=user)
            rides += [(user, year, number, lap, line) for lap, lines in enumerate(laps) for line in lines]

        def expected(season, is_lift, label, group):
            found = {}
            for user, year, day, lap, line in rides:
                if user == self.user and isinstance(line, Aerialway) == is_lift and season in (None, year):
                    runs, on, ways = found.setdefault(group(line), ([], set(), set()))
                    runs.append((day, lap))
                    on.add(day)
                    ways.add((day, lap, line.pk))
            top, unnamed = [], False
            counted = {key: len(runs) if is_lift else len(set(runs)) for key, (runs, _, _) in found.items()}
            metres = {
                key: 0 if is_lift else sum(lengths[way] for _, _, way in ways) for key, (_, _, ways) in found.items()
            }
            for key in sorted(found, key=lambda key: (-metres[key], -counted[key], -len(found[key][1]), key)):
                if len(top) < 10:
                    if label(key):
                        top.append((key, metres[key], counted[key], len(found[key][1])))
                    else:
                        unnamed = True
            return top, unnamed

        for params, season in (({}, None), ({"season": "2025-2026"}, 2026), ({"season": "2024-2025"}, 2025)):
            for kept in (False, True):
                with self.subTest(season=season, kept=kept), patch.object(piste_groups, "_queue"):
                    piste_groups._held = None
                    if kept:
                        piste_groups.build()
                    found = self.most(**params)
                    for kind, is_lift, label, group in (
                        ("lifts", True, lift_names.get, lambda line: line.pk),
                        ("pistes", False, names.get, lambda line: piste_of[line.pk]),
                    ):
                        top, unnamed = expected(season, is_lift, label, group)
                        rows = [
                            (piste_of.get(r["id"], r["id"]) if not is_lift else r["id"]) for r in found[kind]["items"]
                        ]
                        figures = [(row.get("metres", 0), row["count"], row["days"]) for row in found[kind]["items"]]
                        self.assertEqual(rows, [key for key, *_ in top])
                        self.assertEqual(figures, [tuple(figures_) for _, *figures_ in top])
                        self.assertEqual(found[kind]["unnamed"], unnamed)
