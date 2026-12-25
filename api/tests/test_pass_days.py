"""``GET /api/v1/passes/{id}``, ``/ticket-days`` and the pass of ``/days/{id}``, over HTTP on invented areas."""

import random
from datetime import date
from decimal import Decimal

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from activities.models import Activity
from cost.models import SeasonPass, TicketPrice
from osm import history
from osm.models import SkiAreaNetwork, SkiAreaNetworkMember

from .support import make_activity
from .test_areas import at, make_covered_area, ride
from .test_passes import Passes


def chf(amount):
    return {"amount": amount, "currency": "CHF"}


class PassDays(Passes):
    """``Passes`` brings the helpers; its own tests run there."""

    def page(self, season_pass, status=200):
        return self.get(f"/api/v1/passes/{season_pass.pk}", status)

    def without(self, status=200, **params):
        return self.get("/api/v1/ticket-days", status, **params)

    def activity(self, area, day, hour=10, month=1, year=2026, **fields):
        return make_activity(self.user, ski_area_id=area and area.pk, start_time=at(year, month, day, hour), **fields)

    def day(self, activity):
        found = self.get(f"/api/v1/days/{activity.pk}")
        return found["season_pass_id"], found["season_pass"]


# Keeps the runner from running the tests of ``Passes`` twice
for _name in [n for n in vars(Passes) if n.startswith("test_")]:
    setattr(PassDays, _name, None)


class Page(PassDays):
    def test_the_response(self):
        area = make_covered_area("Fictive Alps")
        season_pass = self.season_pass(area, "100.00")
        self.ticket(area, 60)
        first, second, third = (self.activity(area, day) for day in (10, 11, 12))
        found = self.page(season_pass)
        [row] = self.passes()
        self.assertEqual({key: found[key] for key in row}, row)
        named = [{"id": area.pk, "name": "Fictive Alps", "price": chf("60.00"), "price_high": None, "own": False}]
        common = {
            "season": "2025-2026",
            "areas": named,
            "ticket": chf("60.00"),
            "other_ticket": None,
            "source": "listed",
            "ticket_high": None,
            "other_ticket_high": None,
        }
        self.assertEqual(
            found["days"],
            [
                {"date": "2026-01-12", "day_ids": [third.pk], "pays_off": False, **common},
                {"date": "2026-01-11", "day_ids": [second.pk], "pays_off": True, **common},
                {"date": "2026-01-10", "day_ids": [first.pk], "pays_off": False, **common},
            ],
        )
        self.assertEqual(found["other_days"], [])

    def test_two_activities_on_a_day_are_one_row_with_both(self):
        area, other = make_covered_area("B side"), make_covered_area("A side")
        season_pass = self.season_pass(self.network("Pool", area, other))
        later = self.activity(area, 10, 14)
        earlier = self.activity(other, 10, 9)
        [row] = self.page(season_pass)["days"]
        self.assertEqual(row["day_ids"], [earlier.pk, later.pk])
        self.assertEqual([a["name"] for a in row["areas"]], ["A side", "B side"])

    def test_own_price_missing_price_and_another_currency(self):
        own, none, euro, free = (make_covered_area(name) for name in "ONEF")
        season_pass = self.season_pass(self.network("Pool", own, none, euro, free))
        self.ticket(own, 70)
        self.ticket(own, 55, user=self.user)
        self.ticket(own, 500, user=self.other)
        self.ticket(none, 500, user=self.other)
        self.ticket(euro, 60, currency="EUR")
        self.ticket(free, 0)
        for day, area in enumerate((own, none, euro, free), 10):
            self.activity(area, day)
        rows = {row["date"]: row for row in self.page(season_pass)["days"]}
        figures = [
            tuple(rows[f"2026-01-{day}"][key] for key in ("ticket", "other_ticket", "source"))
            for day in (10, 11, 12, 13)
        ]
        self.assertEqual(
            figures,
            [
                (chf("55.00"), None, "own"),
                (None, None, None),
                (None, {"amount": "60.00", "currency": "EUR"}, "listed"),
                (chf("0.00"), None, "listed"),
            ],
        )

    def test_a_pass_with_its_ticket_names_no_other_currency(self):
        area, other = make_covered_area("A"), make_covered_area("B")
        season_pass = self.season_pass(self.network("Pool", area, other))
        self.ticket(area, 60)
        self.ticket(other, 90, currency="EUR")
        self.activity(area, 10, 9)
        self.activity(other, 10, 14)
        [row] = self.page(season_pass)["days"]
        self.assertEqual((row["ticket"], row["other_ticket"]), (chf("60.00"), None))

    def test_counted_for_another_pass(self):
        area, other = make_covered_area("A"), make_covered_area("B")
        network = self.season_pass(self.network("Pool", area, other))
        single = self.season_pass(area)
        self.ticket(area, 60)
        self.ticket(other, 75)
        first, second = self.activity(area, 10, 9), self.activity(other, 10, 14)
        found = self.page(network)
        self.assertEqual(found["days"], [])
        self.assertEqual(found["other_days"], [{"date": "2026-01-10", "pass_id": single.pk, "pass_name": "A"}])
        # The day counts whole: both recordings stand under the one pass, which compares its own area's ticket
        [row] = self.page(single)["days"]
        self.assertEqual((row["day_ids"], row["ticket"]), ([first.pk, second.pk], chf("60.00")))
        self.assertEqual(self.without()["days"], [])
        self.assertEqual([self.day(first), self.day(second)], [(single.pk, "A")] * 2)

    def test_another_users_pass_is_a_404_like_a_missing_one(self):
        area = make_covered_area()
        theirs = self.season_pass(area, user=self.other)
        missing = self.get("/api/v1/passes/999999", 404)
        self.assertEqual(self.page(theirs, 404), missing)
        self.season_pass(area)
        self.assertEqual(self.page(theirs, 404), missing)
        self.get(f"/api/v1/passes/{10**30}", 404)

    def test_a_pass_without_days(self):
        found = self.page(self.season_pass(make_covered_area()))
        self.assertEqual((found["days"], found["other_days"]), ([], []))


