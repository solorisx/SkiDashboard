"""The public season pass calculator. All passes, areas and prices are made up."""

import re
from datetime import date, datetime, timezone as dt_timezone
from decimal import Decimal
from itertools import combinations
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from cost import advisor, calculator
from cost.calculator import Listed
from cost.models import ComparisonRate, PassOffer, TicketPrice
from cost.verdict import next_season_price, ticket_prices
from osm.models import SkiArea, SkiAreaNetwork, SkiAreaNetworkMember

FIRST, LAST = date(2027, 11, 1), date(2028, 4, 30)
PRESALE_UNTIL = date(2027, 4, 30)
NOW = datetime(2027, 3, 10, 12, tzinfo=dt_timezone.utc)


def make_area(osm_id, name):
    return SkiArea.objects.create(osm_id=osm_id, name=name, country="CH")


def make_network(name, *areas, **limit):
    network = SkiAreaNetwork.objects.create(name=name)
    for area in areas:
        SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area, **limit)
    return network


def make_offer(target, price, **fields):
    key = "skiarea" if isinstance(target, SkiArea) else "skiarea_network"
    fields = {"valid_from": FIRST, "valid_until": LAST, **fields}
    return PassOffer.objects.create(price=price, **{key: target}, **fields)


def make_ticket(area, price, high=None, year=2027, **fields):
    fields = {"valid_from": date(year, 7, 1), "valid_until": date(year + 1, 6, 30), **fields}
    return TicketPrice.objects.create(skiarea=area, price=price, price_high=high, **fields)


class CalculatorTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.marmot = make_area(1, "Marmot Alp")
        cls.larch = make_area(2, "Larch Ridge")
        cls.two = make_network("Two Peaks Card", cls.marmot, cls.larch)
        cls.two_offer = make_offer(cls.two, 850)
        cls.marmot_offer = make_offer(cls.marmot, 700, presale_price=600, presale_until=PRESALE_UNTIL)
        make_ticket(cls.marmot, 70)
        make_ticket(cls.larch, 60)

    def setUp(self):
        cache.clear()
        patcher = mock.patch("django.utils.timezone.now", return_value=NOW)
        self.now = patcher.start()
        self.addCleanup(patcher.stop)

    def get(self, query="", status=200):
        response = self.client.get(f"{reverse('season_pass_calculator')}?{query}")
        self.assertEqual(response.status_code, status)
        return response

    def result(self, *wanted):
        return self.get("&".join(f"in={area.pk}:{days}" for area, days in wanted)).context["result"]

    def rows(self, result):
        return {row["name"]: row for row in result["rows"]}


class PageTests(CalculatorTestCase):
    def test_bare_page_lists_the_passes_and_can_be_found(self):
        response = self.get()
        for text in (
            "Which season pass pays off for you?",
            "Season passes for 2027/28",
            "Two Peaks Card",
            "CHF\xa0600 until 30 Apr 2027, then CHF\xa0700",
            "Slopelog doesn't sell passes.",
            '<meta name="description"',
            f'href="{reverse("coverage_passes")}"',
        ):
            self.assertContains(response, text)
        self.assertContains(response, '<link rel="canonical" href="http://testserver/season-pass-calculator/">')
        self.assertNotContains(response, "noindex")
        self.assertNotContains(response, "csrfmiddlewaretoken")
        self.assertEqual(list(response.cookies), [])

    def test_the_list_of_passes_links_here(self):
        response = self.client.get(reverse("coverage_passes"))
        self.assertContains(response, f'href="{reverse("season_pass_calculator")}"')

    def test_a_result_is_not_indexed_and_points_to_the_bare_page(self):
        response = self.get(f"in={self.marmot.pk}:5")
        self.assertContains(response, '<meta name="robots" content="noindex">')
        self.assertContains(response, '<link rel="canonical" href="http://testserver/season-pass-calculator/">')

    def test_signed_in(self):
        self.client.force_login(User.objects.create_user("skier", "skier@example.com", "pw"))
        response = self.get(f"in={self.marmot.pk}:5")
        self.assertIsNotNone(response.context["result"])
        self.assertNotContains(response, "Create account")

    def test_only_copying_needs_the_script(self):
        response = self.get(f"in={self.marmot.pk}:5")
        script = '<script src="/static/js/calculator.js" defer></script>'
        self.assertContains(response, script, html=True)
        self.assertContains(response, "<script src", count=1)
        # Shown by the script alone
        self.assertContains(response, '<div class="copy" hidden>')
        self.assertContains(response, 'role="status" data-copied="Copied"')
        self.assertContains(response, 'method="get"')
        self.assertNotRegex(response.content.decode(), r"\son[a-z]+=")
        self.assertNotContains(self.get(), "<script src")

    def test_the_script_shows_the_button_only_with_a_clipboard(self):
        script = (Path(settings.BASE_DIR) / "static/js/calculator.js").read_text()
        self.assertLess(script.index("!navigator.clipboard"), script.index("box.hidden = false"))

    def test_only_get_and_head(self):
        self.assertEqual(self.client.post(reverse("season_pass_calculator")).status_code, 405)

    def test_no_offers_at_all(self):
        PassOffer.objects.all().delete()
        for query in ("", "in=1:5"):
            self.assertContains(self.get(query), "No season pass prices are listed yet.")

    def test_passes_only_offered_the_season_before_are_named(self):
        old = make_network("Old Card", self.marmot)
        make_offer(old, 500, valid_from=date(2026, 11, 1), valid_until=date(2027, 4, 30))
        make_offer(self.two, 777, valid_from=date(2026, 11, 1), valid_until=date(2027, 4, 30))
        response = self.get()
        self.assertContains(response, "No price yet for: Old Card")
        self.assertNotContains(response, "CHF\xa0777")


