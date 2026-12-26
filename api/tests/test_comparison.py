"""``GET /api/v1/pass-comparison`` over HTTP, on invented areas and made-up prices."""

import random
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from decimal import Decimal
from itertools import combinations, product
from zoneinfo import ZoneInfo

from django.db import connection, reset_queries, transaction
from django.test import SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from activities.models import Activity
from api.comparison import _named
from core.models import UserProfile
from cost import advisor
from cost.advisor import Row
from cost.models import ComparisonRate, PassOffer, SeasonPass, TicketPrice
from osm.models import SkiAreaNetwork, SkiAreaNetworkMember

from .support import make_activity
from .test_areas import at, make_covered_area
from .test_passes import Passes

SEASON = "2025-2026"


def chf(amount):
    return {"amount": amount, "currency": "CHF"}


class Comparisons(Passes):
    """``Passes`` brings the helpers; its own tests run there."""

    def compare(self, season=SEASON, status=200):
        with self.today(at(2026, 7, 2)):
            return self.get("/api/v1/pass-comparison", status, season=season)

    def offer(self, target, price, presale=None, currency="CHF", valid_from=date(2025, 11, 1), **fields):
        covered = {"skiarea_network" if isinstance(target, SkiAreaNetwork) else "skiarea": target}
        if presale is not None:
            fields.update(presale_price=presale, presale_until=fields.get("presale_until", date(2025, 11, 30)))
        fields.setdefault("valid_until", valid_from + timedelta(days=180))
        return PassOffer.objects.create(
            price=price, price_currency=currency, valid_from=valid_from, **covered, **fields
        )

    def skied(self, area, days, month=1, year=2026, user=None):
        for day in range(1, days + 1):
            make_activity(user or self.user, ski_area_id=area and area.pk, start_time=at(year, month, day))

    def price(self, area, low, high=None, currency="CHF", user=None):
        TicketPrice.objects.create(
            skiarea=area,
            price=low,
            price_high=high,
            price_currency=currency,
            user=user,
            valid_from=date(2020, 1, 1),
            valid_until=date(2030, 1, 1),
        )

    def rate(self, currency, value, valid_from=date(2025, 7, 1)):
        ComparisonRate.objects.create(currency=currency, chf=value, valid_from=valid_from)


# Keeps the runner from running the tests of ``Passes`` twice
for _name in [n for n in vars(Passes) if n.startswith("test_")]:
    setattr(Comparisons, _name, None)


def names(row):
    return [p["name"] for p in row["passes"]]


def figures(found):
    """(names, low, high) of every row."""
    return [(names(row), row["low"]["amount"], row["high"]["amount"]) for row in found["rows"]]


def named(found):
    """What the verdict names: the passes of a row, or "yours"."""
    return ["yours" if at_ is None else names(found["rows"][at_]) for at_ in found["named"]]


