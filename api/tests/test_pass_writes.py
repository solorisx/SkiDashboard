"""``POST``, ``PUT`` and ``DELETE /api/v1/passes`` and ``GET /api/v1/networks`` over HTTP, on invented areas."""

import json
import threading
import time
from datetime import date, timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection, connections, transaction
from django.test import Client, TransactionTestCase, override_settings
from django.utils import timezone

from cost.models import SeasonPass
from osm.models import SkiAreaNetwork, SkiAreaNetworkMember

from .support import make_area
from .test_areas import make_covered_area
from .test_pass_days import PassDays

PASSES = "/api/v1/passes"
QUEUE = "cost.signals.recompute_activity_costs.delay"


def body(**change):
    found = {
        "price": {"amount": "500", "currency": "CHF"},
        "valid_from": "2025-11-01",
        "valid_until": "2026-04-30",
        **change,
    }
    return {key: value for key, value in found.items() if value is not None}


class PassWrites(PassDays):
    def setUp(self):
        super().setUp()
        self.area = make_covered_area("Fictive Alps")
        queue = mock.patch(QUEUE)
        self.queued = queue.start()
        self.addCleanup(queue.stop)

    def call(self, method, path, data=None, status=200, client=None):
        send = getattr(client or self.client, method)
        with self.captureOnCommitCallbacks(execute=True):
            response = send(path) if data is None else send(path, json.dumps(data), content_type="application/json")
        self.assertEqual(response.status_code, status, response.content)
        return response.json() if status != 204 else None

    def add(self, status=201, **change):
        change.setdefault("area_id", self.area.pk)
        return self.call("post", PASSES, body(**change), status)

    def put(self, pass_id, status=204, **change):
        change.setdefault("area_id", self.area.pk)
        return self.call("put", f"{PASSES}/{pass_id}", body(**change), status)

    def remove(self, pass_id, status=204):
        return self.call("delete", f"{PASSES}/{pass_id}", status=status)

    def stored(self):
        return list(SeasonPass.objects.order_by("pk").values())


# Keeps the runner from running the tests of ``PassDays`` and ``Passes`` twice
for _name in [n for n in dir(PassDays) if n.startswith("test_")]:
    setattr(PassWrites, _name, None)


