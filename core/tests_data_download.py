"""Tests for the prepared data download. All data here is synthetic, and no prepared content is printed."""

import gzip
import io
import json
import os
import random
import re
import shutil
import signal
import subprocess
import threading
import unittest
import zipfile
from contextlib import contextmanager
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from unittest.mock import patch

from celery import current_app
from celery.exceptions import Retry, SoftTimeLimitExceeded
from django.conf import settings
from django.contrib import admin
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import IntegrityError, OperationalError, connection, transaction
from django.http import Http404
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import get_random_string

from activities.ingest import polar
from activities.ingest.track import Track, TrackPoint
from activities.models import ActivitySource, StoredTrack, UploadedFile
from core import export
from core.data_download import clean_up, current_status, prepare, request_download, track_parts, upload_parts
from core.models import DataDownload, DataDownloadPart
from core.ratelimit import hit
from core.tasks import clean_up_data_downloads, prepare_data_download
from core.tests_account_deletion import WAIT, Worker, after, confirmed
from core.tests_data_export import (
    WHEN,
    export_zip,
    make_activity,
    make_everything,
    make_full_activity,
    make_user,
    make_world,
)

DELAY = "core.tasks.prepare_data_download.delay"
BUILD = "core.data_download.build_parts"
PAGE = reverse("data_export")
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


class PageMixin(DownloadMixin):
    def setUp(self):
        super().setUp()
        self.sign_in(self.user)

    def sign_in(self, user, client=None, ago=0):
        client = client or self.client
        client.force_login(user)
        if ago is not None:
            confirmed(client, ago)
        return client

    def ready(self, user=None, sizes=(3,), **kwargs):
        now = timezone.now()
        values = {"status": "ready", "requested_on": now, "expires_on": now + timedelta(hours=24), **kwargs}
        download = DataDownload.objects.create(user=user or self.user, **values)
        for number, size in enumerate(sizes, 1):
            data = bytes([number]) * size
            DataDownloadPart.objects.create(download=download, number=number, data=data, size_bytes=size)
        return download

    def upload(self, name="ride.gpx", size=None, user=None, data=None):
        """An uploaded file; ``size`` is what its row says when that is more than its data."""
        data = data if data is not None else random.Random(name).randbytes(50)
        return UploadedFile.objects.create(
            user=user or self.user,
            sha256=get_random_string(64),
            original_name=name,
            data=data,
            size_bytes=len(data),
            compressed_bytes=len(data) if size is None else size,
        )

    def files(self, first, last):
        return self.client.get(reverse("data_export_files", args=(first, last)))

    def part(self, number=1, client=None):
        return (client or self.client).get(reverse("data_export_part", args=(number,)))

    def assert_given(self, response):
        """The bytes of a part, read to the end, so that it is closed."""
        self.assertEqual(response.status_code, 200)
        return b"".join(response.streaming_content)

    def close(self, response):
        """What the server does when the connection breaks. The test's database connection stays open."""
        with patch.object(connection, "close_if_unusable_or_obsolete"):
            response.close()

    def assert_asked(self, response):
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], f"{reverse('account_reauthenticate')}?next=%2Faccounts%2Fexport%2F")


