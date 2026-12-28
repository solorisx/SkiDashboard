"""Connecting to Polar and refreshing its tokens. Tokens, codes and answers are invented; nothing leaves the test."""

import json
import logging
import threading
import time
from contextlib import nullcontext
from datetime import timedelta
from unittest import mock
from urllib.parse import parse_qs, parse_qsl, urlsplit

import httpx
from django.contrib import admin
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from activities import polar_link
from activities.models import Activity, ActivitySource, IgnoredSource, PolarConnection, StoredTrack
from activities.tests.helpers import make_activity
from activities.tests.test_strava_token import WAIT_SECONDS, Call
from core import account_deletion
from core.export import _general
from core.logging_filters import RedactSecretsFilter

SECRET = "invented-client-secret"
SECRETS = (SECRET, "access-", "refresh-", "code-", "foreign-text")
CONNECT = "/api/v1/polar/connect"
CALLBACK = "/accounts/polar/callback/"
polar_settings = override_settings(POLAR_CLIENT_ID="invented-client", POLAR_CLIENT_SECRET=SECRET)


def tokens(number=1, **changes):
    return {
        "access_token": f"access-{number}",
        "refresh_token": f"refresh-{number}",
        "token_type": "bearer",
        "expires_in": 3600,
        "scope": "training_sessions:read",
        **changes,
    }


def refused(error, status=400):
    return httpx.Response(status, json={"error": error, "error_description": "foreign-text"})


