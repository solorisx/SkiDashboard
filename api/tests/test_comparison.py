"""``GET /api/v1/pass-comparison`` over HTTP, on invented areas and made-up prices."""

import random
from datetime import date, timedelta
from decimal import Decimal

from django.db import connection, reset_queries
from django.test import SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from api.comparison import _named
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