class PageTests(PageMixin, TestCase):
    def page(self, status=200):
        response = self.client.get(PAGE)
        self.assertEqual(response.status_code, status)
        return response

    def assert_shows(self, response, state, buttons):
        html = response.content.decode()
        self.assertEqual(re.findall(r'data-state="([a-z_-]+)"', html), [state])
        self.assertEqual(re.findall(r'<button class="button[^"]*" type="submit">([^<]+)<', html), buttons)
        self.assertEqual("http-equiv" in html, state.startswith("waiting"))
        self.assertEqual(html.count("csrfmiddlewaretoken"), len(buttons))

    def test_nothing_yet(self):
        response = self.page()
        self.assert_shows(response, "none", ["Prepare my data"])
        self.assertContains(response, "<title>Download my data - Slopelog</title>", html=True)

    def test_expired(self):
        self.ready(expires_on=timezone.now())
        response = self.page()
        self.assert_shows(response, "none", ["Prepare my data"])
        self.assertNotContains(response, "/parts/")

    def test_waiting(self):
        start = timezone.now()
        self.ready(status="waiting", expires_on=None, sizes=(), requested_on=start)
        response = self.page()
        self.assert_shows(response, "waiting", [])
        self.assertContains(response, "<title>Your data is being prepared - Slopelog</title>", html=True)
        self.assertContains(response, "Your data is being prepared. You can leave this page.")
        self.assertContains(
            response, f'<noscript><meta http-equiv="refresh" content="10;url={PAGE}"></noscript>', html=True
        )
        with at(start + timedelta(minutes=11, seconds=59)):
            self.assert_shows(self.page(), "waiting", [])
        with at(start + timedelta(minutes=12)):
            self.assert_shows(self.page(), "waiting-long", ["Start again"])
        with at(start + timedelta(hours=1)):
            self.assert_shows(self.page(), "failed", ["Try again"])

    @unittest.skipUnless(shutil.which("node") or os.environ.get("CI"), "Node is not installed")
    def test_the_script_reloads_only_for_something_new(self):
        self.ready(status="waiting", expires_on=None, sizes=())
        (script,) = re.findall(r"<script>\s*(setInterval.*?)</script>", self.page().content.decode(), re.S)
        answers = [
            (200, "waiting", False),
            (502, None, False),
            (500, None, False),
            (0, None, False),  # no connection
            (200, "waiting-long", True),
            (200, "ready", True),
            (200, None, True),  # the sign-in page, after a redirect
            (404, None, True),
        ]
        # The state of a page stands for its HTML
        program = f"""
            let tick, answer, reloads;
            globalThis.setInterval = (check, wait) => {{ if (wait === 10000) tick = check; }};
            globalThis.fetch = async () => {{
                if (!answer[0]) throw new TypeError();
                return {{ status: answer[0], ok: answer[0] < 300, text: async () => answer[1] }};
            }};
            const page = (state) => ({{ querySelector: () => state && {{ dataset: {{ state }} }} }});
            globalThis.DOMParser = class {{ parseFromString(state) {{ return page(state); }} }};
            globalThis.document = page("waiting");
            globalThis.location = {{ replace: () => reloads++ }};
            {script}
            (async () => {{
                const found = [];
                for (answer of {json.dumps(answers)}) {{
                    reloads = 0;
                    tick();
                    await new Promise(setImmediate);
                    found.push(reloads === 1);
                }}
                console.log(JSON.stringify(found));
            }})();
        """
        result = subprocess.run(["node", "-e", program], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [reload for _status, _state, reload in answers])

    def test_ready(self):
        self.user.userprofile.timezone = "Pacific/Auckland"
        self.user.userprofile.save()
        self.ready(sizes=(2048, 1024), expires_on=datetime(2126, 12, 27, 13, 5, tzinfo=dt_timezone.utc))
        response = self.page()
        self.assert_shows(response, "ready", ["Prepare again", "Delete now"])
        self.assertContains(response, "<title>Your data is ready - Slopelog</title>", html=True)
        self.assertContains(response, "Available until <strong>28 Dec, 02:05</strong>")
        self.assertContains(response, "Ski days and account")
        for number, size in ((1, "2.0"), (2, "1.0")):
            address = reverse("data_export_part", args=(number,))
            self.assertContains(response, f'<a href="{address}">Part {number}</a>', html=True)
            self.assertContains(response, f"{size}\xa0KB")
        self.assertNotContains(response, "Your uploaded files")
        self.assertNotContains(response, "Deleted a day since?")

    def test_ready_without_loading_the_parts(self):
        self.ready()
        self.upload()
        with CaptureQueriesContext(connection) as queries:
            self.page()
        found = [q["sql"] for q in queries if "datadownloadpart" in q["sql"] or "uploadedfile" in q["sql"]]
        self.assertEqual(len(found), 3)
        self.assertFalse([sql for sql in found if '"data"' in sql])

    def test_ready_with_uploads(self):
        self.ready()
        first, second = self.upload(), self.upload("<b>.fit")
        self.upload("<i>big.gpx", size=export.MAX_UPLOAD_BYTES + 1)
        self.upload("another.gpx", user=make_user("other"))
        self.upload("failed.gpx", data=b"")
        response = self.page()
        self.assertContains(response, "Your uploaded files")
        address = reverse("data_export_files", args=(first.pk, second.pk))
        self.assertContains(response, f'<a href="{address}">Files, part 1</a>', html=True)
        self.assertContains(response, "2 files, ")
        self.assertContains(response, "<p>Deleted a day since? Download all file parts again.</p>", html=True)
        self.assertEqual(response.content.decode().count("/export/files/"), 1)
        self.assertContains(response, "Files above 10 MB (compressed)")
        self.assertContains(response, 'href="mailto:contact@slopelog.com"')
        self.assertContains(response, "&lt;i&gt;big.gpx")
        for name in ("another.gpx", "failed.gpx", "<i>"):
            self.assertNotContains(response, name)

    def test_not_prepared(self):
        for state, text in (("failed", "could not be prepared."), ("too_large", "too much data to prepare here.")):
            with self.subTest(state):
                DataDownload.objects.all().delete()
                self.ready(status=state, expires_on=None, sizes=())
                response = self.page()
                self.assert_shows(response, state, ["Try again"])
                self.assertContains(response, "<title>Your data could not be prepared - Slopelog</title>", html=True)
                self.assertContains(response, text)
                self.assertContains(response, 'href="mailto:contact@slopelog.com"')

    def test_prepare(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.assertRedirects(self.client.post(PAGE), PAGE)
        self.assertEqual(self.row().status, "waiting")
        self.delay.assert_called_once()
        self.assertEqual(self.allowed(), 2)
        self.client.post(PAGE)  # while one waits
        self.assertEqual(self.allowed(), 2)

    @override_settings(USER_ACTION_RATE_LIMITS={"data_export": A_DAY})
    def test_over_the_limit(self):
        hit("data_export", self.user)
        response = self.client.post(PAGE)
        self.assertContains(response, 'role="alert">You can prepare your data again in', status_code=429)
        self.assert_shows(response, "none", ["Prepare my data"])
        self.ready()
        self.assert_shows(self.client.post(PAGE), "ready", ["Prepare again", "Delete now"])
        self.assertTrue(DataDownloadPart.objects.exists())

    def test_delete_now(self):
        address = reverse("data_export_delete")
        theirs = self.ready(make_user("other"))
        self.assertRedirects(self.client.post(address), PAGE)
        self.ready()
        self.assertEqual(self.client.get(address).status_code, 405)
        with CaptureQueriesContext(connection) as queries:
            self.client.post(address)
        locks = [q["sql"] for q in queries if "FOR " in q["sql"] or q["sql"].startswith("DELETE")]
        self.assertIn('FROM "auth_user"', locks[0])
        self.assertEqual(list(DataDownload.objects.all()), [theirs])
        self.assertEqual(DataDownloadPart.objects.count(), 1)

    def test_delete_now_leaves_one_that_is_being_prepared(self):
        self.request()
        self.client.post(reverse("data_export_delete"))
        self.assertEqual(self.row().status, "waiting")

    def test_the_forms_need_their_token(self):
        self.ready()
        client = self.sign_in(self.user, Client(enforce_csrf_checks=True))
        for address in (PAGE, reverse("data_export_delete")):
            self.assertEqual(client.post(address).status_code, 403)
        self.assertEqual(self.row().status, "ready")

    def test_signed_out(self):
        self.ready()
        self.client.logout()
        for response in (self.client.get(PAGE), self.client.post(PAGE), self.client.post(PAGE + "delete/")):
            self.assertEqual(response.status_code, 302)
            self.assertIn(reverse("account_login"), response["Location"])
        self.assertEqual(self.row().status, "ready")

    def test_linked_from_profile_and_deletion_pages(self):
        for name in ("profile_management", "account_delete"):
            with self.subTest(page=name):
                self.assertContains(self.client.get(reverse(name)), f'href="{PAGE}"')


class PartTests(PageMixin, TestCase):
    """Who gets which part, and how."""

    def test_the_whole_way(self):
        make_everything(self.user, make_world(), 1, "mine")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(PAGE)
        prepare(*self.queued())
        links = re.findall(r'href="(/accounts/export/[^"]+)"', self.client.get(PAGE).content.decode())
        self.assertEqual(len(links), 2)
        days, uploads = (zipfile.ZipFile(io.BytesIO(self.assert_given(self.client.get(link)))) for link in links)
        self.assertEqual(days.namelist()[:2], ["README.txt", "slopelog.json"])
        listed = json.loads(days.read("slopelog.json"))["uploads"][0]
        self.assertEqual(uploads.namelist(), [f"uploads/{listed['id']}-mine.gpx.gz"])

    def test_the_answer(self):
        download = self.ready(sizes=(5, 7))
        response = self.part(2)
        self.assertEqual(self.assert_given(response), b"\x02" * 7)
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertEqual(response["Content-Length"], "7")
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        name = f"slopelog-{download.requested_on:%Y-%m-%d}-part-2.zip"
        self.assertEqual(response["Content-Disposition"], f'attachment; filename="{name}"')
        upload = self.upload()
        response = self.files(upload.pk, upload.pk)
        self.assert_given(response)
        self.assertEqual((response["Cache-Control"], response["X-Content-Type-Options"]), ("no-store", "nosniff"))
        self.assertIn(f"-files-{upload.pk}-{upload.pk}.zip", response["Content-Disposition"])

    def test_not_of_another_person(self):
        other = make_user("other")
        self.ready(other, sizes=(3, 3))
        theirs = self.upload(user=other)
        self.assertEqual(self.part(1).status_code, 404)
        self.assertEqual(self.files(theirs.pk, theirs.pk).status_code, 404)
        self.ready()  # with one of their own it is the same
        self.assertEqual(self.part(2).status_code, 404)
        self.assertEqual(self.assert_given(self.part(1)), b"\x01" * 3)
        self.assertEqual(self.files(theirs.pk, theirs.pk).status_code, 404)
        mine = self.upload()
        archive = zipfile.ZipFile(io.BytesIO(self.assert_given(self.files(1, 2**63 - 1))))
        self.assertEqual(archive.namelist(), [export.upload_name(mine.pk, "ride.gpx")])

    def test_guessed_numbers(self):
        self.ready()
        upload = self.upload()
        for number in (0, 2, 2**31, 2**63, 10**30, "9" * 5000):
            self.assertEqual(self.client.get(f"/accounts/export/parts/{number}/").status_code, 404)
        for first, last in ((0, 0), (upload.pk + 1, 2**70), (upload.pk, upload.pk - 1), ("9" * 5000, 1)):
            self.assertEqual(self.client.get(f"/accounts/export/files/{first}-{last}/").status_code, 404)

    def test_only_while_ready(self):
        upload = self.upload()
        now = timezone.now()
        for number, values in enumerate(
            (
                None,
                {"expires_on": now},
                {"status": "waiting", "expires_on": None},
                {"status": "failed", "expires_on": None},
                {"status": "too_large", "expires_on": None},
            )
        ):
            with self.subTest(number=number):
                DataDownload.objects.all().delete()
                if values:
                    self.ready(**values)
                self.assertEqual(self.part().status_code, 404)
                self.assertEqual(self.files(upload.pk, upload.pk).status_code, 404)

    def test_only_a_person_who_confirmed_in_the_last_hour(self):
        self.ready()
        upload = self.upload()
        for ago, given in ((None, False), (3590, True), (3610, False)):
            with self.subTest(ago=ago):
                self.client.logout()
                self.sign_in(self.user, ago=ago)
                for get in (self.part, lambda: self.files(upload.pk, upload.pk)):
                    response = get()
                    if given:
                        self.assert_given(response)
                    else:
                        self.assert_asked(response)
        self.assert_asked(self.part(client=self.sign_in(self.user, Client(), ago=None)))  # another device

    def test_the_answer_of_another_person_does_not_count(self):
        other = make_user("other")
        self.ready(other)
        self.client.force_login(other)  # in the session in which the first one confirmed
        self.assert_asked(self.part())

    def test_signed_out(self):
        self.ready()
        self.client.logout()
        response = self.part()
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("account_login"), response["Location"])

    def test_only_read(self):
        self.ready()
        self.assertEqual(self.client.post(reverse("data_export_part", args=(1,))).status_code, 405)
        self.assertEqual(self.client.post(reverse("data_export_files", args=(1, 1))).status_code, 405)
        self.assertEqual(self.client.post(reverse("data_export_polar", args=(1, 1))).status_code, 405)

    def test_sixty_an_hour(self):
        self.ready()
        for _ in range(60):
            self.assert_given(self.part())
        with patch("core.views.io.BytesIO") as built:
            response = self.part()
        built.assert_not_called()
        self.assertContains(response, "You can download more parts in about", status_code=429)
        self.assertIsNone(cache.get(f"zz-lock:data_part:{self.user.pk}"))

    def test_one_at_a_time_and_free_once_closed(self):
        self.ready()
        first = self.part()  # not read yet
        second = self.part()
        self.assertContains(second, "Another part is still being sent.", status_code=429)
        self.assertEqual(self.allowed_parts(), 59)
        other = make_user("other")
        self.ready(other)
        self.assert_given(self.part(client=self.sign_in(other, Client())))
        self.assert_given(first)
        self.assert_given(self.part())
        broken = self.part()
        next(iter(broken.streaming_content))
        self.close(broken)
        self.assert_given(self.part())

    def allowed_parts(self):
        left = 0
        with transaction.atomic():
            while hit("data_part", self.user, [(60, 3600)]).allowed:
                left += 1
            transaction.set_rollback(True)
        return left

    def test_free_after_sixty_seconds(self):
        self.ready()
        cut_off = self.part()
        with patch("django.core.cache.backends.db.tz_now", return_value=timezone.now() + timedelta(seconds=57)):
            self.assertEqual(self.part().status_code, 429)
        with patch("django.core.cache.backends.db.tz_now", return_value=timezone.now() + timedelta(seconds=61)):
            following = self.part()
        self.assertEqual(following.status_code, 200)
        self.close(cut_off)  # late: the lock is the other one's now
        self.assertEqual(self.part().status_code, 429)
        self.assert_given(following)

    def test_free_after_an_error(self):
        self.ready()
        with patch("core.views.PartResponse", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.part()
        with patch("core.views.get_object_or_404", side_effect=Http404):  # deleted in between
            self.assertEqual(self.part().status_code, 404)
        self.assert_given(self.part())


class UploadPartsTests(PageMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.ready()

    def addresses(self):
        return re.findall(r'href="(/accounts/export/files/[^"]+)"', self.client.get(PAGE).content.decode())

    def contents(self, addresses):
        """{name in the ZIP: bytes} of every part. Fails if a name is in two."""
        found = {}
        for address in addresses:
            response = self.client.get(address)
            if response.status_code == 404:
                continue
            with zipfile.ZipFile(io.BytesIO(self.assert_given(response))) as archive:
                self.assertFalse(found.keys() & set(archive.namelist()))
                self.assertEqual({info.compress_type for info in archive.infolist()}, {zipfile.ZIP_STORED})
                found |= {name: archive.read(name) for name in archive.namelist()}
        return found

    def stored(self):
        return {
            export.upload_name(upload.pk, upload.original_name): bytes(upload.data)
            for upload in UploadedFile.objects.filter(user=self.user, compressed_bytes__gt=0)
        }

    def test_every_file_is_in_one_part_as_stored(self):
        other = make_user("other")
        for number in range(12):
            self.upload(f"{number} Föhn.fit", data=gzip.compress(random.Random(number).randbytes(900)))
            self.upload("theirs.gpx", user=other)
        with patch("core.data_download.MAX_ZIP_BYTES", 4000):
            addresses = self.addresses()
            self.assertEqual(len(addresses), 4)
            found = self.contents(addresses)
        self.assertEqual(len(found), 12)
        self.assertTrue(found == self.stored())
        for data in found.values():
            self.assertEqual(len(gzip.decompress(data)), 900)

    def test_the_size_is_that_of_the_zip(self):
        for name in ("a.gpx", "Zürich – 雪.fit", "x" * 90 + ".gpx.gz"):
            self.upload(name)
        (part,) = upload_parts(self.user)
        sent = self.assert_given(self.files(part["first"], part["last"]))
        self.assertEqual((part["size_bytes"], part["files"]), (len(sent), 3))

    def test_ten_megabytes(self):
        with patch("core.data_download._zip_bytes", side_effect=lambda pk, name, size: size):
            half = (export.MAX_ZIP_BYTES - 22) // 2
            pair = self.upload(size=half), self.upload(size=half)
            self.assertEqual(len(upload_parts(self.user)), 1)
            self.assert_given(self.files(pair[0].pk, pair[1].pk))
            third = self.upload(size=1)
            self.assertEqual([part["files"] for part in upload_parts(self.user)], [2, 1])
            self.assertEqual(self.files(pair[0].pk, third.pk).status_code, 404)
            self.assert_given(self.files(pair[1].pk, third.pk))

    def test_a_large_file(self):
        self.assertEqual((export.MAX_UPLOAD_MB, export.MAX_UPLOAD_BYTES), (10, 10 * MB))
        small, largest = self.upload(), self.upload(size=10 * MB)
        above, last = self.upload("above.gpx", size=10 * MB + 1), self.upload()
        parts = [(part["first"], part["last"]) for part in upload_parts(self.user)]
        self.assertEqual(parts, [(small.pk, small.pk), (largest.pk, largest.pk), (last.pk, last.pk)])
        self.assert_given(self.files(largest.pk, largest.pk))
        self.assertEqual(self.files(above.pk, above.pk).status_code, 404)
        with patch("core.data_download.MAX_UPLOAD_BYTES", 25 * MB):  # raised: alone in a part
            parts = [(part["first"], part["last"]) for part in upload_parts(self.user)]
            self.assertIn((above.pk, above.pk), parts)
            self.assert_given(self.files(above.pk, above.pk))
            self.assertEqual(self.files(above.pk, last.pk).status_code, 404)

    def test_files_come_and_go_in_between(self):
        uploads = [self.upload(f"{number}.gpx", data=bytes([number]) * 900) for number in range(9)]
        with patch("core.data_download.MAX_ZIP_BYTES", 3100):
            addresses = self.addresses()
            self.assertEqual(len(addresses), 3)
            for gone in (0, 3, 4, 5):
                uploads[gone].delete()
            left = self.stored()
            self.upload("new.gpx")
            self.assertTrue(self.contents(addresses) == left)
            self.assertTrue(self.contents(self.addresses()) == self.stored())

    def test_after_a_deletion_only_all_parts_of_a_new_page_have_everything(self):
        uploads = [self.upload(f"{number}.gpx", data=bytes([number]) * 900) for number in range(7)]
        with patch("core.data_download.MAX_ZIP_BYTES", 3100):
            before = self.contents(self.addresses()[:1])
            uploads[0].delete()
            addresses = self.addresses()
            both = before.keys() | self.contents(addresses[1:]).keys()
            self.assertEqual(len(self.stored().keys() - both), 1)
            self.assertTrue(self.contents(addresses) == self.stored())

    def test_nothing_is_offered_without_data(self):
        self.upload(data=b"")
        self.assertEqual(self.addresses(), [])


class TrackPartsTests(PageMixin, TestCase):
    """The stored tracks of days from Polar. All of them are invented."""

    def setUp(self):
        super().setUp()
        self.numbers = iter(range(1, 1000))

    def track(self, user=None, data=None):
        user, number = user or self.user, next(self.numbers)
        day = make_activity(user, WHEN + timedelta(days=number), number)
        source = ActivitySource.objects.create(
            activity=day, user=user, provider="polar", external_id=f"invented-{number}", canonical=True
        )
        return StoredTrack.objects.create(source=source, data=data or random.Random(number).randbytes(900))

    def addresses(self):
        return re.findall(r'href="(/accounts/export/polar/[^"]+)"', self.client.get(PAGE).content.decode())

    def tracks(self, first, last):
        return self.client.get(reverse("data_export_polar", args=(first, last)))

    def contents(self, addresses):
        """{name in the ZIP: bytes} of every part. Fails if a name is in two."""
        found = {}
        for address in addresses:
            with zipfile.ZipFile(io.BytesIO(self.assert_given(self.client.get(address)))) as archive:
                self.assertFalse(found.keys() & set(archive.namelist()))
                self.assertEqual({info.compress_type for info in archive.infolist()}, {zipfile.ZIP_STORED})
                found |= {name: archive.read(name) for name in archive.namelist()}
        return found

    def stored(self):
        return {
            f"polar/{track.source.activity_id}.json.gz": bytes(track.data)
            for track in StoredTrack.objects.filter(source__user=self.user)
        }

    def test_a_day_has_the_stored_points_as_the_readme_says(self):
        points = [
            TrackPoint(WHEN + timedelta(milliseconds=1500 * number), 46.5 + number / 1000, 7.25, 1800.5 + number)
            for number in range(3)
        ]
        track = self.track(data=polar.pack(Track(provider="polar", external_id="invented", points=points)))
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(PAGE)
        prepare(*self.queued())
        links = re.findall(r'href="(/accounts/export/[^"]+)"', self.client.get(PAGE).content.decode())
        self.assertEqual(len(links), 2)
        days, tracks = (zipfile.ZipFile(io.BytesIO(self.assert_given(self.client.get(link)))) for link in links)
        self.assertEqual(tracks.namelist(), [f"polar/{track.source.activity_id}.json.gz"])
        self.assertIn(f"days/{track.source.activity_id}.json", days.namelist())

        start = int(WHEN.timestamp() * 1000)
        expected = {
            "version": 1,
            "points": [
                [start, 46.5, 7.25, 1800.5],
                [start + 1500, 46.501, 7.25, 1801.5],
                [start + 3000, 46.502, 7.25, 1802.5],
            ],
        }
        self.assertEqual(json.loads(gzip.decompress(tracks.read(tracks.namelist()[0]))), expected)
        readme = " ".join(days.read("README.txt").decode().split())
        self.assertIn('Format: {"version": 1, "points": [[time, lat, lon, height], ...]}', readme)
        self.assertIn("time is in milliseconds since 1970-01-01 00:00 UTC, lat and lon in degrees (WGS84)", readme)
        self.assertIn("height in metres. Where Polar sends no height, it is copied from another point", readme)

    def test_every_day_is_in_one_part_as_stored(self):
        self.ready()
        for _ in range(12):
            self.track()
            self.track(make_user(f"other {next(self.numbers)}"))
        with patch("core.data_download.MAX_ZIP_BYTES", 4200):
            parts, addresses = track_parts(self.user), self.addresses()
            self.assertEqual([part["files"] for part in parts], [4, 4, 4])
            self.assertEqual(len(addresses), 3)
            for part, address in zip(parts, addresses):
                self.assertEqual(part["size_bytes"], len(self.assert_given(self.client.get(address))))
                self.assertLessEqual(part["size_bytes"], 4200)
            found = self.contents(addresses)
        self.assertEqual(len(found), 12)
        self.assertTrue(found == self.stored())

    def test_a_track_above_the_limit_is_a_part_of_its_own(self):
        self.ready()
        before, large, after = (self.track(data=bytes(size)).source_id for size in (900, 3000, 900))
        with patch("core.data_download.MAX_ZIP_BYTES", 2000):
            parts = [(part["first"], part["last"]) for part in track_parts(self.user)]
            self.assertEqual(parts, [(before, before), (large, large), (after, after)])
            self.assertTrue(self.contents(self.addresses()) == self.stored())
            self.assertEqual(self.tracks(before, large).status_code, 404)

    def test_never_more_than_ten_megabytes(self):
        self.ready()
        first, second, third = (self.track(data=bytes(4 * MB)).source_id for _ in range(3))
        parts = track_parts(self.user)
        self.assertEqual([(part["first"], part["last"]) for part in parts], [(first, second), (third, third)])
        self.assertLessEqual(max(part["size_bytes"] for part in parts), 10 * MB)
        self.assertEqual(self.tracks(first, third).status_code, 404)

    def test_the_page(self):
        self.ready()
        page = self.client.get(PAGE).content.decode()
        self.assertNotIn("Polar", page)
        self.assertNotIn("Deleted a day since?", page)
        self.track(make_user("other"))
        self.assertNotIn("Polar", self.client.get(PAGE).content.decode())
        track = self.track()
        response = self.client.get(PAGE)
        self.assertContains(response, '<h2 id="polar">Your tracks from Polar</h2>', html=True)
        address = reverse("data_export_polar", args=(track.source_id, track.source_id))
        self.assertContains(response, f'<a href="{address}">Files, part 1</a>', html=True)
        self.assertContains(response, "1 file, ")
        self.assertNotContains(response, "Your uploaded files")
        self.assertContains(response, "Deleted a day since? Download all file parts again.", count=1)
        self.upload()
        response = self.client.get(PAGE)
        self.assertContains(response, "Deleted a day since? Download all file parts again.", count=1)
        page = response.content.decode()
        self.assertLess(page.index("Your uploaded files"), page.index("Your tracks from Polar"))

    def test_the_page_loads_no_track(self):
        self.ready()
        self.track()
        with CaptureQueriesContext(connection) as queries:
            self.client.get(PAGE)
        (sql,) = [q["sql"] for q in queries if "storedtrack" in q["sql"]]
        self.assertEqual(sql.count('"data"'), 1)
        self.assertIn('LENGTH("activities_storedtrack"."data")', sql)

    def test_a_part_reads_each_track_once(self):
        self.ready()
        first, last = self.track(), self.track()
        with CaptureQueriesContext(connection) as queries:
            self.assert_given(self.tracks(first.source_id, last.source_id))
        found = [q["sql"].replace('LENGTH("activities_storedtrack"."data")', "") for q in queries]
        self.assertEqual(len([sql for sql in found if '"activities_storedtrack"."data"' in sql]), 1)

    def test_not_of_another_person(self):
        self.ready()
        theirs = self.track(make_user("other")).source_id
        self.assertEqual(self.tracks(theirs, theirs).status_code, 404)
        mine = self.track()
        archive = zipfile.ZipFile(io.BytesIO(self.assert_given(self.tracks(1, 2**63 - 1))))
        self.assertEqual(archive.namelist(), [f"polar/{mine.source.activity_id}.json.gz"])

    def test_guessed_numbers(self):
        self.ready()
        own = self.track().source_id
        for first, last in ((0, 0), (own + 1, 2**70), (own, own - 1), (2**70, 2**71), ("9" * 5000, 1)):
            self.assertEqual(self.client.get(f"/accounts/export/polar/{first}-{last}/").status_code, 404)
        self.assert_given(self.client.get(f"/accounts/export/polar/{own}-{2**70}/"))

    def test_only_while_ready(self):
        own = self.track().source_id
        self.assertEqual(self.tracks(own, own).status_code, 404)
        self.ready(expires_on=timezone.now())
        self.assertEqual(self.tracks(own, own).status_code, 404)

    def test_only_a_signed_in_person_who_confirmed_in_the_last_hour(self):
        self.ready()
        own = self.track().source_id
        self.client.logout()
        response = self.tracks(own, own)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("account_login"), response["Location"])
        for ago in (None, 3610):
            self.client.logout()
            self.sign_in(self.user, ago=ago)
            self.assert_asked(self.tracks(own, own))
        self.sign_in(self.user, ago=3590)
        self.assert_given(self.tracks(own, own))

    def test_one_at_a_time_and_counted_with_the_other_parts(self):
        self.ready()
        own = self.track().source_id
        waiting = self.part()
        self.assertContains(self.tracks(own, own), "Another part is still being sent.", status_code=429)
        self.assert_given(waiting)
        with patch("core.views.PART_LIMITS", [(2, 3600)]):
            response = self.tracks(own, own)
            self.assert_given(response)
            self.assertIn(f"-polar-{own}-{own}.zip", response["Content-Disposition"])
            self.assertEqual((response["Cache-Control"], response["X-Content-Type-Options"]), ("no-store", "nosniff"))
            self.assertContains(self.tracks(own, own), "You can download more parts in", status_code=429)

    def test_a_day_deleted_in_between(self):
        self.ready()
        days = [self.track() for _ in range(3)]
        (address,) = self.addresses()
        for gone in (days[0], days[2]):  # the ones that name the part
            gone.source.activity.delete()
        self.assertEqual(list(self.contents([address])), [f"polar/{days[1].source.activity_id}.json.gz"])


class SendingTests(PageMixin, TransactionTestCase):
    """Requests at once, each on a database connection of its own."""

    def together(self, users):
        """GET part 1 as each of ``users`` while the others build theirs. Returns the responses, not yet read."""
        clients = [self.sign_in(user, Client()) for user in users]
        ready = threading.Barrier(len(users))
        responses = [None] * len(users)

        def get(number):
            try:
                ready.wait(WAIT)
                responses[number] = self.part(client=clients[number])
            finally:
                connection.close()

        threads = [threading.Thread(target=get, args=(number,)) for number in range(len(users))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(WAIT)
        return responses

    def test_two_people(self):
        other = make_user("other")
        self.ready()
        self.ready(other)
        for response in self.together([self.user, other]):
            self.assert_given(response)

    def test_one_person_several_times(self):
        self.ready()
        responses = self.together([self.user] * 4)
        self.assertEqual(sorted(response.status_code for response in responses), [200, 429, 429, 429])
        for response in responses:
            if response.status_code == 200:
                self.assert_given(response)
        self.assert_given(self.part())
