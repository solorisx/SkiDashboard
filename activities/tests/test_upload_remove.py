"""Removing one uploaded file (ADR-0013), and lifting the block on a deleted day without a Strava link (ADR-0009)."""

from datetime import timedelta
from unittest.mock import patch

from django.db import OperationalError, connection, connections, transaction
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse

from activities.ingest import bulk, uploads
from activities.ingest.uploads import import_upload
from activities.models import Activity, ActivitySource, IgnoredSource, UploadedFile
from activities.sources import USER_IMPORT_LOCK_NAMESPACE

from .test_ingest_uploads import START, make_gpx
from .test_strava_attach import CACHES
from .test_upload_bulk import FILE, BulkRequestTestCase, Setup, upload_of
from .test_upload_view import make_upload


def remove_url(pk):
    return reverse("upload_remove", args=[pk])


class RemoveMixin:
    def remove(self, upload):
        return self.client.post(remove_url(upload.pk))

    def imported(self, **kwargs):
        """Send a file and run its step of the chain."""
        self.send(**kwargs)
        self.run_one()
        return UploadedFile.objects.order_by("-pk").first()

    def day_with_attached_file(self):
        day = self.imported()
        attached = self.imported(data=make_gpx(name="second", start=START + timedelta(seconds=30)))
        self.assertEqual((day.status, attached.status), ("done", "attached"))
        return day, attached


def snapshot():
    return (
        list(Activity.objects.values().order_by("pk")),
        list(ActivitySource.objects.values().order_by("pk")),
        list(UploadedFile.objects.values().order_by("pk")),
    )


class RemoveTests(RemoveMixin, BulkRequestTestCase):
    def test_waiting_and_failed_files_are_removed(self):
        for number, (status, is_bulk) in enumerate(
            [("pending", True), ("pending", False), ("failed", True), ("failed", False)]
        ):
            upload = make_upload(self.user, sha=str(number) * 64, status=status, bulk=is_bulk)

            response = self.remove(upload)

            self.assertEqual((response.status_code, response.json()), (200, {"removed": True}))
            self.assertEqual(response["Cache-Control"], "no-store")
        self.assertFalse(UploadedFile.objects.exists())

    def test_an_attached_file_goes_with_its_source_and_the_day_is_unchanged(self):
        day, attached = self.day_with_attached_file()
        activities, sources, files = snapshot()

        self.assertEqual(self.remove(attached).status_code, 200)

        self.assertEqual(
            snapshot(),
            (
                activities,
                [s for s in sources if s["id"] != attached.source_id],
                [f for f in files if f["id"] == day.pk],
            ),
        )

    def test_the_removed_file_can_be_uploaded_again(self):
        _, attached = self.day_with_attached_file()
        self.remove(attached)

        response = self.send(make_gpx(name="second", start=START + timedelta(seconds=30)))

        self.assertEqual(response.json()["status"], "queued")

    def test_an_imported_day_is_refused(self):
        day = self.imported()
        before = snapshot()

        response = self.remove(day)

        self.assertEqual((response.status_code, response.json()), (409, {"message": response.json()["message"]}))
        self.assertIn("Delete the activity", response.json()["message"])
        self.assertEqual(snapshot(), before)

    def test_an_attached_file_whose_source_became_canonical_is_refused(self):
        _, attached = self.day_with_attached_file()
        ActivitySource.objects.update(canonical=False)
        ActivitySource.objects.filter(pk=attached.source_id).update(canonical=True)
        before = snapshot()

        self.assertEqual(self.remove(attached).status_code, 409)

        self.assertEqual(snapshot(), before)

    def test_another_users_file_is_not_found(self):
        upload = make_upload(self.other)

        self.assertEqual(self.remove(upload).status_code, 404)

        self.assertTrue(UploadedFile.objects.filter(pk=upload.pk).exists())

    def test_access(self):
        upload = make_upload(self.user)
        self.assertEqual(self.client.get(remove_url(upload.pk)).status_code, 405)

        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(remove_url(upload.pk)).status_code, 403)

        self.client.logout()
        response = self.remove(upload)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

        self.assertTrue(UploadedFile.objects.filter(pk=upload.pk).exists())

    def test_other_database_errors_are_not_reported_as_busy(self):
        with patch.object(bulk, "_remove_upload", side_effect=OperationalError("connection lost")):
            with self.assertRaises(OperationalError):
                bulk.remove_upload(self.user, 1)

    def test_off_it_is_not_found(self):
        upload = make_upload(self.user)

        with override_settings(BULK_IMPORT_ENABLED=False):
            self.assertEqual(self.remove(upload).status_code, 404)

        self.assertTrue(UploadedFile.objects.filter(pk=upload.pk).exists())

    def test_a_waiting_file_removed_while_it_is_parsed_creates_nothing(self):
        real = uploads.parse_activity_file
        for is_bulk in (True, False):
            upload = self.imported_later(is_bulk)

            def remove_then_parse(raw):
                self.assertEqual(self.remove(upload).status_code, 200)
                return real(raw)

            with patch.object(uploads, "parse_activity_file", side_effect=remove_then_parse) as parse:
                import_upload(upload.pk)

            parse.assert_called_once()
            self.assertEqual(snapshot(), ([], [], []))

    def imported_later(self, is_bulk):
        """A waiting row with a real file."""
        if is_bulk:
            self.send()
        else:
            uploads.store_upload(self.user, "day.gpx", make_gpx())
        return UploadedFile.objects.get(bulk=is_bulk)

    def test_a_deleted_day_comes_back_from_the_archive_after_a_restore(self):
        first = self.imported(strava_id="42")
        with patch("activities.tasks.recalculate_completeness_task"):
            self.client.delete(reverse("activity_api", args=[first.source.activity_id]))
        self.assertEqual(self.send(strava_id="42").json()["status"], "deleted")

        self.client.post(reverse("restore_deleted_activity", args=[IgnoredSource.objects.get().pk]))

        self.assertEqual(self.imported(strava_id="42").status, "done")
        self.assertEqual(Activity.objects.count(), 1)