class Verdicts(Comparisons):
    def setUp(self):
        super().setUp()
        self.area = make_covered_area("Fictive Alps")

    def test_cheapest_with_the_whole_response(self):
        self.offer(self.area, 250, presale=200)
        self.price(self.area, 60)
        self.skied(self.area, 5)
        found = self.compare()
        offer = {
            "name": "Fictive Alps",
            "price": chf("200.00"),
            "presale_until": "2025-11-30",
            "later_price": chf("250.00"),
            "valid_from": "2025-11-01",
            "valid_until": "2026-04-30",
            "limited": False,
        }
        row = {"unpriced_days": 0}
        self.assertEqual(
            found,
            {
                "season": SEASON,
                "running": False,
                "seasons": [SEASON],
                "days": 5,
                "days_without_area": 0,
                "currency": "CHF",
                "rates": [],
                "verdict": "cheapest",
                "named": [0],
                "rows": [
                    {**row, "passes": [offer], "low": chf("200.00"), "high": chf("200.00"), "ticket_days": 0,
                     "days_on_passes": 5},
                    {**row, "passes": [], "low": chf("300.00"), "high": chf("300.00"), "ticket_days": 5,
                     "days_on_passes": 0},
                ],
                "mine": None,
                "mine_left_out": False,
                "left_out": [],
                "tickets": [
                    {"id": self.area.pk, "name": "Fictive Alps", "days": 5, "low": chf("60.00"), "high": chf("60.00"),
                     "currency": "CHF", "own": False}
                ],
                "missing": [],
            },
        )  # fmt: skip

    def test_close_when_the_ranges_overlap(self):
        self.offer(self.area, 250)
        self.price(self.area, 40, 60)
        self.skied(self.area, 5)
        found = self.compare()
        self.assertEqual((found["verdict"], named(found)), ("close", [[], ["Fictive Alps"]]))
        self.assertEqual(figures(found), [([], "200.00", "300.00"), (["Fictive Alps"], "250.00", "250.00")])

    def test_the_close_row_is_named_though_it_is_beyond_the_five(self):
        self.price(self.area, 100)
        self.skied(self.area, 5)
        for price in (480, 481, 482, 483, 484):
            self.offer(make_area_with(self, f"Other {price}"), price)
        self.offer(self.area, 100)
        found = self.compare()
        # Day tickets only and the pass with one more area are what is shown besides the best
        self.assertEqual(len([row for row in found["rows"] if row["passes"]]), 5)
        self.assertEqual(named(found), [["Fictive Alps"]])

    def test_no_winner_while_a_price_is_missing(self):
        other = make_covered_area("Unpriced")
        self.offer(self.area, 100)
        self.price(self.area, 60)
        self.skied(self.area, 5)
        self.skied(other, 2, month=2)
        found = self.compare()
        self.assertEqual((found["verdict"], found["named"]), ("incomplete", []))
        self.assertEqual(
            found["missing"],
            [{"id": other.pk, "name": "Unpriced", "days": ["2026-02-01", "2026-02-02"], "currency": None}],
        )
        # Day tickets only last, whatever it comes to
        self.assertEqual(figures(found), [(["Fictive Alps"], "100.00", "100.00"), ([], "300.00", "300.00")])
        self.assertEqual([row["unpriced_days"] for row in found["rows"]], [2, 2])

        self.put_price(other, "50")
        found = self.compare()
        self.assertEqual((found["verdict"], found["missing"]), ("cheapest", []))
        self.assertEqual(figures(found)[0], (["Fictive Alps"], "200.00", "200.00"))
        self.assertTrue(found["tickets"][1]["own"])

    def put_price(self, area, amount):
        response = self.client.put(
            f"/api/v1/ticket-prices/{area.pk}/{SEASON}",
            {"amount": amount, "currency": "CHF"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 204)

    def test_no_offers_in_the_season(self):
        self.offer(self.area, 100, valid_from=date(2026, 11, 1))
        self.skied(self.area, 2)
        found = self.compare()
        self.assertEqual((found["verdict"], found["rows"], found["mine"]), ("no_offers", [], None))
        self.assertEqual((found["days"], found["seasons"]), (2, [SEASON]))

    def test_no_day_in_a_ski_area(self):
        self.offer(self.area, 100)
        self.skied(None, 2)
        found = self.compare()
        self.assertEqual((found["verdict"], found["rows"]), ("no_days", []))
        self.assertEqual((found["days"], found["days_without_area"]), (0, 2))

    def test_an_offer_without_a_rate_is_named_and_left_out(self):
        self.offer(self.area, 100)
        self.offer(make_covered_area("Sterling Fell"), 90, currency="GBP")
        self.price(self.area, 60)
        self.skied(self.area, 3)
        found = self.compare()
        self.assertEqual((found["verdict"], found["left_out"]), ("cheapest", ["Sterling Fell"]))
        PassOffer.objects.filter(price_currency="CHF").delete()
        found = self.compare()
        self.assertEqual((found["verdict"], found["left_out"], found["rows"]), ("no_offers", ["Sterling Fell"], []))

    def test_a_ticket_without_a_rate_counts_as_missing_and_says_its_currency(self):
        self.offer(self.area, 100)
        self.price(self.area, 60, currency="GBP")
        self.skied(self.area, 1)
        found = self.compare()
        self.assertEqual((found["verdict"], found["currency"]), ("incomplete", "CHF"))
        self.assertEqual([(m["currency"], m["days"]) for m in found["missing"]], [("GBP", ["2026-01-01"])])
        self.assertEqual(found["tickets"], [])

    def test_the_season_holds_today(self):
        self.offer(self.area, 100)
        with self.today(at(2026, 1, 20)):
            self.assertTrue(self.get("/api/v1/pass-comparison", season=SEASON)["running"])
            self.assertFalse(self.get("/api/v1/pass-comparison", season="2024-2025")["running"])


def make_area_with(case, name):
    """An area with one skied day and a ticket, so that a pass for it is worth a row."""
    area = make_covered_area(name)
    case.price(area, 500)
    case.skied(area, 1, month=3)
    return area


class OwnPasses(Comparisons):
    def setUp(self):
        super().setUp()
        self.area, self.other_area = make_covered_area("Alps"), make_covered_area("Hill")
        self.price(self.area, 60)
        self.price(self.other_area, 50)
        self.offer(self.area, 300, presale=250)
        self.skied(self.area, 8)
        self.skied(self.other_area, 2, month=2)

    def test_none_one_and_two(self):
        found = self.compare()
        self.assertIsNone(found["mine"])
        self.assertEqual((found["verdict"], named(found)), ("cheapest", [["Alps"]]))

        self.season_pass(self.area, 400)
        found = self.compare()
        self.assertEqual((found["mine"]["low"], found["mine"]["ticket_days"]), (chf("500.00"), 2))
        # The same pass at a later price isn't a rival of itself
        self.assertEqual((found["verdict"], named(found)), ("cheapest", [["Alps"]]))

        self.season_pass(self.other_area, 30)
        found = self.compare()
        self.assertEqual((names(found["mine"]), found["mine"]["low"]), (["Alps", "Hill"], chf("430.00")))
        self.assertEqual(found["mine"]["days_on_passes"], 10)
        # Still dearer than the offer's 350
        self.assertEqual(named(found), [["Alps"]])

    def test_yours_was_the_cheapest(self):
        self.season_pass(self.area, 250)
        found = self.compare()
        self.assertEqual((found["verdict"], named(found)), ("cheapest", ["yours"]))
        SeasonPass.objects.update(price=200)
        self.assertEqual(named(self.compare()), ["yours"])

    def test_yours_that_is_not_listed_and_cheaper(self):
        network = self.network("Both", self.area, self.other_area)
        self.season_pass(network, 280)
        found = self.compare()
        self.assertEqual((found["verdict"], named(found)), ("cheapest", ["yours"]))

    def test_yours_close_to_the_cheapest(self):
        TicketPrice.objects.filter(skiarea=self.other_area).update(price=20, price_high=80)
        network = self.network("Both", self.area, self.other_area)
        self.season_pass(network, 350)
        found = self.compare()
        # The offer and its two tickets: 290 to 410
        self.assertEqual(figures(found)[0], (["Alps"], "290.00", "410.00"))
        self.assertEqual((found["verdict"], named(found)), ("close", [["Alps"], "yours"]))

    def test_a_pass_of_another_season_does_not_count(self):
        self.season_pass(self.area, 1, valid_from=date(2024, 11, 1), valid_until=date(2025, 4, 30))
        # Its middle day is in the next season, though it covers days of this one
        self.season_pass(self.area, 1, valid_from=date(2026, 1, 1), valid_until=date(2027, 12, 31))
        self.assertIsNone(self.compare()["mine"])

    def test_one_in_a_currency_without_a_rate(self):
        season_pass = self.season_pass(self.area, 100)
        SeasonPass.objects.filter(pk=season_pass.pk).update(price_currency="GBP")
        found = self.compare()
        self.assertEqual((found["mine"], found["mine_left_out"], named(found)), (None, True, [["Alps"]]))

    def test_days_and_own_passes_equal_the_passes_tab(self):
        self.season_pass(self.area, 250)
        with self.today(at(2026, 7, 2)):
            [on_tab] = self.passes()
            without = self.get("/api/v1/ticket-days", season=SEASON)
        found = self.compare()
        self.assertEqual(found["days"], on_tab["verdict"]["days"] + len(without["days"]))
        self.assertEqual(found["mine"]["ticket_days"], len(without["days"]))
        self.assertEqual(found["mine"]["days_on_passes"], on_tab["verdict"]["days"])
        tickets = sum(Decimal(total["amount"]) for total in without["totals"])
        self.assertEqual(Decimal(found["mine"]["low"]["amount"]), 250 + tickets)
        self.assertEqual(names(found["mine"]), [on_tab["name"]])

    def test_the_same_pass_with_other_dates_is_a_rival(self):
        area, hill = make_covered_area("Glacier"), make_covered_area("Dome")
        PassOffer.objects.all().delete()
        Activity.objects.filter(user=self.user).delete()
        both = make_covered_area("Saddle")
        self.price(area, 10, 50)
        self.price(hill, 10, 45)
        self.price(both, 100)
        network = self.network("Card", area, hill, both)
        self.skied(both, 3, month=2)
        self.skied(area, 2)
        self.skied(hill, 2, month=3)
        # The listed pass misses the two days in January, the user's own the two in March
        self.offer(network, 100, valid_from=date(2026, 2, 1), valid_until=date(2026, 4, 30))
        self.season_pass(network, 90, valid_from=date(2025, 11, 1), valid_until=date(2026, 2, 28))
        found = self.compare()
        # With day tickets of CHF 10 in January and 45 in March the own pass comes to 180 and the listed to 120
        self.assertEqual((found["verdict"], named(found)), ("close", ["yours", ["Card"]]))

    def test_a_pass_with_day_limits_says_so(self):
        network = SkiAreaNetwork.objects.create(name="Limited")
        SkiAreaNetworkMember.objects.create(ski_area_network=network, member=self.area, max_days=3)
        SkiAreaNetworkMember.objects.create(ski_area_network=network, member=self.other_area)
        self.season_pass(network, 100)
        found = self.compare()
        self.assertEqual((found["mine"]["passes"][0]["limited"], found["mine"]["ticket_days"]), (True, 5))


class WayIn(Comparisons):
    """``compare_season`` of ``/ticket-days``, which the Passes tab links to."""

    def way_in(self):
        with self.today(at(2026, 7, 2)):
            return self.get("/api/v1/ticket-days", season="2026-2027")["compare_season"]

    def test_the_newest_season_with_an_offer_and_a_day(self):
        area = make_covered_area()
        self.assertIsNone(self.way_in())
        self.skied(area, 1, year=2025)
        self.skied(area, 1)
        self.skied(None, 1, year=2027)
        self.assertIsNone(self.way_in())
        self.offer(area, 100, valid_from=date(2024, 11, 1))
        self.offer(area, 100, valid_from=date(2026, 11, 1))  # no day yet, or none in an area
        self.assertEqual(self.way_in(), "2024-2025")
        self.offer(area, 100)
        self.assertEqual(self.way_in(), SEASON)

    def test_another_users_day_and_a_season_outside_the_plan(self):
        area = make_covered_area()
        self.offer(area, 100)
        self.skied(area, 1, user=self.other)
        self.assertIsNone(self.way_in())
        self.skied(area, 1)
        with override_settings(PREMIUM_ENABLED=True):
            with self.today(at(2026, 7, 2)):
                self.assertIsNone(self.get("/api/v1/ticket-days")["compare_season"])


class Currencies(Comparisons):
    def test_francs_and_euros_by_hand(self):
        francs, euros = make_covered_area("Francs"), make_covered_area("Euros")
        self.price(francs, 60)
        self.price(euros, 65, currency="EUR")
        self.offer(francs, 100)
        self.offer(euros, 900, currency="EUR")
        self.rate("EUR", Decimal("0.93"))
        self.rate("EUR", Decimal("5"), valid_from=date(2026, 7, 1))  # after the season
        self.skied(francs, 3)
        self.skied(euros, 2, month=2)
        found = self.compare()
        self.assertEqual(found["currency"], "CHF")
        self.assertEqual(found["rates"], [{"currency": "EUR", "chf": "0.93", "valid_from": "2025-07-01"}])
        # Tickets: 3 x 60 = 180 and 2 x 65 x 0.93 = 120.90. The euro pass: 900 x 0.93 = 837
        self.assertEqual(
            figures(found),
            [
                (["Francs"], "220.90", "220.90"),
                ([], "300.90", "300.90"),
                (["Euros"], "1017.00", "1017.00"),
            ],
        )
        self.assertEqual(found["rows"][2]["passes"][0]["price"], {"amount": "900.00", "currency": "EUR"})

    def test_the_currency_of_most_ticket_days(self):
        francs, euros = make_covered_area("Francs"), make_covered_area("Euros")
        self.price(francs, 60)
        self.price(euros, 93, currency="EUR")
        self.offer(francs, 100)
        self.rate("EUR", Decimal("0.93"))
        self.skied(francs, 1)
        self.skied(euros, 1, month=2)
        self.assertEqual(self.compare()["currency"], "CHF")  # equal
        make_activity(self.user, ski_area_id=euros.pk, start_time=at(2026, 2, 2))
        found = self.compare()
        self.assertEqual(found["currency"], "EUR")
        # CHF 100 = EUR 107.53, and two tickets of EUR 93
        self.assertEqual(figures(found), [([], "250.52", "250.52"), (["Francs"], "293.53", "293.53")])


class Boundaries(Comparisons):
    def test_another_users_days_passes_and_prices_never_count(self):
        area = make_covered_area("Alps")
        self.price(area, 60)
        self.price(area, 1, user=self.other)
        self.offer(area, 500)
        self.skied(area, 2)
        self.skied(area, 9, month=2, user=self.other)
        self.season_pass(area, 1, user=self.other)
        found = self.compare()
        self.assertEqual((found["days"], found["mine"]), (2, None))
        self.assertEqual(figures(found)[0], ([], "120.00", "120.00"))
        self.assertFalse(found["tickets"][0]["own"])

    def test_signed_out_and_a_malformed_season(self):
        for season in ("", "2025", "2025-2027", "abcd-efgh", "0000-0001"):
            with self.subTest(season):
                self.compare(season, status=404)
        self.client.logout()
        self.compare(status=401)

    @override_settings(PREMIUM_ENABLED=True)
    def test_a_season_outside_the_plan(self):
        area = make_covered_area()
        self.skied(area, 1)
        self.compare(status=403)

    def test_the_queries_do_not_grow_with_days_or_offers(self):
        area = make_covered_area("Area 0")
        self.price(area, 60)

        def queries():
            reset_queries()  # a request empties the log, so the capture has to start from an empty one
            with CaptureQueriesContext(connection) as context:
                self.compare()
            return len(context.captured_queries)

        def add_offers(count):
            for number in range(count):
                network = SkiAreaNetwork.objects.create(name=f"Card {PassOffer.objects.count()}")
                SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area)
                self.offer(network, 100 + number)

        def add_single(name):
            single = make_covered_area(name)
            self.price(single, 70)
            self.offer(single, 80)

        add_offers(1)
        add_single("Single 0")
        self.season_pass(self.network("Mine", area))
        self.skied(area, 1)
        few = queries()
        self.assertGreater(few, 5)
        add_offers(11)
        for number in range(1, 7):
            add_single(f"Single {number}")
        for month in (1, 2, 3, 4):
            self.skied(area, 28, month=month)
        self.skied(area, 8, month=12, year=2025)
        self.assertEqual(self.compare()["days"], 120)
        self.assertEqual(queries(), few)


