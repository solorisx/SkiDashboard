"""The status address (ADR-0022, core/status.py)."""

import hashlib
import json
import logging
import re
import secrets
import socket
import threading
import time
from datetime import timedelta
from unittest import mock

from celery.signals import beat_init, task_postrun, task_prerun, worker_ready
from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import OperationalError, connection, transaction
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.utils import InternalError
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from activities.models import StravaSyncSettings
from activities.tasks import scheduled_strava_sync
from core import status
from core.tasks import check_database, purge_unverified_users
from core.tests_transport import _run
from osm import import_status, tasks as osm_tasks
from osm.models import Aerialway

URL = "/manage/status.json"
TOP_KEYS = [
    "generated_at",
    "database",
    "database_bytes",
    "broker",
    "queue",
    "web",
    "worker",
    "beat",
    "tasks",
    "network_files",
    "osm_import",
    "strava_sync",
]
TASK_KEYS = {name.rsplit(".", 1)[1] for name in status.TASKS}


class FakeBroker:
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def llen(self, name):
        return {"celery": 2}[name]

    def hlen(self, name):
        return {"unacked": 3}[name]


class StatusMixin:
    def setUp(self):
        super().setUp()
        cache.clear()
        status._kept = (0.0, None)
        self.key = secrets.token_urlsafe(32)
        self.enterContext(override_settings(STATUS_KEY_SHA256=hashlib.sha256(self.key.encode()).hexdigest()))

    def get(self, key=None, method="get", fresh=True):
        if fresh:
            status._kept = (0.0, None)
        return getattr(self.client, method)(URL, HTTP_AUTHORIZATION=f"Bearer {key or self.key}")

    def facts(self):
        response = self.get()
        self.assertEqual(response.status_code, 200)
        return response.json()


@mock.patch.object(status.redis.Redis, "from_url", FakeBroker)
class AnswerTest(StatusMixin, TestCase):
    def test_empty_cache(self):
        answer = self.facts()
        self.assertEqual(list(answer), TOP_KEYS)
        self.assertEqual((answer["database"], answer["broker"]), ("ok", "ok"))
        self.assertGreater(answer["database_bytes"], 0)
        self.assertEqual(answer["queue"], {"waiting": 2, "taken": 3})
        self.assertEqual(set(answer["web"]), {"version", "at"})
        self.assertEqual((answer["worker"], answer["beat"], answer["network_files"]), (None, None, None))
        self.assertEqual(answer["tasks"], dict.fromkeys(TASK_KEYS))
        self.assertEqual(answer["osm_import"], {"last": None, "last_success": None})
        StravaSyncSettings.objects.all().delete()
        self.assertEqual(self.facts()["strava_sync"], dict.fromkeys(status.SYNC_FIELDS))

    def test_service_starts(self):
        for _ in range(7):
            status._worker_started()
        with mock.patch.dict("os.environ", {"RAILWAY_GIT_COMMIT_SHA": "a" * 40}):
            status._beat_started()
        answer = self.facts()
        self.assertEqual(len(answer["worker"]), 5)
        self.assertGreaterEqual(answer["worker"][0]["at"], answer["worker"][1]["at"])
        self.assertEqual(len(answer["beat"]), 1)
        self.assertIn("aaaaaaaa", answer["beat"][0]["version"])

    def test_signals_are_connected(self):
        for signal, receiver in (
            (worker_ready, status._worker_started),
            (beat_init, status._beat_started),
            (task_prerun, status._task_started),
            (task_postrun, status._task_finished),
        ):
            self.assertIn(receiver, signal._live_receivers(None))

    def test_network_files_import_and_sync(self):
        with mock.patch("osm.network_files.load", return_value={"loaded": 9, "failed": 0}):
            with mock.patch.object(osm_tasks.SkiArea.objects, "exists", return_value=True):
                osm_tasks.update_places_task()
        run = import_status.start()
        import_status.finish(run, import_status.DONE, counts={"nodes": 1})
        now = timezone.now()
        StravaSyncSettings.objects.all().delete()
        StravaSyncSettings.objects.create(
            enable_scheduled_sync=True, last_run_at=now, last_users_queued=4, consecutive_failures=1
        )
        answer = self.facts()
        self.assertEqual((answer["network_files"]["loaded"], answer["network_files"]["failed"]), (9, 0))
        self.assertIsNotNone(answer["network_files"]["at"])
        for name in ("last", "last_success"):
            self.assertEqual(set(answer["osm_import"][name]), set(status.IMPORT_FIELDS))
            self.assertEqual(answer["osm_import"][name]["counts"], {"nodes": 1})
        sync = answer["strava_sync"]
        self.assertEqual((sync["enabled"], sync["users_queued"], sync["consecutive_failures"]), (True, 4, 1))
        self.assertIsNone(sync["last_success_at"])

    def test_kept_per_process(self):
        first = self.facts()
        status._worker_started()
        self.assertEqual(self.get(fresh=False).json(), first)
        with mock.patch.object(status.time, "monotonic", return_value=time.monotonic() + 16):
            self.assertIsNotNone(self.get(fresh=False).json()["worker"])

    def test_one_fact_that_fails_leaves_the_others(self):
        def broken():
            with connection.cursor() as cursor:
                cursor.execute("SELECT no_such_column")

        status._worker_started()
        with mock.patch.object(status, "_strava_sync", broken), self.assertLogs("core.status", "WARNING"):
            answer = self.facts()
        self.assertEqual(answer["strava_sync"], dict.fromkeys(status.SYNC_FIELDS))
        self.assertIsNotNone(answer["worker"])
        self.assertEqual(answer["database"], "ok")

    def test_no_free_text(self):
        marker = f"marker{secrets.token_hex(8)}"
        User.objects.create(username=marker, first_name=marker, email=f"{marker}@example.com")
        Aerialway.objects.create(aerialway="chair_lift", name=marker)
        StravaSyncSettings.objects.all().delete()
        StravaSyncSettings.objects.create(last_error=marker)
        with mock.patch("core.database_check.run", side_effect=ValueError(marker)):
            check_database.apply()
        returned = {"accounts": marker, "strava_sign_ups": True, "strava_sign_ups_found": 2, marker: 1}
        with mock.patch.object(purge_unverified_users, "run", return_value=returned):
            purge_unverified_users.apply()
        response = self.get()
        self.assertNotIn(marker, response.content.decode())
        tasks = response.json()["tasks"]
        self.assertEqual(tasks["check_database"]["outcome"], "failed")
        self.assertEqual(tasks["purge_unverified_users"]["numbers"], {"strava_sign_ups_found": 2})


