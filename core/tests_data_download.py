"""Tests for the prepared data download. All data here is synthetic, and no prepared content is printed."""

import io
import json
import random
import signal
import threading
import zipfile
from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch

from celery import current_app
from celery.exceptions import Retry, SoftTimeLimitExceeded
from django.conf import settings
from django.contrib import admin
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import IntegrityError, OperationalError, connection, transaction
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core import export
from core.data_download import clean_up, current_status, prepare, request_download
from core.models import DataDownload, DataDownloadPart
from core.ratelimit import hit
from core.tasks import clean_up_data_downloads, prepare_data_download
from core.tests_account_deletion import WAIT, Worker, after
from core.tests_data_export import WHEN, export_zip, make_everything, make_full_activity, make_user, make_world

DELAY = "core.tasks.prepare_data_download.delay"
BUILD = "core.data_download.build_parts"
A_DAY = [(1, 86400)]
MB = 1024 * 1024


def at(moment):
    return patch("core.data_download.timezone.now", return_value=moment)


def built(files):
    return [zipfile.ZipFile(file) for file in files]


@contextmanager
def parts_of(user):
    files = []
    try:
        export.build_parts(user, files)
        yield files
    finally:
        for file in files:
            file.close()


class PartsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = make_world()
        cls.user = make_user("owner")
        make_everything(cls.user, cls.world, 1, "mine")

    def test_the_limits(self):
        self.assertEqual((export.MAX_ZIP_BYTES, export.MAX_DOWNLOAD_BYTES), (10 * MB, 100 * MB))

    def test_a_small_download_is_one_part_with_all_the_files(self):
        whole = export_zip(self.user)
        with parts_of(self.user) as files:
            (part,) = built(files)
            self.assertEqual(part.namelist(), whole.namelist())
            self.assertTrue(all(part.read(name) == whole.read(name) for name in whole.namelist()))

    def test_every_file_is_in_one_part(self):
        for number in range(10, 40):
            make_full_activity(self.user, self.world, number, when=WHEN + timedelta(days=number))
        whole = export_zip(self.user)
        with patch("core.export.MAX_ZIP_BYTES", 12_000), parts_of(self.user) as files:
            parts = built(files)
            self.assertGreater(len(parts), 3)
            self.assertTrue(all(part.testzip() is None for part in parts))
            self.assertLessEqual(max(file.seek(0, io.SEEK_END) for file in files), 12_000)
            names = [name for part in parts for name in part.namelist()]
            self.assertEqual(names, whole.namelist())
            self.assertEqual(parts[0].namelist()[:2], ["README.txt", "slopelog.json"])
            days = [json.loads(part.read(n))["id"] for part in parts for n in part.namelist() if n.startswith("days/")]
            self.assertEqual(sorted(days), sorted(self.user.activity_set.values_list("pk", flat=True)))
            self.assertEqual(len(days), 31)

    def test_text_that_does_not_compress_stays_below_the_limit(self):
        rng = random.Random(622)
        texts = [
            (f"days/{number}.json", "".join(chr(rng.randrange(128)) for _ in range(rng.randrange(1, 9_000))))
            for number in range(150)
        ]
        with patch("core.export.MAX_ZIP_BYTES", 10_000), patch("core.export.entries", return_value=iter(texts)):
            with parts_of(self.user) as files:
                sizes = [file.seek(0, io.SEEK_END) for file in files]
                self.assertLessEqual(max(sizes), 10_000)
                self.assertEqual([n for part in built(files) for n in part.namelist()], [name for name, _ in texts])

    def test_too_large(self):
        for limit in ("MAX_DOWNLOAD_BYTES", "MAX_ZIP_BYTES"):
            with self.subTest(limit), patch(f"core.export.{limit}", 100), self.assertRaises(export.ExportTooLarge):
                with parts_of(self.user):
                    pass

    def test_the_limit_counts_all_parts(self):
        with patch("core.export.MAX_ZIP_BYTES", 3_000):
            with parts_of(self.user) as files:
                self.assertGreater(len(files), 1)
                total = sum(file.seek(0, io.SEEK_END) for file in files)
            with patch("core.export.MAX_DOWNLOAD_BYTES", total), parts_of(self.user):
                pass
            with patch("core.export.MAX_DOWNLOAD_BYTES", total - 1), self.assertRaises(export.ExportTooLarge):
                with parts_of(self.user):
                    pass


