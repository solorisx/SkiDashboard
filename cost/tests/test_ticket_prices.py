"""The write of the user's own day-ticket price (``cost/ticket_prices.py``)."""

from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase
from djmoney.money import Money

from cost.models import TicketPrice
from cost.ticket_prices import clear_price, set_price
from osm.models import SkiArea

FIRST, LAST = date(2025, 7, 1), date(2026, 6, 30)


def chf(amount):
    return Money(amount, "CHF")


class TicketPriceWrites(TestCase):
    def setUp(self):
        self.user, self.other = User.objects.create_user("u"), User.objects.create_user("o")
        self.area = SkiArea.objects.create(osm_id=1, name="Fictive Alps")
        self.next_area = SkiArea.objects.create(osm_id=2, name="Fictive Peak")

    def row(self, valid_from, valid_until, amount, user=None, area=None, name=None):
        return TicketPrice.objects.create(
            user=user or self.user,
            skiarea=area or self.area,
            price=amount,
            name=name,
            valid_from=valid_from,
            valid_until=valid_until,
        )

    def rows(self, user=None, area=None):
        found = TicketPrice.objects.filter(user=user or self.user, skiarea=area or self.area)
        return [(t.valid_from, t.valid_until, t.price, t.name) for t in found.order_by("valid_from", "pk")]

    def set(self, amount=60):
        set_price(self.user, self.area.pk, FIRST, LAST, chf(amount))

    def test_a_price_for_the_season(self):
        self.set()
        self.assertEqual(self.rows(), [(FIRST, LAST, chf(60), None)])
        self.set(70)
        self.assertEqual(self.rows(), [(FIRST, LAST, chf(70), None)])

    def test_the_same_price_again_writes_nothing(self):
        self.set()
        before = list(TicketPrice.objects.values_list("pk", "updated_at"))
        with self.assertNumQueries(4):  # savepoint, lock, read, release
            self.set()
        self.assertEqual(list(TicketPrice.objects.values_list("pk", "updated_at")), before)

    def test_the_same_amount_in_another_currency_is_written(self):
        self.set()
        set_price(self.user, self.area.pk, FIRST, LAST, Money(60, "EUR"))
        self.assertEqual(self.rows(), [(FIRST, LAST, Money(60, "EUR"), None)])

    def test_rows_with_other_dates_keep_their_days_outside_the_season(self):
        cases = {
            "inside": ((date(2025, 12, 1), date(2025, 12, 31)), []),
            "across": (
                (date(2025, 1, 1), date(2027, 1, 1)),
                [(date(2025, 1, 1), date(2025, 6, 30)), (date(2026, 7, 1), date(2027, 1, 1))],
            ),
            "left": ((date(2025, 1, 1), date(2025, 7, 1)), [(date(2025, 1, 1), date(2025, 6, 30))]),
            "right": ((date(2026, 6, 30), date(2027, 1, 1)), [(date(2026, 7, 1), date(2027, 1, 1))]),
            "before": ((date(2025, 1, 1), date(2025, 6, 30)), [(date(2025, 1, 1), date(2025, 6, 30))]),
            "after": ((date(2026, 7, 1), date(2027, 1, 1)), [(date(2026, 7, 1), date(2027, 1, 1))]),
            "always": (
                (date.min, date.max),
                [(date.min, date(2025, 6, 30)), (date(2026, 7, 1), date.max)],
            ),
        }
        for label, (dates, kept) in cases.items():
            for write, added in ((self.set, [(FIRST, LAST, chf(60), None)]), (self.clear, [])):
                with self.subTest(label, write=write.__name__):
                    TicketPrice.objects.all().delete()
                    self.row(*dates, 90, name="Day")
                    write()
                    expected = [(*part, chf(90), "Day") for part in kept] + added
                    self.assertEqual(self.rows(), sorted(expected, key=lambda row: row[0]))

    def clear(self):
        clear_price(self.user, self.area.pk, FIRST, LAST)

    def test_several_own_prices_inside_become_one_and_are_not_restored(self):
        self.row(date(2025, 12, 1), date(2025, 12, 31), 90)
        self.row(date(2026, 2, 1), date(2026, 2, 28), 95)
        self.set()
        self.assertEqual(self.rows(), [(FIRST, LAST, chf(60), None)])
        self.clear()
        self.assertEqual(self.rows(), [])
        self.clear()

    def test_general_other_users_and_other_areas_rows_never_change(self):
        general = TicketPrice.objects.create(skiarea=self.area, price=80, valid_from=date.min, valid_until=date.max)
        self.row(date.min, date.max, 90, user=self.other)
        self.row(date.min, date.max, 95, area=self.next_area)
        everyone = list(TicketPrice.objects.order_by("pk").values())
        self.clear()
        self.set()
        self.set(70)
        self.clear()
        self.assertEqual(list(TicketPrice.objects.order_by("pk").values()), everyone)
        self.assertIsNone(TicketPrice.objects.get(pk=general.pk).user)
