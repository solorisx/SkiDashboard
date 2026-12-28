"""GET /recap: one season or all of them, what was new and where, and the best days."""

import random
from datetime import date, timedelta
from unittest import mock

from django.contrib.gis.geos import LineString
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.premium import grant_premium
from activities.models import Activity
from cost.models import SeasonPass, TicketPrice
from osm import piste_groups, topology
from osm.models import Piste, Way

from .test_areas import make_covered_area, make_lift, make_pass, make_piste, ride
from .test_season import SeasonTestCase, on

SEASON = "2025-2026"


def area_page(area, days, new=(0, 0), first_time=False, page=True):
    return {
        "id": area.pk,
        "name": area.name,
        "page": page,
        "days": days,
        "new": {"lifts": new[0], "pistes": new[1]},
        "first_time": first_time,
    }


class RecapTestCase(SeasonTestCase):
    def recap(self, season=SEASON, status=200):
        response = self.client.get("/api/v1/recap", {"season": season} if season is not None else {})
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def piste(self, area):
        """A piste with a name of its own, so that two that touch stay two."""
        piste = make_piste(area)
        Piste.objects.filter(pk=piste.pk).update(name=f"Piste {piste.pk}")
        return piste

    def skied(self, area, lines, *when, processed=True, **fields):
        start = on(*when)
        return ride(self.user, area, lines, start, processed_on=start if processed else None, **fields)

    def best(self, season=SEASON):
        """{kind: (value, date, day)}"""
        return {row["kind"]: (row["value"], row["date"], row["day_id"]) for row in self.recap(season)["best"]}