class NamedAtRandom(SimpleTestCase):
    """What the verdict names, against every total each row can turn out to be."""

    def row(self, pks, low, high):
        return Row(pks, Decimal(low), Decimal(high), {}, 0, ())

    def test_no_sentence_is_wrong(self):
        chance = random.Random(509)
        seen = set()
        for case in range(4000):
            rows = []
            for pk in range(chance.randint(1, 5)):
                low = chance.randint(1, 12)
                rows.append(self.row((pk,), low, low + chance.choice([0, 0, 1, 3, 6])))
            rows.sort(key=lambda row: (row.low + row.high, row.passes))
            low = chance.randint(1, 12)
            mine = self.row((99,), low, low + chance.choice([0, 0, 1, 3, 6]))
            held = chance.choice([None, *(row.passes for row in rows)])
            verdict, named = _named(rows, mine, lambda row: row.passes == held)
            with self.subTest(case, rows=[(r.low, r.high) for r in rows], mine=(mine.low, mine.high), held=held):
                self.check(rows, mine, held, verdict, [mine if row is None else row for row in named])
            seen.add((verdict, tuple(row is None for row in named)))
        # Every kind of sentence came up
        self.assertEqual(len(seen), 5, seen)

    def check(self, rows, mine, held, verdict, named):
        def totals(row):
            return range(int(row.low), int(row.high) + 1)

        def can_be_below(one, other):
            return any(a < b for a in totals(one) for b in totals(other))

        def surely_below(one, other):
            return all(a < b for a in totals(one) for b in totals(other))

        def can_be_equal(one, other):
            return bool(set(totals(one)) & set(totals(other)))

        # The user's own passes at another price: the two totals differ by the prices, not by the days
        same = [row for row in rows if row.passes == held]
        no_dearer = [row for row in same if row.low >= mine.low and row.high >= mine.high]
        dearer_own = rows[0].passes == held and mine.low >= rows[0].low and mine.high >= rows[0].high
        dearer_own = dearer_own and (mine.low, mine.high) != (rows[0].low, rows[0].high)
        others = [row for row in rows if row not in no_dearer] + ([] if dearer_own else [mine])
        for one in named:
            self.assertFalse([other for other in others if surely_below(other, one)], "a named one is beaten")
        if verdict == "cheapest":
            [winner] = named
            for other in others:
                if other is winner:
                    continue
                if winner is mine:
                    self.assertFalse(can_be_below(other, mine) and not other.low == mine.high == mine.low)
                else:
                    self.assertFalse(can_be_equal(other, winner) or can_be_below(other, winner))
        else:
            self.assertEqual((verdict, len(named)), ("close", 2))
            self.assertTrue(can_be_equal(*named), "named as close but apart")


