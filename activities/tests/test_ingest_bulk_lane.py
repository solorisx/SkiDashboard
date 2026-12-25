"""Bulk files are imported one at a time across all users (ADR-0013)."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings

from activities.ingest import bulk, uploads
from activities.ingest.uploads import BulkDetails, store_upload
from activities.models import Activity, UploadedFile
from activities.tasks import import_bulk_file_task, scheduled_strava_sync

from .test_ingest_uploads import (
    START,
    UploadTestCase,
    database_error,
    fake_process_track,
    imports_locked,
    make_gpx,
)
from .test_strava_attach import CACHES

User = get_user_model()


class Killed(BaseException):
    """A worker that dies mid-import: nothing in the process gets to handle it."""


@override_settings(CACHES=CACHES, BULK_IMPORT_ENABLED=True)
class BulkLaneTestCase(UploadTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.queue = []  # the bulk messages the broker holds
        patcher = patch.object(
            import_bulk_file_task, "delay", side_effect=lambda *args, **kwargs: self.queue.append((args, kwargs))
        )
        self.bulk_delay = patcher.start()
        self.addCleanup(patcher.stop)
        self.patch_process_track(side_effect=lambda user, track, **quiet: fake_process_track(user, track))
        self.imported = []
        self.fail_with = {}  # upload pk -> exception raised instead of importing
        real = bulk.import_upload

        def import_upload(pk):
            self.imported.append(pk)
            if pk in self.fail_with:
                raise self.fail_with[pk]
            real(pk)

        patcher = patch.object(bulk, "import_upload", side_effect=import_upload)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.days = 0

    def add(self, user=None, **kwargs):
        """A stored bulk file of its own day, without starting the chain."""
        self.days += 1
        data = make_gpx(start=START + timedelta(days=self.days), minutes=2)
        return store_upload(user or self.user, f"{self.days}.gpx", data, bulk=BulkDetails(), **kwargs).upload

    def run_one(self):
        (token,), kwargs = self.queue.pop(0)
        bulk.step(token, **kwargs)

    def run_all(self):
        while self.queue:
            self.assertEqual(len(self.queue), 1)
            self.run_one()

    def statuses(self):
        return list(UploadedFile.objects.order_by("pk").values_list("status", flat=True))


class BusyUserTests(BulkLaneTestCase):
    def setUp(self):
        super().setUp()
        self.countdowns = []

        def later(args, kwargs, countdown):
            self.countdowns.append(countdown)
            self.queue.append((args, kwargs))

        patcher = patch.object(import_bulk_file_task, "apply_async", side_effect=later)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_busy_persons_file_costs_no_try_and_the_next_persons_is_next(self):
        other = User.objects.create_user("b", "b@example.com")
        a, b1, b2 = self.add(), self.add(other), self.add(other)
        with imports_locked(self.user.pk):
            bulk.kick()
            for _ in range(2 * bulk.MAX_TRIES + 1):
                self.run_one()
                self.assertIsNone(cache.get(bulk.ATTEMPT_KEY))

            self.assertEqual(self.imported, [a.pk, b1.pk, a.pk, b2.pk, a.pk])
            self.assertEqual(self.countdowns, [15, 15, 15])
            a.refresh_from_db()
            self.assertEqual((a.status, a.error), ("pending", ""))
            self.assertTrue(bytes(a.data))

        self.run_all()
        self.assertEqual(self.statuses(), ["done"] * 3)
        self.assertEqual(self.countdowns, [15, 15, 15])


    def test_a_busy_turn_does_not_forget_that_a_file_did_not_finish(self):
        a = self.add()

        def turn():
            cache.delete(bulk.LEASE_KEY)  # ran out after the crash
            self.queue.clear()
            bulk.kick()
            self.run_one()

        self.fail_with[a.pk] = Killed()
        with self.assertRaises(Killed):
            turn()
        del self.fail_with[a.pk]
        with imports_locked(self.user.pk):
            turn()
        self.fail_with[a.pk] = Killed()
        with self.assertRaises(Killed):
            turn()
        turn()

        a.refresh_from_db()
        self.assertEqual((a.status, a.error), ("failed", uploads.MSG_STALE))
        self.assertEqual(self.imported, [a.pk] * 3)
        self.assertIsNone(cache.get(bulk.ATTEMPT_KEY))


class BulkChainTests(BulkLaneTestCase):
    def test_stored_bulk_files_start_one_chain(self):
        with self.captureOnCommitCallbacks(execute=True):
            for _ in range(3):
                self.add()

        self.assertEqual(len(self.queue), 1)
        self.delay.assert_not_called()

    def test_one_message_at_a_time_for_300_files(self):
        UploadedFile.objects.bulk_create(
            UploadedFile(
                user=self.user, sha256=f"{i:064}", original_name="a.gpx", data=b"x", size_bytes=1,
                compressed_bytes=1, bulk=True,
            )
            for i in range(300)
        )  # fmt: skip
        most_keys = []

        def finish(pk):
            most_keys.append(len([key for key in cache._cache if "bulk" in key]))
            UploadedFile.objects.filter(pk=pk).update(status="done")

        with patch.object(bulk, "import_upload", side_effect=finish) as fake:
            bulk.kick()
            bulk.kick()  # a beat tick while the chain is alive
            steps = 0
            while self.queue:
                self.assertEqual(len(self.queue), 1)
                self.run_one()
                steps += 1

        self.assertEqual((steps, fake.call_count, max(most_keys)), (300, 300, 2))
        self.assertIsNone(cache.get(bulk.LEASE_KEY))

    def test_users_take_turns_in_the_order_of_storing(self):
        other = User.objects.create_user("b", "b@example.com")
        a1, a2, a3 = self.add(), self.add(), self.add()
        b1, b2 = self.add(other), self.add(other)

        bulk.kick()
        self.run_all()

        self.assertEqual(self.imported, [a1.pk, b1.pk, a2.pk, b2.pk, a3.pk])
        self.assertEqual(self.statuses(), ["done"] * 5)

    def test_single_uploads_are_queued_at_once(self):
        self.add()
        bulk.kick()

        upload = self.store().upload

        self.delay.assert_called_once_with(upload.pk)
        self.assertEqual(len(self.queue), 1)

    def test_a_failed_file_does_not_stop_the_run(self):
        bad = self.add()
        UploadedFile.objects.filter(pk=bad.pk).update(data=b"not gzip")
        self.add()

        bulk.kick()
        with self.assertLogs("activities.ingest.uploads", "ERROR"):
            self.run_all()

        self.assertEqual(self.statuses(), ["failed", "done"])

    def test_a_row_deleted_while_waiting_is_passed_over(self):
        first, second, third = self.add(), self.add(), self.add()
        bulk.kick()
        self.run_one()

        second.delete()
        self.run_all()

        self.assertEqual(self.imported, [first.pk, third.pk])

    def test_an_outdated_step_does_nothing(self):
        self.add()
        bulk.kick()
        lease = cache.get(bulk.LEASE_KEY)

        bulk.step("another-token")

        self.assertEqual((self.imported, len(self.queue), cache.get(bulk.LEASE_KEY)), ([], 1, lease))

    def test_a_file_stored_while_the_last_step_ends_is_not_left_behind(self):
        self.add()
        bulk.kick()
        real = bulk._release
        late = []

        def store_then_release(token):
            if not late:
                late.append(self.add())
            real(token)

        with patch.object(bulk, "_release", side_effect=store_then_release):
            self.run_all()

        self.assertEqual(self.statuses(), ["done", "done"])

    def test_log_lines_have_ids_and_counts_only(self):
        self.add()
        bulk.kick()

        with self.assertLogs("activities.ingest.bulk", "INFO") as logs:
            self.run_all()

        self.assertEqual(
            logs.output, [f"INFO:activities.ingest.bulk:Bulk import: step done for user {self.user.pk}, 0 waiting"]
        )


class BulkRecoveryTests(BulkLaneTestCase):
    def kill(self, upload):
        self.fail_with[upload.pk] = Killed()
        with self.assertRaises(Killed):
            self.run_one()

    def tick(self):
        """The beat tick after the lease has run out."""
        cache.delete(bulk.LEASE_KEY)
        scheduled_strava_sync()

    def test_the_tick_restarts_a_lost_chain(self):
        self.add()
        bulk.kick()
        self.queue.clear()  # the message is lost

        scheduled_strava_sync()
        self.assertEqual(self.queue, [])  # the lease is still held
        self.tick()
        self.run_all()

        self.assertEqual(self.statuses(), ["done"])

    def test_the_lease_outlives_a_step_and_allows_a_restart_within_20_minutes(self):
        from django.conf import settings

        from activities.tasks import UPLOAD_TIME_LIMIT

        self.assertGreater(bulk.LEASE_SECONDS, UPLOAD_TIME_LIMIT)
        self.assertLessEqual(bulk.LEASE_SECONDS + settings.STRAVA_SYNC_TICK_SECONDS, 20 * 60)

    def test_a_killed_worker_leaves_one_activity(self):
        upload = self.add()
        bulk.kick()
        self.kill(upload)
        self.fail_with.clear()

        self.tick()
        self.run_all()

        self.assertEqual((self.statuses(), Activity.objects.count()), (["done"], 1))
        self.assertIsNone(cache.get(bulk.ATTEMPT_KEY))

    def test_a_file_that_kills_the_worker_twice_is_marked_failed(self):
        bad, good = self.add(), self.add()
        bulk.kick()
        self.kill(bad)
        self.tick()
        self.kill(bad)
        self.tick()

        with self.assertLogs("activities.ingest.bulk", "WARNING"):
            self.run_all()

        self.assertEqual(self.imported, [bad.pk, bad.pk, good.pk])
        bad.refresh_from_db()
        self.assertEqual((bad.status, bad.error, bytes(bad.data)), ("failed", uploads.MSG_STALE, b""))
        self.assertEqual(self.statuses(), ["failed", "done"])

    def test_the_unfinished_file_goes_first(self):
        other = User.objects.create_user("b", "b@example.com")
        first, second = self.add(), self.add(other)
        bulk.kick()
        self.kill(first)
        self.fail_with.clear()

        self.tick()
        self.run_all()

        self.assertEqual(self.imported, [first.pk, first.pk, second.pk])

    def test_an_exception_releases_the_lease_and_queues_nothing(self):
        upload = self.add()
        bulk.kick()
        self.fail_with[upload.pk] = RuntimeError("secret file content")

        with self.assertLogs("activities.ingest.bulk", "ERROR") as logs:
            self.run_one()

        self.assertEqual(logs.output, ["ERROR:activities.ingest.bulk:Bulk import: step failed (RuntimeError)"])
        self.assertEqual((self.queue, cache.get(bulk.LEASE_KEY)), ([], None))
        self.fail_with.clear()
        scheduled_strava_sync()
        self.run_all()
        self.assertEqual(self.statuses(), ["done"])

    def test_a_lost_cache_costs_no_correctness(self):
        self.add()
        self.add()
        bulk.kick()
        cache.clear()

        self.run_all()  # the queued step takes the lease again

        self.assertEqual((self.statuses(), Activity.objects.count()), (["done", "done"], 2))

    def test_a_broker_error_releases_the_lease_and_spares_the_upload(self):
        self.bulk_delay.side_effect = OSError("broker down")

        with self.assertLogs("django", "ERROR"), self.captureOnCommitCallbacks(execute=True):
            upload = self.add()

        self.assertEqual((upload.status, cache.get(bulk.LEASE_KEY)), ("pending", None))
        with self.assertLogs("activities.tasks", "ERROR"):
            scheduled_strava_sync()


class BulkLockErrorTests(BulkLaneTestCase):
    def test_a_deadlock_counts_as_a_try_and_fails_the_file_after_the_last(self):
        upload = self.add()
        self.patch_process_track(side_effect=lambda user, track, **quiet: database_error("40P01"))

        for attempt in range(bulk.MAX_TRIES):
            bulk.kick()
            with self.assertLogs("activities.ingest.bulk", "ERROR"):
                self.run_one()
            row = UploadedFile.objects.get(pk=upload.pk)
            self.assertEqual(row.status, UploadedFile.Status.PENDING, attempt)
            self.assertTrue(bytes(row.data))

        bulk.kick()
        with self.assertLogs("activities.ingest.bulk", "ERROR"):
            self.run_one()

        row = UploadedFile.objects.get(pk=upload.pk)
        self.assertEqual((row.status, row.error, bytes(row.data)), (UploadedFile.Status.FAILED, uploads.MSG_STALE, b""))