class Recap(RecapTestCase):
    def test_days_areas_new_and_figures(self):
        zeta, alp, hidden = make_covered_area("Zeta"), make_covered_area("Alp"), make_covered_area("Unnamed hill")
        old, fresh, piste = make_lift(zeta), make_lift(zeta), self.piste(zeta)
        other = make_lift(alp)
        self.skied(zeta, [old], 2025, 1, 5)  # the season before
        self.skied(zeta, [old, fresh, piste], 2025, 12, 20, total_descent=1000)
        self.skied(zeta, [fresh], 2025, 12, 20, 14, total_descent=500)  # a second recording: one ski day
        self.skied(alp, [other], 2025, 12, 20, 16)  # a second area on the date: a day in each
        self.skied(zeta, [], 2025, 12, 22, total_descent=None)
        self.skied(alp, [other], 2026, 1, 3)
        self.skied(hidden, [], 2026, 1, 4)  # an area the app doesn't cover
        self.day(2026, 1, 6, descent=200)  # no area
        self.day(2026, 1, 3, 15, descent=0)  # no area, on a date that has one

        data = self.recap()

        self.assertEqual(
            data,
            {
                "season": SEASON,
                "first": "2025-12-20",
                "last": "2026-01-06",
                "days": 5,
                "new": {"lifts": 2, "pistes": 1},
                "areas": [
                    area_page(alp, 2, (1, 0), first_time=True),
                    area_page(zeta, 2, (1, 1)),
                    area_page(hidden, 1, first_time=True, page=False),
                ],
                "days_without_area": 1,
                "lift_rides": 5,
                "descent": 1700.0,
                "distance": 600.0,  # a run of 100 m in each recording with an area
                "best": data["best"],  # in Best, below
                "seasons": None,
                "dates": data["dates"],  # in Dates, below
            },
        )

    def test_the_most_days_first_then_the_name(self):
        bravo, alpha, most = make_covered_area("bravo"), make_covered_area("Alpha"), make_covered_area("Zulu")
        for area, day in ((bravo, 1), (alpha, 2), (most, 3), (most, 4)):
            self.skied(area, [], 2025, 12, day)
        self.assertEqual([area["name"] for area in self.recap()["areas"]], ["Zulu", "Alpha", "bravo"])

    def test_new_is_new_ever_so_an_older_import_changes_it(self):
        area = make_covered_area()
        lift = make_lift(area)
        self.skied(area, [lift], 2025, 12, 1)
        self.assertEqual(self.recap()["new"], {"lifts": 1, "pistes": 0})
        self.skied(area, [lift], 2024, 12, 1)
        data = self.recap()
        self.assertEqual((data["new"]["lifts"], data["areas"][0]["first_time"]), (0, False))

    def test_the_figures_of_this_season_equal_the_season_card(self):
        area = make_covered_area()
        lift, piste = make_lift(area), self.piste(area)
        self.skied(area, [lift, piste], 2026, 12, 1)
        self.skied(area, [lift], 2026, 12, 1, 14)
        self.day(2026, 12, 3, descent=2000)

        card, data = self.season()["now"], self.recap("2026-2027")

        self.assertEqual((data["days"], data["new"], data["descent"]), (card["days"], card["new"], card["descent"]))
        self.assertEqual((data["days"], data["new"]), (2, {"lifts": 1, "pistes": 1}))

    def test_a_day_at_the_edge_of_a_season_is_where_the_seasons_have_it(self):
        # The season starts on 1 July in Zurich: 30 June 22:00 UTC
        self.day(2025, 6, 30, 21, 59, timezone="UTC")
        self.day(2025, 6, 30, 22, 0, timezone="UTC")
        seasons = self.client.get("/api/v1/seasons").json()["seasons"]
        self.assertEqual(seasons, ["2025-2026", "2024-2025"])
        self.assertEqual([self.recap(season)["days"] for season in seasons], [1, 1])

    def test_the_date_is_where_the_day_was(self):
        # 23:30 UTC on the 10th is the 11th in Zurich
        self.day(2026, 1, 10, 23, 30)
        self.day(2026, 1, 11, 9)
        data = self.recap()
        self.assertEqual((data["days"], data["first"], data["last"]), (1, "2026-01-11", "2026-01-11"))

    def test_a_season_without_a_day(self):
        self.day(2024, 12, 1)
        data = self.recap()
        self.assertEqual((data["days"], data["first"], data["last"], data["areas"]), (0, None, None, []))
        self.assertEqual((data["new"], data["lift_rides"]), ({"lifts": 0, "pistes": 0}, 0))
        self.assertEqual((data["descent"], data["distance"]), (0.0, 0.0))

    def test_a_malformed_season(self):
        for season in ("this", "2025", "2025-2027", "0000-0001", "2025-2026\n"):
            with self.subTest(season=season):
                self.recap(season, status=404)

    def test_the_current_season_only_in_a_limited_plan_and_no_all_time(self):
        self.day(2025, 12, 1)
        self.day(2026, 12, 1)
        with self.settings(PREMIUM_ENABLED=True):
            self.assertEqual(self.recap("2026-2027")["days"], 1)
            self.assertEqual(self.recap(status=403)["error"]["code"], "plan_limit")
            for all_time in (None, ""):
                self.assertEqual(self.recap(all_time, status=403)["error"]["code"], "plan_limit")
            grant_premium(self.user, 30)
            self.assertEqual(self.recap()["days"], 1)
            self.assertEqual(self.recap(None)["days"], 2)

    def test_signed_in_only(self):
        self.client.logout()
        self.recap(status=401)

    def test_another_users_days_never_count(self):
        area = make_covered_area()
        lift, piste = make_lift(area), self.piste(area)
        ride(self.other, area, [lift, piste], on(2024, 12, 1))
        ride(self.other, area, [lift, piste], on(2025, 12, 1))
        self.assertEqual(self.recap()["days"], 0)
        all_time = self.recap(None)
        self.assertEqual(
            (all_time["days"], all_time["seasons"], all_time["best"], all_time["areas"], all_time["lift_rides"]),
            (0, [], [], [], 0),
        )

        self.skied(area, [lift, piste], 2025, 12, 2)

        data = self.recap()
        # Their earlier rides take nothing from what is new for me
        self.assertEqual(data["areas"], [area_page(area, 1, (1, 1), first_time=True)])
        self.assertEqual((data["days"], data["lift_rides"], data["distance"]), (1, 1, 100.0))

    def test_as_many_queries_for_120_days_as_for_one(self):
        area = make_covered_area()
        lines = [make_lift(area), self.piste(area)]

        def queries(season):
            self.recap(season)  # the first request after a write also fills the database cache
            with CaptureQueriesContext(connection) as context:
                days = self.recap(season)["days"]
            return days, len(context.captured_queries)

        self.skied(area, lines, 2025, 9, 1)
        one = {season: queries(season) for season in (SEASON, None)}
        for number in range(1, 120):
            when = date(2025, 9, 1) + timedelta(days=number)
            self.skied(area, lines, when.year, when.month, when.day)
        for season, (days, count) in one.items():
            with self.subTest(season=season):
                self.assertEqual((days, queries(season)), (1, (120, count)))


