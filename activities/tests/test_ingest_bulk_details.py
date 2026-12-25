"""Uploads that carry the details of a Strava export (ADR-0013)."""

import gzip
import hashlib
import threading
import time
from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import ANY, patch

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.core import mail
from django.core.cache import cache
from django.db import connection, connections, transaction
from django.db.models import Sum
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from activities.activity_parser import ProfileManager
from activities.ingest import files, uploads
from activities.ingest.bulk import REMOVED, cancel_waiting, progress, remove_upload
from activities.ingest.uploads import BulkDetails, import_upload, store_upload
from activities.models import Activity, ActivitySource, IgnoredSource, UploadedFile
from activities.sources import delete_strava_import, ensure_source, ignore_strava_ids, lock_user_imports
from activities.tasks import import_bulk_file_task, send_activity_summary_email_task
from activities.views.sync import MSG_IMPORT_RUNNING
from core.models import UserProfile

from .test_ignored_sources import ignored_ids, listed
from .test_ingest_uploads import START, UploadTestCase, make_activity, make_gpx
from .test_process_track import admin_email_on
from .test_strava_attach import CACHES

User = get_user_model()

DETAILS = BulkDetails(strava_id=42, title="Powder day", sport_type="Snowboard")


def notes():
    return UploadedFile.objects.filter(status="failed", error=uploads.MSG_BUSY)


def note_ids():
    return list(notes().values_list("strava_id", flat=True).order_by("strava_id"))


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

    def test_gzip_over_the_limit_of_an_import_is_rejected(self):
        with patch.object(uploads, "MAX_GZIP_BYTES", 100):
            result = self.store_bulk(gzip.compress(make_gpx()), filename="day.gpx.gz")

        self.assertEqual((result.status, result.message), ("rejected", files.MSG_TOO_LARGE))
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
        self.assertEqual(note_ids(), [43])

        import_upload(upload.pk)
        activity = Activity.objects.get()
        self.assertEqual(self.store_bulk(bulk=second).status, "duplicate")
        self.assertEqual(note_ids(), [])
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