class DownloadMixin:
    def start_patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.delay = self.start_patch(DELAY)  # there is no broker here
        self.user = make_user("owner")

    def request(self, user=None):
        with self.captureOnCommitCallbacks(execute=True):
            return request_download(user or self.user)

    def queued(self):
        """The arguments of the last task, as they arrive from the broker."""
        return json.loads(json.dumps(self.delay.call_args.args))

    def row(self, user=None):
        return DataDownload.objects.get(user=user or self.user)

    def allowed(self, user=None):
        """What the user has left today, without using it up."""
        left = 0
        with transaction.atomic():
            while hit("data_export", user or self.user).allowed:
                left += 1
            transaction.set_rollback(True)
        return left


class RequestTests(DownloadMixin, TestCase):
    def test_the_first(self):
        self.assertTrue(self.request().allowed)
        row = self.row()
        self.assertEqual((row.status, row.expires_on), ("waiting", None))
        download_id, requested_on, keys = self.queued()
        self.assertEqual((download_id, requested_on), (row.pk, row.requested_on.isoformat()))
        self.assertEqual(len(keys), 1)
        self.assertEqual(self.allowed(), 2)

    def test_queued_after_the_commit(self):
        with self.captureOnCommitCallbacks() as callbacks:
            request_download(self.user)
        self.delay.assert_not_called()
        self.assertEqual(len(callbacks), 1)

    def test_while_one_waits(self):
        start = timezone.now()
        with at(start):
            self.request()
        first = self.row()
        with at(start + timedelta(minutes=11)):
            self.assertTrue(self.request().allowed)
        self.assertEqual(self.delay.call_count, 1)
        self.assertEqual(self.row().requested_on, first.requested_on)

        with at(start + timedelta(minutes=13)):
            self.assertTrue(self.request().allowed)
        again = self.row()
        self.assertEqual((again.pk, again.status), (first.pk, "waiting"))
        self.assertEqual(again.requested_on, start + timedelta(minutes=13))
        self.assertEqual(self.delay.call_count, 2)
        self.assertEqual(self.queued(), [first.pk, again.requested_on.isoformat(), []])
        self.assertEqual(self.allowed(), 2)

    def test_after_an_hour_it_is_a_new_one(self):
        start = timezone.now()
        with at(start):
            self.request()
        first = self.row()
        with at(start + timedelta(hours=1)):
            self.request()
        self.assertNotEqual(self.row().pk, first.pk)
        self.assertEqual(self.allowed(), 1)

    def test_replaces_a_ready_one(self):
        self.request()
        prepare(*self.queued())
        first = self.row()
        self.assertEqual(first.status, "ready")
        self.request()
        self.assertNotEqual(self.row().pk, first.pk)
        self.assertEqual(self.row().status, "waiting")
        self.assertFalse(DataDownloadPart.objects.exists())

    def test_over_the_limit_the_earlier_one_stays(self):
        for _ in range(3):
            self.request()
            prepare(*self.queued())
        first = self.row()
        allowance = self.request()
        self.assertFalse(allowance.allowed)
        self.assertGreater(allowance.retry_after, 0)
        self.assertEqual(self.delay.call_count, 3)
        self.assertEqual((self.row().pk, self.row().status), (first.pk, "ready"))
        self.assertTrue(DataDownloadPart.objects.exists())

    def test_without_a_broker_it_fails_at_once_and_is_not_counted(self):
        self.delay.side_effect = OSError("private detail")
        with self.assertLogs("core.data_download", "ERROR") as logs:
            self.request()
        self.assertEqual(self.row().status, "failed")
        self.assertEqual(self.allowed(), 3)
        self.assertNotIn("private detail", "".join(logs.output))

    def test_a_deleted_account(self):
        User.objects.filter(pk=self.user.pk).delete()
        self.assertTrue(self.request().allowed)
        self.delay.assert_not_called()


class StatusTests(SimpleTestCase):
    def test_what_a_status_means_now(self):
        now = timezone.now()
        for status, age, left, expected in (
            ("waiting", timedelta(minutes=59), None, "waiting"),
            ("waiting", timedelta(hours=1), None, "failed"),
            ("failed", timedelta(0), None, "failed"),
            ("too_large", timedelta(hours=2), None, "too_large"),
            ("ready", timedelta(hours=2), timedelta(seconds=1), "ready"),
            ("ready", timedelta(hours=2), timedelta(0), None),
        ):
            with self.subTest(status=status, age=age, left=left), at(now):
                row = DataDownload(
                    status=status, requested_on=now - age, expires_on=now + left if left is not None else None
                )
                self.assertEqual(current_status(row), expected)
        self.assertIsNone(current_status(None))


