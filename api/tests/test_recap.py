"""GET /recap: one season, what was new and where."""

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

    def skied(self, area, lines, *when, **fields):
        return ride(self.user, area, lines, on(*when), **fields)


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

    def test_no_season_or_a_malformed_one(self):
        for season in (None, "", "this", "2025", "2025-2027", "0000-0001", "2025-2026\n"):
            with self.subTest(season=season):
                self.recap(season, status=404)

    def test_the_current_season_only_in_a_limited_plan(self):
        self.day(2025, 12, 1)
        self.day(2026, 12, 1)
        with self.settings(PREMIUM_ENABLED=True):
            self.assertEqual(self.recap("2026-2027")["days"], 1)
            self.assertEqual(self.recap(status=403)["error"]["code"], "plan_limit")
            grant_premium(self.user, 30)
            self.assertEqual(self.recap()["days"], 1)

    def test_signed_in_only(self):
        self.client.logout()
        self.recap(status=401)

    def test_another_users_days_never_count(self):
        area = make_covered_area()
        lift, piste = make_lift(area), self.piste(area)
        ride(self.other, area, [lift, piste], on(2024, 12, 1))
        ride(self.other, area, [lift, piste], on(2025, 12, 1))
        self.assertEqual(self.recap()["days"], 0)

        self.skied(area, [lift, piste], 2025, 12, 2)

        data = self.recap()
        # Their earlier rides take nothing from what is new for me
        self.assertEqual(data["areas"], [area_page(area, 1, (1, 1), first_time=True)])
        self.assertEqual((data["days"], data["lift_rides"], data["distance"]), (1, 1, 100.0))

    def test_as_many_queries_for_120_days_as_for_one(self):
        area = make_covered_area()
        lines = [make_lift(area), self.piste(area)]

        def queries():
            self.recap()  # the first request after a write also fills the database cache
            with CaptureQueriesContext(connection) as context:
                days = self.recap()["days"]
            return days, len(context.captured_queries)

        self.skied(area, lines, 2025, 9, 1)
        one = queries()
        for number in range(1, 120):
            when = date(2025, 9, 1) + timedelta(days=number)
            self.skied(area, lines, when.year, when.month, when.day)
        self.assertEqual((one[0], queries()), (1, (120, one[1])))