@override_settings(CACHES=CACHES, BULK_IMPORT_ENABLED=True)
class RemoveLockedTests(RemoveMixin, Setup, TransactionTestCase):
    def send(self, data=None, name="day.gpx", **fields):
        # No captureOnCommitCallbacks here: the request commits, so the callbacks run by themselves
        file = upload_of(name, make_gpx() if data is None else data)
        return self.client.post(FILE, {"file": file, **fields})

    def assert_busy_while(self, sql, params, upload):
        other = connections.create_connection("default")
        self.addCleanup(other.close)
        other.set_autocommit(False)
        with other.cursor() as cursor:
            cursor.execute(sql, params)
        before = snapshot()
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                # A wait for the lock would fail the request. Not lock_timeout: its error reads as "busy" too
                cursor.execute("SET LOCAL statement_timeout = '2s'")
                response = self.remove(upload)
        finally:
            other.rollback()

        self.assertEqual(response.status_code, 409)
        self.assertIn("try again shortly", response.json()["message"])
        self.assertEqual(snapshot(), before)

    def test_a_row_an_import_holds_is_busy(self):
        upload = make_upload(self.user)

        self.assert_busy_while("SELECT id FROM activities_uploadedfile WHERE id = %s FOR UPDATE", [upload.pk], upload)

    def test_an_attached_file_is_busy_while_the_users_import_lock_is_held(self):
        _, attached = self.day_with_attached_file()

        self.assert_busy_while(
            "SELECT pg_advisory_xact_lock(%s, %s)", [USER_IMPORT_LOCK_NAMESPACE, self.user.pk], attached
        )

        self.assertEqual(self.remove(attached).status_code, 200)

    def test_an_attached_file_is_busy_while_its_source_row_is_locked(self):
        _, attached = self.day_with_attached_file()

        self.assert_busy_while(
            "SELECT id FROM activities_activitysource WHERE id = %s FOR UPDATE", [attached.source_id], attached
        )

    def test_remove_answers_once_the_row_is_free(self):
        upload = make_upload(self.user)

        self.assertEqual(bulk.remove_upload(self.user, upload.pk), bulk.REMOVED)
        self.assertIsNone(bulk.remove_upload(self.user, upload.pk))
