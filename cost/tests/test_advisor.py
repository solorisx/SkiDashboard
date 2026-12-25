"""What ski days would have cost with other passes. All passes and prices are made up."""

import random
import time
from datetime import date, timedelta
from decimal import Decimal

from django.test import SimpleTestCase
from djmoney.money import Money

from cost.advisor import compare, offer_pass, offer_price, season_of, total
from cost.models import PassOffer, SeasonPass
from osm.models import SkiAreaNetwork, SkiAreaNetworkMember

A, B, C, X = 1, 2, 3, 4
FIRST, LAST = date(2025, 11, 1), date(2026, 4, 30)
RATES = {"EUR": Decimal("0.93")}


def day(number):
    return date(2026, 1, 1) + timedelta(days=number - 1)


def money(low, high=None, currency="CHF"):
    return Decimal(low), Decimal(low if high is None else high), currency


def member(area, max_days=365, valid_from=None, valid_to=None):
    return SkiAreaNetworkMember(member_id=area, max_days=max_days, valid_from=valid_from, valid_to=valid_to)


def offer(pk, area=None, members=(), valid_from=FIRST, valid_until=LAST):
    """An offer for one area, or for a network of ``members`` (area ids or member rows), loaded."""
    network = None
    if area is None:
        network = SkiAreaNetwork(pk=pk, name=f"Network {pk}")
        rows = [row if isinstance(row, SkiAreaNetworkMember) else member(row) for row in members]
        network._prefetched_objects_cache = {"members": rows}
    return SeasonPass(pk=pk, skiarea_id=area, skiarea_network=network, valid_from=valid_from, valid_until=valid_until)


def tickets(**by_area):
    """``ticket_of`` with one price all season per area, given by its letter."""
    found = {{"a": A, "b": B, "c": C, "x": X}[letter]: price for letter, price in by_area.items()}
    return lambda area, on: found.get(area)


def visits(*areas_by_day):
    return {day(number): set(areas) for number, areas in enumerate(areas_by_day, 1)}


def run(offers, prices, days, ticket_of, rates=RATES, currency="CHF"):
    return compare(offers, prices, days, ticket_of, rates, currency)


def table(found):
    return [(r.passes, str(r.low), str(r.high), r.ticket_days, len(r.unpriced)) for r in found.rows]


class Example(SimpleTestCase):
    """Two networks, one of them with a limit, a single-area pass and an area without a ticket price."""

    offers = [offer(1, members=[A, member(B, max_days=4)]), offer(2, members=[C]), offer(3, area=A)]
    prices = {1: money("1000", "1200"), 2: money("900", currency="EUR"), 3: money("700")}
    days = visits(*[[A]] * 20, *[[B]] * 6, *[[C]] * 18, [X])
    ticket_of = staticmethod(tickets(a=money("70", "90"), b=money("60"), c=money("65", currency="EUR")))

    def test_the_table(self):
        found = run(self.offers, self.prices, self.days, self.ticket_of)
        self.assertEqual(
            table(found),
            [
                ((2, 3), "1897.00", "1897.00", 7, 1),
                ((1, 2), "1957.00", "2157.00", 3, 1),
                ((3,), "2148.10", "2148.10", 25, 1),
                ((1,), "2208.10", "2408.10", 21, 1),
                ((2,), "2597.00", "2997.00", 27, 1),
                ((), "2848.10", "3248.10", 45, 1),
            ],
        )
        self.assertEqual((found.verdict, found.close, found.left_out), ("incomplete", [], ()))
        self.assertEqual(found.rows[1].counted, {1: 24, 2: 18})
        self.assertEqual(found.rows[0].unpriced, (day(45),))

    def test_the_order_of_the_input_changes_nothing(self):
        wanted = run(self.offers, self.prices, self.days, self.ticket_of)
        shuffle = random.Random(1)
        for _ in range(10):
            offers = shuffle.sample(self.offers, len(self.offers))
            days = dict(shuffle.sample(list(self.days.items()), len(self.days)))
            prices = dict(shuffle.sample(list(self.prices.items()), len(self.prices)))
            self.assertEqual(run(offers, prices, days, self.ticket_of), wanted)


