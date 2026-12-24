"""``PUT`` and ``DELETE /api/v1/ticket-prices/{area_id}/{season}`` over HTTP, on invented areas."""

import io
import json
import threading
import time
import zipfile
from datetime import date

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection, connections, transaction
from django.test import Client, TransactionTestCase, override_settings

from core.export import build_export
from core.models import UserProfile
from cost.models import TicketPrice

from .support import make_activity
from .test_areas import at, make_covered_area
from .test_pass_days import PassDays, chf


def url(area, season="2025-2026"):
    return f"/api/v1/ticket-prices/{getattr(area, 'pk', area)}/{season}"


class TicketPrices(PassDays):
    def put(self, area, amount="60", currency="CHF", season="2025-2026", status=204, client=None):
        body = json.dumps({"amount": amount, "currency": currency})
        return self.send(url(area, season), body, status, client)

    def send(self, path, body, status, client=None):
        response = (client or self.client).put(path, body, content_type="application/json")
        self.assertEqual(response.status_code, status, response.content)
        return response

    def remove(self, area, season="2025-2026", status=204):
        response = self.client.delete(url(area, season))
        self.assertEqual(response.status_code, status, response.content)
        return response

    def own(self):
        return [
            (t.valid_from, t.valid_until, str(t.price.amount), str(t.price.currency))
            for t in TicketPrice.objects.filter(user=self.user).order_by("valid_from", "pk")
        ]

    def everything(self):
        return list(TicketPrice.objects.order_by("pk").values())


# Keeps the runner from running the tests of ``PassDays`` and ``Passes`` twice
for _name in [n for n in dir(PassDays) if n.startswith("test_")]:
    setattr(TicketPrices, _name, None)