# The day of these tests: the season is 2025/26, the next one 2026/27
TODAY = at(2026, 3, 1)
NEXT = "2026-2027"


class Ahead(Comparisons):
    def ahead(self, *days, status=200, today=TODAY, **params):
        with self.today(today):
            return self.get("/api/v1/pass-comparison/next", status, days=list(days), **params)

    def next_offer(self, target, price, presale=None, **fields):
        fields.setdefault("valid_from", date(2026, 11, 1))
        if presale is not None:
            fields.setdefault("presale_until", date(2026, 4, 3))
        return self.offer(target, price, presale, **fields)


class NextSeason(Ahead):
    def setUp(self):
        super().setUp()
        self.area, self.hill = make_covered_area("Alps"), make_covered_area("Hill")
        self.price(self.area, 60, 80)
        self.price(self.hill, 50)

    def test_the_same_days_at_the_same_prices_give_the_totals_of_the_look_back(self):
        network = self.network("Both", self.area, self.hill, max_days=3)
        for valid_from, until in ((date(2025, 11, 1), date(2025, 11, 30)), (date(2026, 11, 1), date(2026, 4, 3))):
            self.offer(self.area, 300, presale=250, valid_from=valid_from, presale_until=until)
            self.offer(network, 320, valid_from=valid_from)
        self.skied(self.area, 8)
        self.skied(self.hill, 5, month=2)
        back = self.compare()
        found = self.ahead()
        self.assertEqual(figures(found), figures(back))
        self.assertEqual((found["verdict"], named(found)), (back["verdict"], named(back)))
        self.assertEqual((found["season"], found["basis"], found["days"], found["basis_days"]), (NEXT, SEASON, 13, 13))
        self.assertEqual(
            found["areas"],
            [
                {"id": self.area.pk, "name": "Alps", "days": 8, "wanted": 8},
                {"id": self.hill.pk, "name": "Hill", "days": 5, "wanted": 5},
            ],
        )
        self.assertEqual([ticket["from_last_season"] for ticket in found["tickets"]], [False, False])

    def test_one_day_more_past_a_limit_is_one_ticket_more(self):
        self.next_offer(self.network("Card", self.area, max_days=3), 100)
        self.skied(self.area, 3)
        [before] = [row for row in self.ahead()["rows"] if row["passes"]]
        found = self.ahead(f"{self.area.pk}:4")
        [after] = [row for row in found["rows"] if row["passes"]]
        self.assertEqual((before["ticket_days"], after["ticket_days"]), (0, 1))
        self.assertEqual((after["low"], after["high"]), (chf("160.00"), chf("180.00")))
        self.assertEqual((found["days"], found["areas"][0]["days"], found["areas"][0]["wanted"]), (4, 3, 4))
        self.assertTrue(after["passes"][0]["limited"])

    def test_without_a_day_every_pass_at_its_price_and_no_winner(self):
        for number, price in enumerate((700, 600, 500, 400, 300, 200, 100)):
            self.next_offer(self.network(f"Card {number}", self.area), price)
        self.season_pass(self.area, 90, valid_from=date(2026, 11, 1), valid_until=date(2027, 4, 30))
        self.skied(self.area, 3)
        self.skied(self.hill, 1, month=2)
        found = self.ahead(f"{self.area.pk}:0", f"{self.hill.pk}:0")
        self.assertEqual((found["verdict"], found["named"], found["days"]), ("no_days", [], 0))
        self.assertEqual([row["low"]["amount"] for row in found["rows"]], ["0.00", *(f"{n}00.00" for n in range(1, 8))])
        self.assertEqual(found["rows"][0]["passes"], [])
        self.assertEqual(found["mine"]["low"], chf("90.00"))
        self.assertEqual([area["wanted"] for area in found["areas"]], [0, 0])

    def test_the_pre_sale_price_until_its_last_day_in_the_users_time_zone(self):
        self.next_offer(self.area, 1200, presale=1000)
        self.skied(self.area, 1)
        UserProfile.objects.get_or_create(user=self.user)
        for zone in ("Europe/Zurich", "Pacific/Auckland"):
            UserProfile.objects.filter(user=self.user).update(timezone=zone)
            for day, moment, on in ((2, time(23, 30), True), (3, time(0, 30), True), (3, time(23, 30), True),
                                    (4, time(0, 30), False)):  # fmt: skip
                with self.subTest(zone=zone, day=day, moment=moment):
                    today = datetime.combine(date(2026, 4, day), moment, tzinfo=ZoneInfo(zone))
                    today = today.astimezone(dt_timezone.utc)  # as the clock gives it
                    [row] = [row for row in self.ahead(today=today)["rows"] if row["passes"]]
                    [offer] = row["passes"]
                    self.assertEqual(offer["price"], chf("1000.00" if on else "1200.00"))
                    self.assertEqual(offer["presale_until"], "2026-04-03" if on else None)
                    self.assertEqual(offer["later_price"], chf("1200.00") if on else None)

    def test_next_seasons_ticket_where_known_else_the_one_before(self):
        TicketPrice.objects.filter(skiarea=self.area).update(valid_until=date(2026, 6, 30))
        TicketPrice.objects.filter(skiarea=self.hill).update(valid_until=date(2026, 6, 30))
        TicketPrice.objects.create(
            skiarea=self.hill, price=55, valid_from=date(2026, 7, 1), valid_until=date(2027, 6, 30)
        )
        self.next_offer(self.area, 1000)
        self.skied(self.area, 1)
        self.skied(self.hill, 1, month=2)
        found = self.ahead()
        self.assertEqual(found["verdict"], "cheapest")
        self.assertEqual(
            [(t["name"], t["low"]["amount"], t["from_last_season"]) for t in found["tickets"]],
            [("Alps", "60.00", True), ("Hill", "55.00", False)],
        )
        # Days taken from last season still take the price of this one
        self.skied(self.area, 1, year=2025)
        found = self.ahead(basis="2024-2025")
        self.assertEqual((found["basis"], found["days"], found["missing"]), ("2024-2025", 1, []))
        self.assertEqual(found["tickets"][0]["low"], chf("60.00"))

    def test_a_missing_price_is_entered_for_this_season(self):
        TicketPrice.objects.all().delete()
        self.next_offer(self.area, 100)
        self.skied(self.area, 2)
        self.assertEqual(self.ahead()["verdict"], "incomplete")
        self.price(self.area, 70, user=self.user)
        TicketPrice.objects.update(valid_from=date(2025, 7, 1), valid_until=date(2026, 6, 30))
        found = self.ahead()
        self.assertEqual((found["verdict"], found["tickets"][0]["from_last_season"]), ("cheapest", True))

    def test_next_seasons_price_without_a_rate_gives_way_to_one_with(self):
        TicketPrice.objects.all().delete()
        TicketPrice.objects.create(
            skiarea=self.area,
            price=50,
            price_currency="USD",
            valid_from=date(2026, 7, 1),
            valid_until=date(2027, 6, 30),
        )
        self.next_offer(self.area, 100)
        self.skied(self.area, 2)
        found = self.ahead()
        self.assertEqual((found["verdict"], found["missing"][0]["currency"]), ("incomplete", "USD"))
        self.price(self.area, 70, user=self.user)
        TicketPrice.objects.filter(user=self.user).update(valid_from=date(2025, 7, 1), valid_until=date(2026, 6, 30))
        found = self.ahead()
        self.assertEqual((found["verdict"], found["missing"]), ("cheapest", []))
        [ticket] = found["tickets"]
        self.assertEqual((ticket["low"], ticket["from_last_season"]), (chf("70.00"), True))
        # With a rate next season's counts again
        self.rate("USD", Decimal("0.8"))
        [ticket] = self.ahead()["tickets"]
        self.assertEqual((ticket["currency"], ticket["from_last_season"]), ("USD", False))

    def test_the_basis_without_one_asked_for_has_the_more_days(self):
        self.next_offer(self.area, 100)
        self.assertEqual(self.ahead()["basis"], SEASON)
        self.skied(self.area, 2, year=2025)
        self.skied(self.area, 1)
        found = self.ahead()
        self.assertEqual((found["basis"], found["seasons"]), ("2024-2025", [SEASON, "2024-2025"]))
        self.skied(self.area, 2, month=2)
        self.assertEqual(self.ahead()["basis"], SEASON)
        self.assertEqual(self.ahead(basis="2024-2025")["days"], 2)

    def test_no_offers_and_no_days(self):
        self.skied(self.area, 2)
        found = self.ahead()
        self.assertEqual((found["verdict"], found["rows"], found["areas"]), ("no_offers", [], []))
        self.next_offer(self.area, 100)
        found = self.ahead(basis="2024-2025")
        self.assertEqual((found["verdict"], found["rows"], found["areas"]), ("no_days", [], []))

    def test_what_can_not_be_asked(self):
        self.next_offer(self.area, 100)
        self.skied(self.area, 2)
        self.skied(self.hill, 1, year=2025)  # not of this basis
        self.skied(self.hill, 1, month=2, user=self.other)
        elsewhere = make_covered_area("Elsewhere")
        self.skied(elsewhere, 1, user=self.other)
        area = self.area.pk
        for days in (
            ["x"], [f"{area}"], [f"{area}:"], [f"{area}:-1"], [f"{area}:201"], [f"{area}:1.5"], [f" {area}:1"],
            [f"{area}:1\n"], [f"{area}:١"], [f"{area}:1", f"{area}:2"], [f"{self.hill.pk}:1"], [f"{elsewhere.pk}:1"],
            ["999999999:1"], [f"{area}:1"] * 51,
        ):  # fmt: skip
            with self.subTest(days=days):
                self.ahead(*days, status=422, basis=SEASON)
        self.ahead(basis="2023-2024", status=422)
        self.ahead(basis=NEXT, status=422)
        self.ahead(basis="2025", status=404)
        self.ahead(f"{area}:200", basis=SEASON)

    def test_at_most_250_days_in_all(self):
        self.next_offer(self.area, 100)
        self.skied(self.area, 1)
        self.skied(self.hill, 1, month=2)
        self.ahead(f"{self.area.pk}:200", f"{self.hill.pk}:50")
        self.ahead(f"{self.area.pk}:200", f"{self.hill.pk}:51", status=422)

    def test_signed_out(self):
        self.client.logout()
        self.ahead(status=401)

    @override_settings(PREMIUM_ENABLED=True)
    def test_a_limited_plan_takes_the_days_of_this_season_only(self):
        self.next_offer(self.area, 100)
        self.skied(self.area, 3, year=2025)
        self.skied(self.area, 1)
        found = self.ahead()
        self.assertEqual((found["basis"], found["seasons"]), (SEASON, [SEASON]))
        self.ahead(basis="2024-2025", status=403)

    def test_nothing_is_stored(self):
        self.next_offer(self.area, 100)
        self.skied(self.area, 2)
        with CaptureQueriesContext(connection) as context:
            self.ahead(f"{self.area.pk}:9")
        writes = [q["sql"] for q in context.captured_queries if q["sql"].split()[0] in ("INSERT", "UPDATE", "DELETE")]
        self.assertEqual([sql for sql in writes if "cost_" in sql or "activities_" in sql], [])

    def test_the_way_in(self):
        def way_in(today=TODAY):
            with self.today(today):
                return self.get("/api/v1/ticket-days", season=SEASON)["next_season"]

        self.assertFalse(way_in())
        # A day, and an offer for this season only
        self.skied(self.area, 1)
        self.offer(self.area, 100)
        self.assertFalse(way_in())
        Activity.objects.filter(user=self.user).delete()
        self.next_offer(self.area, 100)
        self.assertFalse(way_in())
        self.skied(None, 1)
        self.skied(self.area, 1, year=2024)  # two seasons back
        self.skied(self.area, 1, user=self.other)
        self.assertFalse(way_in())
        self.skied(self.area, 1, year=2025)
        self.assertTrue(way_in())
        with override_settings(PREMIUM_ENABLED=True):
            self.assertFalse(way_in())
        # A season later the offer is this season's
        self.assertFalse(way_in(at(2026, 8, 1)))


