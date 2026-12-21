from datetime import date

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from djmoney.money import Money

from cost.models import TicketPrice
from osm.models import SkiArea

OVERLAP_MESSAGE = "A price for this ski area, type and date range already exists"


class TicketPriceTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.area = SkiArea.objects.create(osm_id=1, name="A")
        cls.other_area = SkiArea.objects.create(osm_id=2, name="B")
        cls.admin = User.objects.create_superuser("admin", "admin@example.com", "pw")
        cls.skier = User.objects.create_user("skier", "skier@example.com", "pw")
        cls.price = TicketPrice.objects.create(
            skiarea=cls.area,
            price=Money(70, "CHF"),
            valid_from=date(2026, 1, 1),
            valid_until=date(2026, 3, 31),
        )


class TicketPriceAdminTests(TicketPriceTestBase):
    def setUp(self):
        self.client.force_login(self.admin)

    def post(self, url=None, **overrides):
        data = {
            "skiarea": self.area.pk,
            "name": "Day pass",
            "price_0": "75.00",
            "price_1": "CHF",
            "valid_from": "2026-04-01",
            "valid_until": "2026-04-30",
            "user": "",
        }
        data.update(overrides)
        return self.client.post(url or reverse("admin:cost_ticketprice_add"), data)

    def test_add_valid(self):
        response = self.post()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(TicketPrice.objects.count(), 2)

    def test_add_overlapping_shows_error(self):
        response = self.post(valid_from="2026-02-01", valid_until="2026-02-28")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, OVERLAP_MESSAGE)
        self.assertEqual(TicketPrice.objects.count(), 1)

    def test_edit_without_changing_dates(self):
        response = self.post(
            url=reverse("admin:cost_ticketprice_change", args=[self.price.pk]),
            valid_from="2026-01-01",
            valid_until="2026-03-31",
        )
        self.assertEqual(response.status_code, 302)
        self.price.refresh_from_db()
        self.assertEqual(self.price.price, Money(75, "CHF"))

    def test_add_with_empty_valid_until_shows_field_error(self):
        response = self.post(valid_until="")
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context["adminform"], "valid_until", "This field is required.")
        self.assertEqual(TicketPrice.objects.count(), 1)

    def test_add_with_empty_ski_area_or_price_shows_field_error(self):
        for field, post_key in (("skiarea", "skiarea"), ("price", "price_0")):
            with self.subTest(field=field):
                response = self.post(**{post_key: ""})
                self.assertEqual(response.status_code, 200)
                self.assertIn(field, response.context["adminform"].errors)
                self.assertEqual(TicketPrice.objects.count(), 1)


class TicketPriceCleanTests(TicketPriceTestBase):
    def build(self, **overrides):
        fields = {
            "skiarea": self.area,
            "price": Money(75, "CHF"),
            "valid_from": date(2026, 2, 1),
            "valid_until": date(2026, 2, 28),
        }
        fields.update(overrides)
        return TicketPrice(**fields)

    def assert_overlaps(self, ticket):
        with self.assertRaisesMessage(ValidationError, OVERLAP_MESSAGE):
            ticket.full_clean()

    def test_general_and_user_price_may_share_dates(self):
        self.build(user=self.skier).full_clean()

    def test_different_users_may_share_dates(self):
        self.build(user=self.skier).save()
        self.build(user=self.admin).full_clean()
        self.assert_overlaps(self.build(user=self.skier))

    def test_other_ski_area_may_share_dates(self):
        self.build(skiarea=self.other_area).full_clean()

    def test_adjacent_ranges_allowed(self):
        self.build(valid_from=date(2026, 4, 1), valid_until=date(2026, 4, 30)).full_clean()
        self.build(valid_from=date(2025, 12, 1), valid_until=date(2025, 12, 31)).full_clean()

    def test_sharing_one_day_rejected(self):
        self.assert_overlaps(self.build(valid_from=date(2026, 3, 31), valid_until=date(2026, 4, 30)))
        self.assert_overlaps(self.build(valid_from=date(2025, 12, 1), valid_until=date(2026, 1, 1)))

    def test_enclosing_range_rejected(self):
        self.assert_overlaps(self.build(valid_from=date(2025, 12, 1), valid_until=date(2026, 4, 30)))

    def test_reversed_dates_rejected(self):
        with self.assertRaisesMessage(ValidationError, "valid_from must be before valid_until"):
            self.build(valid_from=date(2026, 5, 2), valid_until=date(2026, 5, 1)).full_clean()

    def test_negative_price_rejected(self):
        with self.assertRaisesMessage(ValidationError, "price must be positive"):
            self.build(price=Money(-1, "CHF")).full_clean()

    def test_missing_values_report_field_errors(self):
        for field in ("valid_from", "valid_until", "price"):
            with self.subTest(field=field):
                with self.assertRaises(ValidationError) as caught:
                    self.build(**{field: None}).full_clean()
                self.assertIn(field, caught.exception.message_dict)