class FormTests(CalculatorTestCase):
    def test_redirects_to_one_sorted_address_with_the_same_area_added_up(self):
        a, b = self.marmot.pk, self.larch.pk
        query = f"area={b}&days=3&area={a}&days=5&area={b}&days=2&area=&days="
        response = self.get(query, status=302)
        entries = "&".join(f"in={entry}" for entry in sorted([f"{a}:5", f"{b}:5"]))
        self.assertEqual(response["Location"], f"{reverse('season_pass_calculator')}?{entries}#result")
        self.assertEqual(list(response.cookies), [])

    def test_the_address_alone_gives_the_same_result(self):
        location = self.get(f"area={self.marmot.pk}&days=5", status=302)["Location"]
        first = self.client.get(location).context["result"]
        self.client.cookies.clear()
        cache.clear()
        self.assertEqual(self.client.get(location).context["result"], first)

    def test_the_form_keeps_what_was_chosen_with_one_empty_row(self):
        response = self.get(f"in={self.marmot.pk}:5&in={self.larch.pk}:2")
        self.assertEqual(
            [(row["area"], row["days"]) for row in response.context["rows"]],
            [(self.larch.pk, 2), (self.marmot.pk, 5), (None, "")],
        )

    def test_no_more_than_8_rows(self):
        areas = [make_area(10 + number, f"Area {number}") for number in range(8)]
        for area in areas:
            make_offer(area, 100)
        response = self.get("&".join(f"in={area.pk}:1" for area in areas))
        self.assertEqual(len(response.context["rows"]), 8)

    def test_refused(self):
        a = self.marmot.pk
        too_many = "&".join(f"in={number}:1" for number in range(1, 10))
        cases = [
            "in=",
            "in=x:1",
            f"in={a}",
            f"in={a}:0",
            f"in={a}:101",
            f"in={a}:60&in={a}:60",
            f"in={a}:-1",
            f"in={a}:1.5",
            f"in={a}:" + "9" * 5000,
            "in=" + "9" * 5000 + ":1",
            f"in={a}:%D9%A5",  # not an ASCII digit
            f"in={a}:100&in={self.larch.pk}:51",
            too_many,
            "&".join([f"in={a}:1"] * 17),
            "area=&days=",
            f"area={a}&days=",
            "area=&days=5",
            f"area={a}&days=abc",
            "&".join([f"area={a}&days=1"] * 500),
        ]
        for query in cases:
            with self.subTest(query[:60]):
                cache.clear()
                response = self.get(query, status=400)
                self.assertIsNone(response.context["result"])
                self.assertContains(response, 'role="alert"', status_code=400)
                self.assertContains(response, "<form", status_code=400)

    def test_refused_inputs_stay_in_the_form(self):
        a, b = self.marmot.pk, self.larch.pk
        for query in (f"in={a}:100&in={b}:51", f"area={a}&days=100&area={b}&days=51"):
            rows = self.get(query, status=400).context["rows"]
            self.assertEqual([(row["area"], row["days"]) for row in rows[:2]], [(a, "100"), (b, "51")])

    def test_the_limits_themselves_are_taken(self):
        self.get(f"in={self.marmot.pk}:100&in={self.larch.pk}:50")

    def test_an_unknown_area_is_left_out_and_said(self):
        response = self.get(f"in={self.marmot.pk}:5&in=999999:3")
        self.assertContains(response, "left out")
        self.assertEqual([ticket["name"] for ticket in response.context["result"]["tickets"]], ["Marmot Alp"])
        response = self.get("in=999999:3")
        self.assertContains(response, "left out")
        self.assertIsNone(response.context["result"])


