"""Refreshing a Strava token: one caller at a time, over real database connections and threads."""

import json
import logging
import os
import socket
import threading
import time
import traceback
from datetime import timedelta
from unittest import mock

import requests
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from stravalib.exc import Fault

from activities import strava_interface
from core import error_reports

User = get_user_model()

WAIT_SECONDS = 10  # only reached when something is wrong


class Call(threading.Thread):
    """Run ``function`` on a database connection of its own."""

    def __init__(self, function):
        super().__init__(daemon=True)
        self.function = function
        self.result = self.error = None
        self.start()

    def run(self):
        try:
            self.result = self.function()
        except Exception as exc:
            self.error = exc
        finally:
            connection.close()

    def finish(self):
        self.join(WAIT_SECONDS)
        assert not self.is_alive(), "the thread is stuck"
        return self


class FakeStrava:
    """Strava's token endpoint: a refresh token works once. ``hold`` keeps the first request open."""

    def __init__(self):
        self.used = set()
        self.calls = 0
        self.mutex = threading.Lock()
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.same_access_token = None

    def hold(self):
        self.release.clear()

    def refresh(self, client_id, client_secret, refresh_token):
        with self.mutex:
            self.calls += 1
            number = self.calls
            reused = refresh_token in self.used
            self.used.add(refresh_token)
        self.entered.set()
        self.release.wait(WAIT_SECONDS)
        if reused:
            raise Fault("400 Bad Request: refresh token already used")
        return {
            "access_token": self.same_access_token or f"access-{number}",
            "refresh_token": f"refresh-{number}",
            "expires_at": int(time.time()) + 6 * 3600,
        }


class TokenRefreshTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        app = SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        account = SocialAccount.objects.create(user=self.user, provider="strava", uid="1")
        self.token = SocialToken.objects.create(
            app=app, account=account, token="old", token_secret="refresh-0", expires_at=timezone.now()
        )
        self.strava = FakeStrava()
        patcher = mock.patch("stravalib.client.Client.refresh_access_token", side_effect=self.strava.refresh)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.strava.release.set)

    def get_token(self):
        return strava_interface.get_access_token(self.user)

    def row(self):
        return SocialToken.objects.values_list("token", "token_secret").get(pk=self.token.pk)

    def assert_row_is_free(self):
        def lock():
            with transaction.atomic():
                SocialToken.objects.select_for_update(nowait=True).get(pk=self.token.pk)

        self.assertIsNone(Call(lock).finish().error)

    def wait_for_a_blocked_query(self, thread):
        """Until another connection waits for a lock; returns too if ``thread`` ends without having waited."""
        deadline = time.monotonic() + WAIT_SECONDS
        while thread.is_alive() and time.monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT count(*) FROM pg_stat_activity"
                    " WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
                if cursor.fetchone()[0]:
                    return
            time.sleep(0.02)

    def hold_row(self, change):
        """Apply ``change`` to the row in an open transaction, which ``commit.set()`` commits."""
        changed, commit = threading.Event(), threading.Event()

        def write():
            with transaction.atomic():
                change()
                changed.set()
                commit.wait(WAIT_SECONDS)

        writer = Call(write)
        self.addCleanup(commit.set)
        self.assertTrue(changed.wait(WAIT_SECONDS))
        return writer, commit

    def log_in(self):
        """What a Strava login does: save a new token on the same row."""
        SocialToken.objects.filter(pk=self.token.pk).update(
            token="login", token_secret="login-refresh", expires_at=timezone.now() + timedelta(hours=6)
        )

    def test_two_callers_refresh_once(self):
        self.strava.hold()
        first = Call(self.get_token)
        self.assertTrue(self.strava.entered.wait(WAIT_SECONDS))
        second = Call(self.get_token)
        self.wait_for_a_blocked_query(second)
        self.strava.release.set()

        results = [(call.finish().result, call.error) for call in (first, second)]

        self.assertEqual(results, [("access-1", None), ("access-1", None)])
        self.assertEqual(self.strava.calls, 1)
        self.assertEqual(self.row(), ("access-1", "refresh-1"))

    def expire_in(self, minutes):
        SocialToken.objects.filter(pk=self.token.pk).update(expires_at=timezone.now() + timedelta(minutes=minutes))

    def test_a_token_with_90_minutes_left_is_not_refreshed(self):
        self.expire_in(90)

        self.assertEqual(self.get_token(), "old")
        self.assertEqual(self.strava.calls, 0)

    def test_callers_just_inside_the_margin_refresh_once(self):
        for same_access_token in (None, "old"):
            with self.subTest(same_access_token=same_access_token):
                self.expire_in(29)
                self.strava.same_access_token = same_access_token
                self.strava.calls = 0
                self.strava.entered.clear()
                self.strava.hold()
                first = Call(self.get_token)
                self.assertTrue(self.strava.entered.wait(WAIT_SECONDS))
                others = [Call(self.get_token), Call(self.get_token)]
                for call in others:
                    self.wait_for_a_blocked_query(call)
                self.strava.release.set()

                results = {(call.finish().result, call.error) for call in (first, *others)}

                self.assertEqual(results, {(same_access_token or "access-1", None)})
                self.assertEqual(self.strava.calls, 1)

    def test_a_login_during_a_refresh_keeps_its_token(self):
        self.strava.hold()
        refresh = Call(self.get_token)
        self.assertTrue(self.strava.entered.wait(WAIT_SECONDS))
        login = Call(self.log_in)
        self.wait_for_a_blocked_query(login)
        self.strava.release.set()

        self.assertIsNone(refresh.finish().error)
        self.assertIsNone(login.finish().error)
        self.assertEqual(self.row(), ("login", "login-refresh"))

    def test_a_refresh_waits_for_a_login_and_uses_its_token(self):
        writer, commit = self.hold_row(self.log_in)
        refresh = Call(self.get_token)
        self.wait_for_a_blocked_query(refresh)
        commit.set()

        self.assertEqual((refresh.finish().result, refresh.error), ("login", None))
        self.assertIsNone(writer.finish().error)
        self.assertEqual(self.strava.calls, 0)

    def test_a_row_removed_meanwhile_is_a_value_error(self):
        writer, commit = self.hold_row(lambda: SocialToken.objects.filter(pk=self.token.pk).delete())
        refresh = Call(self.get_token)
        self.wait_for_a_blocked_query(refresh)
        commit.set()

        self.assertIsInstance(refresh.finish().error, ValueError)
        self.assertIsNone(writer.finish().error)
        self.assertEqual(self.strava.calls, 0)

    def test_a_valid_token_takes_no_lock(self):
        self.log_in()
        writer, commit = self.hold_row(
            lambda: SocialToken.objects.select_for_update(of=("self",)).get(pk=self.token.pk)
        )

        call = Call(self.get_token).finish()

        self.assertEqual((call.result, call.error), ("login", None))
        self.assertEqual(self.strava.calls, 0)
        commit.set()
        writer.finish()

    def test_a_failed_refresh_changes_nothing_and_releases_the_row(self):
        self.strava.used.add("refresh-0")

        with self.assertLogs("activities.strava_interface", "WARNING"), self.assertRaises(Fault):
            self.get_token()

        self.assertEqual(self.row(), ("old", "refresh-0"))
        self.assert_row_is_free()


