"""The season pass verdict: the case table, the assignment of days to passes and the ticket prices."""

from datetime import date, timedelta
from decimal import Decimal
from itertools import count

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from djmoney.money import Money

from cost.models import SeasonPass, TicketPrice, user_season_passes
from cost.verdict import assign, day_ticket, ticket_prices, verdict
from osm.models import SkiArea, SkiAreaNetwork, SkiAreaNetworkMember

_ids = count(9_100_000_001)
FIRST, LAST = date(2025, 11, 1), date(2026, 4, 30)
TODAY = date(2026, 1, 31)


def chf(amount):
    return Money(Decimal(amount), "CHF")


def day(number):
    return date(2026, 1, 1) + timedelta(days=number - 1)


def number(on):
    """The inverse of ``day``."""
    return (on - day(1)).days + 1


def judge(price, tickets, today=TODAY):
    """``tickets``: one per day; None is missing, a string is CHF."""
    dated = [(day(n), chf(t) if isinstance(t, str) else t) for n, t in enumerate(tickets, 1)]
    return verdict(chf(price), dated, FIRST, LAST, today)


class Cases(SimpleTestCase):
    def test_no_days(self):
        for today, state in ((date(2025, 10, 1), "not_started"), (TODAY, "no_days")):
            found = judge("100", [], today)
            self.assertEqual((found.state, found.saving, found.tickets, found.cost_per_day), (state, None, None, None))
        found = judge("100", [], date(2026, 5, 1))
        self.assertEqual((found.state, found.saving), ("not_paid_off", chf("-100")))

    def test_first_and_last_day_of_the_pass(self):
        self.assertEqual(judge("100", [], FIRST).state, "no_days")
        self.assertEqual(judge("100", [], LAST).state, "no_days")

    def test_paid_off_with_exactly_the_price(self):
        found = judge("180", ["60"] * 3)
        self.assertEqual((found.state, found.paid_off_day, found.paid_off_on), ("paid_off", 3, day(3)))
        self.assertEqual((found.saving, found.at_latest), (chf("0"), False))

    def test_paid_off_with_a_day_more(self):
        found = judge("180", ["60"] * 4)
        self.assertEqual((found.state, found.paid_off_day, found.saving), ("paid_off", 3, chf("60")))
        self.assertEqual((found.days, found.cost_per_day, found.tickets), (4, chf("45.00"), chf("240")))

    def test_one_short(self):
        found = judge("181", ["60"] * 3)
        self.assertEqual((found.state, found.more_days, found.saving), ("open", 1, chf("-1")))

    def test_open_until_the_last_day_then_not_paid_off(self):
        for today in (TODAY, LAST):
            found = judge("420", ["58"] * 4, today)
            self.assertEqual((found.state, found.saving, found.more_days), ("open", chf("-188"), 4))
        found = judge("420", ["58"] * 4, date(2026, 5, 1))
        self.assertEqual((found.state, found.saving, found.more_days), ("not_paid_off", chf("-188"), None))

    def test_long_season(self):
        found = judge("980", ["67"] * 18)
        self.assertEqual((found.state, found.paid_off_day, found.saving), ("paid_off", 15, chf("226")))
        self.assertEqual(found.cost_per_day, chf("54.44"))

    def test_unpriced(self):
        found = judge("690", [None] * 6)
        self.assertEqual((found.state, found.unpriced_days), ("unpriced", 6))
        self.assertEqual((found.break_even_ticket, found.tickets, found.saving), (chf("115.00"), None, None))
        # Also after the pass has ended
        self.assertEqual(judge("690", [None] * 6, date(2026, 5, 1)).state, "unpriced")

    def test_paid_off_at_the_latest(self):
        found = judge("200", [None, "100", "100"])
        self.assertEqual((found.state, found.paid_off_day, found.at_latest), ("paid_off", 3, True))
        self.assertEqual((found.saving, found.unpriced_days), (chf("0"), 1))

    def test_a_gap_after_the_day_it_paid_off(self):
        found = judge("200", ["100", "100", None])
        self.assertEqual((found.state, found.paid_off_day, found.at_latest), ("paid_off", 2, False))
        self.assertEqual(found.unpriced_days, 1)

    def test_another_currency_is_missing(self):
        found = judge("300", ["100", None, Money(Decimal("100"), "EUR")])
        self.assertEqual((found.state, found.unpriced_days, found.tickets), ("unpriced", 2, chf("100")))
        self.assertEqual(found.break_even_ticket, chf("100.00"))

    def test_free_pass(self):
        found = judge("0", ["60"])
        self.assertEqual((found.state, found.paid_off_day), ("paid_off", 1))

    def test_free_tickets(self):
        found = judge("100", ["0"])
        self.assertEqual((found.state, found.more_days, found.tickets), ("open", None, chf("0")))

    def test_cents(self):
        found = judge("100", ["33.33"] * 3)
        self.assertEqual((found.state, found.more_days, found.saving), ("open", 1, chf("-0.01")))
        found = judge("100", ["33.34"] * 3)
        self.assertEqual((found.state, found.paid_off_day), ("paid_off", 3))

    def test_rounding(self):
        # A day's cost rounds half to even, what is still needed rounds up
        self.assertEqual(judge("1", [None] * 8).cost_per_day, chf("0.12"))
        self.assertEqual(judge("3", [None] * 8).cost_per_day, chf("0.38"))
        self.assertEqual(judge("100", [None] * 3).break_even_ticket, chf("33.34"))
        self.assertEqual(judge("250", ["100"]).more_days, 2)