class AmountTests(CalculatorTestCase):
    def test_amounts_are_those_of_the_advisor(self):
        wanted = {self.marmot.pk: 10, self.larch.pk: 5}
        days = advisor.plan({}, wanted, date(2027, 7, 1), date(2028, 6, 30))
        price_of = next_season_price(ticket_prices(None, list(wanted)), date(2027, 7, 1), {"CHF"})
        offers = [self.two_offer, self.marmot_offer]
        expected = advisor.compare(
            [advisor.offer_pass(offer) for offer in offers],
            {offer.pk: advisor.offer_price(offer, calculator.today()) for offer in offers},
            days,
            lambda area, day: (price_of(area, day).price.amount,) * 2 + ("CHF",),
            {},
            "CHF",
        )
        names = {self.two_offer.pk: "Two Peaks Card", self.marmot_offer.pk: "Marmot Alp"}
        want = [
            (
                " + ".join(sorted(names[pk] for pk in row.passes)) or "Day tickets only",
                calculator.money("CHF", row.low),
            )
            for row in expected.rows
        ]
        result = self.result((self.marmot, 10), (self.larch, 5))
        self.assertEqual([(row["name"], row["cost"]) for row in result["rows"]], want)
        self.assertEqual(result["head"]["title"], "Two Peaks Card would be cheapest")
        self.assertEqual(result["head"]["tickets"], "CHF\xa01\u202f000")
        row = self.rows(result)["Two Peaks Card"]
        self.assertEqual(row["covers"], "Covers 15 of your 15 days")
        # 850 for tickets worth 1000 on 15 days
        self.assertEqual(row["after"], "Pays off after 13 days")
        self.assertEqual(row["saves"], "Saves day tickets for CHF\xa01\u202f000")
        self.assertEqual(row["bar"], {"low": "100.00", "high": "100.00", "price": "85.00"})

    def test_presale_before_on_and_after_its_last_day_in_zurich(self):
        for now, price in [
            (datetime(2027, 4, 29, 12, tzinfo=dt_timezone.utc), "1\u202f"),
            (datetime(2027, 4, 30, 21, 59, tzinfo=dt_timezone.utc), "1\u202f"),
            (datetime(2027, 4, 30, 22, 0, tzinfo=dt_timezone.utc), None),  # 1 May in Zurich
            (datetime(2027, 5, 2, 12, tzinfo=dt_timezone.utc), None),
        ]:
            with self.subTest(now):
                self.now.return_value = now
                row = self.rows(self.result((self.marmot, 10)))["Marmot Alp"]
                self.assertEqual(row["cost"], f"CHF\xa0{600 if price else 700}")
                self.assertIn("until" if price else "CHF\xa0700", row["prices"][0][1])
                self.assertEqual("until" in row["prices"][0][1], bool(price))

    def test_ticket_of_a_year_before_is_taken_and_said(self):
        TicketPrice.objects.filter(skiarea=self.larch).delete()
        make_ticket(self.larch, 55, year=2026)
        response = self.get(f"in={self.marmot.pk}:2&in={self.larch.pk}:2")
        tickets = {ticket["name"]: ticket["season"] for ticket in response.context["result"]["tickets"]}
        self.assertEqual(tickets, {"Larch Ridge": "2026/27", "Marmot Alp": None})
        self.assertContains(response, "price of 2026/27")

    def test_a_range(self):
        TicketPrice.objects.filter(skiarea=self.marmot).delete()
        make_ticket(self.marmot, 65, 89)
        response = self.get(f"in={self.marmot.pk}:12")
        result = response.context["result"]
        self.assertEqual(result["tickets"][0]["price"], "CHF\xa065 to 89")
        self.assertEqual(result["head"]["tickets"], "CHF\xa0780 to 1\u202f068")
        # 600 at 89 a day, and at 65
        self.assertEqual(self.rows(result)["Marmot Alp"]["after"], "Pays off after 7 to 10 days")
        self.assertContains(response, "at most")

    def test_a_missing_ticket(self):
        TicketPrice.objects.filter(skiarea=self.larch).delete()
        response = self.get(f"in={self.marmot.pk}:10&in={self.larch.pk}:5")
        result = response.context["result"]
        self.assertEqual(result["head"]["title"], "A day-ticket price is missing")
        self.assertIn("No price for: Larch Ridge.", result["head"]["cost"])
        self.assertFalse(any(row["cheapest"] for row in result["rows"]))
        rows = self.rows(result)
        self.assertEqual(rows["Marmot Alp"]["cost"], "at least CHF\xa0600")
        self.assertEqual(rows["Marmot Alp"]["after"], "Pays off after 9 days")  # all covered days have a price
        self.assertIsNone(rows["Two Peaks Card"]["after"])
        self.assertEqual(result["rows"][-1]["name"], "Day tickets only")
        self.assertContains(response, "No price")

    def test_nothing_covered_has_no_day_to_pay_off(self):
        other = make_area(3, "Chamois Bowl")
        make_offer(other, 300)
        make_ticket(other, 50)
        row = self.rows(self.result((self.marmot, 5), (other, 1))).get("Chamois Bowl")
        self.assertIsNotNone(row)
        self.assertEqual(row["covers"], "Covers 1 of your 6 days")
        row = self.rows(self.result((self.marmot, 5)))["Chamois Bowl"]
        self.assertIsNone(row["after"])

    def test_no_day_to_pay_off_beyond_the_limit_of_days(self):
        PassOffer.objects.all().delete()
        few = make_network("Few Days Card", self.marmot, max_days=3)
        make_offer(few, 500)
        # 500 against 210 for the three days it can ever cover
        row = self.rows(self.result((self.marmot, 10)))["Few Days Card"]
        self.assertEqual(row["after"], "Doesn't pay off within the limit of days")
        PassOffer.objects.update(price=200)
        row = self.rows(self.result((self.marmot, 10)))["Few Days Card"]
        self.assertEqual(row["after"], "Pays off after 3 days")
        # A range: within the limit at the highest ticket only
        TicketPrice.objects.filter(skiarea=self.marmot).update(price=50, price_high=100)
        row = self.rows(self.result((self.marmot, 10)))["Few Days Card"]
        self.assertEqual(row["after"], "Pays off after 2 days, or not within the limit of days")

    def test_a_limit_at_one_area_only_leaves_the_day_to_pay_off(self):
        PassOffer.objects.all().delete()
        card = make_network("Half Card", self.marmot, max_days=3)
        SkiAreaNetworkMember.objects.create(ski_area_network=card, member=self.larch)
        make_offer(card, 900)
        row = self.rows(self.result((self.marmot, 3), (self.larch, 2)))["Half Card"]
        self.assertRegex(row["after"], r"^Pays off after \d+ days$")

    def test_a_ticket_of_this_season_for_some_days_is_not_said_to_be_older(self):
        TicketPrice.objects.filter(skiarea=self.marmot).delete()
        make_ticket(self.marmot, 70, valid_from=date(2028, 1, 25), valid_until=date(2028, 2, 5))
        result = self.result((self.marmot, 40))
        self.assertEqual(result["head"]["title"], "A day-ticket price is missing")
        self.assertEqual(result["tickets"][0]["price"], "CHF\xa070")
        self.assertIsNone(result["tickets"][0]["season"])

    def test_a_converted_price_is_rounded_as_the_totals_are(self):
        PassOffer.objects.all().delete()
        make_offer(self.marmot, 900)
        TicketPrice.objects.filter(skiarea=self.marmot).update(price_currency="EUR")
        ComparisonRate.objects.create(currency="EUR", valid_from=date(2027, 1, 1), chf=Decimal("0.9"))
        row = self.rows(self.result((self.marmot, 10)))["Marmot Alp"]
        self.assertEqual(row["cost"], "EUR\xa01\u202f000")
        self.assertEqual(row["saves"], "Saves day tickets for EUR\xa0700")

    def test_passes_that_cover_none_of_the_days_are_not_paired_and_nothing_changes(self):
        PassOffer.objects.all().delete()
        other, third = make_area(3, "Chamois Bowl"), make_area(4, "Ibex Point")
        offers = [
            make_offer(self.marmot, 500),
            make_offer(self.larch, 250),
            make_offer(make_network("Few Days Card", self.marmot, self.larch, max_days=4), 300),
            make_offer(self.two, 850),
            make_offer(other, 0),
            make_offer(other, 40, valid_from=date(2027, 12, 1)),
            make_offer(make_network("Far Card", other, third), 90),
            make_offer(third, 100),
        ]
        passes = [advisor.offer_pass(offer) for offer in Listed().offers]
        prices = {offer.pk: advisor.offer_price(offer) for offer in offers}
        days = advisor.plan({}, {self.marmot.pk: 8, self.larch.pk: 5}, date(2027, 7, 1), date(2028, 6, 30))

        # Without a price for every other Larch day, so that the rule about missing prices is exercised as well
        def ticket_of(area_id, day):
            if area_id == self.larch.pk and day.day % 2:
                return None
            return Decimal(60), Decimal(80), "CHF"

        def total(chosen):
            return advisor.total(chosen, prices, days, ticket_of, {}, "CHF")

        # The result worked out without leaving any pass out before pairing
        singles = {season_pass.pk: total([season_pass]) for season_pass in passes}
        expected = [total([]), *singles.values()]
        for first, second in combinations(sorted(passes, key=lambda item: item.pk), 2):
            if (first.skiarea_id, first.skiarea_network_id) == (second.skiarea_id, second.skiarea_network_id):
                continue
            pair = total([first, second])
            halves = (singles[first.pk], singles[second.pk])
            beaten = any(half.low <= pair.low and half.high <= pair.high for half in halves)
            if not beaten or all(len(pair.unpriced) < len(half.unpriced) for half in halves):
                expected.append(pair)

        with mock.patch("cost.advisor._row", wraps=advisor._row) as row:
            result = advisor.compare(passes, prices, days, ticket_of, {}, "CHF")
        self.assertCountEqual(result.rows, expected)
        # Day tickets, the 8 single passes and the pairs of the 4 that cover a day
        self.assertEqual(row.call_count, 1 + 8 + 6)

    def test_too_close_to_call(self):
        PassOffer.objects.filter(pk=self.two_offer.pk).update(price=600)
        self.assertEqual(self.result((self.marmot, 12))["head"]["title"], "Too close to call")

    def test_day_tickets_are_named_once(self):
        result = self.result((self.marmot, 1))
        self.assertEqual(result["head"]["title"], "Day tickets would be cheapest")
        self.assertIsNone(result["head"]["tickets"])

    def test_a_pass_without_a_rate(self):
        euro = make_network("Euro Card", self.marmot)
        make_offer(euro, 400, price_currency="EUR")
        result = self.result((self.marmot, 5))
        self.assertEqual(result["left_out"], ["Euro Card"])
        self.assertNotIn("Euro Card", self.rows(result))
        ComparisonRate.objects.create(currency="EUR", valid_from=date(2027, 1, 1), chf=Decimal("0.9"))
        result = self.result((self.marmot, 5))
        self.assertEqual(result["left_out"], [])
        self.assertEqual(self.rows(result)["Euro Card"]["cost"], "CHF\xa0360")
        self.assertEqual(result["rates"], [{"currency": "EUR", "chf": "0.9", "from": "1 Jan 2027"}])

    def test_no_pass_that_can_be_compared(self):
        PassOffer.objects.all().delete()
        make_offer(self.two, 400, price_currency="EUR")
        self.assertEqual(self.result((self.marmot, 5))["head"]["title"], "No listed pass can be compared")

    def test_a_limit_of_days(self):
        PassOffer.objects.all().delete()
        make_offer(make_network("Few Days Card", self.marmot, max_days=3), 100)
        response = self.get(f"in={self.marmot.pk}:5")
        row = self.rows(response.context["result"])["Few Days Card"]
        self.assertEqual(row["covers"], "Covers 3 of your 5 days")
        self.assertEqual(row["cost"], "CHF\xa0240")
        self.assertContains(response, "This pass limits the days at some areas.")

    def test_a_users_own_ticket_price_never_shows(self):
        user = User.objects.create_user("skier", "skier@example.com", "pw")
        TicketPrice.objects.filter(skiarea=self.larch).delete()
        make_ticket(self.larch, 7, user=user)
        make_ticket(self.marmot, 7, user=user)
        for signed_in in (False, True):
            if signed_in:
                self.client.force_login(user)
            result = self.result((self.marmot, 5), (self.larch, 5))
            prices = {ticket["name"]: ticket["price"] for ticket in result["tickets"]}
            self.assertEqual(prices, {"Marmot Alp": "CHF\xa070", "Larch Ridge": None})

    def test_as_of_is_the_oldest_date_of_the_prices_used(self):
        stamp = lambda day: datetime(2027, 1, day, 12, tzinfo=dt_timezone.utc)
        PassOffer.objects.update(updated_at=stamp(20))
        TicketPrice.objects.filter(skiarea=self.marmot).update(updated_at=stamp(15))
        TicketPrice.objects.filter(skiarea=self.larch).update(updated_at=stamp(2))
        self.assertEqual(self.result((self.marmot, 5))["as_of"], "15 Jan 2027")
        self.assertEqual(self.result((self.larch, 5))["as_of"], "2 Jan 2027")
        self.assertContains(self.get(), "as of 20 Jan 2027")


