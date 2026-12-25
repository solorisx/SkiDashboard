import gzip
import time
from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.messages import get_messages
from django.core import mail
from django.core.cache import cache
from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase
from django.urls import reverse

from activities import badges, reprocess, ride_edits, tasks
from activities.activity_parser import ActivityParser
from activities.ingest import files
from activities.ingest.uploads import import_upload, store_upload
from activities.delete_day import delete_day
from activities.models import Activity, ActivityBadge, ActivitySource, Lap, UploadedFile
from activities.reprocess import reprocess_from_upload, reprocess_provider
from activities.sources import ensure_source, lock_user_imports
from activities.tasks import reprocess_uploaded_activity_task
from activities.tests.test_ingest_uploads import (
    START,
    User,
    UploadTestCase,
    make_activity,
    make_fit,
    make_gpx,
    run_as_worker,
)
from activities.utils import completeness_cache
from activities.utils.seasons import local_date
from core import account_deletion
from core.models import UserProfile
from core.tests_account_deletion import IMPORT_LOCK, WAIT, Worker, after
from osm.models import SkiArea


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


class TwoConnectionsTests(TransactionTestCase):
    """File days reprocessed while something else writes the user's days, each on its own database connection.

    The ski area has no lifts, so which day first reached a completeness threshold is made up (``self.crossed``).
    """

    def setUp(self):
        for target in (
            "activities.tasks.import_uploaded_file_task.delay",
            "activities.tasks.send_activity_summary_email_task.delay",
            "activities.tasks.update_strava_description_task.delay",
            "activities.tasks.refresh_badges_task.delay",
            "activities.tasks.reassign_badges_task.delay",
            "activities.tasks.recalculate_completeness_task.delay",
            "cost.tasks.recompute_activity_costs.delay",
        ):
            self.patch(target)
        # A day without a ticket price asks an outside service for the area's country
        self.patch("osm.models.get_country_code", return_value=None)
        cache.clear()
        self.area = SkiArea.objects.create(osm_id=1, name="Test Area")
        self.user, self.first = self.make_day("a", START)
        self.second = self.make_day("a", START + timedelta(days=1))[1]
        self.crossed = {}  # user id -> the day that gets the completeness badge
        self.patch("activities.badges._mapped_lift_ids", return_value={1})
        self.patch("activities.badges._completeness_crossings", side_effect=self.crossings)

    def patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def crossings(self, activity, mapped_ids):
        day = self.crossed.get(activity.user_id, activity)
        return {"COMPLETENESS_25": (day.pk, day.start_time)}

    def make_day(self, username, start):
        user = User.objects.filter(username=username).first()
        if user is None:
            user = User.objects.create_user(username, f"{username}@example.com")
            UserProfile.objects.create(user=user)
            completeness_cache.bump(user.pk)
        data = make_gpx(start=start)
        upload = store_upload(user, "day.gpx", data).upload
        activity = make_activity(user, start=start, ski_area=self.area)
        source = ensure_source(activity, "file", upload.sha256, canonical=True)
        UploadedFile.objects.filter(pk=upload.pk).update(source=source, status=UploadedFile.Status.DONE)
        return user, activity

    def worker(self, work, pause=None):
        """A ``Worker`` that has ended before the database is flushed, also when the test fails."""
        worker = Worker(work, pause)
        # Cleanups run last in, first out: the patches are still in place while the thread finishes
        self.addCleanup(self.end, worker)
        return worker

    def end(self, worker):
        worker.release.set()
        if worker.thread.ident is not None:
            worker.thread.join(40)
            self.assertFalse(worker.thread.is_alive(), "a thread hangs")

    def reprocessing(self, activity, pause=None):
        return self.worker(lambda: reprocess_from_upload(activity.pk), pause)

    def cache_version_written(self):
        """Matches the write that holds the row of the user's cache version until the commit."""
        key = cache.make_key(completeness_cache._version_key(self.user.pk))

        def match(sql, params):
            return sql.startswith(("UPDATE", "INSERT")) and "django_cache_table" in sql and key in params

        return match

    def queued_while(self, first, activity, **kwargs):
        """Runs the task for ``activity`` while ``first`` is paused; returns what it queued again."""
        first.thread.start()
        try:
            self.assertTrue(first.paused.wait(WAIT), f"never reached the pause: {first.error!r}")
            started = time.monotonic()
            again = run_as_worker(reprocess_uploaded_activity_task, activity.pk, **kwargs)
            took = time.monotonic() - started
        finally:
            first.release.set()
        self.end(first)
        self.assertIsNone(first.error)
        self.assertIsNotNone(again, "not queued again")
        self.assertLess(took, 1)
        args, queued_kwargs, countdown = again
        self.assertEqual((args, queued_kwargs), ((activity.pk,), kwargs))
        self.assertTrue(20 <= countdown <= 40, countdown)
        return again

    def versions(self):
        return dict(Activity.objects.values_list("pk", "version"))

    def assert_badge(self, activity):
        held = ActivityBadge.objects.filter(activity__user=activity.user, badge__natural_key="COMPLETENESS_25")
        self.assertEqual(list(held.values_list("activity_id", flat=True)), [activity.pk])

    def test_two_file_days_of_one_user(self):
        self.crossed[self.user.pk] = self.second
        before = self.versions()
        first = self.reprocessing(self.first, self.cache_version_written())

        args, kwargs, _ = self.queued_while(first, self.second, force=False, notify_admin=False)
        self.assertEqual(self.versions()[self.second.pk], before[self.second.pk])
        self.assertIsNone(run_as_worker(reprocess_uploaded_activity_task, *args, **kwargs))

        self.assertEqual(self.versions(), {pk: version + 1 for pk, version in before.items()})
        self.assert_badge(self.second)
        self.assertIsNone(reprocess_uploaded_activity_task.max_retries)

    def test_a_strava_day_and_a_file_day_of_one_user(self):
        Activity.objects.filter(pk=self.first.pk).update(strava_id=7)
        self.crossed[self.user.pk] = self.second
        self.patch("activities.tasks._needs_campaign_reprocess", return_value=True)
        self.patch("activities.tasks.load_activity")
        self.patch("activities.tasks.load_activity_streams")
        self.patch("activities.tasks.is_imported_type", return_value=True)

        def reparse(parser, user, strava_id, **kwargs):
            day = Activity.objects.select_for_update().get(strava_id=strava_id)
            day.version += 1
            day.save()
            badges.assign_badges(day)

        self.patch("activities.activity_parser.ActivityParser.sync_strava_activity", autospec=True, side_effect=reparse)
        before = self.versions()
        strava = self.worker(lambda: tasks._reprocess_from_strava(self.first.pk), self.cache_version_written())

        self.queued_while(strava, self.second)
        self.assertIsNone(run_as_worker(reprocess_uploaded_activity_task, self.second.pk))

        self.assertEqual(self.versions(), {pk: version + 1 for pk, version in before.items()})
        self.assert_badge(self.second)

    def test_two_users_do_not_wait_for_each_other(self):
        other = self.make_day("b", START + timedelta(days=2))[1]
        # Every badge both get exists already, so neither creates one
        reprocess_from_upload(self.first.pk)
        reprocess_from_upload(other.pk)
        first = self.reprocessing(self.first, after('INSERT INTO "activities_activitybadge"'))
        ActivityBadge.objects.filter(activity__in=[self.first, other]).delete()
        second = self.reprocessing(other)

        first.thread.start()
        try:
            self.assertTrue(first.paused.wait(WAIT), f"never reached the pause: {first.error!r}")
            second.thread.start()
            second.thread.join(WAIT - 5)
            ended = not second.thread.is_alive()
        finally:
            first.release.set()
        for worker in (first, second):
            self.end(worker)

        self.assertEqual([first.error, second.error], [None, None])
        self.assertTrue(ended, "the other user waited")

    def test_the_users_lock_is_asked_for_before_the_day(self):
        def writer():
            with transaction.atomic():
                lock_user_imports(self.user.pk)
                list(Activity.objects.select_for_update().filter(pk=self.first.pk))

        writing = self.worker(writer, after('"activities_activity"', "FOR UPDATE"))
        self.queued_while(writing, self.first, force=True)

    def assert_ends_quietly(self, deletion):
        """``deletion`` holds the user's import lock when the reprocess starts."""
        first = self.worker(deletion, IMPORT_LOCK)
        self.queued_while(first, self.first)

        with self.assertLogs("activities", "WARNING") as logs:
            self.assertIsNone(run_as_worker(reprocess_uploaded_activity_task, self.first.pk))

        self.assertEqual(logs.output, [f"WARNING:activities.reprocess:Reprocess: activity {self.first.pk} not found"])
        self.assertFalse(Activity.objects.filter(pk=self.first.pk).exists())
        return first

    def test_the_day_is_deleted_while_a_reprocess_waits(self):
        deleted = self.assert_ends_quietly(lambda: delete_day(self.user, self.first.pk))
        self.assertIs(deleted.result, True)

    def test_the_account_is_deleted_while_a_reprocess_waits(self):
        self.assert_ends_quietly(lambda: account_deletion.delete_account(self.user.pk))
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())

    def test_a_correction_during_a_reprocess_is_busy_and_saved_afterwards(self):
        def correct():
            with ride_edits._correction(self.user, self.second.pk, None):
                pass

        worker = self.reprocessing(self.first, self.cache_version_written())
        worker.thread.start()
        try:
            self.assertTrue(worker.paused.wait(WAIT), f"never reached the pause: {worker.error!r}")
            with patch.object(ride_edits, "LOCK_TIMEOUT", "300ms"), self.assertRaises(ride_edits.Busy):
                correct()
        finally:
            worker.release.set()
        self.end(worker)

        self.assertIsNone(worker.error)
        correct()
        self.assertTrue(Activity.objects.get(pk=self.second.pk).manually_modified)
        self.assertFalse(connection.in_atomic_block)