class Assignment(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("u")
        self.a, self.b, self.x = (SkiArea.objects.create(osm_id=next(_ids), name=n) for n in "ABX")

    def network(self, *members, start=FIRST, name=None):
        """``members``: (area, extra fields)."""
        network = SkiAreaNetwork.objects.create(name=name or f"Net {next(_ids)}")
        for area, fields in members:
            SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area, **fields)
        return self.season_pass(skiarea_network=network, valid_from=start)

    def season_pass(self, valid_from=FIRST, valid_until=LAST, **covered):
        return SeasonPass.objects.create(
            user=self.user, valid_from=valid_from, valid_until=valid_until, price=100, **covered
        )

    def assign(self, *visits):
        counted, elsewhere, _ = assign(user_season_passes(self.user), [(day(n), area.pk) for n, area in visits])
        return (
            {pk: {number(d): areas for d, areas in days.items()} for pk, days in counted.items()},
            {pk: {number(d) for d in days} for pk, days in elsewhere.items()},
        )

    def test_the_prototype_case(self):
        network = self.network((self.a, {}), (self.b, {"max_days": 2}))
        single = self.season_pass(skiarea=self.a)
        a, b, x = self.a, self.b, self.x
        counted, elsewhere = self.assign((1, a), (2, b), (3, b), (4, b), (5, a), (5, b), (6, x))
        self.assertEqual(counted, {single.pk: {1: {a.pk}, 5: {a.pk}}, network.pk: {2: {b.pk}, 3: {b.pk}}})
        self.assertEqual(elsewhere, {network.pk: {1, 5}})

    def test_a_day_in_two_areas_counts_for_one_pass(self):
        network = self.network((self.a, {}), (self.b, {}))
        single = self.season_pass(skiarea=self.a)
        counted, elsewhere = self.assign((1, self.a), (1, self.b))
        self.assertEqual(counted, {single.pk: {1: {self.a.pk}}})
        self.assertEqual(elsewhere, {network.pk: {1}})

    def test_a_day_in_two_areas_of_one_pass(self):
        network = self.network((self.a, {}), (self.b, {}))
        counted, _ = self.assign((1, self.a), (1, self.b))
        self.assertEqual(counted, {network.pk: {1: {self.a.pk, self.b.pk}}})

    def test_earlier_start_then_id(self):
        later = self.season_pass(skiarea=self.a, valid_from=date(2025, 12, 1))
        earlier = self.season_pass(skiarea=self.a)
        same = self.season_pass(skiarea=self.a)
        counted, elsewhere = self.assign((1, self.a))
        self.assertEqual(list(counted), [earlier.pk])
        self.assertEqual(elsewhere, {same.pk: {1}, later.pk: {1}})

    def test_single_area_before_an_earlier_network(self):
        self.network((self.a, {}), start=date(2025, 10, 1))
        single = self.season_pass(skiarea=self.a)
        self.assertEqual(list(self.assign((1, self.a))[0]), [single.pk])

    def test_max_days_is_per_member_and_365_or_0_is_no_limit(self):
        network = self.network((self.a, {"max_days": 1}), (self.b, {"max_days": 0}), (self.x, {"max_days": 365}))
        counted, _ = self.assign(*((n, area) for n in (1, 2) for area in (self.a, self.b, self.x)))
        a, b, x = self.a.pk, self.b.pk, self.x.pk
        self.assertEqual(counted[network.pk], {1: {a, b, x}, 2: {b, x}})

    def test_365_days_are_no_limit_also_on_a_longer_pass(self):
        network = self.network((self.a, {"max_days": 365}))
        SeasonPass.objects.filter(pk=network.pk).update(valid_until=day(400))
        counted, _ = self.assign(*((n, self.a) for n in range(1, 368)))
        self.assertEqual(len(counted[network.pk]), 367)

    def test_two_visits_of_an_area_on_a_day_use_one_day(self):
        network = self.network((self.a, {"max_days": 2}))
        counted, _ = self.assign((1, self.a), (1, self.a), (2, self.a), (3, self.a))
        self.assertEqual(list(counted[network.pk]), [1, 2])

    def test_a_used_up_day_goes_to_the_next_pass(self):
        first = self.network((self.a, {"max_days": 1}))
        second = self.network((self.a, {}), start=date(2025, 12, 1))
        counted, _ = self.assign((1, self.a), (2, self.a))
        self.assertEqual(list(counted[first.pk]), [1])
        self.assertEqual(list(counted[second.pk]), [2])

    def test_max_days_goes_by_the_date_not_by_the_order_of_the_visits(self):
        network = self.network((self.a, {"max_days": 2}))
        counted, _ = self.assign((3, self.a), (1, self.a), (2, self.a))
        self.assertEqual(list(counted[network.pk]), [1, 2])

    def test_first_and_last_day(self):
        single = self.season_pass(skiarea=self.a, valid_from=day(2), valid_until=day(3))
        counted, _ = self.assign(*((n, self.a) for n in (1, 2, 3, 4)))
        self.assertEqual(list(counted[single.pk]), [2, 3])

    def test_a_member_that_left(self):
        network = self.network((self.a, {"valid_to": day(2)}), (self.b, {"valid_from": day(3)}))
        counted, _ = self.assign(*((n, area) for n in (1, 2, 3) for area in (self.a, self.b)))
        a, b = self.a.pk, self.b.pk
        self.assertEqual(counted[network.pk], {1: {a}, 2: {a}, 3: {b}})


