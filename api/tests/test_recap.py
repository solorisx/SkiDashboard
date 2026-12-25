"""GET /recap: one season or all of them, what was new and where, and the best days."""

from datetime import date, timedelta

from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.premium import grant_premium
from osm.models import Piste

from .test_areas import make_covered_area, make_lift, make_piste, ride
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
        """A piste with a name of its own: an unnamed one is never new."""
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
        unnamed = make_piste(area)  # counts, but is never new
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