class Best(RecapTestCase):
    def test_a_ski_day_is_all_recordings_of_its_date(self):
        area = make_covered_area("Alp")
        lift, piste, other = make_lift(area), self.piste(area), self.piste(area)
        self.skied(area, [], 2025, 12, 1)
        first = self.skied(area, [lift] * 10 + [piste], 2025, 12, 20, total_descent=700)
        second = self.skied(area, [lift] * 14 + [piste, other], 2025, 12, 20, 14, total_descent=600)

        data = self.recap()

        self.assertEqual(data["days"], 2)
        self.assertEqual(
            {row["kind"]: (row["value"], row["day_id"]) for row in data["best"]},
            {
                "lift_rides": (24, second.pk),
                "pistes": (2, second.pk),  # the piste of both once
                "new": (3, first.pk),  # it has two of the three first rides
                "descent": (1300, first.pk),
            },
        )
        self.assertEqual({(row["date"], row["area"]) for row in data["best"]}, {("2025-12-20", "Alp")})

    def test_the_ways_of_one_piste_are_one(self):
        area = make_covered_area()
        upper, lower, other = make_piste(area), make_piste(area), self.piste(area)
        Piste.objects.filter(pk__in=[upper.pk, lower.pk]).update(name="Long way down")
        self.skied(area, [upper], 2025, 12, 1)
        both = self.skied(area, [upper, lower, other], 2025, 12, 2)
        self.skied(area, [lower], 2025, 12, 2, 14)
        self.assertEqual(self.best()["pistes"], (2, "2025-12-02", both.pk))

    def test_a_recording_past_midnight_utc_counts_on_its_local_date(self):
        area = make_covered_area()
        lift = make_lift(area)
        self.skied(area, [], 2026, 1, 3)
        self.skied(area, [lift], 2026, 1, 10, 23, 30)  # the 11th in Zurich
        self.skied(area, [lift, lift], 2026, 1, 11, 9)
        self.assertEqual(self.best()["lift_rides"][:2], (3, "2026-01-11"))

    def test_a_tie_goes_to_the_earlier_date_and_recording(self):
        area = make_covered_area()
        lift = make_lift(area)
        later = self.skied(area, [lift, lift], 2025, 12, 5, total_descent=500.2)
        second = self.skied(area, [lift], 2025, 12, 1, 14, total_descent=250)
        first = self.skied(area, [lift], 2025, 12, 1, total_descent=250)
        best = self.best()
        self.assertEqual(best["lift_rides"], (2, "2025-12-01", first.pk))
        self.assertEqual(best["descent"], (500, "2025-12-01", first.pk))  # equal as they are shown
        self.assertNotIn(later.pk, {day for *_, day in best.values()})
        self.assertNotIn(second.pk, {day for *_, day in best.values()})

    def test_none_with_fewer_than_two_ski_days(self):
        area = make_covered_area()
        lift = make_lift(area)
        self.skied(area, [lift], 2025, 12, 1)
        self.skied(area, [lift], 2025, 12, 1, 14)
        self.assertEqual(self.recap()["best"], [])

    def test_a_figure_of_0_is_no_record(self):
        area = make_covered_area()
        self.skied(area, [], 2025, 12, 1, total_descent=None)
        self.skied(area, [], 2025, 12, 2, total_descent=0.2)
        self.assertEqual(self.recap()["best"], [])
        self.skied(area, [], 2025, 12, 3, total_descent=20)
        self.assertEqual(list(self.best()), ["descent"])

    def test_a_day_being_analysed_is_a_day_but_no_record(self):
        area = make_covered_area()
        lift = make_lift(area)
        self.skied(area, [lift] * 9, 2025, 12, 1, processed=False, total_descent=9000)
        self.assertEqual(self.recap()["best"], [])
        done = self.skied(area, [lift], 2025, 12, 2, total_descent=100)
        data = self.recap()
        self.assertEqual((data["days"], data["lift_rides"]), (2, 10))
        self.assertEqual(self.best()["lift_rides"], (1, "2025-12-02", done.pk))
        self.assertEqual(self.best()["descent"], (100, "2025-12-02", done.pk))
        # Its first ride of the lift is not passed on to a later day
        self.assertNotIn("new", self.best())

    def test_no_area(self):
        self.day(2025, 12, 1, processed_on=on(2025, 12, 1))
        self.day(2025, 12, 2, processed_on=on(2025, 12, 2), descent=2000)
        self.assertEqual([(row["kind"], row["area"]) for row in self.recap()["best"]], [("descent", None)])

    def test_every_record_is_the_largest_of_the_day_pages_figures_summed_by_date(self):
        area = make_covered_area()
        lifts = [make_lift(area) for _ in range(4)]
        pistes = [self.piste(area) for _ in range(4)]
        short = self.piste(area)
        Piste.objects.filter(pk=short.pk).update(length=50)  # doesn't count
        unnamed = make_piste(area)  # counts, and is new on its first day
        self.skied(area, [lifts[0]], 2024, 12, 1)
        days = [
            self.skied(area, [lifts[0]] * 3 + [pistes[0], short], 2025, 12, 1, total_descent=900),
            self.skied(area, [lifts[1], pistes[0], pistes[1]], 2025, 12, 1, 14, total_descent=800),
            self.skied(area, [lifts[2], lifts[3], unnamed, pistes[2], pistes[3]], 2025, 12, 2, total_descent=1500),
            self.skied(area, [lifts[0]] * 2 + [pistes[2]], 2026, 1, 4, total_descent=1699),
        ]

        summed = {}
        for activity in days:
            page = self.client.get(f"/api/v1/days/{activity.pk}").json()
            ridden = {way for run in page["runs"] for item in run["pistes"] for way in item["piste_ids"]}
            figures = summed.setdefault(page["date"], {"lift_rides": 0, "pistes": set(), "new": 0, "descent": 0})
            figures["lift_rides"] += page["lift_rides"]
            figures["pistes"] |= ridden - {short.pk}
            figures["new"] += page["new"]["lifts"] + page["new"]["pistes"]
            figures["descent"] += page["descent"]

        for season in (SEASON, None):
            best = {row["kind"]: (row["value"], row["date"]) for row in self.recap(season)["best"]}
            for kind in ("lift_rides", "pistes", "new", "descent"):
                size = {date: len(f[kind]) if kind == "pistes" else f[kind] for date, f in summed.items()}
                if season is None:
                    size["2024-12-01"] = {"lift_rides": 1, "pistes": 0, "new": 1, "descent": 0}[kind]
                with self.subTest(season=season, kind=kind):
                    top = max(sorted(size), key=size.get)
                    self.assertEqual(best[kind], (size[top], top))