class Writes(TicketPrices):
    def test_enter_change_remove_and_the_verdict_follows(self):
        area = make_covered_area("Fictive Alps")
        season_pass = self.season_pass(area, "180.00")
        for day in (10, 11, 12):
            self.activity(area, day)
        self.assertEqual(self.verdict()["state"], "unpriced")

        self.put(area, "60")
        self.assertEqual(self.own(), [(date(2025, 7, 1), date(2026, 6, 30), "60.00", "CHF")])
        self.assertEqual((self.verdict()["state"], self.verdict()["paid_off_day"]), ("paid_off", 3))
        rows = self.page(season_pass)["days"]
        self.assertEqual({(r["ticket"]["amount"], r["source"]) for r in rows}, {("60.00", "own")})
        self.assertEqual({(a["price"]["amount"], a["own"]) for r in rows for a in r["areas"]}, {("60.00", True)})

        self.put(area, "90,5".replace(",", "."))
        self.assertEqual((self.verdict()["paid_off_day"], self.verdict()["tickets"]), (2, chf("271.50")))

        self.remove(area)
        self.assertEqual((self.verdict()["state"], self.own()), ("unpriced", []))
        self.remove(area)

    def test_days_without_a_pass_follow(self):
        area = make_covered_area()
        self.activity(area, 10)
        self.put(area, "60")
        self.assertEqual(self.without()["totals"], [chf("60.00")])
        self.remove(area)
        self.assertEqual(self.without()["totals"], [])

    def test_a_eur_price_is_never_shown_or_saved_as_chf(self):
        area = make_covered_area()
        season_pass = self.season_pass(area, "100.00")
        self.activity(area, 10)
        self.put(area, "60", "EUR")
        self.assertEqual(self.own()[0][2:], ("60.00", "EUR"))
        [row] = self.page(season_pass)["days"]
        self.assertEqual((row["ticket"], row["other_ticket"]), (None, {"amount": "60.00", "currency": "EUR"}))
        self.assertEqual(row["areas"][0]["price"], {"amount": "60.00", "currency": "EUR"})
        found = self.verdict()
        self.assertEqual((found["state"], found["tickets"]), ("unpriced", None))

    def test_the_season_is_the_users_own(self):
        UserProfile.objects.update_or_create(
            user=self.user, defaults={"season_start_month": 9, "season_start_day": 15, "timezone": "Europe/Zurich"}
        )
        area = make_covered_area()
        self.activity(area, 14, month=9, year=2025)
        self.activity(area, 15, month=9, year=2025)
        self.assertEqual([row["season"] for row in self.without()["days"]], ["2025-2026", "2024-2025"])
        self.put(area, "60")
        self.assertEqual(self.own(), [(date(2025, 9, 15), date(2026, 9, 14), "60.00", "CHF")])
        self.assertEqual([row["ticket"] for row in self.without()["days"]], [chf("60.00"), None])

    def test_an_area_no_pass_covers_and_one_never_visited(self):
        self.put(make_covered_area(), "60")
        self.assertEqual(len(self.own()), 1)

    def test_amounts_at_the_edges(self):
        area = make_covered_area()
        for amount, currency, stored in (
            ("0", "CHF", "0.00"),
            ("9999999.99", "CHF", "9999999.99"),
            ("5000", "JPY", "5000.00"),
            ("5000.00", "JPY", "5000.00"),
            ("67.5", "GBP", "67.50"),
        ):
            with self.subTest(amount, currency=currency):
                self.put(area, amount, currency)
                self.assertEqual(self.own()[0][2:], (stored, currency))

    def test_what_is_refused_stores_nothing(self):
        area = make_covered_area()
        self.ticket(area, 80)
        self.put(area, "55")
        before = self.everything()
        amounts = ["NaN", "1e400", "Infinity", "-1", "1.234", "1,5", "12345678", "", " 5", "5\n", "\u0665"]
        bodies = [json.dumps({"amount": amount, "currency": "CHF"}) for amount in amounts]
        bodies += [
            '{"amount": 60, "currency": "CHF"}',
            '{"amount": NaN, "currency": "CHF"}',
            '{"amount": 1e400, "currency": "CHF"}',
            '{"amount": "60", "currency": "chf"}',
            '{"amount": "60", "currency": "CAD"}',
            '{"amount": "60", "currency": "ZZZ"}',
            '{"amount": "5000.50", "currency": "JPY"}',
            '{"amount": "60"}',
            '{"amount": "60", "currency": "CHF", "user": 1}',
        ]
        for body in bodies:
            with self.subTest(body):
                self.send(url(area), body, 422)
        for path in (
            url(999999),
            url(10**30),
            url(area, "2025-2027"),
            url(area, "0000-0001"),
            url(area, "2025-26"),
            url(area, "2025-2026%0A"),
        ):
            with self.subTest(path):
                self.send(path, '{"amount": "60", "currency": "CHF"}', 404)
                self.assertEqual(self.client.delete(path).status_code, 404)
        self.assertEqual(self.everything(), before)

    def test_fields_of_a_refusal(self):
        area = make_covered_area()
        found = self.put(area, "x", status=422).json()["error"]["fields"]
        self.assertEqual(found, [{"path": ["body", "body", "amount"], "code": "string_pattern_mismatch"}])
        found = self.put(area, "60", "CAD", status=422).json()["error"]["fields"]
        self.assertEqual(found, [{"path": ["body", "body", "currency"], "code": "unknown_currency"}])
        found = self.put(area, "1.50", "JPY", status=422).json()["error"]["fields"]
        self.assertEqual([field["code"] for field in found], ["whole_amount"])

    def test_general_and_other_users_rows_never_change(self):
        area = make_covered_area()
        self.ticket(area, 80)
        self.ticket(area, 90, user=self.other)
        before = self.everything()
        self.put(area, "60")
        self.put(area, "70", "EUR")
        self.remove(area)
        self.assertEqual(self.everything(), before)

    def test_without_a_csrf_token(self):
        area = make_covered_area()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(self.put(area, status=403, client=client).json()["error"]["code"], "csrf_failed")
        self.assertEqual(client.delete(url(area)).status_code, 403)
        self.assertEqual(self.own(), [])

    @override_settings(USER_ACTION_RATE_LIMITS={"cost_write": [(3, 3600)]})
    def test_the_limit_counts_what_is_valid(self):
        area = make_covered_area()
        self.put(area, "x", status=422)
        self.put(999999, status=404)
        self.put(area, "1")
        self.put(area, "2")
        self.remove(area)
        response = self.put(area, "3", status=429)
        self.assertGreater(int(response["Retry-After"]), 0)
        self.assertEqual(response.json()["error"]["code"], "rate_limited")
        self.remove(area, status=429)
        self.assertEqual(self.own(), [])

    def test_the_limit_of_the_settings(self):
        from django.conf import settings

        self.assertEqual(settings.USER_ACTION_RATE_LIMITS["cost_write"], [(120, 3600), (300, 86400)])

    @override_settings(PREMIUM_ENABLED=True)
    def test_earlier_seasons_work_without_premium(self):
        area = make_covered_area()
        make_activity(self.user, ski_area_id=area.pk, start_time=at(2020, 1, 10))
        self.get("/api/v1/ticket-days", 403, season="2019-2020")
        self.put(area, "60", season="2019-2020")
        self.assertEqual(self.own(), [(date(2019, 7, 1), date(2020, 6, 30), "60.00", "CHF")])
        self.remove(area, season="2019-2020")

    def test_the_export_has_the_price(self):
        self.put(make_covered_area("Fictive Alps"), "61.50", "EUR")
        buffer = io.BytesIO()
        build_export(self.user, buffer, deadline=float("inf"))
        [price] = json.loads(zipfile.ZipFile(buffer).read("slopelog.json"))["ticket_prices"]
        self.assertEqual(price["price"], {"amount": "61.50", "currency": "EUR"})