class TaskRecordTest(StatusMixin, TestCase):
    def task(self, name):
        with mock.patch.object(status.redis.Redis, "from_url", FakeBroker):
            return self.facts()["tasks"][name]

    def test_ok_with_numbers_then_failed(self):
        check_database.apply()
        first = self.task("check_database")
        self.assertEqual(first["outcome"], "ok")
        self.assertEqual(first["numbers"], {"findings": 0})
        self.assertEqual(first["last_ok_at"], first["finished_at"])
        self.assertLessEqual(first["started_at"], first["finished_at"])

        with mock.patch("core.database_check.run", side_effect=ValueError):
            check_database.apply()
        second = self.task("check_database")
        self.assertEqual((second["outcome"], second["numbers"]), ("failed", None))
        self.assertEqual(second["last_ok_at"], first["last_ok_at"])

    def test_purge_counts_accounts(self):
        old = timezone.now() - timedelta(days=settings.UNVERIFIED_USER_RETENTION_DAYS + 1)
        User.objects.create(username="never-confirmed", date_joined=old)
        purge_unverified_users.apply()
        self.assertEqual(
            self.task("purge_unverified_users")["numbers"],
            {"accounts": 1, "strava_sign_ups": 0, "strava_sign_ups_found": 0},
        )

    def test_task_without_numbers(self):
        with mock.patch.object(scheduled_strava_sync, "run", return_value={"users": 1}):
            scheduled_strava_sync.apply()
        run = self.task("scheduled_strava_sync")
        self.assertEqual((run["outcome"], run["numbers"]), ("ok", None))

    def test_retry(self):
        status._task_started(sender=check_database)
        status._task_finished(sender=check_database, state="RETRY", retval=None)
        self.assertEqual(self.task("check_database")["outcome"], "retry")

    def test_killed(self):
        status._task_started(sender=check_database)
        self.assertEqual(self.task("check_database")["outcome"], "running")
        with mock.patch.object(status.timezone, "now", return_value=timezone.now() + timedelta(hours=2, minutes=1)):
            self.assertEqual(self.task("check_database")["outcome"], "stopped")
        status._worker_started()
        self.assertEqual(self.task("check_database")["outcome"], "stopped")

    def test_a_start_that_was_not_written_gives_no_start_time(self):
        for task_id, written in (("first", True), ("second", False)):
            with mock.patch.object(cache, "set", wraps=cache.set if written else lambda *args: None):
                status._task_started(sender=check_database, task_id=task_id)
            status._task_finished(sender=check_database, task_id=task_id, state="SUCCESS", retval=None)
            run = self.task("check_database")
            self.assertEqual((run["outcome"], run["started_at"] is not None), ("ok", written))
        self.assertEqual(status._started, {})

    def test_an_import_that_outlived_its_limit(self):
        import_status.start()
        later = timezone.now() + timedelta(seconds=import_status.TIME_LIMIT + 60)
        with mock.patch.object(status.redis.Redis, "from_url", FakeBroker):
            self.assertEqual(self.facts()["osm_import"]["last"]["state"], import_status.RUNNING)
            with mock.patch.object(status.timezone, "now", return_value=later):
                self.assertEqual(self.facts()["osm_import"]["last"]["state"], import_status.STOPPED)

    def test_other_tasks_cost_no_query(self):
        other = mock.Mock()
        other.name = "core.tasks.send_email_async"
        with self.assertNumQueries(0):
            status._task_started(sender=other)
            status._task_finished(sender=other, state="SUCCESS")

    def test_cache_failing(self):
        for method in ("get", "set"):
            with self.subTest(method), mock.patch.object(cache, method, side_effect=OSError("secret text")):
                with self.assertLogs("core.status", "WARNING") as logs:
                    self.assertEqual(check_database.apply().get(), {"findings": 0})
                    status._worker_started()
                    status._beat_started()
                    status.keep_network_files({"loaded": 1, "failed": 0})
                self.assertTrue(all("OSError" in line and "secret text" not in line for line in logs.output))