class PolarMixin:
    """Stands in for Polar's token address. ``answer`` is a response, an error to raise or a function."""

    def setUp(self):
        super().setUp()
        self.requests = []
        self.answer = httpx.Response(200, json=tokens())
        transport = httpx.MockTransport(self.handle)
        patcher = mock.patch.object(
            httpx.HTTPTransport, "handle_request", lambda _, request: transport.handle_request(request)
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.enterContext(polar_settings)
        self.user = User.objects.create_user("skier", "skier@example.com")

    def handle(self, request):
        self.requests.append(request)
        answer = self.answer(request) if callable(self.answer) else self.answer
        if isinstance(answer, Exception):
            raise answer
        return answer

    def sent(self, number=-1):
        return dict(parse_qsl(self.requests[number].content.decode()))

    def make_connection(self, user=None, expires_in=timedelta(0), **fields):
        values = {"access_token": "access-0", "refresh_token": "refresh-0", "expires_at": timezone.now() + expires_in}
        return PolarConnection.objects.create(user=user or self.user, **{**values, **fields})

    def row(self):
        return PolarConnection.objects.values_list("access_token", "refresh_token", "reconnect").get(user=self.user)

    def assert_nothing_secret(self, *texts):
        for text in texts:
            for secret in SECRETS:
                self.assertNotIn(secret, str(text))


class ConnectTests(PolarMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({self.user.pk})))
        self.client.force_login(self.user)
        self.steps = self.enterContext(mock.patch("activities.tasks.polar_history_step_task.apply_async"))

    def connect(self):
        """Start connecting; the state that Polar would send back."""
        response = self.client.post(CONNECT)
        self.assertEqual(response.status_code, 200)
        self.address = response.json()["url"]
        return parse_qs(urlsplit(self.address).query)["state"][0]

    def come_back(self, client=None, **query):
        response = (client or self.client).get(CALLBACK, query)
        self.assertEqual(response.status_code, 302)
        address, _, result = response["Location"].partition("?polar=")
        self.assertEqual(address, "/app/settings/polar")
        return result

    def assert_nothing_happened(self):
        self.assertEqual(self.requests, [])
        self.assertFalse(PolarConnection.objects.exists())

    def test_connect(self):
        state = self.connect()
        self.assertTrue(self.address.startswith("https://auth.polar.com/oauth/authorize?"))
        query = dict(parse_qsl(urlsplit(self.address).query))
        redirect_uri = f"http://testserver{CALLBACK}"
        self.assertEqual(
            query,
            {
                "client_id": "invented-client",
                "response_type": "code",
                "scope": "training_sessions:read",
                "state": state,
                "redirect_uri": redirect_uri,
            },
        )
        self.assert_nothing_happened()

        self.assertEqual(self.come_back(state=state, code="code-1"), "connected")

        self.assertEqual(
            self.sent(), {"grant_type": "authorization_code", "code": "code-1", "redirect_uri": redirect_uri}
        )
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0].url, "https://auth.polar.com/oauth/token")
        timeout = self.requests[0].extensions["timeout"]
        self.assertEqual((timeout["connect"], timeout["read"]), (2, 3))
        self.assertEqual(self.row(), ("access-1", "refresh-1", False))
        left = PolarConnection.objects.get().expires_at - timezone.now()
        self.assertAlmostEqual(left.total_seconds(), 3600, delta=30)

    def test_connect_again_starts_anew(self):
        """It can be another Polar account."""
        long_ago = timezone.now() - timedelta(days=9)
        before = self.make_connection(
            reconnect=True,
            connected_on=long_ago,
            last_looked_on=long_ago,
            history_from=long_ago.date(),
            tries={"5": 1},
        )
        state = self.connect()
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.come_back(state=state, code="code-1"), "connected")
        self.assertEqual(self.row(), ("access-1", "refresh-1", False))
        row = PolarConnection.objects.get()
        self.assertEqual((row.pk, row.last_looked_on, row.history_from, row.tries), (before.pk, None, None, {}))
        self.assertLess(timezone.now() - row.connected_on, timedelta(minutes=1))
        self.assertTrue(
            [q for q in queries if "activities_polarconnection" in q["sql"] and "FOR UPDATE" in q["sql"]],
            "the row is not locked",
        )

    def test_connecting_starts_the_history(self):
        for self.steps.side_effect in (None, OSError("foreign-text")):
            cache.clear()
            self.steps.reset_mock()
            state = self.connect()
            with self.assertLogs("activities.polar_link", "WARNING") if self.steps.side_effect else nullcontext():
                self.assertEqual(self.come_back(state=state, code="code-1"), "connected")
            self.steps.assert_called_once()

    def test_cancelled_at_polar(self):
        self.assertEqual(self.come_back(state=self.connect(), error="access_denied"), "cancelled")
        self.assert_nothing_happened()
        self.assertEqual(self.come_back(state=self.connect(), error="server_error"), "failed")
        self.assert_nothing_happened()

    def test_state_that_does_not_fit(self):
        self.connect()
        self.assertEqual(self.come_back(state="other", code="code-1"), "failed")
        state = self.connect()
        self.assertEqual(self.come_back(code="code-1"), "failed")
        self.assertEqual(self.come_back(state=state, code="code-1"), "failed", "the state was used")
        self.assertEqual(self.come_back(state="", code="code-1"), "failed", "nothing was started")
        self.assert_nothing_happened()

    def test_state_works_once(self):
        state = self.connect()
        self.assertEqual(self.come_back(state=state, code="code-1"), "connected")
        PolarConnection.objects.all().delete()
        self.requests.clear()
        self.assertEqual(self.come_back(state=state, code="code-2"), "failed")
        self.assert_nothing_happened()

    def test_state_lasts_ten_minutes(self):
        for minutes, result in ((11, "failed"), (9, "connected")):
            state = self.connect()
            with mock.patch("activities.polar_link.time.time", return_value=time.time() + minutes * 60):
                self.assertEqual(self.come_back(state=state, code="code-1"), result)
            if result == "failed":
                self.assert_nothing_happened()

    def test_state_of_another_user(self):
        state = self.connect()
        other = User.objects.create_user("other")
        elsewhere = Client()
        elsewhere.force_login(other)
        self.assertEqual(self.come_back(elsewhere, state=state, code="code-1"), "failed")
        # The same browser, should the session ever outlive a change of user
        session = self.client.session
        session[polar_link.CONNECTING] = [state, other.pk, int(time.time())]
        session.save()
        self.assertEqual(self.come_back(state=state, code="code-1"), "failed")
        self.assert_nothing_happened()

    def test_signed_out(self):
        state = self.connect()
        self.assertEqual(self.come_back(Client(), state=state, code="code-1"), "failed")
        self.client.logout()
        self.assertEqual(self.come_back(state=state, code="code-1"), "failed")
        self.assert_nothing_happened()

    def test_answers_that_store_nothing(self):
        cases = {
            "no expiry": httpx.Response(200, json=tokens(expires_in=None)),
            "no refresh token": httpx.Response(200, json=tokens(refresh_token=None)),
            "text": httpx.Response(200, text="foreign-text"),
            "timeout": httpx.ReadTimeout("foreign-text"),
            "used code": refused("invalid_grant"),
        }
        for name, self.answer in cases.items():
            with self.subTest(name), self.assertLogs("activities.polar_link", "WARNING") as logs:
                self.assertEqual(self.come_back(state=self.connect(), code="code-1"), "failed")
                self.assert_nothing_secret(logs.output)
                self.assertEqual(logs.records[0].levelname, "WARNING")
        self.assertFalse(PolarConnection.objects.exists())

    def test_refused_client_is_an_error(self):
        self.answer = refused("invalid_client", 401)
        with self.assertLogs("activities.polar_link", "ERROR") as logs:
            self.assertEqual(self.come_back(state=self.connect(), code="code-1"), "failed")
        self.assert_nothing_secret(logs.output)

    def test_not_set_up(self):
        state = self.connect()
        for setting in ("POLAR_CLIENT_ID", "POLAR_CLIENT_SECRET"):
            with self.subTest(setting), override_settings(**{setting: ""}):
                self.assertEqual(self.client.get(CALLBACK, {"state": state, "code": "code-1"}).status_code, 404)
                self.assertEqual(Client().get(CALLBACK).status_code, 404)
        self.assert_nothing_happened()