class AtOnce(TransactionTestCase):
    """Parallel requests on Postgres. They are held at their first write, so that all of them have read by then."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("u")
        self.area = make_covered_area()
        enabled = override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({self.user.pk}))
        enabled.enable()
        self.addCleanup(enabled.disable)

    def waiting(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
            return cursor.fetchone()[0]

    def at_once(self, calls):
        """The status codes of the calls, each ``(method, body)``, run in parallel."""
        clients = [Client() for _ in calls]
        for client in clients:
            client.force_login(self.user)
        codes = []

        def run(client, method, body):
            try:
                send = getattr(client, method)
                response = send(url(self.area), body, content_type="application/json") if body else send(url(self.area))
                codes.append(response.status_code)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=run, args=(c, *call)) for c, call in zip(clients, calls)]
        with transaction.atomic():
            with connection.cursor() as cursor:
                # Reads pass, writes wait
                cursor.execute(f"LOCK TABLE {TicketPrice._meta.db_table} IN EXCLUSIVE MODE")
            for thread in threads:
                thread.start()
            deadline = time.monotonic() + 20
            # pg_stat_activity is a snapshot per transaction: clear it to see new waiters
            while time.monotonic() < deadline:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_stat_clear_snapshot()")
                if self.waiting() >= len(calls):
                    break
                time.sleep(0.05)
        for thread in threads:
            thread.join(20)
        return codes

    def body(self, amount):
        return json.dumps({"amount": str(amount), "currency": "CHF"})

    def test_eight_equal_requests_write_one_row_once(self):
        codes = self.at_once([("put", self.body(60))] * 8)
        self.assertEqual(codes, [204] * 8)
        row = TicketPrice.objects.get()
        later = TicketPrice.objects.create(skiarea=self.area, price=1, valid_from=date.min, valid_until=date.min)
        self.assertEqual(later.pk, row.pk + 1)  # one insert in all

    def test_eight_different_requests_leave_one_row(self):
        codes = self.at_once([("put", self.body(60 + n)) for n in range(8)])
        self.assertEqual(codes, [204] * 8)
        self.assertIn(TicketPrice.objects.get().price.amount, range(60, 68))

    def test_setting_and_removing_at_once(self):
        codes = self.at_once([("put", self.body(60 + n)) for n in range(4)] + [("delete", None)] * 4)
        self.assertEqual(codes, [204] * 8)
        self.assertLessEqual(TicketPrice.objects.count(), 1)