class Writes(PassWrites):
    def test_add_change_delete_and_the_list_and_day_follow(self):
        day = self.activity(self.area, 10)
        added = self.add()["id"]
        [row] = self.passes()
        self.assertEqual((row["id"], row["area_id"], row["network_id"]), (added, self.area.pk, None))
        self.assertEqual((row["price"], row["verdict"]["days"]), ({"amount": "500.00", "currency": "CHF"}, 1))
        self.assertEqual(self.get(f"/api/v1/days/{day.pk}")["season_pass_id"], added)

        network = self.network("Fictive Card", self.area)
        self.put(added, area_id=None, network_id=network.pk, price={"amount": "600.50", "currency": "EUR"})
        [row] = self.passes()
        self.assertEqual((row["area_id"], row["network_id"], row["name"]), (None, network.pk, "Fictive Card"))
        self.assertEqual(row["price"], {"amount": "600.50", "currency": "EUR"})

        self.remove(added)
        self.assertEqual((self.passes(), self.get(f"/api/v1/days/{day.pk}")["season_pass_id"]), ([], None))

    def test_a_retry_finds_the_pass_and_queues_nothing(self):
        first = self.add()["id"]
        self.assertEqual(self.add(status=200), {"id": first})
        self.assertEqual((SeasonPass.objects.count(), self.queued.call_count), (1, 1))

    def test_an_unchanged_put_queues_nothing(self):
        added = self.add()["id"]
        self.queued.reset_mock()
        self.put(added, price={"amount": "500.00", "currency": "CHF"})
        self.queued.assert_not_called()

    def test_an_area_that_is_no_longer_covered(self):
        self.add(area_id=make_area("Gone").pk)

    def test_the_edges_of_dates_and_prices(self):
        self.add(valid_from="1990-01-01", valid_until="1990-01-01", price={"amount": "0", "currency": "CHF"})
        self.add(valid_from="2100-12-31", valid_until="2100-12-31", price={"amount": "9999999.99", "currency": "CHF"})

    def test_what_is_refused_stores_nothing(self):
        network = self.network("Fictive Card", self.area)
        added = self.add()["id"]
        before, queued = self.stored(), self.queued.call_count
        money = lambda amount, currency="CHF": {"price": {"amount": amount, "currency": currency}}
        refused = {
            "end before start": ({"valid_until": "2025-10-31"}, ["body"], "end_before_start"),
            "both targets": ({"network_id": network.pk}, ["body"], "one_target"),
            "no target": ({"area_id": None}, ["body"], "one_target"),
            "true as area": ({"area_id": True}, ["area_id"], "int_type"),
            "text as area": ({"area_id": str(self.area.pk)}, ["area_id"], "int_type"),
            "true as network": ({"area_id": None, "network_id": True}, ["network_id"], "int_type"),
            "negative": (money("-1"), ["price", "amount"], "string_pattern_mismatch"),
            "comma": (money("1,5"), ["price", "amount"], "string_pattern_mismatch"),
            "a number": (money(5), ["price", "amount"], "string_type"),
            "currency": (money("5", "ZZZ"), ["price", "currency"], "unknown_currency"),
            "cents": (money("5.50", "JPY"), ["price"], "whole_amount"),
            "no price": ({"price": None}, ["price"], "missing"),
            "too early": ({"valid_from": "1989-12-31"}, ["valid_from"], "greater_than_equal"),
            "too late": ({"valid_until": "2101-01-01"}, ["valid_until"], "less_than_equal"),
            "no such date": ({"valid_until": "2026-02-30"}, ["valid_until"], None),
            "no date": ({"valid_from": ""}, ["valid_from"], None),
            "another field": ({"user_id": self.other.pk}, ["body"], "extra_forbidden"),
        }
        for name, (change, path, code) in refused.items():
            for method, url in (("post", PASSES), ("put", f"{PASSES}/{added}")):
                with self.subTest(name, method=method):
                    data = body(**{"area_id": self.area.pk, **change})
                    fields = self.call(method, url, data, 422)["error"]["fields"]
                    self.assertEqual(fields[0]["path"][-len(path) :], path, fields)
                    if code:
                        self.assertEqual(fields[0]["code"], code)
        self.assertEqual((self.stored(), self.queued.call_count), (before, queued))

    def test_an_unknown_target_is_not_found(self):
        added = self.add()["id"]
        before = self.stored()
        for target in (
            {"area_id": 0},
            {"area_id": 10**30},
            {"area_id": None, "network_id": 10**9},
            {"area_id": None, "network_id": 10**30},
        ):
            with self.subTest(target):
                self.add(status=404, **target)
                self.put(added, status=404, **target)
        self.assertEqual(self.stored(), before)

    def test_another_users_pass_answers_like_a_missing_one(self):
        theirs = self.season_pass(self.area, user=self.other)
        before = self.stored()
        for pass_id in (theirs.pk, theirs.pk + 1000, 10**30):
            with self.subTest(pass_id):
                self.assertEqual(self.put(pass_id, status=404)["error"]["code"], "not_found")
                self.assertEqual(self.remove(pass_id, status=404)["error"]["code"], "not_found")
        self.assertEqual(self.stored(), before)

    def test_without_a_csrf_token(self):
        added = self.add()["id"]
        before = self.stored()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        for method, path, data in (
            ("post", PASSES, body(area_id=self.area.pk, valid_from="2024-11-01")),
            ("put", f"{PASSES}/{added}", body(area_id=self.area.pk, valid_from="2024-11-01")),
            ("delete", f"{PASSES}/{added}", None),
        ):
            with self.subTest(method):
                answer = self.call(method, path, data, 403, client)
                self.assertEqual(answer["error"]["code"], "csrf_failed")
        self.assertEqual(self.stored(), before)

    @override_settings(USER_ACTION_RATE_LIMITS={"cost_write": [(3, 3600)]})
    def test_the_writes_share_the_limit_of_the_prices(self):
        price = f"/api/v1/ticket-prices/{self.area.pk}/2025-2026"
        self.call("put", price, {"amount": "60", "currency": "CHF"}, 204)
        added = self.add()["id"]
        self.put(added, price={"amount": "1", "currency": "CHF"})
        before = self.stored()
        for method, path, data in (
            ("post", PASSES, body(area_id=self.area.pk)),
            ("put", f"{PASSES}/{added}", body(area_id=self.area.pk)),
            ("delete", f"{PASSES}/{added}", None),
        ):
            with self.subTest(method):
                self.assertEqual(self.call(method, path, data, 429)["error"]["code"], "rate_limited")
        self.assertEqual(self.stored(), before)

    @override_settings(PREMIUM_ENABLED=True)
    def test_without_premium(self):
        added = self.add(valid_from="2019-11-01", valid_until="2020-04-30")["id"]
        self.put(added)
        self.remove(added)


class Networks(PassWrites):
    def test_all_by_name_with_the_members_of_today_and_later(self):
        today = timezone.localdate()
        card = SkiAreaNetwork.objects.create(name="Fictive Card")
        for valid_to in (None, today, today + timedelta(days=1), today - timedelta(days=1)):
            SkiAreaNetworkMember.objects.create(ski_area_network=card, member=make_area(), valid_to=valid_to)
        empty = SkiAreaNetwork.objects.create(name="Alpine Card")
        self.assertEqual(
            self.get("/api/v1/networks"),
            [{"id": empty.pk, "name": "Alpine Card", "areas": 0}, {"id": card.pk, "name": "Fictive Card", "areas": 3}],
        )