class WithoutAPass(PassDays):
    def test_an_area_no_pass_covers_on_a_day_that_counts(self):
        area, other = make_covered_area("A"), make_covered_area("X")
        season_pass = self.season_pass(area)
        self.ticket(other, 40)
        mine, extra = self.activity(area, 10, 9), self.activity(other, 10, 14)
        [counted] = self.page(season_pass)["days"]
        self.assertEqual((counted["day_ids"], [a["name"] for a in counted["areas"]]), ([mine.pk], ["A"]))
        [row] = self.without()["days"]
        self.assertEqual((row["day_ids"], [a["name"] for a in row["areas"]]), ([extra.pk], ["X"]))
        self.assertNotIn("pays_off", row)
        self.assertEqual([self.day(mine), self.day(extra)], [(season_pass.pk, "A"), (None, None)])

    def test_a_used_up_limit(self):
        area, other = make_covered_area("A"), make_covered_area("B")
        network = SkiAreaNetwork.objects.create(name="Pool")
        SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area)
        SkiAreaNetworkMember.objects.create(ski_area_network=network, member=other, max_days=1)
        season_pass = self.season_pass(network)
        first = self.activity(other, 10)
        second = self.activity(other, 11)
        third, fourth = self.activity(area, 12, 9), self.activity(other, 12, 14)
        self.assertEqual([row["date"] for row in self.without()["days"]], ["2026-01-12", "2026-01-11"])
        self.assertEqual([row["day_ids"] for row in self.page(season_pass)["days"]], [[third.pk], [first.pk]])
        self.assertEqual(self.day(second), (None, None))
        self.assertEqual(self.day(fourth), (None, None))

    def test_totals_per_currency_and_missing_prices(self):
        franc, euro, none, free = (make_covered_area(name) for name in "FENG")
        self.ticket(franc, 67)
        self.ticket(euro, 60, currency="EUR")
        self.ticket(free, 0)
        for day, area in enumerate((franc, franc, euro, none, none, free), 10):
            self.activity(area, day)
        found = self.without()
        self.assertEqual(found["totals"], [chf("134.00"), {"amount": "60.00", "currency": "EUR"}])
        self.assertEqual((len(found["days"]), found["unpriced_days"]), (6, 2))
        self.assertEqual([row["ticket"] for row in found["days"] if not row["ticket"]], [None, None])

    def test_two_currencies_on_one_day(self):
        franc, euro = make_covered_area("A"), make_covered_area("B")
        self.ticket(euro, 90, currency="EUR")
        self.ticket(franc, 50)
        self.activity(euro, 10, 9)
        self.activity(franc, 10, 14)
        found = self.without()
        [row] = found["days"]
        self.assertEqual((row["ticket"], row["other_ticket"]), (chf("50.00"), {"amount": "90.00", "currency": "EUR"}))
        self.assertEqual(found["totals"], [chf("50.00")])

    def test_chf_comes_before_a_currency_that_sorts_earlier(self):
        dollar, franc = make_covered_area("A"), make_covered_area("B")
        self.ticket(dollar, 90, currency="CAD")
        self.ticket(franc, 50)
        self.activity(dollar, 10, 9)
        self.activity(franc, 10, 14)
        [row] = self.without()["days"]
        self.assertEqual((row["ticket"], row["other_ticket"]["currency"]), (chf("50.00"), "CAD"))

    def test_at_the_same_amount_the_users_own_price_is_named(self):
        listed, own = make_covered_area("A"), make_covered_area("B")
        self.ticket(listed, 60)
        self.ticket(own, 60, user=self.user)
        self.activity(listed, 10, 9)
        self.activity(own, 10, 14)
        self.assertEqual(self.without()["days"][0]["source"], "own")

    def test_days_without_an_area(self):
        area = make_covered_area()
        self.activity(None, 10)
        self.activity(None, 10, 14)
        # A date that also has an area is not without one
        self.activity(None, 11)
        self.activity(area, 11, 14)
        found = self.without()
        self.assertEqual((found["days_without_area"], len(found["days"])), (1, 1))
        self.assertEqual(self.day(Activity.objects.filter(ski_area=None).first()), (None, None))

    def test_a_season_by_the_local_date(self):
        area = make_covered_area()
        self.activity(area, 30, month=6, year=2025)
        self.activity(area, 1, month=7, year=2025)
        self.activity(None, 2, month=7, year=2025)
        self.activity(None, 29, month=6, year=2025)
        found = self.without(season="2025-2026")
        self.assertEqual(([r["date"] for r in found["days"]], found["days_without_area"]), (["2025-07-01"], 1))
        self.assertEqual(len(self.without()["days"]), 2)
        self.assertEqual(len(self.without(season="")["days"]), 2)
        self.without(404, season="2025")

    def test_an_earlier_season_is_refused_when_the_plan_has_only_the_current_one(self):
        with override_settings(PREMIUM_ENABLED=True), self.today(at(2026, 1, 20)):
            self.assertEqual(self.without(403, season="2024-2025")["error"]["code"], "plan_limit")
            self.without(season="2025-2026")
            self.without()

    def test_nothing(self):
        self.assertEqual(
            self.without(),
            {
                "days": [],
                "totals": [],
                "unpriced_days": 0,
                "days_without_area": 0,
                "compare_season": None,
                "next_season": False,
            },
        )