class PrepareTests(DownloadMixin, TestCase):
    def test_ready(self):
        make_everything(self.user, make_world(), 1, "mine")
        self.request()
        now = timezone.now()
        with at(now), patch("core.export.MAX_ZIP_BYTES", 3_000):
            prepare_data_download(*self.queued())
        row = self.row()
        self.assertEqual((row.status, row.expires_on), ("ready", now + timedelta(hours=24)))
        parts = list(row.parts.order_by("number"))
        self.assertGreater(len(parts), 1)
        self.assertEqual([part.number for part in parts], list(range(1, len(parts) + 1)))
        names = []
        for part in parts:
            self.assertEqual(part.size_bytes, len(part.data))
            names += zipfile.ZipFile(io.BytesIO(part.data)).namelist()
        self.assertEqual(names, export_zip(self.user).namelist())
        self.assertEqual(self.allowed(), 2)

    def test_delivered_again_after_it_is_ready(self):
        self.request()
        prepare(*self.queued())
        row = self.row()
        with patch(BUILD) as build:
            self.assertTrue(prepare(*self.queued()))
        build.assert_not_called()
        self.assertEqual((self.row().pk, self.row().expires_on), (row.pk, row.expires_on))
        self.assertEqual(row.parts.count(), 1)

    def assert_not_prepared(self, error, status, level):
        """One failure: nothing is saved, one use is given back, and only the type is logged."""
        with self.settings(USER_ACTION_RATE_LIMITS={"data_export": [(5, 86400)]}):
            hit("data_export", self.user)
            self.request()
            self.assertEqual(self.allowed(), 3)

            def build(user, files):
                files.append(io.BytesIO(b"half"))
                raise error

            with patch(BUILD, side_effect=build), self.assertLogs("core.data_download", "WARNING") as logs:
                self.assertTrue(prepare(*self.queued()))
                self.assertTrue(prepare(*self.queued()))  # delivered again
            self.assertEqual([record.levelname for record in logs.records], [level])
            self.assertIn(type(error).__name__, logs.output[0])
            self.assertNotIn("private detail", logs.output[0])
            self.assertIsNone(logs.records[0].exc_info)
            self.assertEqual((self.row().status, self.row().expires_on), (status, None))
            self.assertFalse(DataDownloadPart.objects.exists())
            self.assertEqual(self.allowed(), 4)

    def test_an_error(self):
        self.assert_not_prepared(RuntimeError("private detail"), "failed", "ERROR")

    def test_too_much_data(self):
        self.assert_not_prepared(export.ExportTooLarge("private detail"), "too_large", "WARNING")

    def test_too_much_time(self):
        self.assert_not_prepared(SoftTimeLimitExceeded("private detail"), "too_large", "WARNING")

    def test_an_error_while_saving(self):
        self.request()
        real = DataDownloadPart.objects.create

        def create(**kwargs):
            if kwargs["number"] == 2:
                raise RuntimeError
            return real(**kwargs)

        make_everything(self.user, make_world(), 1, "mine")
        with patch("core.export.MAX_ZIP_BYTES", 3_000), patch.object(DataDownloadPart.objects, "create", create):
            with self.assertLogs("core.data_download", "ERROR"):
                prepare(*self.queued())
        self.assertEqual(self.row().status, "failed")
        self.assertFalse(DataDownloadPart.objects.exists())

    def test_a_killed_worker_leaves_it_waiting(self):
        start = timezone.now()
        with at(start):
            self.request()
        with patch(BUILD, side_effect=SystemExit), self.assertRaises(SystemExit):
            prepare(*self.queued())
        row = self.row()
        self.assertEqual(row.status, "waiting")
        self.assertFalse(DataDownloadPart.objects.exists())
        for minutes, status in ((59, "waiting"), (60, "failed")):
            with at(start + timedelta(minutes=minutes)):
                self.assertEqual(current_status(row), status)

    def test_a_turn_that_comes_after_an_hour_is_too_late(self):
        start = timezone.now()
        with at(start):
            self.request()
        with at(start + timedelta(hours=1)), patch(BUILD) as build:
            with self.assertLogs("core.data_download", "ERROR"):
                self.assertTrue(prepare(*self.queued()))
        build.assert_not_called()
        self.assertEqual(self.row().status, "failed")
        self.assertEqual(self.allowed(), 3)

    def test_the_files_are_closed(self):
        self.request()
        seen = []

        def build(user, files):
            files.append(io.BytesIO(b"zip"))
            seen.extend(files)

        with patch(BUILD, side_effect=build):
            prepare(*self.queued())
        self.assertTrue(seen[0].closed)