class RefusedRefreshTests(TransactionTestCase):
    """How loud a refused refresh is, read by the real stravalib."""

    PROBE = "probe-answer"

    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        app = SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="probe-secret")
        account = SocialAccount.objects.create(user=self.user, provider="strava", uid="1")
        SocialToken.objects.create(
            app=app, account=account, token="old", token_secret="probe-refresh", expires_at=timezone.now()
        )

    def refused(self, status, body=None, error=None):
        """Refresh against this answer; return the one log record and the exception."""
        reply = requests.Response()
        reply.status_code = status
        reply._content = body if isinstance(body, bytes) else json.dumps(body).encode()
        with (
            mock.patch("requests.Session.request", return_value=reply, side_effect=error),
            self.assertLogs("activities.strava_interface", "DEBUG") as logs,
        ):
            try:
                strava_interface.get_access_token(self.user)
            except Exception as exc:
                raised = exc
            else:
                self.fail("the refresh did not raise")
        (record,) = logs.records
        return record, raised

    def errors(self, resource, code="invalid"):
        return [{"resource": resource, "field": self.PROBE, "code": code}]

    def test_a_refused_app_is_an_error(self):
        for status in (400, 401, 403):
            for errors in (self.errors("Application"), self.errors("Application")[0]):
                with self.subTest(status=status, errors=errors):
                    record, raised = self.refused(status, {"message": self.PROBE, "errors": errors})
                    self.assertEqual(record.levelname, "ERROR")
                    self.assertIsInstance(raised, Fault)
                    # The record has no exception of its own: the mail takes the one being handled when it is logged
                    self.assertIsNone(record.exc_info)
                    written = logging.Formatter().format(record)
                    for probe in (self.PROBE, "probe-secret", "probe-refresh", "a@example.com"):
                        self.assertNotIn(probe, written)

    @override_settings(ERROR_REPORT_EMAIL="reports@example.test")
    def test_a_refused_app_is_reported_once(self):
        reply = requests.Response()
        reply.status_code = 401
        reply._content = json.dumps({"message": self.PROBE, "errors": self.errors("Application")}).encode()
        error_reports.reset()
        self.addCleanup(error_reports.reset)
        # No assertLogs here: it would take the handler that mails out of the way
        with mock.patch("requests.Session.request", return_value=reply):
            with mock.patch.object(error_reports, "_publish") as publish:
                for _ in range(2):
                    with self.assertRaises(Fault):
                        strava_interface.get_access_token(self.user)
        publish.assert_called_once()
        report = publish.call_args.args[0]
        self.assertTrue(report["exception"].startswith("stravalib.exc."), report["exception"])
        self.assertIn("refresh_strava_token", [frame["function"] for frame in report["frames"]])
        for probe in (self.PROBE, "probe-secret", "probe-refresh", "a@example.com"):
            self.assertNotIn(probe, json.dumps(report))

    def test_everything_else_is_a_warning(self):
        limit = {"message": "Rate Limit Exceeded", "errors": self.errors("Application", "exceeded")}
        application = {"errors": self.errors("Application")}
        cases = {
            "the token": (400, {"errors": self.errors("RefreshToken")}, Fault),
            "rate limit": (429, limit, Fault),
            "server error": (503, application, Fault),
            "not JSON": (400, b"<html>Application</html>", Fault),
            "a list": (400, ["Application"], Fault),
            "errors are text": (400, {"errors": "Application"}, Fault),
            "no errors": (401, {"message": "Application"}, Fault),
        }
        for name, (status, body, expected) in cases.items():
            with self.subTest(name):
                record, raised = self.refused(status, body)
                self.assertEqual(record.levelname, "WARNING")
                self.assertIsInstance(raised, expected)

    def test_a_timeout_is_a_warning(self):
        record, raised = self.refused(200, {}, error=requests.Timeout())
        self.assertEqual(record.levelname, "WARNING")
        self.assertIsInstance(raised, requests.Timeout)

    def test_a_fault_without_a_response_is_a_warning(self):
        record, raised = self.refused(200, {"access_token": "", "refresh_token": "r", "expires_at": 2000000000})
        self.assertEqual(record.levelname, "WARNING")
        self.assertIsInstance(raised, Fault)