class TheDayPage(PassDays):
    def test_with_two_passes_on_one_area(self):
        area = make_covered_area("A")
        network = self.season_pass(self.network("Pool", area))
        single = self.season_pass(area)
        activity = self.activity(area, 10)
        self.assertEqual(self.day(activity), (single.pk, "A"))
        self.assertEqual(len(self.page(single)["days"]), 1)
        self.assertEqual(self.page(network)["days"], [])

    def test_the_limit_of_earlier_days_counts(self):
        area = make_covered_area("A")
        network = self.network("Pool", area, max_days=1)
        first = self.season_pass(network)
        second = self.season_pass(self.network("Later", area), valid_from=date(2025, 12, 1))
        one, two = self.activity(area, 10), self.activity(area, 11)
        self.assertEqual([self.day(one), self.day(two)], [(first.pk, "Pool"), (second.pk, "Later")])

    def test_the_local_date_of_the_activity_counts(self):
        area = make_covered_area("A")
        season_pass = self.season_pass(area, valid_from=date(2026, 1, 10), valid_until=date(2026, 1, 10))
        # The 11th in UTC
        activity = self.activity(area, 11, 4, timezone="America/Los_Angeles")
        self.assertEqual(self.day(activity), (season_pass.pk, "A"))

    def test_another_users_pass_does_not_show(self):
        area = make_covered_area()
        self.season_pass(area, user=self.other)
        self.assertEqual(self.day(self.activity(area, 10)), (None, None))