class TaskTests(SimpleTestCase):
    def test_tries_again_while_another_one_is_built(self):
        with patch("core.data_download.prepare", return_value=False):
            with patch.object(prepare_data_download, "retry", return_value=Retry()) as retry:
                with self.assertRaises(Retry):
                    prepare_data_download(1, "2026-01-01T00:00:00+00:00", [])
        retry.assert_called_once_with(countdown=30)
        self.assertIsNone(prepare_data_download.max_retries)

    def test_limits(self):
        self.assertEqual((prepare_data_download.soft_time_limit, prepare_data_download.time_limit), (300, 360))

    def test_the_clean_up_runs_every_hour(self):
        entry = settings.CELERY_BEAT_SCHEDULE["data-download-clean-up"]
        self.assertIn(entry["task"], current_app.tasks)
        self.assertEqual(entry["task"], clean_up_data_downloads.name)
        self.assertEqual((len(entry["schedule"].hour), len(entry["schedule"].minute)), (24, 1))

    def test_not_in_the_admin(self):
        self.assertFalse(admin.site.is_registered(DataDownload) or admin.site.is_registered(DataDownloadPart))


class TogetherTests(DownloadMixin, TransactionTestCase):
    """Several tasks and requests at once, each on a database connection of its own."""

    def setUp(self):
        super().setUp()
        self.building, self.go_on = threading.Event(), threading.Event()
        self.builds = []

    def request(self, user=None):
        return request_download(user or self.user)

    @contextmanager
    def while_building(self, error=None):
        """The task last queued runs in a thread and is in the middle of building."""

        def build(user, files):
            self.builds.append(user.pk)
            if len(self.builds) == 1:
                self.building.set()
                self.go_on.wait(WAIT)
                if error:
                    raise error
            export.build_parts(user, files)

        args = self.queued()
        worker = Worker(lambda: prepare(*args))
        with patch(BUILD, side_effect=build):
            worker.thread.start()
            try:
                self.assertTrue(self.building.wait(WAIT), worker.error)
                yield worker
            finally:
                self.go_on.set()
                worker.thread.join(WAIT)
            self.assertFalse(worker.thread.is_alive())
        self.assertIsNone(worker.error)
        self.assertTrue(worker.result)

    def test_one_is_built_and_another_waits(self):
        other = make_user("other")
        self.request(other)
        theirs = self.queued()
        self.request()
        with self.while_building():
            self.assertFalse(prepare(*theirs))
            self.assertEqual(self.row(other).status, "waiting")
        self.assertEqual(self.builds, [self.user.pk])
        self.assertEqual((self.row().status, self.row(other).status), ("ready", "waiting"))
        self.assertTrue(prepare(*theirs))
        self.assertEqual(self.row(other).status, "ready")

    def test_one_that_waits_for_its_turn_gives_up_after_an_hour(self):
        other = make_user("other")
        self.request(other)
        theirs = self.queued()
        self.request()
        with self.while_building():
            start = self.row(other).requested_on
            with at(start + timedelta(minutes=59)):
                self.assertFalse(prepare(*theirs))
                self.assertEqual(self.row(other).status, "waiting")
            with at(start + timedelta(minutes=60)), self.assertLogs("core.data_download", "ERROR"):
                self.assertTrue(prepare(*theirs))
        self.assertEqual(self.row(other).status, "failed")

    def test_delivered_twice_at_once(self):
        self.request()
        with self.while_building():
            self.assertFalse(prepare(*self.queued()))
        row = self.row()
        self.assertTrue(prepare(*self.queued()))
        self.assertEqual(self.builds, [self.user.pk])
        self.assertEqual((row.status, row.parts.count()), ("ready", 1))
        self.assertEqual(self.row().expires_on, row.expires_on)

    def test_two_taps_at_once(self):
        first = Worker(self.request, after('"auth_user"', "FOR NO KEY UPDATE"))
        second = Worker(self.request)
        first.thread.start()
        self.assertTrue(first.paused.wait(WAIT))
        second.thread.start()
        second.thread.join(0.5)
        self.assertTrue(second.thread.is_alive())  # it waits for the user's row
        first.release.set()
        for worker in (first, second):
            worker.thread.join(WAIT)
            self.assertIsNone(worker.error)
        self.assertEqual(self.delay.call_count, 1)
        self.assertEqual(self.allowed(), 2)

    def test_replaced_while_building(self):
        start = timezone.now()
        with at(start - timedelta(hours=1)):
            self.request()
        with at(start - timedelta(minutes=30)), self.while_building():
            with at(start):
                self.request()
            newer = self.row()
        self.assertEqual((self.row().pk, self.row().status), (newer.pk, "waiting"))
        self.assertFalse(DataDownloadPart.objects.exists())
        self.assertEqual(self.allowed(), 1)

    def started_again_while_building(self, error=None):
        start = timezone.now()
        with at(start - timedelta(minutes=13)):
            self.request()
        with self.while_building(error):
            self.request()
        return self.row()

    def test_started_again_while_building(self):
        row = self.started_again_while_building()
        self.assertEqual(row.status, "waiting")
        self.assertFalse(DataDownloadPart.objects.exists())
        self.assertTrue(prepare(*self.queued()))
        self.assertEqual((self.row().status, row.parts.count()), ("ready", 1))

    def test_an_old_task_that_fails_changes_nothing(self):
        with self.assertNoLogs("core.data_download", "WARNING"):
            row = self.started_again_while_building(RuntimeError())
        self.assertEqual(row.status, "waiting")
        self.assertEqual(self.allowed(), 2)

    def test_giving_up_holds_the_row_of_the_user(self):
        """The user's row before the download's, as a new request and a deletion of the account do."""
        self.request()
        args = self.queued()
        worker = Worker(lambda: prepare(*args), after('UPDATE "core_datadownload"'))
        with patch(BUILD, side_effect=RuntimeError), self.assertLogs("core.data_download", "ERROR"):
            worker.thread.start()
            try:
                self.assertTrue(worker.paused.wait(WAIT), worker.error)
                with self.assertRaises(OperationalError), transaction.atomic():
                    list(User.objects.select_for_update(no_key=True, nowait=True).filter(pk=self.user.pk))
            finally:
                worker.release.set()
                worker.thread.join(WAIT)
        self.assertEqual((worker.error, worker.result), (None, True))
        self.assertEqual(self.row().status, "failed")

    def test_deleted_while_building(self):
        self.request()
        with self.while_building():
            DataDownload.objects.all().delete()
        self.assertFalse(DataDownload.objects.exists() or DataDownloadPart.objects.exists())

    @override_settings(USER_ACTION_RATE_LIMITS={"data_export": A_DAY})
    def test_the_time_limit_during_a_query(self):
        """The limit is a signal, which can arrive while the database is working."""

        def limit(*args):
            raise SoftTimeLimitExceeded

        def build(user, files):
            signal.setitimer(signal.ITIMER_REAL, 0.3)
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_sleep(3)")

        self.request()
        self.assertEqual(self.allowed(), 0)
        earlier = signal.signal(signal.SIGALRM, limit)
        try:
            with patch(BUILD, side_effect=build), self.assertLogs("core.data_download", "WARNING"):
                self.assertTrue(prepare(*self.queued()))
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, earlier)
        self.assertEqual(self.row().status, "too_large")
        self.assertEqual(self.allowed(), 1)


