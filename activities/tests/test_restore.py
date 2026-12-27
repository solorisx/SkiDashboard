"""A day that is brought back counts again as soon as its import has run."""

import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

import requests
from celery.exceptions import Retry
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from stravalib.exc import AccessUnauthorized, Fault, ObjectNotFound

from activities.activity_parser import ActivityParser
from activities.ingest.uploads import BulkDetails, store_upload
from activities.models import Activity, IgnoredSource, Trip
from activities.restore import restore_deleted
from activities.sources import ensure_source, ignore_again_unless_imported, ignore_day, lock_user_imports
from activities.tasks import (
    MAX_STRAVA_DEFERRALS,
    sync_strava_activity_task,
)
from activities.tests.test_ingest_uploads import make_gpx
from activities.tests.test_strava_attach import CACHES, StravaApiMixin, make_activity, strava_payload
from activities.tests.test_strava_quota import QuotaTestMixin, worker_request
from activities.utils import completeness_cache
from core.models import UserProfile

User = get_user_model()


@override_settings(CACHES=CACHES, NEW_CLIENT_ENABLED=True)
class RestoredDayTests(StravaApiMixin, TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("a", "a@example.com")
        UserProfile.objects.get_or_create(user=self.user)
        self.user.socialaccount_set.create(provider="strava", uid="1")
        self.patch_strava()
        allowed = override_settings(NEW_CLIENT_USER_IDS={self.user.pk})
        allowed.enable()
        self.addCleanup(allowed.disable)
        self.client.force_login(self.user)

    def days(self):
        return self.client.get("/api/v1/days").json()["count"]

    def test_after_the_import_the_day_its_trip_badges_and_totals_are_back(self):
        with self.captureOnCommitCallbacks(execute=True):
            sync_strava_activity_task(self.user.id, 42)
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                activity = Activity.objects.get()
                ignore_day(activity)
                activity.delete()
        self.assertEqual((self.days(), Trip.objects.count()), (0, 0))
        version = completeness_cache.user_version(self.user.id)
        self.badges.reset_mock()

        with self.captureOnCommitCallbacks(execute=True):
            restore_deleted(
                self.user,
                IgnoredSource.objects.get().pk,
                delay=lambda user_id, strava_id, **kwargs: transaction.on_commit(
                    lambda: sync_strava_activity_task(user_id, strava_id, **kwargs)
                ),
            )

        self.assertEqual((self.days(), Trip.objects.count()), (1, 1))
        self.badges.assert_called()
        self.assertNotEqual(completeness_cache.user_version(self.user.id), version)


SPAN = (datetime(2026, 1, 10, 9, tzinfo=timezone.utc), datetime(2026, 1, 10, 14, 30, tzinfo=timezone.utc))
DELETED_ON = datetime(2026, 1, 20, 8, 30, 15, 123456, tzinfo=timezone.utc)


def fault(status):
    return Fault(f"{status} Error", response=SimpleNamespace(status_code=status))


@override_settings(CACHES=CACHES)
class RestoredImportTests(QuotaTestMixin, StravaApiMixin, TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.user = User.objects.create_user("a", "a@example.com")
        UserProfile.objects.get_or_create(user=self.user)
        self.user.socialaccount_set.create(provider="strava", uid="1")
        self.patch_strava()
        self.mail = self.start_patch("activities.tasks.send_activity_summary_email_task.delay")
        self.description = self.start_patch("activities.tasks.update_strava_description_task.delay")
        self.start_patch("activities.tasks.refresh_badges_task.delay")

    def restore(self, span=SPAN):
        """Delete the day (again), restore it, and return what was queued."""
        cache.clear()
        IgnoredSource.objects.all().delete()
        row = IgnoredSource.objects.create(
            user=self.user, provider="strava", external_id="42", ignored_on=DELETED_ON, start=span[0], end=span[1]
        )
        queued = []
        with self.captureOnCommitCallbacks(execute=True):
            result = restore_deleted(self.user, row.pk, delay=lambda *args, **kwargs: queued.append((args, kwargs)))
        self.assertTrue(result.importing)
        self.assertFalse(IgnoredSource.objects.exists())
        return queued[0]

    def run_task(self, queued, worker=False, **extra):
        args, kwargs = queued
        with self.captureOnCommitCallbacks(execute=True):
            if not worker:
                return sync_strava_activity_task(*args, **kwargs, **extra)
            with worker_request(sync_strava_activity_task):
                return sync_strava_activity_task.run(*args, **kwargs, **extra)

    def assert_deleted_again(self, span=SPAN):
        row = IgnoredSource.objects.get()
        self.assertEqual((row.user, row.provider, row.external_id), (self.user, "strava", "42"))
        self.assertEqual((row.ignored_on, row.start, row.end), (DELETED_ON, *span))

    def assert_no_row(self):
        self.assertFalse(IgnoredSource.objects.exists())

    def test_a_failed_import_puts_the_day_back_and_it_can_be_restored_again(self):
        def failing(mocked, error):
            return lambda: setattr(mocked, "side_effect", error)

        def broken_analysis():
            self._patch(mock.patch.object(ActivityParser, "calc_ridden_segments", side_effect=ValueError("boom")))

        failures = {
            "Strava 5xx": failing(self.load, fault(503)),
            "timeout": failing(self.load, requests.Timeout()),
            "refused access": failing(self.load, AccessUnauthorized("401")),
            "streams": failing(self.streams, fault(500)),
            "analysis": broken_analysis,
        }
        for worker in (False, True):
            for name, fail in failures.items():
                with self.subTest(name, worker=worker):
                    self.load.side_effect = self.streams.side_effect = None
                    queued = self.restore()
                    fail()
                    # A worker gives up quietly while Strava is away; anything else is raised as before
                    try:
                        self.run_task(queued, worker)
                    except (Fault, requests.Timeout, AccessUnauthorized, ValueError):
                        pass
                    self.assertFalse(Activity.objects.exists())
                    self.assert_deleted_again()
        self.restore()

    def test_a_day_without_times_is_queued_as_before_and_put_back_without_them(self):
        queued = self.restore(span=(None, None))
        self.assertEqual(queued, ((self.user.id, 42), {"restored": DELETED_ON.isoformat()}))
        self.load.return_value = strava_payload(type="Run")

        self.run_task(queued)

        self.assert_deleted_again(span=(None, None))

    def test_a_queue_that_is_down_puts_the_day_back_with_its_times(self):
        self.restore()
        row = IgnoredSource.objects.create(
            user=self.user, provider="strava", external_id="42", ignored_on=DELETED_ON, start=SPAN[0], end=SPAN[1]
        )
        cache.clear()
        with self.assertLogs("activities.restore", "ERROR"), self.captureOnCommitCallbacks(execute=True):
            restore_deleted(self.user, row.pk, delay=mock.Mock(side_effect=OSError("down")))

        self.assert_deleted_again()

    def test_the_error_is_still_raised(self):
        queued = self.restore()
        self.load.side_effect = AccessUnauthorized("401")

        with self.assertRaises(AccessUnauthorized):
            self.run_task(queued, worker=True)

    def test_held_by_another_user_puts_the_day_back(self):
        other = User.objects.create_user("b", "b@example.com")
        make_activity(other, strava_id=42)

        self.run_task(self.restore())

        self.assert_deleted_again()

    def test_no_longer_ski_puts_the_day_back(self):
        self.load.return_value = strava_payload(type="Run")

        self.run_task(self.restore())

        self.assert_deleted_again()

    def test_gone_from_strava_leaves_no_row_and_the_file_can_be_imported(self):
        self.start_patch("activities.tasks.import_uploaded_file_task.delay")
        for mocked in (self.load, self.streams):
            for worker in (False, True):
                with self.subTest(worker=worker):
                    mocked.side_effect = ObjectNotFound("404")
                    queued = self.restore()

                    if worker:
                        self.run_task(queued, worker)
                    else:
                        with self.assertRaises(ObjectNotFound):
                            self.run_task(queued)

                    self.assert_no_row()
            mocked.side_effect = None

        result = store_upload(self.user, "day.gpx", make_gpx(), bulk=BulkDetails(strava_id=42))

        self.assertEqual(result.status, "queued")

    def test_while_deferred_there_is_no_row_and_the_retry_keeps_the_date_and_times(self):
        def usage_high():
            self.observe(read=(95, 10))

        def answered_429():
            self.load.side_effect = fault(429)

        for name, arrange in (("usage", usage_high), ("429", answered_429)):
            with self.subTest(name):
                self._reset()
                queued = self.restore()
                arrange()
                with mock.patch.object(sync_strava_activity_task, "retry", side_effect=Retry()) as retry:
                    with self.assertRaises(Retry):
                        self.run_task(queued, worker=True)

                self.assert_no_row()
                again = retry.call_args.kwargs["kwargs"]
                self.assertEqual(again["restored"], DELETED_ON.isoformat())

                # The next run gets what the retry sends, and fails
                self._reset()
                self.load.side_effect = AccessUnauthorized("401")
                with self.assertRaises(AccessUnauthorized):
                    self.run_task(((), again), worker=True)

                self.assert_deleted_again()
                self.load.side_effect = None

    def test_given_up_after_the_last_deferral_puts_the_day_back(self):
        queued = self.restore()
        self.observe(read=(95, 10))

        self.run_task(queued, worker=True, _deferrals=MAX_STRAVA_DEFERRALS)

        self.assert_deleted_again()

    def test_an_imported_day_leaves_no_row_sends_no_mail_and_writes_the_description(self):
        self.run_task(self.restore(), worker=True)

        self.assertEqual(Activity.objects.get().strava_id, 42)
        self.assert_no_row()
        self.mail.assert_not_called()
        self.description.assert_called_once_with(Activity.objects.get().pk)

    def test_a_new_day_still_sends_the_mail(self):
        with self.captureOnCommitCallbacks(execute=True):
            sync_strava_activity_task(self.user.id, 42)

        self.mail.assert_called_once_with(Activity.objects.get().pk)

    def test_a_day_that_is_there_already_leaves_no_row(self):
        for attached in (False, True):
            with self.subTest(attached=attached):
                Activity.objects.all().delete()
                activity = make_activity(self.user, strava_id=None if attached else 42)
                if attached:
                    ensure_source(activity, "strava", "42")

                self.run_task(self.restore())

                self.assert_no_row()
                self.load.assert_not_called()

    def test_a_failure_to_put_the_day_back_is_logged_by_type_and_the_import_error_wins(self):
        queued = self.restore()
        self.load.side_effect = AccessUnauthorized("401")

        with mock.patch("activities.tasks.ignore_again_unless_imported", side_effect=RuntimeError("private")):
            with self.assertLogs("activities.tasks", "ERROR") as logs, self.assertRaises(AccessUnauthorized):
                self.run_task(queued)

        self.assertIn("RuntimeError", logs.output[-1])
        self.assertNotIn("private", "".join(logs.output))


class PutBackBesideAnImportTests(TransactionTestCase):
    def test_it_waits_for_an_import_of_the_same_id_and_adds_no_row(self):
        user = User.objects.create_user("a", "a@example.com")
        locked, release = threading.Event(), threading.Event()

        def other_import():
            try:
                with transaction.atomic():
                    lock_user_imports(user.id)
                    locked.set()
                    release.wait(10)
                    make_activity(user, strava_id=42)
            finally:
                connection.close()

        thread = threading.Thread(target=other_import)
        thread.start()
        timer = threading.Timer(0.5, release.set)
        try:
            self.assertTrue(locked.wait(10))
            timer.start()
            ignore_again_unless_imported(user.id, 42, DELETED_ON + timedelta(days=1))
        finally:
            release.set()
            timer.cancel()
            thread.join()

        self.assertEqual(Activity.objects.count(), 1)
        self.assertFalse(IgnoredSource.objects.exists())