class UnnamedDrawnAgain(RecapTestCase):
    def way(self, area, number, gone=False):
        """A piste without name and number on the line ``number``; a gone one was last on the map in January 2025."""
        x, y = area.geom.extent[0] + number * 0.005, area.geom.extent[1] + 0.02
        way = Way.objects.create(osm_id=9_000_000 + Way.objects.count())
        piste = Piste.objects.create(way=way, geom=LineString((x, y), (x, y + 0.004), srid=4326), piste_type="downhill")
        if gone:
            seen = on(2025, 1, 1)
            Piste.objects.filter(pk=piste.pk).update(created_on=seen - timedelta(days=999), verified_on=seen)
        return piste

    def test_every_page_gives_the_same_number(self):
        self.enterContext(mock.patch("osm.history.cutoff", return_value=on(2025, 6, 1)))
        area = make_covered_area()
        for seed in range(3):
            with self.subTest(seed=seed):
                Activity.objects.all().delete()
                Piste.objects.all().delete()
                pick = random.Random(seed)
                # On each line a gone way and the one drawn in its place
                lines = [(self.way(area, n, gone=True), self.way(area, n)) for n in range(6)]
                seen, expected = set(), {}
                for number in range(12):
                    when = date(2025, 9, 1) + timedelta(days=number * 7)
                    chosen = pick.sample(range(6), 2)
                    ways = [lines[n][pick.randrange(2)] for n in chosen]
                    activity = self.skied(area, ways, when.year, when.month, when.day)
                    new = 0
                    for line, way in zip(chosen, ways):
                        # Once per line: the gone way and the one in its place are on the same ground
                        new += not seen & {piste.pk for piste in lines[line]}
                        seen.add(way.pk)
                    expected[activity.pk] = new

                topology.bump_map()
                if seed:  # the first without the kept grouping
                    piste_groups.build()
                    self.addCleanup(setattr, piste_groups, "_held", None)  # it outlives the rolled back ways
                data = self.recap()
                pages = {pk: self.client.get(f"/api/v1/days/{pk}").json() for pk in expected}
                listed = self.client.get("/api/v1/days", {"season": SEASON}).json()["items"]
                total = sum(expected.values())
                self.assertEqual({pk: page["new"]["pistes"] for pk, page in pages.items()}, expected)
                self.assertEqual({row["id"]: row["new"]["pistes"] for row in listed}, expected)
                self.assertEqual({row["day_id"]: row["new"] for row in data["dates"]}, expected)
                self.assertEqual(data["new"]["pistes"], total)
                best = {row["kind"]: row["value"] for row in data["best"]}
                self.assertEqual(best["new"], max(expected.values()))
                self.assertEqual({row["kind"]: row["value"] for row in self.recap(None)["best"]}["new"], best["new"])
                self.today(on(2026, 4, 1))
                self.assertEqual(self.season()["now"]["new"]["pistes"], total)
                self.today(on(2026, 12, 24, 12))


