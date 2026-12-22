"""Adding and editing season passes: validation, field errors and the cost page's prefill."""

import json
from datetime import date, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from djmoney.money import Money

from activities.models import Activity
from core.models import UserProfile
from core.premium import grant_premium
from cost.models import SeasonPass
from osm.models import SkiArea, SkiAreaNetwork

URL = "/api/season-pass/"


class SeasonPassTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.create(user=cls.user, profile_confirmed=True, timezone="Europe/Zurich")
        grant_premium(cls.user, "manual")
        cls.area = SkiArea.objects.create(osm_id=1, name="Home Area")
        cls.network = SkiAreaNetwork.objects.create(name="Network")

    def setUp(self):
        self.client.force_login(self.user)

    def payload(self, **changes):
        data = {
            "skiarea": str(self.area.pk),
            "skiarea_network": None,
            "valid_from": "2025-12-01",
            "valid_until": "2026-04-30",
            "price_0": "549.00",
            "price_1": "CHF",
        }
        data.update(changes)
        return data

    def make_pass(self, user=None, **kwargs):
        values = {
            "skiarea": self.area,
            "valid_from": date(2025, 1, 1),
            "valid_until": date(2025, 3, 31),
            "price": Money(100, "CHF"),
        }
        values.update(kwargs)
        return SeasonPass.objects.create(user=user or self.user, **values)

    def send(self, method, url, body):
        if not isinstance(body, (str, bytes)):
            body = json.dumps(body)
        return getattr(self.client, method)(url, body, content_type="application/json")


class SeasonPassApiTests(SeasonPassTestBase):
    def invalid_cases(self):
        return [
            ({"skiarea": None}, "skiarea"),
            ({"skiarea": None}, "skiarea_network"),
            ({"skiarea_network": str(self.network.pk)}, "skiarea"),
            ({"skiarea_network": str(self.network.pk)}, "skiarea_network"),
            ({"skiarea": "999999"}, "skiarea"),
            ({"skiarea": "abc"}, "skiarea"),
            ({"skiarea": [1]}, "skiarea"),
            ({"skiarea": None, "skiarea_network": "999999"}, "skiarea_network"),
            ({"valid_from": ""}, "valid_from"),
            ({"valid_until": None}, "valid_until"),
            ({"valid_from": "01.12.2025x"}, "valid_from"),
            ({"valid_from": "2025-13-40"}, "valid_from"),
            ({"valid_from": 20251201}, "valid_from"),
            ({"valid_until": {"a": 1}}, "valid_until"),
            ({"valid_until": "2025-11-30"}, "valid_until"),
            ({"price_0": ""}, "price"),
            ({"price_0": "abc"}, "price"),
            ({"price_0": "NaN"}, "price"),
            ({"price_0": "-1"}, "price"),
            ({"price_0": "1.234"}, "price"),
            ({"price_1": ""}, "price"),
            ({"price_1": "XXXX"}, "price"),
        ]

    def assert_field_error(self, response, field):
        self.assertEqual(response.status_code, 400)
        errors = response.json()["errors"]
        self.assertIn(field, errors)
        self.assertTrue(errors[field][0])

    def test_create(self):
        response = self.send("post", URL, self.payload())
        self.assertEqual(response.status_code, 201)
        season_pass = SeasonPass.objects.get()
        self.assertEqual(season_pass.user, self.user)
        self.assertEqual(season_pass.skiarea, self.area)
        self.assertIsNone(season_pass.skiarea_network)
        self.assertEqual(season_pass.valid_from, date(2025, 12, 1))
        self.assertEqual(season_pass.valid_until, date(2026, 4, 30))
        self.assertEqual(season_pass.price, Money("549.00", "CHF"))

    def test_create_network_pass_with_one_day_and_free(self):
        payload = self.payload(
            skiarea=None, skiarea_network=str(self.network.pk), valid_until="2025-12-01", price_0="0", price_1="EUR"
        )
        self.assertEqual(self.send("post", URL, payload).status_code, 201)
        self.assertEqual(SeasonPass.objects.get().price, Money(0, "EUR"))

    def test_create_ignores_a_user_in_the_payload(self):
        other = User.objects.create_user("other", "other@example.com", "pw")
        self.assertEqual(self.send("post", URL, self.payload(user=other.pk)).status_code, 201)
        self.assertEqual(SeasonPass.objects.get().user, self.user)

    def test_create_rejects_invalid_fields(self):
        for changes, field in self.invalid_cases():
            with self.subTest(changes=changes, field=field):
                self.assert_field_error(self.send("post", URL, self.payload(**changes)), field)
        self.assertFalse(SeasonPass.objects.exists())

    def test_missing_fields_are_named(self):
        response = self.send("post", URL, {})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            set(response.json()["errors"]), {"skiarea", "skiarea_network", "valid_from", "valid_until", "price"}
        )

    def test_update(self):
        season_pass = self.make_pass()
        payload = self.payload(skiarea=None, skiarea_network=str(self.network.pk))
        response = self.send("patch", f"{URL}{season_pass.pk}/", payload)
        self.assertEqual(response.status_code, 204)
        season_pass.refresh_from_db()
        self.assertIsNone(season_pass.skiarea)
        self.assertEqual(season_pass.skiarea_network, self.network)
        self.assertEqual(season_pass.valid_until, date(2026, 4, 30))
        self.assertEqual(season_pass.price, Money("549.00", "CHF"))
        self.assertEqual(SeasonPass.objects.count(), 1)

    def test_update_rejects_invalid_fields_and_keeps_the_pass(self):
        season_pass = self.make_pass()
        before = SeasonPass.objects.filter(pk=season_pass.pk).values().get()
        for changes, field in self.invalid_cases():
            with self.subTest(changes=changes, field=field):
                response = self.send("patch", f"{URL}{season_pass.pk}/", self.payload(**changes))
                self.assert_field_error(response, field)
        self.assertEqual(SeasonPass.objects.filter(pk=season_pass.pk).values().get(), before)

    def test_bad_body(self):
        season_pass = self.make_pass()
        for body in ["", "{", "[]", '"x"', "null", b"\xff\xfe", "[" * 100000]:
            for method, url in [("post", URL), ("patch", f"{URL}{season_pass.pk}/")]:
                with self.subTest(method=method, body=body[:10]):
                    response = self.send(method, url, body)
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("__all__", response.json()["errors"])
        self.assertEqual(SeasonPass.objects.count(), 1)

    def test_other_users_pass_is_404(self):
        other = User.objects.create_user("other", "other@example.com", "pw")
        season_pass = self.make_pass(user=other)
        self.assertEqual(self.send("patch", f"{URL}{season_pass.pk}/", self.payload()).status_code, 404)
        self.assertEqual(self.send("patch", f"{URL}{season_pass.pk}/", "{").status_code, 404)
        season_pass.refresh_from_db()
        self.assertEqual(season_pass.price, Money(100, "CHF"))

    @override_settings(PREMIUM_ENABLED=True)
    def test_non_premium_is_403(self):
        free = User.objects.create_user("free", "free@example.com", "pw")
        UserProfile.objects.create(user=free, profile_confirmed=True)
        season_pass = self.make_pass(user=free)
        self.client.force_login(free)
        self.assertEqual(self.send("post", URL, self.payload()).status_code, 403)
        self.assertEqual(self.send("patch", f"{URL}{season_pass.pk}/", self.payload()).status_code, 403)
        self.assertEqual(SeasonPass.objects.count(), 1)


