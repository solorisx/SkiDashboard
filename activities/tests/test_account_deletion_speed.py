"""Deleting an account must not do per-ride work, while every other deletion still invalidates."""

import threading
import time
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.db import connection, transaction
from django.db.models.signals import post_delete
from django.test import TestCase, TransactionTestCase, override_settings

from activities.models import Activity, Lap, LiftRide, PisteRide, Trip
from activities.utils import completeness_cache
from core.tasks import purge_unverified_users
from osm.models import Aerialway, Piste, Way

WHEN = datetime(2026, 2, 1, 10, tzinfo=dt_timezone.utc)
HERE = Point(7.1, 46.5, srid=4326)
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "account-deletion"}}
RECLUSTER = "activities.trips.recluster_user_trips"
# Runs after a commit; there is no broker here. The task itself, not its delay: Celery resolves that per thread
BADGE_TASK = "activities.tasks.refresh_badges_task"


def seed(username, days, rides, piste_rides=True):
    """A user with ``days`` ski days, each with ``rides`` laps of one lift ride (and one piste ride)."""
    way, _ = Way.objects.get_or_create(osm_id=1)
    lift = Aerialway.objects.first() or Aerialway.objects.create(aerialway="chair_lift", name="Lift", way=way)
    piste = Piste.objects.first() or Piste.objects.create(piste_type="downhill", name="Run", way=way)
    user = User.objects.create_user(username, f"{username}@example.com", "pw")
    # bulk_create sends no signals
    activities = Activity.objects.bulk_create(
        [
            Activity(
                user=user,
                name="Ski day",
                timestamp=WHEN - timedelta(days=day),
                start_time=WHEN - timedelta(days=day),
                total_elapsed_time=timedelta(hours=5),
                total_timer_time=timedelta(hours=4),
                total_distance=30000,
                start_position=HERE,
                sport_profile_name="AlpineSki",
            )
            for day in range(days)
        ],
        batch_size=1000,
    )
    laps = Lap.objects.bulk_create(
        [
            Lap(
                activity=activity,
                lap_index=index,
                timestamp=WHEN,
                start_time=WHEN,
                start_position=HERE,
                end_position=HERE,
                total_elapsed_time=timedelta(minutes=5),
                total_timer_time=timedelta(minutes=5),
                total_distance=1000,
            )
            for activity in activities
            for index in range(rides)
        ],
        batch_size=5000,
    )
    LiftRide.objects.bulk_create([LiftRide(lap=lap, aerialway=lift, timestamp=WHEN) for lap in laps], batch_size=5000)
    if piste_rides:
        PisteRide.objects.bulk_create(
            [PisteRide(lap=lap, piste=piste, timestamp=WHEN) for lap in laps], batch_size=5000
        )
    return user


def count_queries(action):
    count = 0

    def counter(execute, *args):
        nonlocal count
        count += 1
        return execute(*args)

    with connection.execute_wrapper(counter):
        action()
    return count


def by_instance(user):
    user.delete()


def by_queryset(user):
    User.objects.filter(pk=user.pk).delete()