class KeyTest(StatusMixin, TestCase):
    def assert_ordinary_404(self, response):
        ordinary = self.client.generic(response.request["REQUEST_METHOD"], "/manage/nothing.json")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.content, ordinary.content)
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertFalse(response.cookies)

    def test_no_and_wrong_key(self):
        for header in (None, "", "Bearer", "Bearer ", f"Bearer {self.key}x", f"Token {self.key}", "Bearer \xe9"):
            with self.subTest(header=header and header[:6]):
                extra = {} if header is None else {"HTTP_AUTHORIZATION": header}
                self.assert_ordinary_404(self.client.get(URL, **extra))
        self.assert_ordinary_404(self.client.options(URL))

    def test_off(self):
        for value in ("", hashlib.sha256(b"").hexdigest()):
            with override_settings(STATUS_KEY_SHA256=value):
                self.assert_ordinary_404(self.get())
                self.assert_ordinary_404(self.client.get(URL, HTTP_AUTHORIZATION="Bearer "))

    @mock.patch.object(status.redis.Redis, "from_url", FakeBroker)
    def test_methods(self):
        for method, code in (("get", 200), ("head", 200), ("options", 405), ("put", 405), ("delete", 405)):
            with self.subTest(method):
                response = self.client.generic(method.upper(), URL, HTTP_AUTHORIZATION=f"Bearer {self.key}")
                self.assertEqual(response.status_code, code)
                self.assertEqual(response["Cache-Control"], "no-store")
                self.assertFalse(response.cookies)

    def test_post_is_refused_by_csrf(self):
        client = self.client_class(enforce_csrf_checks=True)
        response = client.post(URL, HTTP_AUTHORIZATION=f"Bearer {self.key}")
        self.assertEqual(response.status_code, 403)

    def test_nothing_logs_key_header_or_broker(self):
        broker = f"redis://:{secrets.token_hex(12)}@127.0.0.1:1/0"
        records = []
        handler = logging.Handler(level=logging.DEBUG)
        handler.emit = lambda record: records.append(self.format_all(record))
        loggers = [logging.getLogger(name) for name in ("", "core", "django", "redis")]
        for logger in loggers:
            logger.addHandler(handler)
        try:
            with override_settings(CELERY_BROKER_URL=broker):
                self.assertEqual(self.get().status_code, 200)
                self.assertEqual(self.get(method="options").status_code, 405)
                self.assertEqual(self.get(key=self.key + "x").status_code, 404)
        finally:
            for logger in loggers:
                logger.removeHandler(handler)
        everything = "\n".join(records)
        self.assertIn("broker", everything)
        for hidden in (self.key, settings.STATUS_KEY_SHA256, "Bearer", broker.split("@")[0].split(":")[-1]):
            self.assertNotIn(hidden, everything)

    @staticmethod
    def format_all(record):
        return f"{logging.Formatter().format(record)} {record.__dict__.get('request')}"


class SettingTest(SimpleTestCase):
    def loaded(self, value):
        """``settings.STATUS_KEY_SHA256`` of a process with this variable."""
        script = "import django; django.setup(); from django.conf import settings; print(settings.STATUS_KEY_SHA256)"
        result = _run(["-c", f"{script}; print('end')"], {"STATUS_KEY_SHA256": value})
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        return result.stdout.splitlines()[-2]

    def test_only_64_hex_digits_switch_it_on(self):
        value = hashlib.sha256(secrets.token_bytes(8)).hexdigest()
        # Uppercase is the same hash, as some tools print it: accepted
        for given, kept in ((value, value), (f" {value.upper()} ", value)):
            self.assertEqual(self.loaded(given), kept)
        for given in (value[:-1], value + "0", "g" * 64, "\u00e9" * 64, "\uff11" * 64, secrets.token_urlsafe(32)):
            self.assertEqual(self.loaded(given), "")