class CleanUpTests(DownloadMixin, TestCase):
    def test_after_24_hours(self):
        now = timezone.now()
        world = make_world()
        users = {status: make_user(status) for status in ("ready", "waiting", "failed", "too_large")}
        for status, user in users.items():
            # A ready one is kept for 24 hours from when it was ready, not from when it was asked for
            row = DataDownload.objects.create(user=user, status=status, requested_on=now)
            if status == "ready":
                make_full_activity(user, world, 1)
                DataDownload.objects.filter(pk=row.pk).update(
                    requested_on=now - timedelta(minutes=30), expires_on=now + timedelta(hours=24)
                )
                DataDownloadPart.objects.create(download=row, number=1, data=b"zip", size_bytes=3)

        with at(now + timedelta(hours=23, minutes=59)):
            self.assertEqual(clean_up(), 0)
        self.assertEqual((DataDownload.objects.count(), DataDownloadPart.objects.count()), (4, 1))
        with at(now + timedelta(hours=24, minutes=1)):
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(clean_up_data_downloads(), 4)
            self.assertEqual(clean_up_data_downloads(), 0)
        self.assertFalse(DataDownload.objects.exists() or DataDownloadPart.objects.exists())
        self.assertFalse([q["sql"] for q in queries if '"data"' in q["sql"]])
        self.assertEqual(User.objects.count(), 5)

    def test_one_of_several(self):
        now = timezone.now()
        other = make_user("other")
        for user, expires_on in ((self.user, now - timedelta(seconds=1)), (other, now + timedelta(hours=1))):
            DataDownload.objects.create(user=user, status="ready", requested_on=now, expires_on=expires_on)
        self.assertEqual(clean_up(), 1)
        self.assertEqual(DataDownload.objects.get().user, other)


