"""Single files whose import task got lost are queued again by the scheduled tick."""

import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, TransactionTestCase
from kombu.exceptions import OperationalError

from activities.activity_parser import ProfileManager
from activities.ingest import uploads
from activities.ingest.uploads import MSG_STALE, store_upload
from activities.models import Activity, IgnoredSource, UploadedFile
from activities.tasks import import_uploaded_file_task, scheduled_strava_sync
from core.tests_account_deletion import Worker, after

from .test_ingest_uploads import imports_locked, make_activity, make_gpx, run_as_worker
from .test_process_track import admin_email_on

NOON = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)


class LostFiles:
    """A clock, a broker that can be away, and files whose first task is lost."""

    def setUp(self):
        cache.clear()
        self.now = NOON
        clock = patch("django.utils.timezone.now", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.sent, self.broker_down = [], False
        self.patched("activities.tasks.import_uploaded_file_task.delay", side_effect=self.publish)
        self.patched("activities.tasks.run_scheduled_strava_sync")
        self.patched("activities.tasks.history_import.kick")
        self.patched("activities.tasks.reprocess_campaign.kick")
        self.bulk_kick = self.patched("activities.tasks.bulk.kick")
        self.user = User.objects.create_user("a", "a@example.com")

    def patched(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def publish(self, upload_id):
        if self.broker_down:
            raise OperationalError("away")
        self.sent.append(upload_id)

    def lost(self, name="Run", **fields):
        """A file of which no task is left, sent now."""
        data = make_gpx(name=name)
        with patch.object(uploads, "_queue_import"):
            upload = store_upload(self.user, "day.gpx", data).upload
        if fields:
            UploadedFile.objects.filter(pk=upload.pk).update(**fields)
        return upload

    def tick(self, minutes=0):
        self.now += minutes * MINUTE
        with self.commits():
            scheduled_strava_sync()

    def state(self, upload):
        upload.refresh_from_db()
        return upload.status, upload.error, bytes(upload.data) != b""


class RequeueTests(LostFiles, TestCase):
    def commits(self):
        return self.captureOnCommitCallbacks(execute=True)

    def test_a_failed_publish_is_made_up_for_and_the_file_becomes_a_day(self):
        self.broker_down = True
        with self.assertLogs("django.test", "ERROR"), self.captureOnCommitCallbacks(execute=True):
            upload = store_upload(self.user, "day.gpx", make_gpx()).upload
        self.broker_down = False

        self.tick(5)
        self.assertEqual(self.sent, [])
        self.tick(6)
        self.assertEqual(self.sent, [upload.pk])
        with self.commits():
            import_uploaded_file_task(self.sent[0])

        self.assertEqual(self.state(upload)[0], "done")
        self.assertEqual(Activity.objects.filter(user=self.user).count(), 1)

    def test_young_bulk_and_finished_files_are_left_alone(self):
        self.lost("bulk", bulk=True)
        for status in ("done", "attached", "failed"):
            self.lost(status, status=status)
        self.tick(11)
        self.assertEqual(self.sent, [])

        young = self.lost("young")
        self.tick(9)
        self.assertEqual(self.sent, [])
        self.tick(2)
        self.assertEqual(self.sent, [young.pk])

    def test_twice_in_two_hours_of_ticks_then_failed_and_it_can_be_sent_again(self):
        upload = self.lost()
        with self.assertLogs("activities.ingest.uploads", "INFO") as logs:
            for _ in range(24):
                self.tick(5)

        self.assertEqual(self.sent, [upload.pk, upload.pk])
        self.assertEqual(self.state(upload), ("failed", MSG_STALE, False))
        self.assertEqual(
            logs.output,
            [
                "INFO:activities.ingest.uploads:Uploads queued again: 1",
                "INFO:activities.ingest.uploads:Uploads queued again: 1",
                f"WARNING:activities.ingest.uploads:Upload {upload.pk} given up after being queued again 2 times",
            ],
        )
        self.assertEqual(cache.get(uploads.REQUEUE_KEY), {})
        with self.commits():
            self.assertEqual(store_upload(self.user, "day.gpx", make_gpx()).status, "queued")

    def test_the_two_tries_are_30_minutes_apart(self):
        self.lost()
        self.tick(11)
        self.tick(29)
        self.assertEqual(len(self.sent), 1)
        self.tick(1)
        self.assertEqual(len(self.sent), 2)

    def test_five_a_tick_the_oldest_first(self):
        lost = []
        for n in range(7):
            lost.append(self.lost(str(n)).pk)
            self.now += MINUTE

        self.tick(10)
        self.assertEqual(self.sent, lost[:5])
        self.tick(5)
        self.assertEqual(self.sent, lost)

    def test_a_broker_that_is_away_counts_nothing_and_stops_nothing_else(self):
        first, second = self.lost("1"), self.lost("2")
        self.broker_down = True
        with self.assertLogs("activities.ingest.uploads", "WARNING") as logs:
            self.tick(11)

        self.assertEqual(
            logs.output,
            [f"WARNING:activities.ingest.uploads:Upload {first.pk} could not be queued again: OperationalError"],
        )
        self.assertFalse(cache.get(uploads.REQUEUE_KEY))
        self.assertIsNone(cache.get(uploads.REQUEUE_LOCK_KEY))
        self.bulk_kick.assert_called_once_with()

        self.broker_down = False
        self.tick(5)
        self.assertEqual(self.sent, [first.pk, second.pk])

    def test_the_tick_goes_on_if_the_pass_breaks(self):
        with patch("activities.tasks.requeue_lost", side_effect=ValueError("broken")):
            with patch("activities.tasks.run_scheduled_strava_sync") as sync, self.assertLogs("activities.tasks"):
                scheduled_strava_sync()
        sync.assert_called_once_with(False)

    def test_a_day_deleted_after_sending_is_not_imported(self):
        upload = self.lost()
        IgnoredSource.objects.create(
            user=self.user, provider="strava", external_id="7", ignored_on=upload.created_on + MINUTE
        )
        other = User.objects.create_user("b", "b@example.com")
        with patch.object(uploads, "_queue_import"):
            theirs = store_upload(other, "day.gpx", make_gpx()).upload

        self.tick(11)

        self.assertEqual(self.sent, [theirs.pk])
        self.assertEqual(self.state(upload), ("failed", MSG_STALE, False))

    def test_a_deleted_day_from_a_file_gives_up_no_other_file(self):
        upload = self.lost()
        IgnoredSource.objects.create(
            user=self.user, provider="file", external_id="ab" * 32, ignored_on=upload.created_on + MINUTE
        )

        self.tick(11)

        self.assertEqual(self.sent, [upload.pk])
        self.assertEqual(self.state(upload), ("pending", "", True))

    def test_a_day_deleted_before_sending_changes_nothing(self):
        IgnoredSource.objects.create(user=self.user, provider="strava", external_id="7", ignored_on=NOON - MINUTE)
        upload = self.lost()
        self.tick(11)
        self.assertEqual(self.sent, [upload.pk])

    def mails_of_an_import_after(self, days):
        """The summary tasks queued and the admin mails sent for a file imported ``days`` after it was sent."""
        upload = self.lost()
        self.tick(days * 24 * 60 + 11)
        with patch("activities.tasks.send_activity_summary_email_task.delay") as summary:
            with patch.object(ProfileManager, "notify_admin") as admin, admin_email_on(), self.commits():
                import_uploaded_file_task(self.sent[0])
        self.assertEqual(self.state(upload)[0], "done")
        return summary.call_count, admin.call_count

    def test_a_file_that_waited_three_weeks_is_imported_without_mail(self):
        self.assertEqual(self.mails_of_an_import_after(days=21), (0, 0))

    def test_a_file_of_today_still_gets_its_mails(self):
        self.assertEqual(self.mails_of_an_import_after(days=0), (1, 1))

    def test_an_old_file_of_an_existing_day_is_attached_to_it(self):
        day = make_activity(self.user)
        upload = self.lost()
        self.tick(21 * 24 * 60)
        with self.commits():
            import_uploaded_file_task(self.sent[0])

        self.assertEqual(self.state(upload)[0], "attached")
        self.assertEqual(list(Activity.objects.filter(user=self.user)), [day])


class WaitingTests(LostFiles, TestCase):
    """A file that waits for its turn is not a lost one."""

    def commits(self):
        return self.captureOnCommitCallbacks(execute=True)

    def test_it_keeps_its_data_for_hours_however_often_it_is_looked_at(self):
        upload = self.lost()
        with imports_locked(self.user.pk):
            for minute in range(0, 185, 5):
                self.assertIsNotNone(run_as_worker(import_uploaded_file_task, upload.pk))
                self.tick(5)
                if minute == 60:
                    # A deletion since the file was sent gives up a lost file at once
                    IgnoredSource.objects.create(user=self.user, provider="strava", external_id="1")
                if minute == 150:
                    self.lost(name="Other")  # a new upload gives up the old ones
                self.assertEqual(self.state(upload), ("pending", "", True))

        self.assertNotIn(upload.pk, self.sent)
        self.assertNotIn(upload.pk, cache.get(uploads.REQUEUE_KEY) or {})
        with self.commits():
            self.assertIsNone(run_as_worker(import_uploaded_file_task, upload.pk))
        self.assertEqual(self.state(upload)[0], "done")

    def test_one_that_is_lost_after_waiting_is_queued_again_and_given_up(self):
        upload = self.lost()
        with imports_locked(self.user.pk), patch.object(uploads.cache, "set", wraps=cache.set) as stored:
            run_as_worker(import_uploaded_file_task, upload.pk)
        stored.assert_called_once_with(uploads.WAITING_KEY % upload.pk, True, 7200)
        cache.delete(uploads.WAITING_KEY % upload.pk)  # ran out: no task renewed it

        self.tick(11)
        self.tick(31)
        self.assertEqual(self.sent, [upload.pk] * 2)
        self.tick(31)

        self.assertEqual(self.state(upload), ("failed", MSG_STALE, False))


class AtOnceTests(LostFiles, TransactionTestCase):
    def commits(self):
        return patch("activities.tasks.run_scheduled_strava_sync")  # autocommit: nothing to capture

    def test_two_passes_send_one_message(self):
        upload = self.lost()
        self.now += 11 * MINUTE
        publishing, go_on = threading.Event(), threading.Event()

        def slow(upload_id):
            publishing.set()
            go_on.wait(15)
            self.sent.append(upload_id)

        def pass_():
            try:
                uploads.requeue_lost()
            finally:
                connection.close()

        with patch.object(uploads, "_queue_import", side_effect=slow):
            first = threading.Thread(target=pass_)
            first.start()
            self.assertTrue(publishing.wait(15))
            second = threading.Thread(target=pass_)
            second.start()
            second.join(15)
            self.assertFalse(second.is_alive())
            go_on.set()
            first.join(15)

        self.assertEqual(self.sent, [upload.pk])

    def test_two_tasks_for_one_file_make_one_day(self):
        upload = self.lost()
        first = Worker(lambda: uploads.import_upload(upload.pk), after('"activities_uploadedfile"', "FOR UPDATE"))
        second = Worker(lambda: uploads.import_upload(upload.pk))

        first.thread.start()
        try:
            self.assertTrue(first.paused.wait(15), f"never reached the pause: {first.error!r}")
            second.thread.start()
            second.thread.join(2)
        finally:
            first.release.set()
        for worker in (first, second):
            worker.thread.join(40)
            self.assertFalse(worker.thread.is_alive(), "a thread hangs")

        self.assertEqual([first.error, second.error], [None, None])
        self.assertEqual(Activity.objects.filter(user=self.user).count(), 1)
        self.assertEqual(self.state(upload)[0], "done")