class UnchangedPagesTest(StatusMixin, TestCase):
    """The header may reach every address of the host: nothing else reads it."""

    PATHS = ("/", "/app/", "/accounts/login/", "/api/v1/me", "/api/v1/days")

    def answers(self, **headers):
        found = []
        for path in self.PATHS:
            response = self.client.get(path, **headers)
            content = re.sub(rb"[A-Za-z0-9]{64}", b"", response.content)  # CSRF tokens differ each time
            found.append((path, response.status_code, response.get("Location"), content))
        return found

    @override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({"all"}))
    def test_same_with_the_header(self):
        user = User.objects.create_user(username="someone", email="someone@example.com")
        for signed_in in (False, True):
            if signed_in:
                self.client.force_login(user)
            with self.subTest(signed_in=signed_in):
                self.assertEqual(self.answers(HTTP_AUTHORIZATION=f"Bearer {self.key}"), self.answers())


class OutageTest(StatusMixin, TransactionTestCase):
    def test_a_write_inside_the_read_raises(self):
        seen = []

        def writes():
            try:
                User.objects.create(username="written")
            except InternalError as exc:
                seen.append(str(exc))
                raise

        with (
            mock.patch.object(status, "_strava_sync", writes),
            mock.patch.object(status.redis.Redis, "from_url", FakeBroker),
        ):
            self.assertEqual(self.get().status_code, 200)
        self.assertIn("read-only transaction", seen[0])
        self.assertFalse(User.objects.filter(username="written").exists())
        with transaction.atomic():
            status._read_only()
            with self.assertRaises(InternalError), transaction.atomic():
                cache.set("key", "value")
                User.objects.create(username="written")
        User.objects.create(username="afterwards")  # the next transaction writes again

    @mock.patch.object(status.redis.Redis, "from_url", FakeBroker)
    def test_database_down(self):
        down = mock.patch.object(BaseDatabaseWrapper, "ensure_connection", side_effect=OperationalError)
        connection.close()
        with down:
            answer = json.loads(self.get().content)
        self.assertEqual(list(answer), TOP_KEYS)
        self.assertEqual((answer["database"], answer["broker"]), ("unreachable", "ok"))
        self.assertEqual(answer["queue"], {"waiting": 2, "taken": 3})
        self.assertIsNotNone(answer["web"]["at"])
        self.assertIsNone(answer["database_bytes"])
        self.assertEqual(answer["tasks"], dict.fromkeys(TASK_KEYS))

    @mock.patch.object(status.redis.Redis, "from_url", FakeBroker)
    def test_locked_cache_table_costs_one_timeout(self):
        status._worker_started()
        other = connection.Database.connect(**connection.get_connection_params())
        other.cursor().execute("LOCK TABLE django_cache_table IN ACCESS EXCLUSIVE MODE")
        release = threading.Timer(8, other.rollback)  # so that a call without a limit ends too
        release.start()
        try:
            started = time.monotonic()
            with self.assertLogs("core.status", "WARNING"):
                answer = self.facts()
            took = time.monotonic() - started
        finally:
            release.cancel()
            release.join()
            other.close()
        self.assertLess(took, 3.5)
        self.assertEqual(answer["database"], "unreachable")
        self.assertEqual((answer["worker"], answer["network_files"]), (None, None))
        self.assertEqual(answer["tasks"], dict.fromkeys(TASK_KEYS))
        self.assertEqual(answer["strava_sync"], dict.fromkeys(status.SYNC_FIELDS))
        self.assertEqual(answer["queue"], {"waiting": 2, "taken": 3})

    def test_broker_down_or_silent(self):
        status._worker_started()
        with socket.socket() as silent:  # accepts and never answers
            silent.bind(("127.0.0.1", 0))
            silent.listen()
            for url in ("redis://127.0.0.1:1/0", f"redis://127.0.0.1:{silent.getsockname()[1]}/0", None):
                with self.subTest(url=url), override_settings(CELERY_BROKER_URL=url):
                    started = time.monotonic()
                    answer = self.facts()
                    self.assertLess(time.monotonic() - started, 3)
                    self.assertEqual(answer["broker"], "unreachable")
                    self.assertEqual(answer["queue"], {"waiting": None, "taken": None})
                    self.assertEqual(answer["database"], "ok")
                    self.assertIsNotNone(answer["worker"])