class SentencesAhead(Ahead):
    """What the page says of next season, against every price a ticket can turn out to have."""

    def test_no_sentence_is_wrong(self):
        areas = [make_covered_area(name) for name in ("Alps", "Hill", "Peak")]
        chance = random.Random(510)
        seen = set()
        for case in range(150):
            with transaction.atomic():
                with self.subTest(case):
                    seen.add(self.one(areas, chance))
                transaction.set_rollback(True)
        self.assertLessEqual({"cheapest", "close", "yours", "no_days"}, seen)

    def one(self, areas, chance):
        season = date(2026, 7, 1), date(2027, 6, 30)

        def dates():
            """All season, or a part of it: other ski days need a ticket then."""
            return chance.choice(
                [(date(2026, 11, 1), date(2027, 4, 30))] * 3
                + [(date(2027, 1, 15), date(2027, 5, 30)), (date(2026, 9, 1), date(2027, 1, 31))]
            )

        tickets = {}
        for area in areas:
            low = chance.randint(1, 6) * 10
            tickets[area.pk] = (low, low + chance.choice([0, 0, 10, 40]))
            known = chance.choice([True, False])
            self.price(area, *tickets[area.pk])
            TicketPrice.objects.filter(skiarea=area).update(
                valid_from=date(2026, 7, 1) if known else date(2025, 7, 1),
                valid_until=date(2027, 6, 30) if known else date(2026, 6, 30),
            )
        basis, taken = {}, set()
        for area in areas:
            number = chance.randint(0, 5)
            for day in chance.sample(sorted({date(2026, 1, n) for n in range(1, 29)} - taken), number):
                taken.add(day)
                basis[day] = {area.pk}
                make_activity(self.user, ski_area_id=area.pk, start_time=at(day.year, day.month, day.day))
        if not basis:
            return "nothing"

        def target(number):
            covered = chance.sample(areas, chance.randint(1, 3))
            if len(covered) == 1 and chance.random() < 0.5:
                return covered[0]
            network = self.network(f"Card {case_number()}", *covered, max_days=chance.choice([365, 365, 1, 3]))
            return network

        counter = iter(range(100))
        case_number = lambda: next(counter)  # noqa: E731
        listed = []
        for number in range(chance.randint(1, 4)):
            valid_from, valid_until = dates()
            covered = target(number)
            if PassOffer.objects.filter(
                **{"skiarea_network" if isinstance(covered, SkiAreaNetwork) else "skiarea": covered}
            ).exists():
                continue
            price = chance.randint(1, 30) * 10
            offer = self.next_offer(covered, price, valid_from=valid_from, valid_until=valid_until)
            listed.append((advisor.offer_pass(offer), price))
        own = []
        if chance.random() < 0.6:
            # Often what is listed, at another price or with other dates
            covered = chance.choice([p.skiarea or p.skiarea_network for p, _ in listed] + [target(9)])
            valid_from, valid_until = dates()
            price = chance.randint(1, 30) * 10
            own = [(self.season_pass(covered, price, valid_from=valid_from, valid_until=valid_until), price)]

        wanted = {pk: chance.choice([0, 1, 3, 6]) for pk in {a for day in basis.values() for a in day}}
        if chance.random() < 0.5:
            wanted = {}
        elif chance.random() < 0.15:
            wanted = dict.fromkeys(wanted, 0)
        found = self.ahead(*(f"{pk}:{number}" for pk, number in wanted.items()), basis=SEASON)
        planned = advisor.plan(basis, wanted, *season)

        # "With the same n days" and "With these n days"
        self.assertEqual(found["days"], len(planned))
        self.assertEqual(all(a["days"] == a["wanted"] for a in found["areas"]), len(wanted) == 0 or all(
            wanted[pk] == sum(pk in areas_ for areas_ in basis.values()) for pk in wanted))  # fmt: skip

        def cost(passes, prices):
            """One area a day; a pass with a limit is used on as many of its days as it allows."""
            total_ = sum(price for _, price in passes)
            used = Counter()
            for day, (area_id,) in sorted(planned.items()):
                for season_pass, _ in passes:
                    if season_pass.covers_day(area_id, day):
                        limit = 365 if season_pass.skiarea_id else season_pass.member_on(area_id, day).max_days
                        if used[season_pass, area_id] < limit:
                            used[season_pass, area_id] += 1
                            break
                else:
                    total_ += prices[area_id]
            return total_

        scenarios = [dict(zip(tickets, prices)) for prices in product(*tickets.values())]
        listed = [
            (SeasonPass.objects.model(
                pk=p.pk + 10**6, skiarea_id=p.skiarea_id, skiarea_network=p.skiarea_network,
                valid_from=p.valid_from, valid_until=p.valid_until), price)
            for p, price in listed
        ]  # fmt: skip
        options = [[], *([one] for one in listed)]
        options += [
            list(pair)
            for pair in combinations(listed, 2)
            if (pair[0][0].skiarea_id, pair[0][0].skiarea_network)
            != (pair[1][0].skiarea_id, pair[1][0].skiarea_network)
        ]
        if own:
            options.append(own)
        costs = [[cost(option, prices) for prices in scenarios] for option in options]

        if not planned:
            self.assertEqual((found["verdict"], found["named"]), ("no_days", []))
            return "no_days"

        def of(position):
            """The costs of what is named, by the names and figures of its row."""
            if position is None:
                return costs[-1]
            row = found["rows"][position]
            figures_ = (Decimal(row["low"]["amount"]), Decimal(row["high"]["amount"]))
            matching = [
                each
                for option, each in zip(options[: len(options) - len(own)], costs)
                if sorted(p["name"] for p in row["passes"])
                == sorted((p.skiarea or p.skiarea_network).name for p, _ in option)
            ]
            [each] = [each for each in matching if (min(each), max(each)) == figures_]
            return each

        named_ = [of(position) for position in found["named"]]
        if found["verdict"] == "cheapest":
            [winner] = named_
            for other in costs:
                self.assertTrue(all(a <= b for a, b in zip(winner, other)), ("not the cheapest", winner, other))
            return "yours" if found["named"] == [None] else "cheapest"
        self.assertEqual((found["verdict"], len(named_)), ("close", 2))
        first, second = named_
        self.assertTrue(max(min(first), min(second)) <= min(max(first), max(second)), "named as close but apart")
        for one in named_:
            self.assertFalse([other for other in costs if max(other) < min(one)], "a named one is beaten")
        return "close"