class OwnPriceTests(CalculatorTestCase):
    """The larch has no listed day-ticket price."""

    def setUp(self):
        super().setUp()
        TicketPrice.objects.filter(skiarea=self.larch).delete()

    def days(self, price=""):
        price = f":{price}" if price else ""
        return f"in={self.marmot.pk}:2&in={self.larch.pk}:10{price}"

    def test_with_the_price_filled_in_the_cheapest_is_named(self):
        response = self.get(self.days())
        result = response.context["result"]
        self.assertEqual(result["head"]["title"], "A day-ticket price is missing")
        self.assertContains(response, f'name="own-{self.larch.pk}-CHF"')
        self.assertNotContains(response, f'name="own-{self.marmot.pk}-')
        self.assertContains(response, "Your day-ticket price at Larch Ridge in CHF")
        self.assertContains(response, f'href="#own-{self.larch.pk}"')
        self.assertNotContains(response, "your price")

        response = self.get(self.days("85-CHF"))
        result = response.context["result"]
        self.assertEqual(result["head"]["title"], "Two Peaks Card would be cheapest")
        self.assertIsNone(result["head"]["enter"])
        self.assertContains(response, "your price")
        self.assertContains(response, "With your price for: Larch Ridge")
        self.assertContains(response, 'value="85"')
        tickets = {ticket["name"]: ticket for ticket in result["tickets"]}
        self.assertEqual((tickets["Larch Ridge"]["own"], tickets["Larch Ridge"]["price"]), ("CHF\xa085", None))
        self.assertIsNone(tickets["Marmot Alp"]["own"])
        # Exact: 2 days at 70 and 10 at 85
        self.assertEqual(self.rows(result)["Two Peaks Card"]["saves"], "Saves day tickets for CHF\xa0990")

    def test_the_form_puts_the_price_into_the_address(self):
        a, b = self.marmot.pk, self.larch.pk
        query = f"area={a}&days=2&area={b}&days=10&own-{b}-CHF=85.50&own-{a}-CHF=&own-999-EUR=5"
        location = self.get(query, status=302)["Location"]
        entries = "&".join(f"in={entry}" for entry in sorted([f"{a}:2", f"{b}:10:85.5-CHF"]))
        self.assertEqual(location, f"{reverse('season_pass_calculator')}?{entries}#result")

    def test_the_copied_address_gives_the_same_result_to_another_visitor(self):
        query = f"area={self.larch.pk}&days=12&own-{self.larch.pk}-CHF=85"
        location = self.get(query, status=302)["Location"]
        first = self.client.get(location).context["result"]
        self.assertEqual(first["head"]["title"], "Two Peaks Card would be cheapest")
        other = self.client_class()
        other.force_login(User.objects.create_user("other", "other@example.com", "pw"))
        self.assertEqual(other.get(location).context["result"], first)

    def test_a_listed_price_goes_before_the_own_one(self):
        make_ticket(self.larch, 60)
        response = self.get(self.days("5-CHF"))
        result = response.context["result"]
        tickets = {ticket["name"]: ticket for ticket in result["tickets"]}
        self.assertEqual((tickets["Larch Ridge"]["own"], tickets["Larch Ridge"]["price"]), (None, "CHF\xa060"))
        self.assertEqual(self.rows(result)["Day tickets only"]["cost"], "CHF\xa0740")
        self.assertNotContains(response, "your price")
        self.assertNotContains(response, f'name="own-{self.larch.pk}-')

    def test_a_listed_price_for_some_days_leaves_the_rest_to_the_own_one(self):
        make_ticket(self.larch, 60, valid_from=date(2028, 1, 31), valid_until=date(2028, 2, 2))
        result = self.get(self.days("85-CHF")).context["result"]
        ticket = next(ticket for ticket in result["tickets"] if ticket["name"] == "Larch Ridge")
        self.assertEqual((ticket["price"], ticket["own"], ticket["season"]), ("CHF\xa060", "CHF\xa085", None))
        # 2 at 70, 1 at 60, 9 at 85
        self.assertEqual(self.rows(result)["Day tickets only"]["cost"], "CHF\xa0965")

    def test_a_euro_area_is_asked_in_euro(self):
        SkiArea.objects.filter(pk=self.larch.pk).update(country="AT")
        self.assertContains(self.get(self.days()), f'name="own-{self.larch.pk}-EUR"')
        # Without a rate the price can't be counted, which is said
        response = self.get(self.days("60-EUR"))
        self.assertEqual(response.context["result"]["head"]["title"], "A day-ticket price is missing")
        self.assertContains(response, "there is no exchange rate for EUR")
        ComparisonRate.objects.create(currency="EUR", valid_from=date(2027, 1, 1), chf=Decimal("0.9"))
        result = self.get(self.days("60-EUR")).context["result"]
        self.assertNotEqual(result["head"]["title"], "A day-ticket price is missing")
        ticket = next(ticket for ticket in result["tickets"] if ticket["name"] == "Larch Ridge")
        self.assertEqual(ticket["own"], "EUR\xa060")
        self.assertEqual([rate["currency"] for rate in result["rates"]], ["EUR"])

    def test_bounds(self):
        for price in ("0-CHF", "0.5-EUR", "999.99-CHF", "12.34-CHF"):
            with self.subTest(price):
                cache.clear()
                self.get(self.days(price))
        a = self.larch.pk
        bad = [
            "1000-CHF",
            "999.999-CHF",
            "1.234-CHF",
            "-1-CHF",
            "1e2-CHF",
            "85",
            "85-",
            "85-USD",
            "85-chf",
            "85,5-CHF",
            "NaN-CHF",
            "Infinity-CHF",
            "-CHF",
            "",
            "85-CHF:1",
            "9" * 5000 + "-CHF",
            "%D9%A5-CHF",
            "<script>alert(1)</script>-CHF",
            "85-<script>alert(1)</script>",
        ]
        queries = [self.days() + f"&in={a}:1:{price}" for price in bad]
        queries += [
            f"in={a}:1:5-CHF&in={a}:1:6-CHF",
            f"area={a}&days=1&own-{a}-CHF=1000",
            f"area={a}&days=1&own-{a}-CHF=-1",
            f"area={a}&days=1&own-{a}-USD=5",
            f"area={a}&days=1&own-<script>alert(1)</script>-CHF=5",
            f"area={a}&days=1&own-{a}-CHF=<script>alert(1)</script>",
            f"area={a}&days=1&own-{a}-CHF=5&own-{a}-EUR=5",
            f"area={a}&days=1&" + "&".join([f"own-{a}-CHF=5"] * 17),
        ]
        for query in queries:
            with self.subTest(query[-60:]):
                cache.clear()
                response = self.get(query, status=400)
                self.assertIsNone(response.context["result"])
                self.assertContains(response, 'role="alert"', status_code=400)
                self.assertNotContains(response, "<script>alert", status_code=400)
                self.assertNotContains(response, "alert(1)", status_code=400)

    def test_a_typed_price_stays_in_a_refused_form(self):
        a = self.larch.pk
        for query in (f"in={a}:101:85-CHF", f"area={a}&days=101&own-{a}-CHF=85"):
            self.assertContains(self.get(query, status=400), f'name="own-{a}-CHF"', status_code=400)
        # Refused for the days: the price that can't be taken either stays, but isn't what the message is about
        response = self.get(f"area={a}&days=101&own-{a}-CHF=1000", status=400)
        self.assertContains(response, 'value="1000"', status_code=400)
        self.assertNotContains(response, "aria-invalid", status_code=400)

    def test_a_refused_price_stays_and_is_named(self):
        a, b = self.larch.pk, self.marmot.pk
        for query, typed in (
            (f"area={a}&days=1&own-{a}-CHF=1000,50", "1000,50"),
            (f"area={a}&days=1&own-{a}-CHF= 67 Fr. ", "67 Fr."),
            (f"area={a}&days=1&own-{a}-CHF=<b>", "&lt;b&gt;"),
            (f"in={a}:1:6.555-CHF", "6.555"),
            (f"area={a}&days=1&own-{a}-CHF={'9' * 21}", ""),
        ):
            with self.subTest(query):
                cache.clear()
                html = self.get(query, status=400).content.decode()
                self.assertIn(
                    '<p class="errors" id="refused" role="alert">'
                    "Larch Ridge: enter a day-ticket price from 0 to 999.99, for example 67.50.</p>",
                    html,
                )
                (field,) = re.findall(r'<input id="own-[^>]*>', html)
                self.assertIn(f'name="own-{a}-CHF"', field)
                self.assertIn(f'value="{typed}" aria-invalid="true" aria-describedby="refused"', field)
        # Two of three
        query = f"area={a}&days=1&area={b}&days=2&own-{a}-CHF=x&own-{b}-CHF=5"
        fields = re.findall(r'<input id="own-[^>]*>', self.get(query, status=400).content.decode())
        self.assertEqual([("aria-invalid" in field) for field in fields], [True, False])
        response = self.get(f"area={a}&days=1&area={b}&days=2&own-{a}-CHF=x&own-{b}-CHF=y", status=400)
        self.assertContains(response, "Larch Ridge, Marmot Alp: enter", status_code=400)
        # An area that isn't in the form has no field to name
        response = self.get(f"area={a}&days=1&own-{b}-CHF=x", status=400)
        self.assertContains(response, "Enter a day-ticket price from 0 to 999.99, in CHF or EUR.", status_code=400)
        self.assertNotContains(response, "aria-invalid", status_code=400)

    def test_without_any_ticket_price_it_is_said_and_no_saving_of_0(self):
        TicketPrice.objects.all().delete()
        response = self.get(self.days())
        result = response.context["result"]
        self.assertNotRegex(response.content.decode(), "CHF\xa00(?![0-9])")
        self.assertIsNone(result["head"]["tickets"])
        rows = self.rows(result)
        self.assertEqual(rows["Day tickets only"]["cost"], "Day-ticket price missing")
        self.assertEqual(rows["Marmot Alp"]["cost"], "at least CHF\xa0600")
        self.assertIsNone(rows["Two Peaks Card"]["bar"])
        self.assertEqual(rows["Two Peaks Card"]["covers"], "Covers 12 of your 12 days")
        self.assertContains(response, "What it saves isn&#x27;t known, as a day-ticket price is missing.")

    def test_the_link_leads_to_a_field_that_is_still_empty(self):
        ComparisonRate.objects.all().delete()
        SkiArea.objects.filter(pk=self.larch.pk).update(country="AT")
        response = self.get(self.days("60-EUR"))
        self.assertIsNone(response.context["result"]["head"]["enter"])
        self.assertNotContains(response, 'class="enter"')
        TicketPrice.objects.all().delete()
        query = f"in={self.marmot.pk}:2&in={self.larch.pk}:10:60-EUR"
        self.assertEqual(self.get(query).context["result"]["head"]["enter"], self.marmot.pk)

    def test_a_listed_price_without_a_rate_is_shown_as_not_counted(self):
        make_ticket(self.larch, 50, 65, price_currency="EUR")
        for price, counted in (("85-CHF", "CHF\xa085"), ("", None)):
            cache.clear()
            response = self.get(self.days(price))
            ticket = next(t for t in response.context["result"]["tickets"] if t["name"] == "Larch Ridge")
            self.assertEqual(ticket["own"], counted)
            self.assertEqual(ticket["uncounted"], {"price": "EUR\xa050 to 65", "code": "EUR"})
            self.assertContains(response, "EUR\xa050 to 65 listed, not counted: there is no exchange rate for EUR.")

    def test_a_refused_form_keeps_empty_and_invalid_price_fields(self):
        a = self.larch.pk
        for query, kept in (
            (f"area={a}&days=101&own-{a}-CHF=", ""),
            (f"area={a}&days=1&own-{a}-CHF=1000", "1000"),
            (f"area={a}&days=1&own-{a}-CHF=abc", "abc"),
            (f"area={a}&days=1&own-{a}-USD=5", ""),
            (f"in={a}:1:1000-CHF", "1000"),
            (f"in={a}:1:", ""),
        ):
            with self.subTest(query):
                cache.clear()
                response = self.get(query, status=400)
                own = response.context["rows"][0]["own"]
                self.assertEqual((own["code"], own["value"]), ("CHF", kept))
        # The currency of the field stays
        response = self.get(f"area={a}&days=101&own-{a}-EUR=", status=400)
        self.assertContains(response, f'name="own-{a}-EUR"', status_code=400)

    def test_an_area_entered_twice_has_one_price_field(self):
        a = self.larch.pk
        for query in (
            f"area={a}&days=101&area={a}&days=1&own-{a}-CHF=85",
            f"in={a}:101:85-CHF&in={a}:1:85-CHF",
            f"in={a}:1:5-CHF&in={a}:1:6-CHF",
        ):
            with self.subTest(query):
                cache.clear()
                response = self.get(query, status=400)
                self.assertContains(response, f'id="own-{a}"', count=1, status_code=400)

    def test_nothing_is_written_to_the_price_tables(self):
        def prices():
            return [list(model.objects.order_by("pk").values()) for model in (TicketPrice, PassOffer, ComparisonRate)]

        before = prices()
        self.client.force_login(User.objects.create_user("skier", "skier@example.com", "pw"))
        with CaptureQueriesContext(connection) as context:
            self.get(f"area={self.larch.pk}&days=10&own-{self.larch.pk}-CHF=85", status=302)
            self.get(self.days("85-CHF"))
        written = [query["sql"] for query in context.captured_queries if re.match(r"(INSERT|UPDATE)", query["sql"])]
        self.assertEqual([sql for sql in written if "cost_" in sql.split("(")[0].split(" SET ")[0]], [])
        self.assertEqual(prices(), before)