class AccountDeletionQueryTests(TestCase):
    def _assert_queries_do_not_grow_per_ride(self, delete):
        small, large = seed("small", 2, 5), seed("large", 40, 25)
        small_queries = count_queries(lambda: delete(small))
        large_queries = count_queries(lambda: delete(large))
        more_laps = 40 * 25 - 2 * 5
        more_rides = 2 * more_laps  # one lift ride and one piste ride per lap
        self.assertLessEqual(large_queries - small_queries, more_laps // 100 + more_rides // 100)
        self.assertFalse(Activity.objects.exists())

    def test_instance_delete(self):
        self._assert_queries_do_not_grow_per_ride(by_instance)

    def test_queryset_delete(self):
        self._assert_queries_do_not_grow_per_ride(by_queryset)


class AccountDeletionTimeTests(TestCase):
    """A backstop only: the query tests are the guard."""

    def _assert_fast(self, rides):
        user = seed("skier", 1000, rides, piste_rides=False)
        start = time.monotonic()
        user.delete()
        self.assertLess(time.monotonic() - start, 15)
        self.assertFalse(Activity.objects.exists())

    def test_1000_days_of_12_rides(self):
        self._assert_fast(12)

    def test_1000_days_of_30_rides(self):
        self._assert_fast(30)


class AccountDeletionPathTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "admin@example.com", "pw")
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")

    @override_settings(STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
    def test_admin_single(self):
        user = seed("skier", 2, 3)
        response = self.client.post(f"/admin/auth/user/{user.pk}/delete/", {"post": "yes"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(User.objects.filter(pk=user.pk).exists())
        self.assertFalse(Activity.objects.exists())

    @override_settings(STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
    def test_admin_bulk_action(self):
        users = [seed("one", 2, 3), seed("two", 2, 3)]
        response = self.client.post(
            "/admin/auth/user/",
            {"action": "delete_selected", "_selected_action": [user.pk for user in users], "post": "yes"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(list(User.objects.all()), [self.admin])
        self.assertFalse(Activity.objects.exists())

    def test_purge_keeps_accounts_with_days(self):
        skier, stale = seed("skier", 2, 3), User.objects.create_user("stale", "stale@example.com", "pw")
        User.objects.filter(pk__in=[skier.pk, stale.pk]).update(date_joined=WHEN - timedelta(days=400))
        purge_unverified_users()
        self.assertEqual(set(User.objects.values_list("pk", flat=True)), {self.admin.pk, skier.pk})


@override_settings(CACHES=LOCMEM)
class DeletionStillInvalidatesTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = seed("skier", 2, 2)
        self.day = Activity.objects.filter(user=self.user).first()
        self.lap = self.day.laps.first()

    def _assert_bumps(self, delete, user=None):
        user = user or self.user
        before = completeness_cache.user_version(user.pk)
        delete()
        self.assertNotEqual(completeness_cache.user_version(user.pk), before)

    def test_ride_by_instance_and_queryset(self):
        for model in (LiftRide, PisteRide):
            with self.subTest(model=model.__name__):
                self._assert_bumps(model.objects.filter(lap=self.lap).get().delete)
                self._assert_bumps(model.objects.filter(lap__activity=self.day).delete)

    def test_lap_with_rides_by_instance_and_queryset(self):
        self._assert_bumps(self.lap.delete)
        self._assert_bumps(Lap.objects.filter(activity=self.day).delete)

    def test_day_by_instance_and_queryset(self):
        # Without laps, so that only the day's own receiver can bump
        Lap.objects.filter(activity__user=self.user).delete()
        for delete in (self.day.delete, Activity.objects.filter(user=self.user).delete):
            with mock.patch(RECLUSTER) as recluster, mock.patch(BADGE_TASK):
                with self.captureOnCommitCallbacks(execute=True):
                    self._assert_bumps(delete)
            recluster.assert_called_once_with(self.user.pk)

    def test_deleting_one_account_leaves_another_alone(self):
        other = seed("other", 2, 2)
        trip = Trip.objects.create(user=other, name="Trip", start_date=WHEN.date(), end_date=WHEN.date())
        Activity.objects.filter(user=other).update(trip=trip)
        before = completeness_cache.user_version(other.pk)

        by_instance(self.user)
        by_queryset(seed("third", 1, 1))

        self.assertEqual(completeness_cache.user_version(other.pk), before)
        self.assertEqual(Activity.objects.filter(user=other, trip=trip).count(), 2)
        self.assertEqual(LiftRide.objects.filter(lap__activity__user=other).count(), 4)
        self.assertEqual(PisteRide.objects.filter(lap__activity__user=other).count(), 4)
        self.assertTrue(Trip.objects.filter(pk=trip.pk).exists())

    def test_rolled_back_account_deletion_leaves_later_deletions_invalidating(self):
        def fail(**kwargs):
            raise RuntimeError("deletion fails after the rides")

        for delete in (by_instance, by_queryset):
            with self.subTest(delete=delete.__name__):
                user = User.objects.get(pk=self.user.pk)
                post_delete.connect(fail, sender=User)
                try:
                    with self.assertRaises(RuntimeError), transaction.atomic():
                        delete(user)
                finally:
                    post_delete.disconnect(fail, sender=User)
                self._assert_bumps(LiftRide.objects.filter(lap__activity__user=self.user).first().delete)


@override_settings(CACHES=LOCMEM)
@mock.patch(BADGE_TASK, new=mock.Mock())
class ConcurrentDeletionTests(TransactionTestCase):
    def test_other_thread_invalidates_while_an_account_is_being_deleted(self):
        cache.clear()
        deleted, kept = seed("deleted", 1, 1), seed("kept", 1, 1)
        deleted_pk = deleted.pk  # delete() clears it
        ride = LiftRide.objects.get(lap__activity__user=kept)
        before = {user.pk: completeness_cache.user_version(user.pk) for user in (deleted, kept)}
        during, done = threading.Event(), threading.Event()
        errors = []

        def pause(sender, instance, **kwargs):
            during.set()
            done.wait(10)

        def delete_account():
            try:
                deleted.delete()
            except Exception as error:
                errors.append(error)
            finally:
                connection.close()

        post_delete.connect(pause, sender=User)
        try:
            thread = threading.Thread(target=delete_account)
            thread.start()
            self.assertTrue(during.wait(10))
            ride.delete()
            self.assertNotEqual(completeness_cache.user_version(kept.pk), before[kept.pk])
        finally:
            done.set()
            thread.join(20)
            post_delete.disconnect(pause, sender=User)
        self.assertEqual(errors, [])
        self.assertFalse(User.objects.filter(pk=deleted_pk).exists())
        self.assertEqual(completeness_cache.user_version(deleted_pk), before[deleted_pk])
