"""The committed schema, the shared types and paging."""

from datetime import datetime, timezone

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings
from djmoney.money import Money
from ninja import Schema
from pydantic import ValidationError

from activities.models import Activity
from api.management.commands.export_api_schema import SCHEMA_FILE, render_schema
from api.schemas import Instant, Metres, MoneyOut, paged
from api.v1 import api

from .support import build, make_activity


class Drift(SimpleTestCase):
    def test_committed_schema_is_current(self):
        self.assertEqual(
            SCHEMA_FILE.read_text(encoding="utf-8"),
            render_schema(),
            "api/schema/v1.json is out of date: run `python3 manage.py export_api_schema`",
        )

    def test_errors_are_in_the_schema(self):
        schema = api.schema()
        self.assertIn("ErrorOut", schema["components"]["schemas"])
        responses = schema["paths"]["/api/v1/me"]["get"]["responses"]
        self.assertLessEqual({200, 400, 401, 403, 404, 422, 429, 500}, set(responses))

    def test_a_stored_day_without_family_and_area_of_a_badge_is_valid(self):
        required = api.schema()["components"]["schemas"]["BadgeOut"]["required"]
        self.assertEqual(sorted(required), ["description", "name", "rarity"])


class Types(SimpleTestCase):
    def test_instant_metres_money(self):
        class Out(Schema):
            at: Instant
            length: Metres
            price: MoneyOut

        aware = datetime(2026, 1, 1, tzinfo=timezone.utc)
        out = Out.model_validate({"at": aware, "length": 5, "price": Money("12.5", "CHF")})
        self.assertEqual(
            out.model_dump(mode="json"),
            {"at": "2026-01-01T00:00:00Z", "length": 5.0, "price": {"amount": "12.50", "currency": "CHF"}},
        )
        with self.assertRaises(ValidationError):
            Out.model_validate({"at": datetime(2026, 1, 1), "length": 1, "price": Money("1", "CHF")})


class Row(Schema):
    id: int


@override_settings(ROOT_URLCONF="api.tests.support", NEW_CLIENT_ENABLED=True)
class Paging(TestCase):
    def test_default_and_maximum(self):
        user = User.objects.create_user("u")
        for _ in range(101):
            make_activity(user)

        @paged
        def rows(request):
            return request.scope.mine(Activity).order_by("pk")

        build(("get", "/rows", list[Row], rows))
        self.client.force_login(user)
        with override_settings(NEW_CLIENT_USER_IDS=frozenset({user.pk})):
            for query, size in (("", 50), ("?page_size=500", 100), ("?page=2&page_size=100", 1)):
                body = self.client.get(f"/api/v1/rows{query}").json()
                self.assertEqual((len(body["items"]), body["count"]), (size, 101), query)

    def test_a_huge_page_is_refused(self):
        user = User.objects.create_user("u")

        @paged
        def rows(request):
            return request.scope.mine(Activity).order_by("pk")

        build(("get", "/rows", list[Row], rows))
        self.client.force_login(user)
        with override_settings(NEW_CLIENT_USER_IDS=frozenset({user.pk})):
            self.assertEqual(self.client.get(f"/api/v1/rows?page={10**30}").status_code, 422)