class Rules(SimpleTestCase):
    def test_no_days(self):
        found = run([offer(1, area=A)], {1: money("500")}, {}, tickets())
        self.assertEqual(table(found), [((), "0.00", "0.00", 0, 0), ((1,), "500.00", "500.00", 0, 0)])
        self.assertEqual(found.verdict, "cheapest")

    def test_no_offers(self):
        found = run([], {}, visits([A], [A]), tickets(a=money("50")))
        self.assertEqual((table(found), found.verdict), ([((), "100.00", "100.00", 2, 0)], "cheapest"))

    def test_limit_of_days(self):
        row = total([offer(1, members=[member(A, max_days=4)])], {1: money("100")}, visits(*[[A]] * 6),
                    tickets(a=money("50")), {}, "CHF")  # fmt: skip
        self.assertEqual((row.ticket_days, row.counted, str(row.low)), (2, {1: 4}, "200.00"))

    def test_member_that_joins_or_leaves_within_the_season(self):
        network = offer(1, members=[member(A, valid_from=day(3)), member(B, valid_to=day(2))])
        row = total([network], {1: money("0")}, visits([A], [B], [A], [B]), tickets(a=money("50"), b=money("30")),
                    {}, "CHF")  # fmt: skip
        self.assertEqual((row.ticket_days, str(row.low)), (2, "80.00"))  # A on day 1, B on day 4

    def test_day_outside_every_pass(self):
        early = offer(1, area=A, valid_until=day(1))
        row = total([early], {1: money("10")}, visits([A], [A]), tickets(a=money("50")), {}, "CHF")
        self.assertEqual((row.ticket_days, str(row.low)), (1, "60.00"))

    def test_two_areas_half_covered_and_the_dearest_ticket(self):
        days = visits([A, B, C])
        ticket_of = tickets(a=money("99"), b=money("40", "80"), c=money("40", "60"))
        row = total([offer(1, area=A)], {1: money("0")}, days, ticket_of, {}, "CHF")
        self.assertEqual((row.ticket_days, str(row.low), str(row.high)), (1, "40.00", "80.00"))  # B, by its high
        row = total([], {}, days, ticket_of, {}, "CHF")
        self.assertEqual((str(row.low), str(row.high)), ("99.00", "99.00"))  # by the low first

    def test_one_area_of_a_day_without_a_price(self):
        row = total([], {}, visits([A, X]), tickets(a=money("50")), {}, "CHF")
        self.assertEqual((str(row.low), row.unpriced), ("50.00", ()))

    def test_no_price_at_all_is_missing_not_free(self):
        found = run([offer(1, area=A)], {1: money("20")}, visits([A], [X]), tickets(a=money("50")))
        self.assertEqual(table(found), [((1,), "20.00", "20.00", 1, 1), ((), "50.00", "50.00", 2, 1)])
        self.assertEqual(found.verdict, "incomplete")

    def test_pair_that_does_not_pay_has_no_row(self):
        offers = [offer(1, area=A), offer(2, area=B)]
        # Pass 2 costs as much as the one ticket it saves: the pair ties with pass 1 and gets no row
        found = run(offers, {1: money("10"), 2: money("50")}, visits([A], [B]), tickets(a=money("99"), b=money("50")))
        self.assertEqual([r.passes for r in found.rows], [(1,), (), (2,)])

    def test_pair_that_prices_more_days_has_a_row(self):
        offers = [offer(1, area=A), offer(2, area=X)]
        found = run(offers, {1: money("500"), 2: money("500")}, visits([A], [X]), tickets())
        self.assertIn((1, 2), [r.passes for r in found.rows])
        self.assertEqual(found.rows[-1].unpriced, ())

    def test_two_offers_for_the_same_target_are_no_pair(self):
        offers = [offer(1, area=A, valid_until=day(1)), offer(2, area=A, valid_from=day(2))]
        found = run(offers, {1: money("1"), 2: money("1")}, visits([A], [A]), tickets(a=money("50")))
        self.assertEqual([r.passes for r in found.rows], [(1,), (2,), ()])

    def test_price_zero(self):
        found = run([offer(1, area=A)], {1: money("0")}, visits([A]), tickets(a=money("0")))
        self.assertEqual(table(found), [((), "0.00", "0.00", 1, 0), ((1,), "0.00", "0.00", 0, 0)])
        self.assertEqual(found.verdict, "close")

    def test_order_by_low_and_high_then_fewer_passes_then_ids(self):
        offers = [offer(2, area=B), offer(1, area=A), offer(3, area=C)]
        prices = {1: money("60", "90"), 2: money("70", "70"), 3: money("75", "75")}
        found = run(offers, prices, {}, tickets())
        self.assertEqual([r.passes for r in found.rows], [(), (2,), (1,), (3,)])

    def test_cheapest_and_close(self):
        offers = [offer(1, area=A)]
        for ticket, verdict in (("100.01", "cheapest"), ("100", "close"), ("99", "close")):
            found = run(offers, {1: money("80", "100")}, visits([A]), tickets(a=money(ticket)))
            self.assertEqual(found.verdict, verdict, ticket)
        self.assertEqual([r.passes for r in found.close], [()])

    def test_a_later_row_that_overlaps_makes_it_close(self):
        offers = [offer(1, members=[A]), offer(2, members=[A]), offer(3, members=[A])]
        prices = {1: money("100"), 2: money("110"), 3: money("50", "200")}
        found = run(offers, prices, visits([A]), tickets(a=money("1000")))
        self.assertEqual([r.passes for r in found.rows], [(1,), (2,), (3,), ()])
        # The second row is above the first; the third, further down the list, is not
        self.assertEqual((found.verdict, [r.passes for r in found.close]), ("close", [(3,)]))

    def test_currency_without_a_rate(self):
        offers = [offer(1, area=A), offer(2, area=B)]
        prices = {1: money("10", currency="USD"), 2: money("30")}
        found = run(offers, prices, visits([A]), tickets(a=money("50", currency="USD")))
        self.assertEqual(found.left_out, (1,))
        self.assertEqual(table(found), [((), "0.00", "0.00", 1, 1), ((2,), "30.00", "30.00", 1, 1)])
        self.assertIsNone(total(offers[:1], prices, {}, tickets(), RATES, "CHF"))

    def test_result_in_another_currency(self):
        row = total([offer(1, area=A)], {1: money("93")}, visits([B]), tickets(b=money("10", currency="EUR")),
                    RATES, "EUR")  # fmt: skip
        self.assertEqual(str(row.low), "110.00")

    def test_result_currency_without_a_rate_takes_only_its_own(self):
        offers = [offer(1, area=A), offer(2, area=B)]
        prices = {1: money("10", currency="EUR"), 2: money("10")}
        found = run(offers, prices, visits([C]), tickets(c=money("50", currency="EUR")), {}, "EUR")
        self.assertEqual((found.left_out, str(found.rows[0].low)), ((2,), "50.00"))

    def test_rounded_once_at_the_end(self):
        row = total([], {}, visits([A], [A], [A]), tickets(a=money("0.01", currency="EUR")),
                    {"EUR": Decimal("0.5")}, "CHF")  # fmt: skip
        self.assertEqual(str(row.low), "0.02")  # 0.015, not three times 0.00

    def test_own_passes_at_the_price_paid(self):
        own = [SeasonPass(pk=7, skiarea_id=A, valid_from=FIRST, valid_until=LAST, price=Money("321", "CHF"))]
        row = total(own, {7: money("321")}, visits([A], [B]), tickets(b=money("50")), {}, "CHF")
        self.assertEqual((row.passes, str(row.low), row.counted), ((7,), "371.00", {7: 1}))