class SignUpTests(CalculatorTestCase):
    OWN = "Compare with your own ski days"

    def test_signed_out(self):
        response = self.get()
        self.assertContains(response, "Did your pass pay off?")
        self.assertContains(response, f'href="{reverse("account_signup")}"')
        self.assertNotContains(response, self.OWN)

    def test_signed_in_with_and_without_the_new_client(self):
        user = User.objects.create_user("skier", "skier@example.com", "pw")
        self.client.force_login(user)
        with self.settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({user.pk})):
            response = self.get()
            self.assertContains(response, f'<a class="button" href="/app/passes/next">{self.OWN}</a>', html=True)
            self.assertNotContains(response, "Create account")
        with self.settings(NEW_CLIENT_ENABLED=False):
            response = self.get()
            self.assertNotContains(response, self.OWN)
            self.assertNotContains(response, "Create account")


class LandingLinkTests(CalculatorTestCase):
    def linked(self):
        response = self.client.get(reverse("landing"))
        link = f'<a class="covered" href="{reverse("season_pass_calculator")}">Compare season passes</a>'
        return link in response.content.decode()

    def test_with_two_offers_of_the_season(self):
        self.assertTrue(self.linked())

    def test_not_with_one_or_none(self):
        self.two_offer.delete()
        self.assertFalse(self.linked())
        PassOffer.objects.all().delete()
        self.assertFalse(self.linked())

    def test_offers_of_an_earlier_season_do_not_count(self):
        self.two_offer.delete()
        make_offer(self.two, 500, valid_from=date(2026, 11, 1), valid_until=date(2027, 4, 30))
        self.assertFalse(self.linked())


