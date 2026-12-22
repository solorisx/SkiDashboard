"""Uploads that carry the details of a Strava export (ADR-0013)."""

import gzip
import hashlib
import threading
import time
from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from activities.activity_parser import ProfileManager
from activities.ingest import uploads
from activities.ingest.uploads import BulkDetails, import_upload, store_upload
from activities.models import Activity, ActivitySource, IgnoredSource, UploadedFile
from activities.sources import ensure_source, lock_user_imports
from activities.tasks import import_bulk_file_task, send_activity_summary_email_task
from core.models import UserProfile

from .test_ignored_sources import listed
from .test_ingest_uploads import START, UploadTestCase, make_activity, make_gpx
from .test_process_track import admin_email_on
from .test_strava_attach import CACHES

User = get_user_model()

DETAILS = BulkDetails(strava_id=42, title="Powder day", sport_type="Snowboard")


def strava_ids(activity):
    return list(
        activity.sources.filter(provider="strava").values_list("external_id", "canonical").order_by("external_id")
    )


class BulkTestCase(UploadTestCase):
    def setUp(self):
        super().setUp()
        patcher = patch.object(import_bulk_file_task, "delay")  # the chain is tested in test_ingest_bulk_lane
        patcher.start()
        self.addCleanup(patcher.stop)

    def store_bulk(self, data=None, filename="day.gpx", bulk=DETAILS):
        with self.captureOnCommitCallbacks(execute=True):
            return store_upload(self.user, filename, make_gpx() if data is None else data, bulk=bulk)