class AccessTokenTests(PolarMixin, TransactionTestCase):
    def get_token(self):
        return polar_link.access_token(self.user)

    def test_a_token_that_lasts_needs_neither_lock_nor_request(self):
        self.make_connection(expires_in=timedelta(minutes=6))
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.get_token(), "access-0")
        self.assertEqual(len(queries), 1)
        self.assertEqual(self.requests, [])

    def test_refresh_saves_the_new_tokens(self):
        self.make_connection(expires_in=timedelta(minutes=4), tries={"5": 1})
        self.assertEqual(self.get_token(), "access-1")
        self.assertEqual(self.sent(), {"grant_type": "refresh_token", "refresh_token": "refresh-0"})
        self.assertEqual(self.row(), ("access-1", "refresh-1", False))
        self.assertEqual(PolarConnection.objects.get().tries, {"5": 1})
        self.assertEqual(self.get_token(), "access-1")
        self.assertEqual(len(self.requests), 1)

    def test_a_refresh_token_that_is_not_replaced_stays(self):
        self.make_connection()
        self.answer = httpx.Response(200, json=tokens(refresh_token=None))
        self.get_token()
        self.assertEqual(self.row(), ("access-1", "refresh-0", False))

    def test_two_refreshes_at_once_send_one_request(self):
        self.make_connection()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def slow(request):
            entered.set()
            release.wait(WAIT_SECONDS)
            return httpx.Response(200, json=tokens(len(self.requests)))

        self.answer = slow
        first = Call(self.get_token)
        self.assertTrue(entered.wait(WAIT_SECONDS))
        second = Call(self.get_token)
        self.assertTrue(self.somebody_waits(), "the second caller doesn't wait for the row")
        release.set()

        results = [(call.finish().result, call.error) for call in (first, second)]

        self.assertEqual(results, [("access-1", None), ("access-1", None)])
        self.assertEqual(len(self.requests), 1)

    def somebody_waits(self):
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT count(*) FROM pg_stat_activity"
                    " WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
                if cursor.fetchone()[0]:
                    return True
            time.sleep(0.02)
        return False

    def test_disconnected_during_the_wait(self):
        self.make_connection()
        deleted, commit = threading.Event(), threading.Event()
        self.addCleanup(commit.set)

        def disconnect():
            with transaction.atomic():
                PolarConnection.objects.all().delete()
                deleted.set()
                commit.wait(WAIT_SECONDS)

        disconnecting = Call(disconnect)
        self.assertTrue(deleted.wait(WAIT_SECONDS))
        call = Call(self.get_token)
        self.assertTrue(self.somebody_waits())
        commit.set()
        self.assertIsNone(disconnecting.finish().error)
        self.assertIsInstance(call.finish().error, polar_link.NoAccess)
        self.assertEqual(self.requests, [])

    def test_answers_that_change_nothing(self):
        before = PolarConnection.objects.filter(pk=self.make_connection().pk).values()
        stored = before.get()
        cases = {
            "connect timeout": httpx.ConnectTimeout("foreign-text"),
            "read timeout": httpx.ReadTimeout("foreign-text"),
            "no connection": httpx.ConnectError("foreign-text"),
            "server error": httpx.Response(503, text="foreign-text"),
            "not JSON": httpx.Response(200, text="foreign-text"),
            "nested too deep": httpx.Response(200, text="[" * 200_000),
            "a list": httpx.Response(200, json=["foreign-text"]),
            "no expiry": httpx.Response(200, json=tokens(expires_in=None)),
            "expiry is text": httpx.Response(200, json=tokens(expires_in="foreign-text")),
            "no access token": httpx.Response(200, json=tokens(access_token=None)),
            "a token that can't be stored": httpx.Response(200, json=tokens(refresh_token="refresh-\x00")),
            "a token that can't be sent": httpx.Response(200, json=tokens(access_token="access-\n1")),
            "too many requests": refused("temporarily_unavailable", 429),
        }
        for name, self.answer in cases.items():
            with self.subTest(name), self.assertLogs("activities.polar_link", "WARNING") as logs:
                with self.assertRaises(polar_link.NoAccess) as raised:
                    self.get_token()
                self.assertEqual([record.levelname for record in logs.records], ["WARNING"])
                self.assert_nothing_secret(logs.output, repr(raised.exception), raised.exception.__context__)
                self.assertEqual(before.get(), stored)
        self.assertEqual(len(self.requests), len(cases))

    def test_invalid_grant_asks_for_connecting_again(self):
        self.make_connection()
        self.answer = refused("invalid_grant")
        with self.assertLogs("activities.polar_link", "WARNING") as logs, self.assertRaises(polar_link.NoAccess):
            self.get_token()
        self.assert_nothing_secret(logs.output)
        self.assertEqual(self.row(), ("access-0", "refresh-0", True))
        with self.assertRaises(polar_link.NoAccess):
            self.get_token()
        self.assertEqual(len(self.requests), 1)

    def test_invalid_client_is_an_error_and_changes_nothing(self):
        self.make_connection()
        self.answer = refused("invalid_client", 401)
        with self.assertLogs("activities.polar_link", "ERROR") as logs, self.assertRaises(polar_link.NoAccess):
            self.get_token()
        self.assertIn("client id or secret refused", logs.output[0])
        self.assert_nothing_secret(logs.output)
        self.assertEqual(self.row(), ("access-0", "refresh-0", False))

    def test_not_connected(self):
        with self.assertRaises(polar_link.NoAccess):
            self.get_token()
        self.assertEqual(self.requests, [])

    def test_no_refresh_inside_a_longer_transaction(self):
        self.make_connection()
        with self.assertRaisesMessage(RuntimeError, "durable"), transaction.atomic():
            self.get_token()
        self.assertEqual(self.requests, [])

    def test_account_deletion_waits_for_a_refresh(self):
        self.make_connection()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def slow(request):
            entered.set()
            release.wait(WAIT_SECONDS)
            return httpx.Response(200, json=tokens())

        self.answer = slow
        refresh = Call(self.get_token)
        self.assertTrue(entered.wait(WAIT_SECONDS))
        deletion = Call(lambda: account_deletion.delete_account(self.user.pk))
        self.assertTrue(self.somebody_waits())
        # Longer than DELETE_LOCK_TIMEOUT: only the lock taken before the rows are deleted waits this long
        time.sleep(1.5)
        release.set()
        self.assertEqual((refresh.finish().result, refresh.error), ("access-1", None))
        self.assertIsNone(deletion.finish().error)
        self.assertFalse(User.objects.exists() or PolarConnection.objects.exists())