class Tickets(TestCase):
    def setUp(self):
        self.user, self.other = User.objects.create_user("u"), User.objects.create_user("o")
        self.a, self.b = (SkiArea.objects.create(osm_id=next(_ids), name=n) for n in "AB")

    def price(self, amount, area=None, user=None, currency="CHF", start=FIRST, end=LAST):
        TicketPrice.objects.create(
            skiarea=area or self.a, price=Money(amount, currency), user=user, valid_from=start, valid_until=end
        )

    def of(self, area=None, on=TODAY):
        area = area or self.a
        found = ticket_prices(self.user, [self.a.pk, self.b.pk])(area.pk, on)
        return found and found.price

    def test_own_before_general_and_never_another_users(self):
        self.price(99, user=self.other)
        self.assertIsNone(self.of())
        self.price(60)
        self.assertEqual(self.of(), chf("60"))
        self.price(50, user=self.user)
        self.assertEqual(self.of(), chf("50"))

    def test_of_overlapping_prices_the_older_row_counts(self):
        self.price(60)
        self.price(70)
        # A changed row comes last from the database unless the query orders
        first = TicketPrice.objects.order_by("pk").first()
        TicketPrice.objects.filter(pk=first.pk).update(price=Money(65, "CHF"))
        self.assertEqual(self.of(), chf("65"))

    def test_validity_days(self):
        self.price(60)
        self.price(50, user=self.user, start=day(2), end=day(3))
        self.assertEqual([self.of(on=day(n)) for n in (1, 2, 3, 4)], [chf("60"), chf("50"), chf("50"), chf("60")])
        self.assertIsNone(self.of(on=FIRST - timedelta(days=1)))
        self.assertIsNone(self.of(on=LAST + timedelta(days=1)))

    def test_dearest_known_of_the_day(self):
        self.price(60)
        price_of = ticket_prices(self.user, [self.a.pk, self.b.pk])
        both = [self.a.pk, self.b.pk]
        self.assertEqual(day_ticket(both, TODAY, price_of, chf(0).currency).ticket, chf("60"))  # B has none
        self.price(75, area=self.b)
        price_of = ticket_prices(self.user, both)
        self.assertEqual(day_ticket(both, TODAY, price_of, chf(0).currency).ticket, chf("75"))

    def test_another_currency_is_not_converted(self):
        self.price(60)
        self.price(90, area=self.b, currency="EUR")
        both = [self.a.pk, self.b.pk]
        price_of = ticket_prices(self.user, both)
        self.assertEqual(day_ticket(both, TODAY, price_of, chf(0).currency).ticket, chf("60"))
        self.assertIsNone(day_ticket([self.b.pk], TODAY, price_of, chf(0).currency).ticket)

    def test_an_own_price_in_another_currency_is_not_replaced_by_the_general_one(self):
        self.price(60)
        self.price(55, user=self.user, currency="EUR")
        price_of = ticket_prices(self.user, [self.a.pk])
        self.assertIsNone(day_ticket([self.a.pk], TODAY, price_of, chf(0).currency).ticket)