class BulkDetailsTests(BulkTestCase):
    def test_details_are_stored_and_nothing_is_queued(self):
        result = self.store_bulk()

        self.assertEqual(result.status, "queued")
        upload = UploadedFile.objects.get()
        self.assertEqual(
            (upload.bulk, upload.strava_id, upload.title, upload.sport_type), (True, 42, "Powder day", "Snowboard")
        )
        self.delay.assert_not_called()

    def test_title_is_cleaned(self):
        self.assertEqual(BulkDetails(title="a\x00b\n\u202ec" + "x" * 200).title, "abc" + "x" * 97)
        self.assertEqual(BulkDetails(title="  Powder day \t").title, "Powder day")
        self.assertEqual(BulkDetails(title="   ").title, "")

    def test_other_sport_types_are_refused(self):
        with self.assertRaises(ValueError):
            BulkDetails(sport_type="Run")

    def test_strava_id_range(self):
        for strava_id in (1, 2**63 - 1):
            BulkDetails(strava_id=strava_id)
        for strava_id in (0, -1, 2**63):
            with self.subTest(strava_id), self.assertRaises(ValueError):
                BulkDetails(strava_id=strava_id)

    def test_a_bulk_row_is_never_stale(self):
        bulk = self.store_bulk().upload
        self.age(bulk, minutes=600)

        self.store(make_gpx(name="Another"))

        bulk.refresh_from_db()
        self.assertEqual(bulk.status, "pending")

    def test_insert_without_the_new_columns(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO activities_uploadedfile (user_id, sha256, original_name, data, size_bytes, "
                "compressed_bytes, status, error, created_on) "
                "VALUES (%s, 'x', 'a.gpx', ''::bytea, 0, 0, 'pending', '', now())",
                [self.user.pk],
            )
        upload = UploadedFile.objects.get()
        self.assertEqual((upload.bulk, upload.strava_id, upload.title, upload.sport_type), (False, None, "", ""))


class GzipTests(BulkTestCase):
    def test_gzipped_and_plain_are_one_upload(self):
        data = make_gpx()
        first = self.store(gzip.compress(data), filename="day.gpx.gz")
        second = self.store(data)

        self.assertEqual((first.status, second.status), ("queued", "duplicate"))
        upload = UploadedFile.objects.get()
        self.assertEqual(upload.sha256, hashlib.sha256(data).hexdigest())
        self.assertEqual((upload.size_bytes, gzip.decompress(bytes(upload.data))), (len(data), data))

    def test_bad_gzip_is_rejected(self):
        packed = gzip.compress(make_gpx())
        cases = {
            "corrupt": packed[:10] + b"\xff" * 50,
            "cut off": packed[:-20],
            "too large": gzip.compress(b"0" * 1001),
        }
        with patch("activities.ingest.files.MAX_FILE_BYTES", 1000):
            for name, data in cases.items():
                with self.subTest(name):
                    result = self.store(data)
                    self.assertEqual((result.status, result.message), ("rejected", uploads.MSG_BAD_GZIP))
        self.assertEqual(UploadedFile.objects.count(), 0)


@override_settings(CACHES=CACHES, DEFAULT_FROM_EMAIL="from@example.com")
class BulkImportTests(BulkTestCase):
    def setUp(self):
        super().setUp()
        UserProfile.objects.update_or_create(user=self.user, defaults={"opt_in_summary_email": True})
        # The admin's email is off by default, and there is no worker: run the queued summary email here
        self._patch(admin_email_on())
        self.notify_admin = self._patch(patch.object(ProfileManager, "notify_admin"))
        self._patch(patch.object(send_activity_summary_email_task, "delay", send_activity_summary_email_task))
        self._patch(patch("activities.tasks.refresh_badges_task.delay"))  # no broker here

    def _patch(self, patcher):
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def import_day(self, **kwargs):
        upload = self.store_bulk(**kwargs).upload
        # Emails go out on commit
        with self.captureOnCommitCallbacks(execute=True):
            import_upload(upload.pk)
        upload.refresh_from_db()
        return upload

    def delete_day(self, activity):
        self.client.force_login(self.user)
        with patch("activities.tasks.recalculate_completeness_task"):
            self.assertEqual(self.client.delete(reverse("activity_api", args=[activity.pk])).status_code, 204)

    def test_new_day(self):
        upload = self.import_day()

        self.assertEqual(upload.status, "done")
        activity = Activity.objects.get()
        self.assertEqual((activity.name, activity.strava_id), ("Powder day", None))
        self.assertEqual(
            list(activity.sources.values_list("provider", "canonical").order_by("provider")),
            [("file", True), ("strava", False)],
        )
        self.assertEqual(mail.outbox, [])
        self.notify_admin.assert_not_called()

    def test_without_a_title_the_name_of_the_file_is_kept(self):
        self.import_day(bulk=BulkDetails())
        self.assertEqual(Activity.objects.get().name, "Run")

    def test_later_sync_and_delete(self):
        self.import_day()

        with patch("activities.activity_parser.load_activity") as load:
            self.assertEqual(listed(self.user, 42), [])
        load.assert_not_called()

        self.delete_day(Activity.objects.get())

        self.assertEqual(list(IgnoredSource.objects.values_list("external_id", flat=True)), ["42"])
        self.assertEqual(self.store_bulk().status, "deleted")
        self.assertEqual(UploadedFile.objects.count(), 0)

    def test_known_id_stores_and_compresses_nothing(self):
        activity = make_activity(self.user, strava_id=42)
        IgnoredSource.objects.create(user=self.user, provider="strava", external_id="43")

        with patch.object(uploads.gzip, "compress") as compress:
            imported = self.store_bulk()
            deleted = self.store_bulk(bulk=BulkDetails(strava_id=43))

        self.assertEqual((imported.status, imported.activity), ("duplicate", activity))
        self.assertEqual(deleted.status, "deleted")
        compress.assert_not_called()
        self.assertEqual(UploadedFile.objects.count(), 0)

    def test_known_file_with_a_new_id_is_linked(self):
        self.import_day(bulk=BulkDetails())
        activity = Activity.objects.get()

        with patch.object(uploads.gzip, "compress") as compress:
            result = self.store_bulk()

        compress.assert_not_called()
        self.assertEqual((result.status, result.activity), ("duplicate", activity))
        self.assertEqual(strava_ids(activity), [("42", False)])

        self.delete_day(activity)
        self.assertEqual(self.store_bulk().status, "deleted")

    def test_pending_file_with_a_new_id_gets_the_details(self):
        first = self.store().upload

        result = self.store_bulk()

        self.assertEqual((result.status, result.upload), ("duplicate", first))
        first.refresh_from_db()
        self.assertEqual(
            (first.bulk, first.strava_id, first.title, first.sport_type), (False, 42, "Powder day", "Snowboard")
        )
        # The same id again is no conflict
        self.assertEqual(self.store_bulk().status, "duplicate")

    def test_second_id_for_a_pending_file_is_linked_after_the_import(self):
        upload = self.store_bulk().upload
        second = BulkDetails(strava_id=43, title="Other")

        self.assertEqual(self.store_bulk(bulk=second).status, "busy")
        upload.refresh_from_db()
        self.assertEqual((upload.strava_id, upload.title), (42, "Powder day"))

        import_upload(upload.pk)
        activity = Activity.objects.get()
        self.assertEqual(self.store_bulk(bulk=second).status, "duplicate")
        self.assertEqual(strava_ids(activity), [("42", False), ("43", False)])

        self.delete_day(activity)
        for bulk in (DETAILS, second):
            self.assertEqual(self.store_bulk(bulk=bulk).status, "deleted")
        self.assertEqual(Activity.objects.count(), 0)

    def test_id_deleted_before_the_link_is_locked(self):
        self.import_day(bulk=BulkDetails())
        link = uploads._link_to_activity

        def delete_first(user, duplicate, strava_id):
            IgnoredSource.objects.create(user=user, provider="strava", external_id=str(strava_id))
            return link(user, duplicate, strava_id)

        with patch.object(uploads, "_link_to_activity", side_effect=delete_first):
            result = self.store_bulk()

        self.assertEqual(result.status, "deleted")
        self.assertEqual(strava_ids(Activity.objects.get()), [])

    def test_id_imported_between_store_and_import(self):
        upload = self.store_bulk().upload
        activity = make_activity(self.user, start=START - timedelta(days=30))  # no overlap
        ensure_source(activity, "strava", "42", canonical=True)

        import_upload(upload.pk)

        upload.refresh_from_db()
        self.assertEqual((upload.status, upload.source.activity), ("attached", activity))
        self.assertEqual(Activity.objects.count(), 1)
        self.assertEqual(strava_ids(activity), [("42", True)])

    def test_overlapping_day_gets_the_id(self):
        activity = make_activity(self.user)

        upload = self.import_day()

        self.assertEqual(upload.status, "attached")
        self.assertEqual(strava_ids(activity), [("42", False)])

    def test_id_deleted_between_store_and_import(self):
        upload = self.store_bulk().upload
        IgnoredSource.objects.create(user=self.user, provider="strava", external_id="42")

        import_upload(upload.pk)

        upload.refresh_from_db()
        self.assertEqual((upload.status, upload.error), ("failed", uploads.MSG_DELETED))
        self.assertEqual(Activity.objects.count(), 0)


class BusyTests(TransactionTestCase):
    """A known file with a new id while another connection holds what linking it needs."""

    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        patcher = patch("activities.tasks.import_uploaded_file_task.delay")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.data = make_gpx()
        self.upload = store_upload(self.user, "day.gpx", self.data).upload

    @contextmanager
    def held(self, lock):
        locked, release = threading.Event(), threading.Event()

        def hold():
            try:
                with transaction.atomic():
                    lock()
                    locked.set()
                    release.wait(10)
            finally:
                connections.close_all()

        thread = threading.Thread(target=hold)
        thread.start()
        try:
            self.assertTrue(locked.wait(10))
            yield
        finally:
            release.set()
            thread.join()

    def assert_busy(self, lock):
        with self.held(lock):
            started = time.monotonic()
            result = store_upload(self.user, "day.gpx", self.data, bulk=DETAILS)
            self.assertLess(time.monotonic() - started, 1)
        self.assertEqual((result.status, result.message), ("busy", uploads.MSG_BUSY))
        self.assertFalse(ActivitySource.objects.filter(provider="strava").exists())

    def finish_import(self):
        activity = make_activity(self.user)
        source = ensure_source(activity, "file", self.upload.sha256, canonical=True)
        UploadedFile.objects.filter(pk=self.upload.pk).update(status="done", source=source)
        return activity

    def test_pending_row_locked(self):
        self.assert_busy(lambda: UploadedFile.objects.select_for_update().get(pk=self.upload.pk))
        self.assertIsNone(UploadedFile.objects.get().strava_id)

    def test_import_lock_held(self):
        self.finish_import()
        self.assert_busy(lambda: lock_user_imports(self.user.pk))

    def test_activity_row_locked(self):
        activity = self.finish_import()
        self.assert_busy(lambda: Activity.objects.select_for_update().get(pk=activity.pk))