class SeasonPassCleanTests(SeasonPassTestBase):
    def test_full_clean_names_the_fields(self):
        season_pass = SeasonPass(
            user=self.user, valid_from=date(2026, 1, 2), valid_until=date(2026, 1, 1), price=Money(-1, "CHF")
        )
        with self.assertRaises(ValidationError) as caught:
            season_pass.full_clean()
        self.assertEqual(set(caught.exception.message_dict), {"skiarea", "skiarea_network", "valid_until", "price"})


class CostHomeTests(SeasonPassTestBase):
    def get_page(self, today=date(2026, 12, 22)):
        with mock.patch("activities.utils.seasons.timezone.localdate", return_value=today):
            return self.client.get(reverse("cost_home"))

    def test_add_modal_is_prefilled_with_the_current_season(self):
        response = self.get_page()
        self.assertContains(response, 'type="date" class="form-control" id="addValidFrom" name="valid_from"')
        self.assertContains(response, 'value="2026-07-01"')
        self.assertContains(response, 'value="2027-06-30"')

    def test_prefill_follows_the_users_season_start(self):
        UserProfile.objects.filter(user=self.user).update(season_start_month=10, season_start_day=15)
        response = self.get_page(today=date(2026, 10, 14))
        self.assertContains(response, 'value="2025-10-15"')
        self.assertContains(response, 'value="2026-10-14"')

    def test_edit_button_carries_names_dates_and_price(self):
        self.make_pass(price=Money("1234.50", "CHF"))
        self.make_pass(skiarea=None, skiarea_network=self.network)
        response = self.get_page()
        self.assertContains(response, 'data-pass-skiarea-name="Home Area"')
        self.assertContains(response, 'data-pass-network-name="Network"')
        self.assertContains(response, 'data-pass-valid-from="2025-01-01"')
        self.assertContains(response, 'data-pass-price-amount="1234.50"')

    def test_top_ski_areas_are_offered(self):
        other = User.objects.create_user("other", "other@example.com", "pw")
        areas = [SkiArea.objects.create(osm_id=10 + i, name=f"Area {i}") for i in range(6)]
        unnamed = SkiArea.objects.create(osm_id=30, name=None)
        foreign = SkiArea.objects.create(osm_id=31, name="Someone else's")
        when = datetime(2026, 1, 1, 9, tzinfo=ZoneInfo("UTC"))
        # Area i gets i + 1 activities, so Area 0 is the one left out
        rows = [(self.user, area) for i, area in enumerate(areas) for _ in range(i + 1)]
        rows += [(self.user, unnamed)] * 9 + [(other, foreign)] * 9 + [(self.user, None)] * 9
        for user, area in rows:
            Activity.objects.create(
                user=user,
                ski_area=area,
                timestamp=when,
                start_time=when,
                timezone="Europe/Zurich",
                total_elapsed_time=timedelta(hours=5),
                total_timer_time=timedelta(hours=4),
                total_distance=30000,
                start_position=Point(8.5, 46.7, srid=4326),
            )

        response = self.get_page()

        self.assertEqual(
            [area["name"] for area in response.context["top_areas"]],
            ["Area 5", "Area 4", "Area 3", "Area 2", "Area 1"],
        )
        self.assertContains(response, "Your ski areas")
        self.assertContains(response, f'data-skiarea-id="{areas[5].pk}"')

    def test_no_areas_no_suggestions(self):
        self.assertNotContains(self.get_page(), "Your ski areas")

    def test_no_datepicker_assets(self):
        response = self.get_page()
        self.assertNotContains(response, "datepicker")

    def test_post_does_not_create_a_pass(self):
        response = self.client.post(reverse("cost_home"), {"priceAdd_0": "1", "priceAdd_1": "CHF"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(SeasonPass.objects.exists())