class DatabaseTests(DownloadMixin, TestCase):
    def test_both_foreign_keys_cascade_in_the_database(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT conrelid::regclass::text, confrelid::regclass::text, confdeltype, condeferred, convalidated "
                "FROM pg_constraint WHERE contype = 'f' "
                "AND conrelid IN ('core_datadownload'::regclass, 'core_datadownloadpart'::regclass) ORDER BY 1"
            )
            self.assertEqual(
                cursor.fetchall(),
                [
                    ("core_datadownload", "auth_user", "c", True, True),
                    ("core_datadownloadpart", "core_datadownload", "c", True, True),
                ],
            )

    def test_plain_sql_deletes_a_user_with_a_download(self):
        """As a release does that doesn't know the two tables."""
        self.request()
        prepare(*self.queued())
        self.assertTrue(DataDownloadPart.objects.exists())
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM core_userprofile WHERE user_id = %s", [self.user.pk])
            cursor.execute("DELETE FROM auth_user WHERE id = %s", [self.user.pk])
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        self.assertFalse(DataDownload.objects.exists() or DataDownloadPart.objects.exists())

    def test_deleting_a_user_does_not_load_the_parts(self):
        self.request()
        prepare(*self.queued())
        with CaptureQueriesContext(connection) as queries:
            self.user.delete()
        self.assertFalse([q["sql"] for q in queries if '"data"' in q["sql"]])
        self.assertFalse(DataDownload.objects.exists() or DataDownloadPart.objects.exists())

    def test_the_admin_page_for_deleting_a_user_does_not_load_the_parts(self):
        self.request()
        prepare(*self.queued())
        self.client.force_login(User.objects.create_superuser("admin", "admin@example.com", "pw-synthetic-123"))
        url = reverse("admin:auth_user_delete", args=[self.user.pk])
        with CaptureQueriesContext(connection) as queries:
            self.assertContains(self.client.get(url), "Are you sure")
            self.assertTrue(DataDownloadPart.objects.exists())
            self.assertRedirects(self.client.post(url, {"post": "yes"}), reverse("admin:auth_user_changelist"))
        self.assertTrue([q["sql"] for q in queries if '"core_datadownload"' in q["sql"]])
        self.assertFalse([q["sql"] for q in queries if "core_datadownloadpart" in q["sql"] and '"data"' in q["sql"]])
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())
        self.assertFalse(DataDownload.objects.exists() or DataDownloadPart.objects.exists())

    def test_deleting_a_download_deletes_its_parts(self):
        for delete in (lambda row: row.delete(), lambda row: DataDownload.objects.filter(pk=row.pk).delete()):
            self.request()
            prepare(*self.queued())
            self.assertTrue(DataDownloadPart.objects.exists())
            delete(self.row())
            self.assertFalse(DataDownload.objects.exists() or DataDownloadPart.objects.exists())

    def test_unique(self):
        row = DataDownload.objects.create(user=self.user, requested_on=timezone.now())
        DataDownloadPart.objects.create(download=row, number=1, data=b"", size_bytes=0)
        with self.assertRaises(IntegrityError), transaction.atomic():
            DataDownloadPart.objects.create(download=row, number=1, data=b"", size_bytes=0)
        with self.assertRaises(IntegrityError), transaction.atomic():
            DataDownload.objects.create(user=self.user, requested_on=timezone.now())