class KeptDeletedTests(BulkTestCase):
    """Strava ids the day lost or never got, before its owner deleted it."""

    def setUp(self):
        super().setUp()
        cache.clear()
        patcher = patch("activities.tasks.refresh_badges_task.delay")  # no broker here
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(self.user)

    import_day = BulkImportTests.import_day
    delete_day = BulkImportTests.delete_day

    def detach_and_delete(self, activity):
        delete_strava_import(self.user, 42)
        # A delete from Strava alone records nothing, and the day stays
        self.assertEqual((ignored_ids(self.user), strava_ids(activity)), ([], []))
        self.assertTrue(Activity.objects.filter(pk=activity.pk).exists())
        self.delete_day(activity)
        self.assertEqual(ignored_ids(self.user), [("strava", "42")])
        self.assertEqual(self.store_bulk().status, "deleted")
        self.assertFalse(Activity.objects.exists())

    def test_day_from_an_export(self):
        self.import_day()
        self.detach_and_delete(Activity.objects.get())

    def test_export_file_attached_to_a_day(self):
        activity = make_activity(self.user)
        self.assertEqual(self.import_day().status, "attached")
        self.detach_and_delete(activity)

    def test_id_linked_after_a_file_without_one(self):
        upload = self.import_day(bulk=BulkDetails())
        self.assertEqual(self.store_bulk().status, "duplicate")

        activity = Activity.objects.get()
        delete_strava_import(self.user, 42)

        upload.refresh_from_db()
        self.assertEqual(upload.strava_id, 42)
        self.delete_day(activity)
        self.assertEqual(self.store_bulk().status, "deleted")

    def test_the_detached_id_goes_to_the_first_file_without_one(self):
        activity = make_activity(self.user)
        first = self.import_day(bulk=BulkDetails(strava_id=41))
        second = self.import_day(data=make_gpx(name="Second"), bulk=BulkDetails())
        third = self.import_day(data=make_gpx(name="Third"), bulk=BulkDetails())
        ensure_source(activity, "strava", "43")

        delete_strava_import(self.user, 43)

        ids = [UploadedFile.objects.get(pk=upload.pk).strava_id for upload in (first, second, third)]
        self.assertEqual(ids, [41, 43, None])

    def test_an_id_another_activity_holds_is_not_recorded(self):
        upload = self.import_day(bulk=BulkDetails())
        activity = Activity.objects.get()
        UploadedFile.objects.filter(pk=upload.pk).update(strava_id=43)
        other = make_activity(self.user, start=START - timedelta(days=30))
        ensure_source(other, "strava", "43")

        self.delete_day(activity)

        self.assertEqual(ignored_ids(self.user), [])

    def test_another_users_file_is_not_read(self):
        upload = self.import_day(bulk=BulkDetails())
        other = User.objects.create_user("b", "b@example.com")
        UploadedFile.objects.create(
            user=other, sha256=upload.sha256, data=b"", size_bytes=0, compressed_bytes=0, strava_id=44
        )

        self.delete_day(Activity.objects.get())

        self.assertEqual(ignored_ids(self.user), [])

    def test_another_days_file_is_not_read(self):
        self.import_day()
        activity = Activity.objects.get()
        self.store_bulk(data=make_gpx(start=START - timedelta(days=30)), bulk=BulkDetails(strava_id=44))

        self.delete_day(activity)

        self.assertEqual(ignored_ids(self.user), [("strava", "42")])

    def test_notes_are_per_user(self):
        data = make_gpx()
        self.store_bulk(data=data)
        second = BulkDetails(strava_id=43)
        self.store_bulk(data=data, bulk=second)
        other = User.objects.create_user("b", "b@example.com")

        # Neither does the other user's answer remove my note
        self.assertEqual(store_upload(other, "day.gpx", data, bulk=second).status, "queued")
        self.assertEqual(list(notes().values_list("user", flat=True)), [self.user.pk])

        # nor does the other user's row stand in for it
        notes().delete()
        self.assertEqual(self.store_bulk(data=data, bulk=second).status, "busy")
        self.assertEqual(list(notes().values_list("user", flat=True)), [self.user.pk])

    def test_notes_are_per_file(self):
        first = self.store_bulk().upload
        other_data = make_gpx(name="Second")
        second = self.store_bulk(data=other_data, bulk=BulkDetails(strava_id=52)).upload
        third = BulkDetails(strava_id=43)

        self.store_bulk(bulk=third)
        self.assertEqual(self.store_bulk(data=other_data, bulk=third).status, "busy")
        self.assertEqual(sorted(notes().values_list("sha256", flat=True)), sorted([first.sha256, second.sha256]))

        second.delete()
        self.assertEqual(self.store_bulk(data=other_data, bulk=third).status, "queued")
        self.assertEqual(list(notes().values_list("sha256", flat=True)), [first.sha256])

    def test_busy_id_stays_deleted(self):
        upload = self.store_bulk().upload
        second = BulkDetails(strava_id=43)
        self.assertEqual(self.store_bulk(bulk=second).status, "busy")
        import_upload(upload.pk)

        self.delete_day(Activity.objects.get())

        self.assertEqual(ignored_ids(self.user), [("strava", "42"), ("strava", "43")])
        self.assertEqual(self.store_bulk(bulk=second).status, "deleted")
        self.assertEqual(note_ids(), [])
        self.assertFalse(Activity.objects.exists())

    def test_one_note_per_id_and_it_uses_no_storage(self):
        upload = self.store_bulk().upload
        second = BulkDetails(strava_id=43, title="Other", sport_type="AlpineSki")
        used = upload.compressed_bytes

        with patch.object(uploads, "USER_STORAGE_CAP_BYTES", used):
            answers = [self.store_bulk(bulk=second, filename="copy.gpx").status for _ in range(2)]

        self.assertEqual(answers, ["busy", "busy"])
        note = notes().get()
        self.assertEqual(
            (note.bulk, note.strava_id, note.title, note.sport_type, note.original_name, note.sha256),
            (True, 43, "Other", "AlpineSki", "copy.gpx", upload.sha256),
        )
        self.assertEqual((bytes(note.data), note.size_bytes, note.compressed_bytes), (b"", 0, 0))
        self.assertIsNotNone(note.processed_on)
        self.assertEqual(UploadedFile.objects.aggregate(total=Sum("compressed_bytes"))["total"], used)
        listed_files = progress(self.user)["files"]
        self.assertEqual([(f["id"], f["message"]) for f in listed_files], [(note.pk, uploads.MSG_BUSY)])
        self.assertEqual(remove_upload(self.user, note.pk), REMOVED)

    def test_a_stored_file_removes_the_note_of_its_id_only(self):
        first = self.store_bulk().upload
        for strava_id in (43, 44):
            self.store_bulk(bulk=BulkDetails(strava_id=strava_id))
        first.delete()

        self.assertEqual(self.store_bulk(bulk=BulkDetails(strava_id=43)).status, "queued")

        self.assertEqual(note_ids(), [44])

    def mark_failed(self, upload):
        UploadedFile.objects.filter(pk=upload.pk).update(status="failed", error=uploads.MSG_STALE, data=b"")

    def test_a_file_that_fails_again_is_listed_once(self):
        for _ in range(3):
            self.mark_failed(self.store_bulk().upload)

        self.assertEqual(UploadedFile.objects.count(), 1)

    def test_a_file_without_an_id_that_fails_again_is_listed_once(self):
        for _ in range(3):
            self.mark_failed(self.store().upload)

        self.assertEqual(UploadedFile.objects.count(), 1)

    def test_other_failed_rows_are_kept(self):
        data = make_gpx()
        another_id = self.store_bulk(data=data, bulk=BulkDetails(strava_id=43)).upload
        self.mark_failed(another_id)
        without_id = self.store(data).upload
        self.mark_failed(without_id)
        other = User.objects.create_user("b", "b@example.com")
        theirs = store_upload(other, "day.gpx", data, bulk=DETAILS).upload
        self.mark_failed(theirs)
        another_file = self.store_bulk(data=make_gpx(name="Second")).upload
        self.mark_failed(another_file)

        self.assertEqual(self.store_bulk(data=data).status, "queued")

        kept = [another_id.pk, without_id.pk, theirs.pk, another_file.pk]
        self.assertEqual(UploadedFile.objects.filter(pk__in=kept).count(), 4)

    def note(self, user, sha256, **fields):
        """A failed row without data: a busy note with ``error``, else an id note."""
        return UploadedFile.objects.create(
            user=user, sha256=sha256, data=b"", size_bytes=0, compressed_bytes=0, status="failed", **fields
        )

    def test_deleting_a_day_leaves_other_users_notes_and_failed_files(self):
        self.import_day()
        upload = UploadedFile.objects.get()
        other = User.objects.create_user("b", "b@example.com")
        theirs = self.note(other, upload.sha256, strava_id=43)
        failed = self.store(make_gpx(name="Second")).upload
        self.mark_failed(failed)
        UploadedFile.objects.filter(pk=failed.pk).update(sha256=upload.sha256)

        self.delete_day(Activity.objects.get())

        self.assertEqual(sorted(UploadedFile.objects.values_list("pk", flat=True)), sorted([theirs.pk, failed.pk]))

    def two_files_with_a_removed_id(self):
        """A Strava day with the files A and B, from which the id 44 (on A) was removed."""
        activity = make_activity(self.user, strava_id=7)
        first = self.import_day(bulk=BulkDetails())
        second = self.import_day(data=make_gpx(name="Second"), bulk=BulkDetails())
        ensure_source(activity, "strava", "44")
        # Neither row is free, so 44 goes to a note
        UploadedFile.objects.filter(pk=first.pk).update(strava_id=41)
        UploadedFile.objects.filter(pk=second.pk).update(strava_id=42)
        delete_strava_import(self.user, 44)
        self.assertEqual(UploadedFile.objects.get(compressed_bytes=0).sha256, first.sha256)
        return activity, first, second

    def test_ids_stay_with_the_day_when_their_file_is_removed(self):
        activity, first, second = self.two_files_with_a_removed_id()

        self.assertEqual(remove_upload(self.user, first.pk), REMOVED)

        moved = UploadedFile.objects.filter(compressed_bytes=0)
        self.assertEqual(sorted(moved.values_list("sha256", "strava_id")), [(second.sha256, 41), (second.sha256, 44)])
        self.delete_day(activity)
        self.assertEqual(
            ignored_ids(self.user), [("strava", "41"), ("strava", "42"), ("strava", "44"), ("strava", "7")]
        )
        third = make_gpx(name="Third")
        self.assertEqual(self.store_bulk(data=third, bulk=BulkDetails(strava_id=44)).status, "deleted")
        self.assertFalse(UploadedFile.objects.filter(compressed_bytes=0).exists())

    def test_removing_the_only_file_of_a_day_keeps_its_note(self):
        activity = make_activity(self.user)
        upload = self.import_day(bulk=BulkDetails(strava_id=41))
        ensure_source(activity, "strava", "43")
        delete_strava_import(self.user, 43)

        self.assertEqual(remove_upload(self.user, upload.pk), REMOVED)

        self.assertEqual(list(UploadedFile.objects.values_list("strava_id", flat=True)), [43])

    def test_removing_a_waiting_file_removes_its_busy_note(self):
        upload = self.store_bulk().upload
        self.assertEqual(self.store_bulk(bulk=BulkDetails(strava_id=43)).status, "busy")
        other = User.objects.create_user("b", "b@example.com")
        theirs = self.note(other, upload.sha256, strava_id=43, error=uploads.MSG_BUSY)
        kept = self.note(self.user, upload.sha256, strava_id=45)

        self.assertEqual(remove_upload(self.user, upload.pk), REMOVED)

        self.assertEqual(sorted(UploadedFile.objects.values_list("pk", flat=True)), [theirs.pk, kept.pk])

    def test_a_day_deleted_by_strava_takes_its_notes(self):
        self.attach_two_ids()
        delete_strava_import(self.user, 43)
        Activity.objects.update(strava_id=42)

        delete_strava_import(self.user, 42)

        self.assertFalse(Activity.objects.exists())
        self.assertFalse(UploadedFile.objects.exists())

    def test_an_empty_file_that_fails_is_listed(self):
        upload = self.store(gzip.compress(b""), filename="day.gpx.gz").upload

        import_upload(upload.pk)

        upload.refresh_from_db()
        self.assertEqual((upload.status, upload.size_bytes), ("failed", 0))
        response = self.client.get(reverse("activity_upload"))
        self.assertEqual([u.pk for u in response.context["uploads"]], [upload.pk])

    def attach_two_ids(self):
        """A day of one file that holds the Strava ids 42 and 43."""
        self.import_day()
        self.assertEqual(self.store_bulk(bulk=BulkDetails(strava_id=43)).status, "duplicate")
        return Activity.objects.get()

    def test_every_removed_id_of_a_deleted_day_stays_blocked(self):
        activity = self.attach_two_ids()
        delete_strava_import(self.user, 42)
        delete_strava_import(self.user, 43)

        self.delete_day(activity)

        self.assertEqual(ignored_ids(self.user), [("strava", "42"), ("strava", "43")])
        self.assertEqual(self.store_bulk(bulk=BulkDetails(strava_id=43)).status, "deleted")
        self.assertFalse(UploadedFile.objects.filter(size_bytes=0).exists())

    def test_id_note_is_not_listed(self):
        self.attach_two_ids()
        upload = UploadedFile.objects.get()

        delete_strava_import(self.user, 43)

        note = UploadedFile.objects.exclude(pk=upload.pk).get()
        self.assertEqual(
            (note.sha256, note.strava_id, note.status, note.bulk, bytes(note.data)),
            (upload.sha256, 43, "failed", True, b""),
        )
        self.assertEqual((note.size_bytes, note.compressed_bytes, note.processed_on), (0, 0, None))
        self.assertEqual((progress(self.user)["failed"], progress(self.user)["files"]), (0, []))
        response = self.client.get(reverse("activity_upload"), {"dup": note.pk})
        self.assertEqual([u.pk for u in response.context["uploads"]], [upload.pk])

    def test_no_id_note_when_a_row_has_the_id(self):
        self.attach_two_ids()

        delete_strava_import(self.user, 42)  # the file itself came with 42

        self.assertEqual(UploadedFile.objects.count(), 1)

    def test_no_id_note_for_a_day_without_a_file(self):
        activity = make_activity(self.user)
        ensure_source(activity, "strava", "43")

        delete_strava_import(self.user, 43)

        self.assertFalse(UploadedFile.objects.exists())

    def test_busy_note_is_not_listed_in_recent_uploads(self):
        upload = self.store_bulk().upload
        self.assertEqual(self.store_bulk(bulk=BulkDetails(strava_id=43)).status, "busy")

        response = self.client.get(reverse("activity_upload"))

        self.assertEqual([u.pk for u in response.context["uploads"]], [upload.pk])

    def test_cancel_removes_the_notes_of_the_cancelled_files_only(self):
        first = self.store_bulk().upload
        self.store_bulk(bulk=BulkDetails(strava_id=43))
        # A note of a file that does not wait any more
        other_data = make_gpx(name="Second")
        done = self.store_bulk(data=other_data, bulk=BulkDetails(strava_id=52)).upload
        self.store_bulk(data=other_data, bulk=BulkDetails(strava_id=53))
        import_upload(done.pk)
        # An ordinary failed row
        self.mark_failed(self.store_bulk(data=make_gpx(name="Third"), bulk=BulkDetails(strava_id=62)).upload)
        # An id note of the file that is cancelled
        id_note = self.note(self.user, first.sha256, strava_id=44)
        # Another user's note of the same file
        other = User.objects.create_user("b", "b@example.com")
        for strava_id in (42, 43):
            store_upload(other, "day.gpx", make_gpx(), bulk=BulkDetails(strava_id=strava_id))
        self.assertEqual(note_ids(), [43, 43, 53])

        self.assertEqual(cancel_waiting(self.user), 1)

        left = UploadedFile.objects.filter(user=self.user, sha256=first.sha256).values_list("pk", flat=True)
        self.assertEqual(list(left), [id_note.pk])
        self.assertEqual(sorted(notes().values_list("user", "strava_id")), sorted([(other.pk, 43), (self.user.pk, 53)]))
        self.assertEqual(UploadedFile.objects.filter(user=self.user, status="failed", strava_id=62).count(), 1)

    def restored_day_is_imported_again(self):
        self.import_day()
        activity = Activity.objects.get()
        delete_strava_import(self.user, 42)
        self.delete_day(activity)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("restore_deleted_activity", args=[IgnoredSource.objects.get().pk]))
        self.assertEqual(ignored_ids(self.user), [])

        self.assertEqual(self.import_day().status, "done")
        self.assertEqual(Activity.objects.count(), 1)

    def test_restore_without_a_strava_link(self):
        self.restored_day_is_imported_again()

    def test_restore_with_a_strava_link(self):
        self.user.socialaccount_set.create(provider="strava", uid="111")
        with patch("activities.views.sync.sync_strava_activity_task") as task:
            self.restored_day_is_imported_again()
        task.delay.assert_called_once_with(self.user.id, 42, restored=ANY)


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
        self.assertEqual(note_ids(), [DETAILS.strava_id])

    def finish_import(self):
        activity = make_activity(self.user)
        source = ensure_source(activity, "file", self.upload.sha256, canonical=True)
        UploadedFile.objects.filter(pk=self.upload.pk).update(status="done", source=source)
        return activity

    def test_pending_row_locked(self):
        self.assert_busy(lambda: UploadedFile.objects.select_for_update().get(pk=self.upload.pk))
        self.assertIsNone(UploadedFile.objects.get(pk=self.upload.pk).strava_id)

    def test_import_lock_held(self):
        self.finish_import()
        self.assert_busy(lambda: lock_user_imports(self.user.pk))

    def test_activity_row_locked(self):
        activity = self.finish_import()
        self.assert_busy(lambda: Activity.objects.select_for_update().get(pk=activity.pk))

    def test_no_note_when_a_row_has_the_id(self):
        UploadedFile.objects.filter(pk=self.upload.pk).update(strava_id=DETAILS.strava_id)
        with self.held(lambda: UploadedFile.objects.select_for_update().get(pk=self.upload.pk)):
            result = store_upload(self.user, "day.gpx", self.data, bulk=DETAILS)

        self.assertEqual(result.status, "busy")
        self.assertEqual(UploadedFile.objects.count(), 1)

    def test_detach_does_not_wait_for_a_file_being_imported(self):
        activity = self.finish_import()
        ensure_source(activity, "strava", "42")
        # The attached file has an id already: only a file without a source would be left to write to
        UploadedFile.objects.filter(pk=self.upload.pk).update(strava_id=41)
        waiting = store_upload(self.user, "other.gpx", make_gpx(name="Other")).upload

        with self.held(lambda: UploadedFile.objects.select_for_update().get(pk=waiting.pk)):
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL statement_timeout = '2s'")
                delete_strava_import(self.user, 42)

        self.assertFalse(ActivitySource.objects.filter(provider="strava").exists())
        self.assertIsNone(UploadedFile.objects.get(pk=waiting.pk).strava_id)

    def test_a_locked_note_is_left_and_not_waited_for(self):
        UploadedFile.objects.filter(pk=self.upload.pk).update(strava_id=41)  # so that 42 is answered with busy
        store_upload(self.user, "day.gpx", self.data, bulk=DETAILS)
        note = notes().get()
        IgnoredSource.objects.create(user=self.user, provider="strava", external_id="42")

        with self.held(lambda: UploadedFile.objects.select_for_update().get(pk=note.pk)):
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL statement_timeout = '2s'")
                result = store_upload(self.user, "day.gpx", self.data, bulk=DETAILS)

        self.assertEqual(result.status, "deleted")
        self.assertEqual(note_ids(), [42])

    def test_two_busy_answers_at_once_leave_one_note(self):
        UploadedFile.objects.filter(pk=self.upload.pk).update(strava_id=41)  # so that 42 is answered with busy
        writing, release = threading.Event(), threading.Event()
        clean_name = uploads._clean_name

        def pause_the_first(filename):
            if not writing.is_set():
                writing.set()
                release.wait(10)
            return clean_name(filename)

        def store():
            try:
                store_upload(self.user, "day.gpx", self.data, bulk=DETAILS)
            finally:
                connections.close_all()

        first, second = threading.Thread(target=store), threading.Thread(target=store)
        with patch.object(uploads, "_clean_name", side_effect=pause_the_first):
            first.start()
            try:
                self.assertTrue(writing.wait(10))
                second.start()
                second.join(1)
                self.assertTrue(second.is_alive())  # it waits for the user row
            finally:
                release.set()
                first.join()
            second.join()

        self.assertEqual(note_ids(), [42])

    @contextmanager
    def no_waiting(self):
        """A transaction in which a wait for a lock fails instead of ending with the lock holder."""
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '2s'")
            yield

    def lock_row(self, pk):
        return lambda: UploadedFile.objects.select_for_update().get(pk=pk)

    def failed_note(self, strava_id):
        return UploadedFile.objects.create(
            user=self.user,
            sha256=self.upload.sha256,
            data=b"",
            size_bytes=0,
            compressed_bytes=0,
            status="failed",
            error=uploads.MSG_BUSY,
            bulk=True,
            strava_id=strava_id,
        )

    def test_deleting_the_day_does_not_wait_for_a_locked_note(self):
        activity = self.finish_import()
        note = self.failed_note(43)

        with self.held(self.lock_row(note.pk)), self.no_waiting():
            ignore_strava_ids(activity)

        self.assertEqual(ignored_ids(self.user), [("strava", "43")])
        self.assertTrue(UploadedFile.objects.filter(pk=note.pk).exists())

    def test_cancel_does_not_wait_for_a_locked_note(self):
        UploadedFile.objects.filter(pk=self.upload.pk).update(bulk=True)
        note = self.failed_note(43)

        with self.held(self.lock_row(note.pk)), self.no_waiting():
            self.assertEqual(cancel_waiting(self.user), 1)

        self.assertEqual(list(UploadedFile.objects.values_list("pk", flat=True)), [note.pk])

    def test_a_new_upload_does_not_wait_for_a_locked_failed_row(self):
        UploadedFile.objects.filter(pk=self.upload.pk).update(status="failed", error=uploads.MSG_STALE, data=b"")

        with self.held(self.lock_row(self.upload.pk)), self.no_waiting():
            result = store_upload(self.user, "day.gpx", self.data)

        self.assertEqual(result.status, "queued")
        self.assertEqual(UploadedFile.objects.count(), 2)

    def restore_while_importing(self):
        ignored = IgnoredSource.objects.create(user=self.user, provider="strava", external_id="42")
        self.client.force_login(self.user)
        with self.held(lambda: lock_user_imports(self.user.pk)):
            started = time.monotonic()
            response = self.client.post(reverse("restore_deleted_activity", args=[ignored.pk]))
            self.assertLess(time.monotonic() - started, 2)
        self.assertRedirects(response, reverse("strava-connection"), fetch_redirect_response=False)
        self.assertEqual([str(m) for m in get_messages(response.wsgi_request)], [MSG_IMPORT_RUNNING])
        self.assertTrue(IgnoredSource.objects.filter(pk=ignored.pk).exists())

    def test_restore_without_a_link_does_not_wait_for_an_import(self):
        self.restore_while_importing()

    def test_restore_with_a_link_does_not_wait_for_an_import(self):
        self.user.socialaccount_set.create(provider="strava", uid="111")
        with patch("activities.restore.refund") as refund:
            with patch("activities.views.sync.sync_strava_activity_task") as task:
                self.restore_while_importing()

        task.delay.assert_not_called()
        refund.assert_called_once()