class AtOnce(TransactionTestCase):
    """Parallel requests on Postgres."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("u")
        self.area = make_covered_area()
        enabled = override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({self.user.pk}))
        enabled.enable()
        self.addCleanup(enabled.disable)
        queue = mock.patch(QUEUE)
        self.queued = queue.start()
        self.addCleanup(queue.stop)

    def signed_in(self):
        """Not inside a transaction that holds a lock: signing in writes the user row."""
        client = Client()
        client.force_login(self.user)
        return client

    def thread(self, codes, client, method, path, data=None):
        """A started thread that sends one request and notes ``(method, status)``."""

        def run():
            try:
                send = getattr(client, method)
                response = send(path) if data is None else send(path, data, content_type="application/json")
                codes.append((method, response.status_code))
            finally:
                connections.close_all()

        thread = threading.Thread(target=run)
        thread.start()
        return thread

    def wait_for_waiting(self, number):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            with connection.cursor() as cursor:
                # pg_stat_activity is a snapshot per transaction: clear it to see new waiters
                cursor.execute("SELECT pg_stat_clear_snapshot()")
                cursor.execute(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
                if cursor.fetchone()[0] >= number:
                    return
            time.sleep(0.05)
        self.fail(f"Not {number} requests waiting")

    def at_once(self, calls):
        """The sorted answers of the calls, held at their first write so that all of them have read by then."""
        codes, threads = [], []
        clients = [self.signed_in() for _ in calls]
        with transaction.atomic():
            with connection.cursor() as cursor:
                # Reads and row locks pass, writes wait
                cursor.execute(f"LOCK TABLE {SeasonPass._meta.db_table} IN SHARE MODE")
            for client, call in zip(clients, calls):
                threads.append(self.thread(codes, client, *call))
                # In the order given: each one waits before the next starts
                self.wait_for_waiting(len(threads))
        for thread in threads:
            thread.join(20)
        return sorted(codes)

    def body(self, price=500):
        return json.dumps(body(area_id=self.area.pk, price={"amount": str(price), "currency": "CHF"}))

    def season_pass(self):
        return SeasonPass.objects.create(
            user=self.user, skiarea=self.area, price=100, valid_from=date(2025, 11, 1), valid_until=date(2026, 4, 30)
        )

    def test_eight_equal_posts_make_one_pass_and_one_recalculation(self):
        answers = self.at_once([("post", PASSES, self.body())] * 8)
        self.assertEqual(answers, [("post", 200)] * 7 + [("post", 201)])
        self.assertEqual((SeasonPass.objects.count(), self.queued.call_count), (1, 1))

    def test_eight_deletes(self):
        path = f"{PASSES}/{self.season_pass().pk}"
        self.queued.reset_mock()
        answers = self.at_once([("delete", path)] * 8)
        self.assertEqual(answers, [("delete", 204)] + [("delete", 404)] * 7)
        self.assertEqual(self.queued.call_count, 1)

    def test_a_put_after_a_delete_never_brings_the_pass_back(self):
        path = f"{PASSES}/{self.season_pass().pk}"
        answers = self.at_once([("delete", path), ("put", path, self.body())])
        self.assertEqual(answers, [("delete", 204), ("put", 404)])
        self.assertFalse(SeasonPass.objects.exists())

    def while_saving(self, method, path, delete):
        """Send the request; once it has read the pass and before it saves, start ``delete`` and give it a second."""
        codes, deletes = [], []
        first, second = self.signed_in(), self.signed_in()

        def saving(season_pass):
            deletes.append(self.thread(codes, second, *delete))
            deletes[0].join(1)

        with mock.patch.object(SeasonPass, "clean", saving):
            self.thread(codes, first, method, path, self.body()).join(20)
        deletes[0].join(20)
        return sorted(codes)

    def test_a_delete_of_the_old_page_during_a_put_is_not_undone(self):
        # The old page locks no user: the lock on the pass row is what holds it up
        season_pass = self.season_pass()
        answers = self.while_saving(
            "put", f"{PASSES}/{season_pass.pk}", ("post", f"/cost/delete_season_pass/{season_pass.pk}/")
        )
        self.assertEqual(answers, [("post", 302), ("put", 204)])
        self.assertFalse(SeasonPass.objects.exists())

    def test_a_delete_during_a_put_waits_for_it(self):
        path = f"{PASSES}/{self.season_pass().pk}"
        answers = self.while_saving("put", path, ("delete", path))
        self.assertEqual(answers, [("delete", 204), ("put", 204)])
        self.assertFalse(SeasonPass.objects.exists())