class Offers(SimpleTestCase):
    def listed(self, **values):
        defaults = dict(pk=5, skiarea_id=A, price=Money("800", "EUR"), valid_from=FIRST, valid_until=LAST)
        return PassOffer(**{**defaults, **values})

    def test_offer_as_a_pass(self):
        made = offer_pass(self.listed())
        self.assertEqual((made.pk, made.skiarea_id, made.skiarea_network, made.user_id), (5, A, None, None))
        self.assertTrue(made.covers_day(A, FIRST))
        self.assertFalse(made.covers_day(A, LAST + timedelta(days=1)))

    def test_offer_of_a_network(self):
        network = offer(9, members=[B]).skiarea_network
        made = offer_pass(self.listed(skiarea_id=None, skiarea_network=network))
        self.assertTrue(made.covers_day(B, FIRST))
        self.assertFalse(made.covers_day(A, FIRST))

    def test_price_with_and_without_pre_sale(self):
        plain = self.listed()
        self.assertEqual(offer_price(plain), money("800", currency="EUR"))
        early = self.listed(presale_price=Decimal("700"), presale_until=day(10))
        for on, amount in ((None, "700"), (day(9), "700"), (day(10), "700"), (day(11), "800")):
            self.assertEqual(offer_price(early, on), money(amount, currency="EUR"), on)

    def test_season_of(self):
        def year(first, last, start=(7, 1)):
            return season_of(self.listed(valid_from=first, valid_until=last), *start)

        self.assertEqual(year(FIRST, LAST), 2025)
        self.assertEqual(year(date(2026, 5, 1), date(2027, 4, 30)), 2026)
        self.assertEqual(year(date(2026, 6, 30), date(2026, 7, 2)), 2026)  # middle: the first day of a season
        self.assertEqual(year(date(2026, 6, 29), date(2026, 7, 1)), 2025)
        self.assertEqual(year(date(2026, 1, 1), date(2026, 12, 31), (1, 1)), 2026)


class Speed(SimpleTestCase):
    def test_twelve_offers_of_a_hundred_areas_and_120_days(self):
        areas = range(1, 101)
        offers = [offer(pk, members=[member(a, max_days=30 if a % 10 == pk % 10 else 365) for a in areas])
                  for pk in range(1, 13)]  # fmt: skip
        prices = {pk: money(str(500 + pk)) for pk in range(1, 13)}
        days = {day(n): {1 + n * 7 % 100} for n in range(120)}
        start = time.perf_counter()
        found = run(offers, prices, days, lambda area, on: money("60", "80"))
        self.assertLess(time.perf_counter() - start, 1)
        self.assertEqual(sum(len(r.passes) < 2 for r in found.rows), 13)