class Ranges(SimpleTestCase):
    """A day in ``ranged`` counts its lowest price."""

    def judge(self, price, tickets, ranged, today=TODAY):
        dated = [(day(n), chf(t) if isinstance(t, str) else t) for n, t in enumerate(tickets, 1)]
        return verdict(chf(price), dated, FIRST, LAST, today, {day(n) for n in ranged})

    def test_each_state_keeps_its_amounts(self):
        cases = (
            ("180", ["60"] * 4, TODAY, "paid_off"),
            ("420", ["58"] * 4, TODAY, "open"),
            ("420", ["58"] * 4, date(2026, 5, 1), "not_paid_off"),
            ("690", [None, "58"], TODAY, "unpriced"),
        )
        for price, tickets, today, state in cases:
            with self.subTest(state):
                exact = self.judge(price, tickets, [], today)
                found = self.judge(price, tickets, [2], today)
                self.assertEqual((exact.state, exact.from_lowest, found.from_lowest), (state, False, True))
                changed = {"from_lowest": True, "at_latest": found.paid_off_on is not None}
                self.assertEqual(vars(found), {**vars(exact), **changed})

    def test_up_to_the_day_it_paid_off_it_is_at_the_latest(self):
        for ranged in (1, 3):
            found = self.judge("180", ["60"] * 4, [ranged])
            self.assertEqual((found.paid_off_day, found.at_latest, found.from_lowest), (3, True, True))

    def test_after_the_day_it_paid_off_it_is_not(self):
        found = self.judge("180", ["60"] * 4, [4])
        self.assertEqual((found.paid_off_day, found.at_latest, found.from_lowest), (3, False, True))

    def test_a_ticket_that_is_not_counted_has_no_say(self):
        for ticket in (None, Money(60, "EUR")):
            found = self.judge("180", ["60", ticket], [2])
            self.assertEqual(found.from_lowest, False)


class RangedTickets(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a@example.com")
        self.a, self.b = (SkiArea.objects.create(osm_id=next(_ids), name=n) for n in "AB")

    def ticket(self, skiarea, price, high=None, user=None, currency="CHF"):
        return TicketPrice.objects.create(
            skiarea=skiarea,
            price=Money(Decimal(price), currency),
            price_high=high,
            user=user,
            valid_from=FIRST,
            valid_until=LAST,
        )

    def found(self, currency="CHF"):
        price_of = ticket_prices(self.user, [self.a.pk, self.b.pk])
        return day_ticket({self.a.pk, self.b.pk}, TODAY, price_of, currency)

    def test_the_dearest_area_is_chosen_by_its_lowest_price(self):
        self.ticket(self.a, 65, 89)
        self.ticket(self.b, 70)
        self.assertEqual((self.found().ticket, self.found().ticket_high), (chf("70"), chf("89")))

    def test_an_own_price_beside_a_range(self):
        self.ticket(self.a, 70, user=self.user)
        self.ticket(self.b, 65, 89)
        found = self.found()
        self.assertEqual((found.source, found.ticket, found.ticket_high), ("own", chf("70"), chf("89")))

    def test_a_range_that_ends_below_the_ticket(self):
        self.ticket(self.a, 90)
        self.ticket(self.b, 65, 89)
        self.assertEqual((self.found().ticket, self.found().ticket_high), (chf("90"), None))

    def test_at_the_same_lowest_price_the_higher_range(self):
        self.ticket(self.a, 65)
        self.ticket(self.b, 65, 89)
        self.assertEqual((self.found().ticket, self.found().ticket_high), (chf("65"), chf("89")))

    def test_the_users_own_price_is_exact_and_without_it_the_range_is_back(self):
        self.ticket(self.a, 65, 89)
        own = self.ticket(self.a, 65, user=self.user)
        self.assertEqual((self.found().source, self.found().ticket_high), ("own", None))
        own.delete()
        self.assertEqual((self.found().source, self.found().ticket_high), ("listed", chf("89")))

    def test_both_ends_the_same_is_one_price(self):
        self.ticket(self.a, 65, 65)
        self.assertIsNone(self.found().ticket_high)

    def test_a_range_in_another_currency(self):
        self.ticket(self.a, 60, 80, currency="EUR")
        found = self.found()
        self.assertEqual((found.ticket, found.ticket_high), (None, None))
        self.assertEqual((found.other_ticket, found.other_ticket_high), (Money(60, "EUR"), Money(80, "EUR")))