class PrivacyTests(PolarMixin, TestCase):
    def test_tokens_show_nowhere(self):
        row = self.make_connection()
        self.assert_nothing_secret(repr(row), str(row), repr([row]))
        self.assertFalse(admin.site.is_registered(PolarConnection) or admin.site.is_registered(StoredTrack))

    def test_the_download_has_the_dates_only(self):
        self.assertNotIn("polar", _general(self.user))
        when = timezone.now().replace(year=2026, month=2, day=3, hour=4, minute=5, second=6)
        self.make_connection(connected_on=when, last_looked_on=when, history_from=when.date())
        data = _general(self.user)
        self.assertEqual(
            data["polar"],
            {
                "connected_on": "2026-02-03T04:05:06+00:00",
                "last_looked_on": "2026-02-03T04:05:06+00:00",
                "history_from": "2026-02-03",
            },
        )
        self.assert_nothing_secret(json.dumps(data))

    def test_the_log_filter_knows_the_client_secret(self):
        record = logging.LogRecord("tests", logging.WARNING, "", 0, "sent %s", (SECRET,), None)
        RedactSecretsFilter().filter(record)
        self.assertEqual(record.getMessage(), "sent [redacted]")

    def test_the_http_client_does_not_log_addresses(self):
        for name in ("httpx", "httpcore.connection", "httpcore.http11"):
            self.assertFalse(logging.getLogger(name).isEnabledFor(logging.INFO), name)


