import threading
from contextlib import contextmanager
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from activities.delete_day import delete_day
from activities.models import Activity, IgnoredSource, Lap, LiftRide, PisteRide, UploadedFile
from activities.restore import restore_deleted
from activities.ride_edits import Busy
from activities.sources import ensure_source, lock_user_imports
from api.tests.test_areas import make_covered_area, make_lift, make_piste, ride
from core.models import UserProfile

from .test_ignored_sources import CACHES, ignored_ids, listed
from .test_ingest_uploads import START, make_activity

TASK = "activities.tasks.recalculate_completeness_task"


def a_day(user, area, lines):
    activity = ride(user, area, lines, strava_id=42)
    ensure_source(activity, "file", "sha", canonical=True)
    ensure_source(activity, "strava", "43")
    return activity


def rows():
    return [model.objects.count() for model in (Activity, Lap, LiftRide, PisteRide)]


@override_settings(CACHES=CACHES)
class SameAsTheCurrentPage(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("a", "a@example.com")
        UserProfile.objects.get_or_create(user=self.user)
        self.area = make_covered_area()
        self.lines = [make_lift(self.area), make_piste(self.area)]
        task = mock.patch(TASK)
        task.start()
        self.addCleanup(task.stop)

    def deleted_by(self, delete):
        activity = a_day(self.user, self.area, self.lines)
        before = rows()
        delete(activity)
        found = ([b - a for b, a in zip(before, rows())], ignored_ids(self.user))
        IgnoredSource.objects.all().delete()
        return found

    def test_same_rows_gone_and_same_ids_noted(self):
        self.client.force_login(self.user)

        page = self.deleted_by(lambda a: self.client.delete(reverse("activity_api", args=[a.pk])))
        shared = self.deleted_by(lambda a: delete_day(self.user, a.pk))

        self.assertEqual(page, shared)
        self.assertEqual(shared, ([1, 1, 1, 1], [("strava", "42"), ("strava", "43")]))

    def test_no_sync_brings_it_back_until_it_is_restored(self):
        delete_day(self.user, a_day(self.user, self.area, self.lines).pk)
        self.assertEqual(listed(self.user, 42, 43, 44), [44])

        for row in IgnoredSource.objects.filter(user=self.user):
            restore_deleted(self.user, row.pk)

        self.assertEqual(sorted(listed(self.user, 42, 43, 44)), [42, 43, 44])


class WhatIsKept(TestCase):
    """One row per id of the day at Strava and Polar, or one for its file; each with the day's start and end."""

    TIMES = (START, START + timedelta(minutes=100))

    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        task = mock.patch(TASK)
        task.start()
        self.addCleanup(task.stop)

    def kept(self, *sources, **fields):
        """The rows after deleting a day with ``sources``, the first of them canonical."""
        activity = make_activity(self.user, **fields)
        for number, (provider, external_id) in enumerate(sources):
            ensure_source(activity, provider, external_id, canonical=number == 0)
        IgnoredSource.objects.all().delete()
        self.assertTrue(delete_day(self.user, activity.pk))
        for row in IgnoredSource.objects.all():
            self.assertEqual((row.start, row.end), self.TIMES)
        return ignored_ids(self.user)

    def test_each_kind_of_day(self):
        strava, polar = ("strava", "42"), ("polar", "p-1")
        files = [("file", "sha-2"), ("file", "sha-1")]
        self.assertEqual(self.kept(strava, strava_id=42), [strava])
        self.assertEqual(self.kept(*files), [("file", "sha-2")])  # the oldest one
        self.assertEqual(self.kept(polar), [polar])
        self.assertEqual(self.kept(strava, polar, strava_id=42), [polar, strava])
        self.assertEqual(self.kept(*files, polar), [polar])
        self.assertEqual(self.kept(*files, strava), [strava])
        self.assertEqual(self.kept(), [])

    def test_a_file_whose_strava_id_another_day_holds_is_kept_itself(self):
        UploadedFile.objects.create(
            user=self.user, sha256="sha", data=b"", size_bytes=1, compressed_bytes=1, strava_id=42, status="done"
        )
        make_activity(self.user, start=START - timedelta(days=1), strava_id=42)

        self.assertEqual(self.kept(("file", "sha")), [("file", "sha")])

    def test_a_row_that_is_there_already_gets_the_new_times_and_date(self):
        activity = make_activity(self.user, strava_id=42)
        old = IgnoredSource.objects.create(
            user=self.user, provider="strava", external_id="42", ignored_on=START - timedelta(days=400)
        )

        delete_day(self.user, activity.pk)

        row = IgnoredSource.objects.get()
        self.assertEqual((row.pk, row.start, row.end), (old.pk, *self.TIMES))
        self.assertGreater(row.ignored_on, START)


@override_settings(CACHES=CACHES)
class AtTheSameTime(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("a", "a@example.com")
        area = make_covered_area()
        self.activity = a_day(self.user, area, [make_lift(area), make_piste(area)])
        task = mock.patch(TASK)
        self.task = task.start()
        self.addCleanup(task.stop)

    def delete_in_threads(self, count):
        results = []

        def run():
            try:
                results.append(delete_day(self.user, self.activity.pk))
            finally:
                connection.close()

        threads = [threading.Thread(target=run) for _ in range(count)]
        for thread in threads:
            thread.start()
        return threads, results

    @contextmanager
    def held(self, lock):
        """``lock`` taken in another transaction; the deletion has to wait for its end."""
        with transaction.atomic():
            lock()
            threads, results = self.delete_in_threads(1)
            threads[0].join(1)
            self.assertTrue(threads[0].is_alive(), "didn't wait")
            yield
        threads[0].join(20)
        self.assertEqual(results, [True])
        self.assertEqual(rows(), [0, 0, 0, 0])

    def test_twice_is_one_deletion(self):
        with transaction.atomic():
            lock_user_imports(self.user.id)
            threads, results = self.delete_in_threads(2)
        for thread in threads:
            thread.join(20)

        self.assertEqual(sorted(results), [False, True])
        self.task.delay.assert_called_once()

    def test_waits_for_an_import(self):
        with self.held(lambda: lock_user_imports(self.user.id)):
            pass

    def test_waits_for_a_ride_edit(self):
        with self.held(lambda: Activity.objects.select_for_update().get(pk=self.activity.pk)):
            LiftRide.objects.filter(lap__activity=self.activity).update(timestamp=self.activity.start_time)

    def test_a_lock_that_stays_is_busy_and_nothing_changes(self):
        locks = {
            "import": lambda: lock_user_imports(self.user.id),
            "ride edit": lambda: Activity.objects.select_for_update().get(pk=self.activity.pk),
        }
        self.client.force_login(self.user)
        for name, lock in locks.items():
            with self.subTest(name), mock.patch("activities.delete_day.LOCK_TIMEOUT", "200ms"):
                self.busy_while(lock)
        self.assertEqual(IgnoredSource.objects.count(), 0)
        self.assertEqual(rows(), [1, 1, 1, 1])
        self.task.delay.assert_not_called()

    def busy_while(self, lock):
        held, release = threading.Event(), threading.Event()

        def hold():
            try:
                with transaction.atomic():
                    lock()
                    held.set()
                    release.wait(20)
            finally:
                connection.close()

        thread = threading.Thread(target=hold)
        thread.start()
        try:
            self.assertTrue(held.wait(20))
            with self.assertRaises(Busy):
                delete_day(self.user, self.activity.pk)
            response = self.client.delete(reverse("activity_api", args=[self.activity.pk]))
            self.assertEqual(response.status_code, 409)
            self.assertIn("try again in a moment", response.json()["error"])
        finally:
            release.set()
            thread.join(20)
