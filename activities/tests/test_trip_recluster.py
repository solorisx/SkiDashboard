"""Trips are re-clustered once per user after commit, writing only what changed."""

from contextlib import contextmanager
from unittest import mock

from django.contrib.auth.models import User
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities import trips
from activities.models import Activity, Trip
from activities.tasks import import_uploaded_file_task
from activities.ingest.uploads import import_upload, store_upload
from core import profile_settings
from core.models import UserProfile
from core.tests_account_deletion import Worker, after, blocked_backends

from .test_ingest_uploads import make_gpx
from .test_local_date import LocalDateTestCase, tokyo

WRITES = ("INSERT", "UPDATE", "DELETE")


def writes(queries):
    return [q["sql"] for q in queries if q["sql"].startswith(WRITES)]


class RecountMixin:
    @contextmanager
    def count_runs(self):
        with mock.patch.object(
            trips, "cluster_activities_into_trips", wraps=trips.cluster_activities_into_trips
        ) as run:
            yield run


class CoalescingTests(RecountMixin, LocalDateTestCase):
    def test_gpx_import_clusters_once(self):
        with mock.patch.object(import_uploaded_file_task, "delay"):
            with self.captureOnCommitCallbacks(execute=True):
                upload = store_upload(self.user, "day.gpx", make_gpx()).upload

        with self.count_runs() as run, self.captureOnCommitCallbacks(execute=True):
            import_upload(upload.pk)

        self.assertEqual(run.call_count, 1)
        self.assertIsNotNone(Activity.objects.get(user=self.user).trip)

    def test_ten_saves_give_one_run_per_user(self):
        other = User.objects.create_user("other", "other@example.com", "pw")
        UserProfile.objects.create(user=other)
        with self.captureOnCommitCallbacks(execute=True):
            activity = self.make_activity(tokyo(10))
            foreign = self.make_activity(tokyo(10))
            Activity.objects.filter(pk=foreign.pk).update(user=other)
        foreign.refresh_from_db()

        with self.count_runs() as run, self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                for _ in range(10):
                    activity.save()
            run.assert_not_called()
        self.assertEqual([c.args[0].pk for c in run.call_args_list], [self.user.pk])

        with self.count_runs() as run, self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                for _ in range(5):
                    activity.save()
                    foreign.save()
        self.assertEqual(sorted(c.args[0].pk for c in run.call_args_list), sorted([self.user.pk, other.pk]))

    def test_rolled_back_transaction_gives_no_run(self):
        other = User.objects.create_user("other", "other@example.com", "pw")
        UserProfile.objects.create(user=other)

        with self.count_runs() as run:
            with self.captureOnCommitCallbacks(execute=True):
                with self.assertRaises(RuntimeError), transaction.atomic():
                    self.create_activity(tokyo(10))
                    raise RuntimeError
            run.assert_not_called()

            with self.captureOnCommitCallbacks(execute=True):
                self.create_activity(tokyo(10), user=other)

        self.assertEqual([c.args[0].pk for c in run.call_args_list], [other.pk])

    def test_deleting_a_user_with_activities_does_not_run(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.make_activity(tokyo(10))

        with self.count_runs() as run, self.assertNoLogs("activities.signals", level="ERROR"):
            with self.captureOnCommitCallbacks(execute=True):
                self.user.delete()

        run.assert_not_called()

    def test_a_failing_run_is_logged_and_the_other_users_still_run(self):
        other = User.objects.create_user("other", "other@example.com", "pw")
        UserProfile.objects.create(user=other)
        with mock.patch.object(trips, "cluster_activities_into_trips", side_effect=[ValueError("boom"), None]) as run:
            with self.assertLogs("activities.signals", level="ERROR"):
                with self.captureOnCommitCallbacks(execute=True):
                    from activities.signals import _recluster_trips_for_user

                    _recluster_trips_for_user(self.user)
                    _recluster_trips_for_user(other)

        self.assertEqual(run.call_count, 2)

    def test_run_holds_the_users_trip_lock(self):
        with CaptureQueriesContext(connection) as captured, self.captureOnCommitCallbacks(execute=True):
            self.make_activity(tokyo(10))

        locks = [q["sql"] for q in captured.captured_queries if "pg_advisory_xact_lock" in q["sql"]]
        self.assertEqual(len(locks), 1)
        self.assertIn(f"{trips.USER_TRIPS_LOCK_NAMESPACE}, {self.user.pk}", locks[0])


class QueryCountTests(LocalDateTestCase):
    def build(self, num_trips, per_trip):
        """``num_trips`` trips a month apart, each of ``per_trip`` activities on one day, clustered."""
        Activity.objects.bulk_create(
            Activity(
                user=self.user,
                name="Ski day",
                timestamp=when,
                start_time=when,
                timezone="Asia/Tokyo",
                total_elapsed_time=tokyo(10, 9) - tokyo(10, 8),
                total_timer_time=tokyo(10, 9) - tokyo(10, 8),
                total_distance=1,
                start_position="SRID=4326;POINT(8 46)",
            )
            for when in (
                tokyo(10, 9, i).replace(year=2020 + month // 12, month=month % 12 + 1)
                for month in range(num_trips)
                for i in range(per_trip)
            )
        )
        trips.cluster_activities_into_trips(self.user)
        self.assertEqual(Trip.objects.filter(user=self.user).count(), num_trips)

    def test_unchanged_recluster_has_a_constant_query_count_and_no_writes(self):
        for num_activities in (20, 100):
            with self.subTest(activities=num_activities):
                with self.captureOnCommitCallbacks(execute=True):
                    Activity.objects.filter(user=self.user).delete()
                self.build(20, num_activities // 20)

                with self.assertNumQueries(2), CaptureQueriesContext(connection) as captured:
                    trips.cluster_activities_into_trips(self.user)

                self.assertEqual(writes(captured.captured_queries), [])

    def test_adding_a_day_to_one_trip_does_not_grow_with_the_number_of_trips(self):
        counts = []
        for num_trips in (5, 20):
            with self.captureOnCommitCallbacks(execute=True):
                Activity.objects.filter(user=self.user).delete()
            self.build(num_trips, 1)
            with self.captureOnCommitCallbacks() as callbacks:
                self.create_activity(tokyo(11).replace(year=2020))

            with CaptureQueriesContext(connection) as captured:
                for callback in callbacks:
                    if callback.__module__ == "activities.signals":
                        callback()
            counts.append(len(captured))

        self.assertEqual(counts[0], counts[1])
        self.assertGreater(counts[0], 0)
        self.assertLessEqual(counts[1], 8)

    def test_only_changed_trips_are_written(self):
        self.build(3, 1)
        untouched = dict(Trip.objects.values_list("pk", "modified_on"))
        with self.captureOnCommitCallbacks(execute=True):
            self.make_activity(tokyo(11).replace(year=2020))

        changed = [pk for pk, modified in Trip.objects.values_list("pk", "modified_on") if modified != untouched[pk]]
        self.assertEqual(changed, [Trip.objects.get(start_date__month=1).pk])

    def test_an_unused_trip_is_deleted(self):
        self.build(2, 1)
        first, second = Trip.objects.order_by("start_date")

        with self.captureOnCommitCallbacks(execute=True):
            Activity.objects.get(trip=second).delete()

        self.assertEqual(list(Trip.objects.values_list("pk", flat=True)), [first.pk])


class OutsideTransactionTests(TestCase):
    def test_runs_at_once_outside_a_transaction(self):
        from activities.signals import _recluster_trips_for_user

        user = User.objects.create_user("skier", "skier@example.com", "pw")
        # What on_commit does in autocommit mode
        with mock.patch("django.db.transaction.on_commit", side_effect=lambda func, **kwargs: func()):
            with mock.patch.object(trips, "cluster_activities_into_trips") as run:
                _recluster_trips_for_user(user)
                _recluster_trips_for_user(user)

        self.assertEqual(run.call_count, 2)


class DirectCallerLockTests(LocalDateTestCase):
    """The "Recluster" button and a saved time zone cluster under the user's trip lock."""

    def setUp(self):
        super().setUp()
        for task in ("cost.tasks.recompute_activity_costs.delay", "activities.tasks.reassign_badges_task.delay"):
            patcher = mock.patch(task)
            patcher.start()
            self.addCleanup(patcher.stop)
        with self.captureOnCommitCallbacks(execute=True):
            self.make_activity(tokyo(10))
            self.make_activity(tokyo(20))
        Trip.objects.filter(start_date__day=10).update(name="Powder week", name_modified=True)
        self.before = self.trips()

    def trips(self):
        return list(Trip.objects.filter(user=self.user).values_list("pk", "name", "start_date").order_by("start_date"))

    def assert_locked(self, run):
        with CaptureQueriesContext(connection) as captured, self.captureOnCommitCallbacks(execute=True):
            run()
        locks = [q["sql"] for q in captured.captured_queries if "pg_advisory_xact_lock" in q["sql"]]
        self.assertEqual(len(locks), 1)
        self.assertIn(f"{trips.USER_TRIPS_LOCK_NAMESPACE}, {self.user.pk}", locks[0])
        self.assertEqual(self.trips(), self.before)

    def test_recluster_button(self):
        self.client.force_login(self.user)
        self.assert_locked(lambda: self.assertEqual(self.client.post(reverse("recluster_trips")).status_code, 200))

    def test_saved_time_zone(self):
        self.assert_locked(lambda: profile_settings.apply(self.user, {"timezone": "Europe/Paris"}))


class TwoClusteringsAtOnceTests(TransactionTestCase):
    def setUp(self):
        for task in ("cost.tasks.recompute_activity_costs.delay", "activities.tasks.reassign_badges_task.delay"):
            patcher = mock.patch(task)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.create(user=self.user)
        # bulk_create: no signal clusters it
        Activity.objects.bulk_create(
            [
                Activity(
                    user=self.user,
                    name="Ski day",
                    timestamp=tokyo(10),
                    start_time=tokyo(10),
                    timezone="Asia/Tokyo",
                    total_elapsed_time=tokyo(10, 9) - tokyo(10, 8),
                    total_timer_time=tokyo(10, 9) - tokyo(10, 8),
                    total_distance=1,
                    start_position="SRID=4326;POINT(8 46)",
                )
            ]
        )

    def test_no_trip_twice(self):
        client = self.client_class()
        client.force_login(self.user)
        button = lambda: client.post(reverse("recluster_trips"))  # noqa: E731
        saved_zone = lambda: profile_settings.refresh(User.objects.get(pk=self.user.pk), ["timezone"])  # noqa: E731
        first = Worker(button, after('FROM "activities_trip"'))
        second = Worker(saved_zone)

        first.thread.start()
        try:
            self.assertTrue(first.paused.wait(15), f"never reached the pause: {first.error!r}")
            second.thread.start()
            second.thread.join(1)
            waited = second.thread.is_alive() and blocked_backends()
        finally:
            first.release.set()
        for worker in (first, second):
            worker.thread.join(40)
            self.assertFalse(worker.thread.is_alive(), "a thread hangs")

        self.assertEqual([first.error, second.error], [None, None])
        self.assertEqual(Trip.objects.filter(user=self.user).count(), 1)
        self.assertTrue(waited, "the second clustering did not wait")