class Dates(RecapTestCase):
    def dates(self, season=SEASON):
        """[(date, day, area, new)]"""
        return [(row["date"], row["day_id"], row["area"], row["new"]) for row in self.recap(season)["dates"]]

    def test_one_per_ski_day_by_date_with_what_was_new_on_it(self):
        alp, zeta = make_covered_area("Alp"), make_covered_area("Zeta")
        old, fresh, other = make_lift(zeta), make_lift(zeta), make_lift(alp)
        piste = self.piste(zeta)
        self.skied(zeta, [old], 2025, 1, 5)  # the season before
        later = self.skied(alp, [other], 2026, 1, 3)
        first = self.skied(zeta, [old, fresh, piste], 2025, 12, 20)
        bare = self.day(2026, 1, 6)  # no area

        data = self.recap()

        self.assertEqual(
            data["dates"],
            [
                {"date": "2025-12-20", "day_id": first.pk, "area": "Zeta", "new": 2},
                {"date": "2026-01-03", "day_id": later.pk, "area": "Alp", "new": 1},
                {"date": "2026-01-06", "day_id": bare.pk, "area": None, "new": 0},
            ],
        )
        self.assertEqual(len(data["dates"]), data["days"])
        self.assertEqual(sum(row["new"] for row in data["dates"]), data["new"]["lifts"] + data["new"]["pistes"])

    def test_two_recordings_on_a_date_are_one_leading_to_the_one_with_most_lift_rides(self):
        alp, zeta = make_covered_area("Alp"), make_covered_area("Zeta")
        lift, other = make_lift(alp), make_lift(zeta)
        self.skied(alp, [lift], 2025, 12, 20)
        more = self.skied(zeta, [other] * 3, 2025, 12, 20, 14)
        self.assertEqual(self.dates(), [("2025-12-20", more.pk, "Zeta", 2)])

    def test_of_recordings_with_as_many_lift_rides_the_earlier(self):
        area = make_covered_area("Alp")
        lift = make_lift(area)
        self.skied(area, [lift], 2025, 12, 20, 14)
        earlier = self.skied(area, [lift], 2025, 12, 20, 9)
        self.assertEqual(self.dates(), [("2025-12-20", earlier.pk, "Alp", 1)])

    def test_the_date_is_where_the_day_was(self):
        # 23:30 UTC on 31 December is 1 January in Zurich
        night = self.day(2025, 12, 31, 23, 30)
        abroad = self.day(2026, 1, 10, 3, 0, timezone="America/Denver")  # the 9th there
        self.assertEqual(self.dates(), [("2026-01-01", night.pk, None, 0), ("2026-01-09", abroad.pk, None, 0)])

    def test_a_day_being_analysed_is_a_ski_day_without_anything_new(self):
        waiting = self.day(2025, 12, 1)
        self.assertEqual(self.dates(), [("2025-12-01", waiting.pk, None, 0)])

    def test_none_over_all_time_and_an_empty_list_without_a_day(self):
        self.assertEqual(self.dates(), [])
        self.day(2025, 12, 1)
        self.assertIsNone(self.recap(None)["dates"])