class LimitTests(CalculatorTestCase):
    def query(self):
        return f"{reverse('season_pass_calculator')}?in={self.marmot.pk}:5"

    def test_10_a_minute_for_an_address(self):
        first = {"HTTP_X_FORWARDED_FOR": "198.51.100.1"}
        for _ in range(10):
            self.assertEqual(self.client.get(self.query(), **first).status_code, 200)
        self.assertEqual(self.client.get(self.query(), **first).status_code, 429)
        # A made-up first entry doesn't help: the proxy's entry counts
        forged = {"HTTP_X_FORWARDED_FOR": "203.0.113.9, 198.51.100.1"}
        self.assertEqual(self.client.get(self.query(), **forged).status_code, 429)
        self.assertEqual(self.client.head(self.query(), **first).status_code, 429)
        other = {"HTTP_X_FORWARDED_FOR": "198.51.100.2"}
        self.assertEqual(self.client.get(self.query(), **other).status_code, 200)
        self.assertEqual(self.client.get(reverse("season_pass_calculator"), **first).status_code, 200)

    def test_refused_inputs_count_too(self):
        url = f"{reverse('season_pass_calculator')}?in=x"
        for _ in range(10):
            self.assertEqual(self.client.get(url).status_code, 400)
        self.assertEqual(self.client.get(url).status_code, 429)


class QueryTests(CalculatorTestCase):
    def queries(self, query):
        cache.clear()
        with CaptureQueriesContext(connection) as context:
            self.get(query)
        # The rate limit's own reads and writes of the cache table
        return len([item for item in context.captured_queries if not re.search(r"cache|SAVEPOINT", item["sql"])])

    def test_does_not_grow_with_passes_or_areas(self):
        query = f"in={self.marmot.pk}:5"
        before = (self.queries(""), self.queries(query))
        areas = [make_area(20 + number, f"Area {number}") for number in range(4)]
        for number in range(4):
            make_offer(make_network(f"Card {number}", self.marmot, *areas), 500)
        for area in areas:
            make_offer(area, 200)
            make_ticket(area, 40)
        more = query + "".join(f"&in={area.pk}:2" for area in areas)
        self.assertEqual((self.queries(""), self.queries(more)), before)
