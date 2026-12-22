import gzip
from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.messages import get_messages
from django.core import mail
from django.core.cache import cache
from django.db import DatabaseError
from django.urls import reverse

from activities import reprocess
from activities.activity_parser import ActivityParser
from activities.ingest import files
from activities.ingest.uploads import import_upload
from activities.models import Activity, ActivitySource, Lap, UploadedFile
from activities.reprocess import reprocess_from_upload, reprocess_provider
from activities.sources import ensure_source
from activities.tasks import reprocess_uploaded_activity_task
from activities.tests.test_ingest_uploads import START, User, UploadTestCase, make_activity, make_fit, make_gpx
from activities.utils.seasons import local_date
from core.models import UserProfile


class ReprocessTestCase(UploadTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        UserProfile.objects.create(user=self.user, profile_confirmed=True)
        self.client.force_login(self.user)

    def make_file_activity(self, data=None, user=None):
        """An imported activity with its stored file; ``process_track`` is faked for the import only."""
        user = user or self.user
        upload = self.store(data, user=user).upload
        activity = make_activity(user)
        source = ensure_source(activity, "file", upload.sha256, canonical=True)
        UploadedFile.objects.filter(pk=upload.pk).update(source=source, status=UploadedFile.Status.DONE)
        return activity


class ProviderTests(ReprocessTestCase):
    def test_canonical_source_wins(self):
        activity = self.make_file_activity()
        activity.strava_id = 1
        activity.save()
        ensure_source(activity, "strava", "1")
        self.assertEqual(reprocess_provider(activity), "file")

    def test_without_a_canonical_source(self):
        self.assertEqual(reprocess_provider(make_activity(self.user, strava_id=2)), "strava")
        self.assertIsNone(reprocess_provider(make_activity(self.user)))


class ViewTests(ReprocessTestCase):
    def setUp(self):
        super().setUp()
        self.queue = self._patch("activities.views.sync.reprocess_uploaded_activity_task.delay")
        self.strava = self._patch("activities.views.sync.parse_strava_activity")
        self.hit = self._patch("activities.views.sync.hit")
        self.hit.return_value.allowed = True

    def _patch(self, target):
        patcher = patch(target)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def post(self, activity):
        response = self.client.post(reverse("reprocess_activity", args=[activity.id]))
        self.messages = [str(m) for m in get_messages(response.wsgi_request)]
        return response

    def dedup_key(self, activity):
        return f"zz-reprocess:{self.user.id}:{activity.id}"

    def test_file_source_queues_the_upload_task(self):
        activity = self.make_file_activity()
        self.post(activity)
        self.queue.assert_called_once_with(activity.id, force=True)
        self.strava.assert_not_called()
        self.hit.assert_called_once_with("strava_reprocess", self.user)
        self.assertIsNotNone(cache.get(self.dedup_key(activity)))

    def test_strava_source_and_legacy_activity_keep_the_strava_path(self):
        with_source = make_activity(self.user, strava_id=10)
        ensure_source(with_source, "strava", "10", canonical=True)
        legacy = make_activity(self.user, strava_id=11)
        for activity in (with_source, legacy):
            self.post(activity)
            self.strava.assert_called_with(
                user=self.user, activity_id=activity.strava_id, update=True, background=True, force=True
            )
        self.assertEqual(self.strava.call_count, 2)
        self.queue.assert_not_called()

    def test_nothing_to_reprocess_from(self):
        activity = make_activity(self.user)
        self.post(activity)
        self.assertEqual(self.messages, ["Activity 'Existing' cannot be reprocessed."])
        self.hit.assert_not_called()
        self.assertIsNone(cache.get(self.dedup_key(activity)))
        self.queue.assert_not_called()
        self.strava.assert_not_called()

    def test_other_users_activity_is_404(self):
        other = User.objects.create_user("b", "b@example.com")
        activity = self.make_file_activity(user=other)
        self.assertEqual(self.post_status(activity), 404)
        self.queue.assert_not_called()
        self.hit.assert_not_called()

    def post_status(self, activity):
        return self.client.post(reverse("reprocess_activity", args=[activity.id])).status_code

    def test_dedup_is_per_activity(self):
        first = self.make_file_activity()
        second = self.make_file_activity(make_gpx(start=START + timedelta(days=1)))
        self.post(first)
        self.post(first)
        self.assertIn("already queued", self.messages[-1])
        self.post(second)
        self.assertEqual(self.queue.call_count, 2)


class ReprocessFromUploadTests(ReprocessTestCase):
    def assert_unchanged(self, activity, process_track=None):
        before = Activity.objects.values().get(pk=activity.pk)
        reprocess_uploaded_activity_task(activity.pk, force=True)
        self.assertEqual(Activity.objects.values().get(pk=activity.pk), before)
        if process_track:
            process_track.assert_not_called()

    def patch_reprocess(self, **kwargs):
        patcher = patch.object(reprocess, "process_track", **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def set_data(self, activity, data):
        UploadedFile.objects.filter(source__activity=activity).update(data=data)

    def test_processes_a_stored_fit_file(self):
        activity = self.make_file_activity(data=make_fit())
        process_track = self.patch_reprocess()
        reprocess_from_upload(activity.pk)

        self.assertEqual(len(process_track.call_args.args[1]), 3)

    def test_processes_the_stored_track(self):
        activity = self.make_file_activity()
        process_track = self.patch_reprocess()
        reprocess_from_upload(activity.pk, force=True)

        (user, track), kwargs = process_track.call_args
        self.assertEqual((user, len(track)), (self.user, 101))
        self.assertEqual(kwargs, {"activity": activity, "force": True, "notify": False, "notify_admin": True})

    def test_parse_error(self):
        activity = self.make_file_activity(b"<gpx>broken")
        process_track = self.patch_reprocess()
        with self.assertLogs("activities.tasks", "ERROR") as logs:
            self.assert_unchanged(activity, process_track)
        self.assertEqual(logs.output, [f"ERROR:activities.tasks:Reprocess of activity {activity.pk} failed"])

    def test_database_error_rolls_everything_back(self):
        activity = self.make_file_activity()

        def fail(user, track, activity, **kwargs):
            activity.version += 1
            activity.save()
            raise DatabaseError("boom")

        self.patch_reprocess(side_effect=fail)
        with self.assertLogs("activities.tasks", "ERROR"):
            self.assert_unchanged(activity)

    def test_sha_mismatch(self):
        activity = self.make_file_activity()
        self.set_data(activity, gzip.compress(make_gpx(name="Changed")))
        process_track = self.patch_reprocess()
        with self.assertLogs("activities.reprocess", "WARNING"):
            self.assert_unchanged(activity, process_track)

    def test_blob_over_the_cap_is_not_expanded(self):
        activity = self.make_file_activity()
        self.set_data(activity, gzip.compress(b"0" * 5000))
        process_track = self.patch_reprocess()
        with patch.object(files, "MAX_FILE_BYTES", 1000), patch.object(reprocess.hashlib, "sha256") as sha256:
            with self.assertLogs("activities.reprocess", "WARNING"):
                self.assert_unchanged(activity, process_track)
        sha256.assert_not_called()

    def test_invalid_gzip(self):
        activity = self.make_file_activity()
        self.set_data(activity, b"not gzip")
        process_track = self.patch_reprocess()
        with self.assertLogs("activities.tasks", "ERROR"):
            self.assert_unchanged(activity, process_track)

    def test_empty_data(self):
        activity = self.make_file_activity()
        self.set_data(activity, b"")
        process_track = self.patch_reprocess()
        with self.assertLogs("activities.reprocess", "WARNING"):
            self.assert_unchanged(activity, process_track)

    def test_upload_of_another_user(self):
        activity = self.make_file_activity()
        other = User.objects.create_user("b", "b@example.com")
        UploadedFile.objects.filter(source__activity=activity).update(user=other)
        process_track = self.patch_reprocess()
        with self.assertLogs("activities.reprocess", "WARNING"):
            self.assert_unchanged(activity, process_track)

    def test_canonical_source_that_is_not_a_file(self):
        activity = make_activity(self.user, strava_id=5)
        ensure_source(activity, "strava", "5", canonical=True)
        process_track = self.patch_reprocess()
        with self.assertLogs("activities.reprocess", "WARNING"):
            self.assert_unchanged(activity, process_track)

    def test_missing_activity_is_logged(self):
        with self.assertLogs("activities.reprocess", "WARNING"):
            reprocess_uploaded_activity_task(999999)

    def test_task_stores_no_result(self):
        self.assertTrue(reprocess_uploaded_activity_task.ignore_result)


class EndToEndTests(ReprocessTestCase):
    def setUp(self):
        super().setUp()
        for attribute, target in (
            ("summary_email", "activities.tasks.send_activity_summary_email_task.delay"),
            ("write_back", "activities.tasks.update_strava_description_task.delay"),
            ("refresh_badges", "activities.tasks.refresh_badges_task.delay"),
        ):
            patcher = patch(target)
            setattr(self, attribute, patcher.start())
            self.addCleanup(patcher.stop)

    def test_reprocess_keeps_the_activity_timezone(self):
        upload = self.store(make_gpx(start=START.replace(hour=20))).upload
        import_upload(upload.pk)
        activity = Activity.objects.get()
        Activity.objects.filter(pk=activity.pk).update(timezone="Asia/Tokyo")
        make_activity(self.user, start=START + timedelta(days=30), timezone="Europe/Zurich")

        reprocess_from_upload(activity.pk, force=True)

        reprocessed = Activity.objects.get(pk=activity.pk)
        self.assertEqual(reprocessed.version, activity.version + 1)
        self.assertEqual(reprocessed.timezone, "Asia/Tokyo")
        self.assertEqual(local_date(reprocessed), date(2026, 1, 11))

    def test_reprocess_keeps_the_activity_and_sends_no_email(self):
        upload = self.store().upload
        import_upload(upload.pk)
        activity = Activity.objects.get()
        Activity.objects.filter(pk=activity.pk).update(manually_modified=True, name="Mine")
        lap_ids = set(Lap.objects.values_list("pk", flat=True))
        with patch("activities.views.sync.reprocess_uploaded_activity_task.delay") as delay:
            self.client.post(reverse("reprocess_activity", args=[activity.pk]))
        with self.captureOnCommitCallbacks(execute=True):
            reprocess_uploaded_activity_task(*delay.call_args.args, **delay.call_args.kwargs)

        reprocessed = Activity.objects.get()
        self.assertEqual((reprocessed.pk, reprocessed.name), (activity.pk, "Mine"))
        self.assertEqual(reprocessed.version, activity.version + 1)
        self.assertTrue(lap_ids)
        self.assertFalse(lap_ids & set(Lap.objects.values_list("pk", flat=True)))
        self.assertEqual(ActivitySource.objects.get().uploaded_file, upload)
        self.summary_email.assert_not_called()
        self.write_back.assert_not_called()
        self.assertEqual(mail.outbox, [])

    def test_failed_reprocess_keeps_the_manual_corrections(self):
        import_upload(self.store().upload.pk)
        Activity.objects.update(manually_modified=True, strava_description_updated=True)
        activity = Activity.objects.values().get()
        lap_ids = set(Lap.objects.values_list("pk", flat=True))

        # Fails after the laps were replaced
        with (
            patch.object(ActivityParser, "_finalize_activity_processing", side_effect=RuntimeError("boom")) as finalize,
            self.assertLogs("activities.tasks", "ERROR"),
        ):
            reprocess_uploaded_activity_task(activity["id"], force=True)

        finalize.assert_called_once()
        self.assertEqual(Activity.objects.values().get(), activity)
        self.assertEqual(set(Lap.objects.values_list("pk", flat=True)), lap_ids)