class Agreement(PassDays):
    """The list, the pages and the Day page on random passes, limits and areas."""

    WORLDS = 30

    def world(self, chance, areas):
        SeasonPass.objects.all().delete()
        Activity.objects.all().delete()
        passes = []
        for number in range(chance.randint(1, 3)):
            start = date(2026, 1, chance.randint(1, 4))
            end = date(2026, 1, chance.randint(8, 12))
            if chance.random() < 0.4:
                covered = chance.choice(areas)
            else:
                covered = SkiAreaNetwork.objects.create(name=f"Net {chance.random()}")
                for area in chance.sample(areas, chance.randint(1, 3)):
                    SkiAreaNetworkMember.objects.create(
                        ski_area_network=covered, member=area, max_days=chance.choice((0, 0, 1, 2, 3))
                    )
            passes.append(self.season_pass(covered, chance.choice(("0", "100", "250")), None, start, end))
        activities = [
            self.activity(chance.choice([*areas, None]), chance.randint(1, 12), chance.randint(8, 14))
            for _ in range(chance.randint(1, 14))
        ]
        return passes, activities

    def limit(self, season_pass, area_id, day):
        if season_pass.skiarea_network is None:
            return None
        return season_pass.member_on(area_id, day).max_days or None

    def test_random_worlds(self):
        chance = random.Random(363)
        areas = [make_covered_area(name) for name in ("A", "B", "C", "X")]
        self.ticket(areas[0], 60)
        self.ticket(areas[1], 75, user=self.user)
        self.ticket(areas[2], 50, currency="EUR")
        for number in range(self.WORLDS):
            with self.subTest(world=number):
                self.check(*self.world(chance, areas))

    def check(self, passes, activities):
        listed = {row["id"]: row for row in self.passes()}
        without = self.without()
        stands = {}  # activity id -> pass id or None
        under = {}  # date -> pass id
        pages = {}
        for season_pass in passes:
            page = self.page(season_pass)
            pages[season_pass.pk] = page
            row = listed[season_pass.pk]
            verdict = row["verdict"]
            self.assertEqual({key: page[key] for key in row}, row)
            days = page["days"]
            self.assertEqual([d["date"] for d in days], sorted((d["date"] for d in days), reverse=True))
            self.assertEqual(len(days), verdict["days"])
            tickets = [Decimal(d["ticket"]["amount"]) for d in days if d["ticket"]]
            self.assertEqual(sum(tickets), Decimal(verdict["tickets"]["amount"]) if verdict["tickets"] else 0)
            self.assertEqual(bool(tickets), verdict["tickets"] is not None)
            self.assertEqual(len(days) - len(tickets), verdict["unpriced_days"])
            paid = [d["date"] for d in days if d["pays_off"]]
            self.assertEqual(paid, [verdict["paid_off_on"]] if verdict["state"] == "paid_off" else [])
            self.assertEqual(len(page["other_days"]), verdict["days_on_other_pass"])
            for day in days:
                self.assertNotIn(day["date"], under)
                under[day["date"]] = season_pass.pk
                for activity_id in day["day_ids"]:
                    self.assertNotIn(activity_id, stands)
                    stands[activity_id] = season_pass.pk
        for page in pages.values():
            for other in page["other_days"]:
                self.assertEqual(under[other["date"]], other["pass_id"])
        for day in without["days"]:
            for activity_id in day["day_ids"]:
                self.assertNotIn(activity_id, stands)
                stands[activity_id] = None
        self.assertEqual(set(stands), {a.pk for a in activities if a.ski_area_id is not None})
        for activity in activities:
            expected = stands.get(activity.pk)
            self.assertEqual(self.day(activity)[0], expected, activity.start_time)
        # What stands without a pass is what none could take: each that covers it had used up its days before
        for day in without["days"]:
            on = date.fromisoformat(day["date"])
            for area in day["areas"]:
                for season_pass in passes:
                    if not season_pass.covers_day(area["id"], on):
                        continue
                    before = [
                        d
                        for d in pages[season_pass.pk]["days"]
                        if d["date"] < day["date"] and area["id"] in [a["id"] for a in d["areas"]]
                    ]
                    limit = self.limit(season_pass, area["id"], on)
                    self.assertIsNotNone(limit, (day["date"], area["name"]))
                    self.assertGreaterEqual(len(before), limit)