class DatabaseTests(PolarMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.make_connection()
        self.day = make_activity(self.user, timezone.now(), 1)
        self.source = ActivitySource.objects.create(
            activity=self.day, user=self.user, provider="polar", external_id="5"
        )
        StoredTrack.objects.create(source=self.source, data=b"invented")

    def run_sql(self, *statements):
        with connection.cursor() as cursor:
            for statement, value in statements:
                cursor.execute(statement, [value])
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

    DAY = (
        "DELETE FROM activities_activitysource WHERE activity_id = %s",
        "DELETE FROM activities_activity WHERE id = %s",
    )

    def test_plain_sql_deletes_a_day(self):
        """As a release does that doesn't know the two tables."""
        self.run_sql(*((statement, self.day.pk) for statement in self.DAY))
        self.assertFalse(StoredTrack.objects.exists())
        self.assertTrue(PolarConnection.objects.exists())

    def test_plain_sql_deletes_an_account(self):
        self.run_sql(
            *((statement, self.day.pk) for statement in self.DAY),
            ("DELETE FROM core_userprofile WHERE user_id = %s", self.user.pk),
            ("DELETE FROM auth_user WHERE id = %s", self.user.pk),
        )
        self.assertFalse(PolarConnection.objects.exists() or StoredTrack.objects.exists())

    def test_django_deletes_both_without_loading_a_track(self):
        with CaptureQueriesContext(connection) as queries:
            self.day.delete()
        self.assertFalse([q for q in queries if "activities_storedtrack" in q["sql"]])
        self.assertFalse(StoredTrack.objects.exists())
        account_deletion.delete_account(self.user.pk)
        self.assertFalse(PolarConnection.objects.exists())


class MigrationTests(TransactionTestCase):
    def migrate(self, name=None):
        executor = MigrationExecutor(connection)
        executor.migrate([("activities", name)] if name else executor.loader.graph.leaf_nodes())

    def test_back_and_forwards(self):
        self.addCleanup(self.migrate)
        user = User.objects.create_user("skier")
        PolarConnection.objects.create(user=user, access_token="a", refresh_token="r", expires_at=timezone.now())
        day = make_activity(user, timezone.now(), 1)
        source = ActivitySource.objects.create(activity=day, user=user, provider="polar", external_id="5")
        StoredTrack.objects.create(source=source, data=b"invented")
        IgnoredSource.objects.create(user=user, provider="polar", external_id="6", start=timezone.now())

        self.migrate("0038_area_badges")

        tables = connection.introspection.table_names()
        self.assertFalse({"activities_polarconnection", "activities_storedtrack"} & set(tables))
        with connection.cursor() as cursor:  # as the release before inserts
            cursor.execute(
                "INSERT INTO activities_ignoredsource (user_id, provider, external_id, ignored_on)"
                " VALUES (%s, 'strava', '7', now())",
                [user.pk],
            )

        self.migrate()

        self.assertEqual(
            list(IgnoredSource.objects.order_by("external_id").values_list("external_id", "start", "end")),
            [("6", None, None), ("7", None, None)],
        )
        self.assertTrue(Activity.objects.filter(pk=day.pk, sources=source).exists())
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT conrelid::regclass::text, confrelid::regclass::text, confdeltype, convalidated"
                " FROM pg_constraint WHERE contype = 'f' AND conrelid IN"
                " ('activities_polarconnection'::regclass, 'activities_storedtrack'::regclass) ORDER BY 1"
            )
            self.assertEqual(
                cursor.fetchall(),
                [
                    ("activities_polarconnection", "auth_user", "c", True),
                    ("activities_storedtrack", "activities_activitysource", "c", True),
                ],
            )