class AllTime(RecapTestCase):
    def test_seasons_areas_and_figures(self):
        alp, zeta = make_covered_area("Alp"), make_covered_area("Zeta")
        lift = make_lift(zeta)
        self.skied(zeta, [lift], 2024, 11, 30, total_descent=100)
        self.skied(zeta, [lift], 2025, 1, 2, total_descent=100)
        self.skied(zeta, [lift], 2025, 12, 20, total_descent=100)
        self.skied(zeta, [lift], 2025, 12, 20, 14, total_descent=100)
        self.skied(alp, [], 2025, 12, 21, total_descent=100)
        self.day(2025, 12, 22, descent=50)

        data = self.recap(None)

        self.assertEqual(data, self.recap(""))
        self.assertEqual(
            data["seasons"],
            [
                {"season": "2025-2026", "days": 3, "months": [{"month": "2025-12-01", "days": 3}]},
                {
                    "season": "2024-2025",
                    "days": 2,
                    "months": [{"month": "2024-11-01", "days": 1}, {"month": "2025-01-01", "days": 1}],
                },
            ],
        )
        self.assertEqual((data["season"], data["new"]), (None, None))
        self.assertEqual((data["first"], data["last"], data["days"]), ("2024-11-30", "2025-12-22", 5))
        self.assertEqual(
            data["areas"],
            [
                {**area_page(zeta, 3), "new": None, "first_time": None},
                {**area_page(alp, 1), "new": None, "first_time": None},
            ],
        )
        self.assertEqual(
            (data["days_without_area"], data["lift_rides"], data["descent"], data["distance"]), (1, 4, 550.0, 500.0)
        )
        # Each season's page has the same days
        for season in data["seasons"]:
            self.assertEqual(self.recap(season["season"])["days"], season["days"])

    def test_a_date_in_two_seasons_is_a_day_of_each(self):
        # 1 July starts a season in Zurich, where 30 June 22:00 UTC is; the recordings' own zone is UTC
        self.day(2025, 6, 30, 21, 0, timezone="UTC")
        self.day(2025, 6, 30, 23, 0, timezone="UTC")
        data = self.recap(None)
        self.assertEqual((data["days"], [season["days"] for season in data["seasons"]]), (2, [1, 1]))


def chf(amount, currency="CHF"):
    return {"amount": amount, "currency": currency}