class UnusableResponseTests(TransactionTestCase):
    """A token response that Strava answers 200, read by the real stravalib."""

    PROBES = {"access_token": "probe-access", "refresh_token": "probe-refresh", "expires_at": 2000000000}
    MISSING = object()

    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        app = SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        account = SocialAccount.objects.create(user=self.user, provider="strava", uid="1")
        self.token = SocialToken.objects.create(
            app=app, account=account, token="old", token_secret="refresh-0", expires_at=timezone.now()
        )

    def test_the_row_is_unchanged_and_nothing_of_the_response_is_shown(self):
        text = (None, "", 41414141, ["probe-list"])
        bad = {
            "access_token": text,
            "refresh_token": text,
            "expires_at": (None, "41414141", 41414141.5, True, 41414141414141414141),
        }
        cases = [(key, value) for key, values in bad.items() for value in (self.MISSING, *values)]
        for key, value in cases:
            with self.subTest(key=key, value="missing" if value is self.MISSING else value):
                response = {**self.PROBES, key: value}
                if value is self.MISSING:
                    del response[key]

                with (
                    mock.patch("stravalib.protocol.ApiV3._request", return_value=response),
                    self.assertLogs("activities.strava_interface", "DEBUG") as logs,
                ):
                    try:
                        strava_interface.get_access_token(self.user)
                    except (Fault, KeyError):  # KeyError: stravalib's own, for a missing field
                        shown = traceback.format_exc()
                    else:
                        self.fail("the response was accepted")

                shown += "".join(logging.Formatter().format(record) for record in logs.records)
                for probe in ("probe-", "41414141"):
                    self.assertNotIn(probe, shown)
                row = SocialToken.objects.get(pk=self.token.pk)
                self.assertEqual((row.token, row.token_secret), ("old", "refresh-0"))


class HungRefreshTests(TransactionTestCase):
    """Real requests to a socket that accepts the connection and never answers."""

    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        app = SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        account = SocialAccount.objects.create(user=self.user, provider="strava", uid="1")
        self.token = SocialToken.objects.create(
            app=app, account=account, token="old", token_secret="refresh-0", expires_at=timezone.now()
        )
        self.server = socket.create_server(("127.0.0.1", 0))  # nothing ever accepts or answers
        self.addCleanup(self.server.close)
        client = strava_interface._client

        def local_client(*args, **kwargs):
            local = client(*args, **kwargs)
            local.protocol.server = f"127.0.0.1:{self.server.getsockname()[1]}"
            return local

        for patcher in (
            mock.patch.object(strava_interface, "_client", local_client),
            mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_connect_and_read_timeouts(self):
        self.assertEqual(strava_interface.TOKEN_REFRESH_TIMEOUT, (3, 10))

    def test_a_hung_refresh_ends_and_releases_the_row(self):
        def get_token():
            with self.assertLogs("activities.strava_interface", "WARNING"):
                strava_interface.get_access_token(self.user)

        with mock.patch.object(strava_interface, "TOKEN_REFRESH_TIMEOUT", (1, 1)):
            started = time.monotonic()
            call = Call(get_token)
            call.join(WAIT_SECONDS)
            elapsed = time.monotonic() - started
            if call.is_alive():
                self.server.close()  # resets the connection, so the thread can end
            call.finish()

        self.assertLess(elapsed, 5)
        self.assertIsInstance(call.error, requests.exceptions.Timeout)
        with transaction.atomic():
            row = SocialToken.objects.select_for_update(nowait=True).get(pk=self.token.pk)
        self.assertEqual((row.token, row.token_secret), ("old", "refresh-0"))