class Queries(PassDays):
    def count(self, url):
        with CaptureQueriesContext(connection) as context:
            self.get(url)
        return len(context)

    def test_constant_for_1_and_100_days(self):
        area, other = make_covered_area("A"), make_covered_area("B")
        season_pass = self.season_pass(area, valid_from=date(2025, 1, 1))
        self.season_pass(self.network("Pool", area))
        self.ticket(area, 60)
        first = self.activity(area, 1, month=2, year=2025)
        self.activity(other, 1, month=2, year=2025)
        urls = (f"/api/v1/passes/{season_pass.pk}", "/api/v1/ticket-days", f"/api/v1/days/{first.pk}")
        history.cutoff()  # read once, then cached: as in every request but the first after an import
        counts = [self.count(url) for url in urls]
        for number in range(99):
            month, day = divmod(number, 27)
            self.activity(area, day + 2, month=month + 3, year=2025)
            self.activity(other, day + 2, month=month + 3, year=2025)
        self.assertEqual(len(self.page(season_pass)["days"]), 100)
        self.assertEqual(len(self.without()["days"]), 100)
        self.assertEqual([self.count(url) for url in urls], counts)

    def test_the_day_page_reads_no_days_without_a_pass(self):
        area = make_covered_area()
        activity = self.activity(area, 10)
        ride(self.user, area, [], at(2026, 1, 11))
        url = f"/api/v1/days/{activity.pk}"
        history.cutoff()  # read once, then cached: as in every request but the first after an import
        without = self.count(url)
        self.season_pass(area)
        self.assertGreater(self.count(url), without)


class Ranges(PassDays):
    def ranged(self, area, low, high, currency="CHF"):
        TicketPrice.objects.create(
            skiarea=area,
            price=low,
            price_currency=currency,
            price_high=high,
            valid_from=date(2020, 1, 1),
            valid_until=date(2030, 1, 1),
        )

    def test_the_lowest_price_counts_and_the_highest_is_told(self):
        area = make_covered_area("Fictive Alps")
        season_pass = self.season_pass(area, "100.00")
        self.ranged(area, 65, 89)
        for day in (10, 11):
            self.activity(area, day)
        found = self.page(season_pass)
        verdict = found["verdict"]
        self.assertEqual(
            (verdict["tickets"], verdict["saving"], verdict["from_lowest"], verdict["at_latest"]),
            (chf("130.00"), chf("30.00"), True, True),
        )
        row = found["days"][0]
        self.assertEqual((row["ticket"], row["ticket_high"]), (chf("65.00"), chf("89.00")))
        self.assertEqual((row["areas"][0]["price"], row["areas"][0]["price_high"]), (chf("65.00"), chf("89.00")))
        [listed] = self.passes()
        self.assertEqual(listed["verdict"], verdict)

    def test_an_own_price_is_exact_until_it_is_removed(self):
        area = make_covered_area("Fictive Alps")
        season_pass = self.season_pass(area, "100.00")
        self.ranged(area, 65, 89)
        self.activity(area, 10)

        def figures():
            found = self.page(season_pass)
            return found["verdict"]["from_lowest"], found["days"][0]["ticket_high"]

        url = f"/api/v1/ticket-prices/{area.pk}/2025-2026"
        price = {"amount": "70", "currency": "CHF"}
        self.assertEqual(self.client.put(url, price, content_type="application/json").status_code, 204)
        self.assertEqual(figures(), (False, None))
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertEqual(figures(), (True, chf("89.00")))

    def test_a_range_in_another_currency_is_shown_and_not_counted(self):
        area = make_covered_area("Fictive Alps")
        season_pass = self.season_pass(area, "100.00")
        self.ranged(area, 60, 80, currency="EUR")
        self.activity(area, 10)
        found = self.page(season_pass)
        self.assertEqual((found["verdict"]["from_lowest"], found["verdict"]["unpriced_days"]), (False, 1))
        [row] = found["days"]
        self.assertEqual(
            (row["ticket"], row["ticket_high"], row["other_ticket"], row["other_ticket_high"]),
            (None, None, {"amount": "60.00", "currency": "EUR"}, {"amount": "80.00", "currency": "EUR"}),
        )

    def test_days_without_a_pass(self):
        area = make_covered_area("Fictive Alps")
        self.ranged(area, 65, 89)
        self.activity(area, 10)
        found = self.without()
        [row] = found["days"]
        self.assertEqual((row["ticket"], row["ticket_high"]), (chf("65.00"), chf("89.00")))
        self.assertEqual(found["totals"], [chf("65.00")])