class Cost(RecapTestCase):
    def cost(self, season=SEASON, status=200):
        response = self.client.get("/api/v1/recap/cost", {"season": season})
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def season_pass(self, area, price, currency="CHF", user=None, valid=(date(2025, 11, 1), date(2026, 4, 30))):
        season_pass = make_pass(user or self.user, *valid, skiarea=area)
        SeasonPass.objects.filter(pk=season_pass.pk).update(price=price, price_currency=currency)
        return season_pass.pk

    def ticket(self, area, amount, currency="CHF", own=True, user=None, high=None):
        return TicketPrice.objects.create(
            skiarea=area,
            price=amount,
            price_currency=currency,
            price_high=high,
            user=(user or self.user) if own else None,
            valid_from=date(2020, 1, 1),
            valid_until=date(2030, 1, 1),
        )

    def assertFigure(self, per_day, reason=None, **expected):
        data = self.cost()
        self.assertEqual((data["per_day"], data["reason"]), (per_day, reason))
        self.assertEqual({key: data[key] for key in expected}, expected)

    def test_one_pass_and_day_tickets(self):
        home, away = make_covered_area(), make_covered_area("Far")
        pk = self.season_pass(home, "890.00")
        self.ticket(away, "60.00")
        for day in (1, 2):
            self.skied(home, [], 2025, 12, day)
        self.skied(away, [], 2025, 12, 3)
        self.day(2025, 12, 4)  # no area: named, not counted
        self.day(2024, 12, 4)  # likewise, in another season
        self.assertEqual(
            self.cost(),
            {
                "per_day": chf("316.67"),  # 950 / 3
                "reason": None,
                "from_lowest": False,
                "passes": [chf("890.00")],
                "tickets": [chf("60.00")],
                "pass_ids": [pk],
                "unused_pass_ids": [],
                "days": 3,
                "ticket_days": 1,
                "unpriced_days": 0,
                "days_without_area": 1,
            },
        )

    def test_two_passes(self):
        home, away = make_covered_area(), make_covered_area("Far")
        first = self.season_pass(home, "300.00")
        second = self.season_pass(away, "201.00", valid=(date(2025, 12, 1), date(2026, 4, 30)))
        self.skied(home, [], 2025, 12, 1)
        self.skied(away, [], 2025, 12, 2)
        self.assertFigure(chf("250.50"), passes=[chf("501.00")], pass_ids=[second, first], ticket_days=0, tickets=[])

    def test_only_tickets_and_a_half_cent_is_rounded_to_even(self):
        area = make_covered_area()
        ticket = self.ticket(area, "10.01")
        for day in (1, 2):
            self.skied(area, [], 2025, 12, day)
        self.assertFigure(chf("10.01"), passes=[], pass_ids=[], tickets=[chf("20.02")])
        TicketPrice.objects.filter(pk=ticket.pk).update(price="10.00")
        self.season_pass(make_covered_area("Far"), "0.01", valid=(date(2025, 12, 1), date(2025, 12, 31)))
        self.season_pass(area, "0.01", valid=(date(2025, 12, 1), date(2025, 12, 1)))
        # (0.01 + 10.00) / 2 = 5.005
        self.assertFigure(chf("5.00"))

    def test_neither_a_pass_nor_a_ticket_day(self):
        self.day(2025, 12, 1)
        self.assertFigure(None, passes=[], tickets=[], pass_ids=[], unused_pass_ids=[], days=0, ticket_days=0)

    def test_two_recordings_on_a_date_cost_one_ticket(self):
        area = make_covered_area()
        self.ticket(area, "60.00")
        self.skied(area, [], 2025, 12, 1)
        self.skied(area, [], 2025, 12, 1, 14)
        self.assertFigure(chf("60.00"), tickets=[chf("60.00")], days=1, ticket_days=1)

    def test_a_day_of_the_pass_with_an_area_it_does_not_cover_costs_a_ticket_too(self):
        home, away = make_covered_area(), make_covered_area("Far")
        self.season_pass(home, "100.00")
        self.ticket(away, "60.00")
        self.skied(home, [], 2025, 12, 1)
        self.skied(away, [], 2025, 12, 1, 14)
        self.assertFigure(chf("160.00"), days=1, ticket_days=1)

    def test_a_general_price_is_missing_and_not_used(self):
        area = make_covered_area()
        self.ticket(area, "60.00", own=False)
        self.skied(area, [], 2025, 12, 1)
        self.assertFigure(None, "missing", tickets=[], ticket_days=1, unpriced_days=1, from_lowest=False)

    def test_a_missing_price_leaves_the_known_parts(self):
        area, far = make_covered_area(), make_covered_area("Far")
        self.ticket(area, "60.00")
        self.skied(area, [], 2025, 12, 1)
        self.skied(far, [], 2025, 12, 2)
        self.assertFigure(None, "missing", tickets=[chf("60.00")], ticket_days=2, unpriced_days=1)

    def test_two_currencies_are_not_added_up(self):
        area, far = make_covered_area(), make_covered_area("Far")
        self.season_pass(area, "500.00")
        self.ticket(far, "60.00", "EUR")
        self.skied(area, [], 2025, 12, 1)
        self.skied(far, [], 2025, 12, 2)
        self.assertFigure(None, "currencies", passes=[chf("500.00")], tickets=[chf("60.00", "EUR")])

    def test_a_pass_that_counts_days_of_another_season(self):
        area = make_covered_area()
        pk = self.season_pass(area, "500.00", valid=(date(2025, 4, 1), date(2026, 4, 30)))
        self.skied(area, [], 2025, 5, 1)  # before 1 July
        self.skied(area, [], 2025, 12, 1)
        self.assertFigure(None, "two_seasons", passes=[chf("500.00")], pass_ids=[pk], days=1)

    def test_a_pass_bought_but_not_used_is_named_and_not_counted(self):
        home, away = make_covered_area(), make_covered_area("Far")
        unused = self.season_pass(away, "500.00")
        self.season_pass(away, "400.00", valid=(date(2024, 11, 1), date(2025, 4, 30)))  # another season
        self.skied(away, [], 2024, 12, 1)  # its day counts there, not here
        # Valid in both seasons, with a day in the earlier one only
        both = make_covered_area("Both")
        earlier = self.season_pass(both, "300.00", valid=(date(2025, 4, 1), date(2026, 4, 30)))
        self.skied(both, [], 2025, 5, 1)
        self.ticket(home, "60.00")
        self.skied(home, [], 2025, 12, 1)
        self.assertFigure(chf("60.00"), passes=[], pass_ids=[], unused_pass_ids=[unused, earlier])

    def test_the_passes_are_those_of_the_passes_tab(self):
        area = make_covered_area()
        used = self.season_pass(area, "500.00")
        spare = self.season_pass(area, "300.00", valid=(date(2025, 12, 1), date(2026, 4, 30)))
        self.skied(area, [], 2025, 12, 5)
        verdicts = {row["id"]: row["verdict"]["days"] for row in self.client.get("/api/v1/passes").json()}
        self.assertEqual(verdicts, {used: 1, spare: 0})
        self.assertFigure(chf("500.00"), pass_ids=[used], unused_pass_ids=[spare])

    def test_a_range_beside_the_own_price_makes_it_at_least(self):
        area, far = make_covered_area(), make_covered_area("Far")
        self.ticket(area, "70.00")
        self.ticket(far, "65.00", own=False, high="89.00")
        self.skied(area, [], 2025, 12, 1)
        self.assertFigure(chf("70.00"), from_lowest=False)
        self.skied(far, [], 2025, 12, 1, 14)
        self.assertFigure(chf("70.00"), tickets=[chf("70.00")], from_lowest=True)
        # A range below the own price says nothing
        TicketPrice.objects.filter(user=None).update(price="50.00", price_high="70.00")
        self.assertFigure(chf("70.00"), from_lowest=False)

    def test_a_dearer_general_price_of_the_day_makes_it_at_least(self):
        area, far = make_covered_area(), make_covered_area("Far")
        self.ticket(area, "60.00")
        self.ticket(far, "75.00", own=False)
        self.skied(area, [], 2025, 12, 1)
        self.skied(far, [], 2025, 12, 1, 14)
        self.assertFigure(chf("60.00"), from_lowest=True)

    def test_another_area_of_the_day_without_a_price_to_compare_makes_it_at_least(self):
        area, far = make_covered_area(), make_covered_area("Far")
        self.ticket(area, "60.00")
        self.skied(area, [], 2025, 12, 1)
        self.skied(far, [], 2025, 12, 1, 14)
        self.assertFigure(chf("60.00"), from_lowest=True)  # no price
        general = self.ticket(far, "40.00", "EUR", own=False)
        self.assertFigure(chf("60.00"), from_lowest=True)  # one in another currency
        TicketPrice.objects.filter(pk=general.pk).update(price_currency="CHF")
        self.assertFigure(chf("60.00"), from_lowest=False)  # a lower one

    def test_a_range_alone_is_missing(self):
        area = make_covered_area()
        self.ticket(area, "65.00", own=False, high="89.00")
        self.skied(area, [], 2025, 12, 1)
        self.assertFigure(None, "missing", from_lowest=False, tickets=[])

    def test_right_after_a_price_and_a_pass_change(self):
        area = make_covered_area()
        self.skied(area, [], 2025, 12, 1)
        url = f"/api/v1/ticket-prices/{area.pk}/{SEASON}"
        response = self.client.put(url, chf("42.00"), content_type="application/json")
        self.assertEqual(response.status_code, 204, response.content)
        self.assertFigure(chf("42.00"))
        body = {"area_id": area.pk, "price": chf("99.00"), "valid_from": "2025-11-01", "valid_until": "2026-04-30"}
        response = self.client.post("/api/v1/passes", body, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertFigure(chf("99.00"), ticket_days=0)

    def test_another_users_passes_and_prices_never_count(self):
        area = make_covered_area()
        self.season_pass(area, "500.00", user=self.other)
        self.ticket(area, "60.00", user=self.other)
        ride(self.other, area, [], on(2025, 12, 2))
        self.skied(area, [], 2025, 12, 1)
        self.assertFigure(None, "missing", passes=[], tickets=[], pass_ids=[], unused_pass_ids=[], days=1)

    def test_the_season_is_required_and_bounded_as_the_recap(self):
        for season in ("", "this", "2025-2027"):
            with self.subTest(season=season):
                self.cost(season, status=404)
        self.assertEqual(self.client.get("/api/v1/recap/cost").status_code, 422)
        with self.settings(PREMIUM_ENABLED=True):
            self.cost("2026-2027")
            self.assertEqual(self.cost(status=403)["error"]["code"], "plan_limit")
        self.client.logout()
        self.cost(status=401)

    def test_as_many_queries_for_60_days_as_for_one(self):
        home, away = make_covered_area(), make_covered_area("Far")
        self.season_pass(home, "500.00")
        self.ticket(away, "60.00")

        def queries():
            self.cost()
            with CaptureQueriesContext(connection) as context:
                self.cost()
            return len(context.captured_queries)

        self.skied(home, [], 2025, 12, 1)
        self.skied(away, [], 2025, 12, 2)
        few = queries()
        for number in range(3, 61):
            when = date(2025, 12, 1) + timedelta(days=number)
            self.skied(home if number % 2 else away, [], when.year, when.month, when.day)
        self.assertEqual(queries(), few)
