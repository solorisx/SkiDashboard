"""A day that is brought back counts again as soon as its import has run."""

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.test import TestCase, override_settings

from activities.models import Activity, IgnoredSource, Trip
from activities.restore import restore_deleted
from activities.sources import ignore_strava_ids
from activities.tasks import sync_strava_activity_task
from activities.tests.test_strava_attach import CACHES, StravaApiMixin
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
                ignore_strava_ids(activity)
                activity.delete()
        self.assertEqual((self.days(), Trip.objects.count()), (0, 0))
        version = completeness_cache.user_version(self.user.id)
        self.badges.reset_mock()

        with self.captureOnCommitCallbacks(execute=True):
            restore_deleted(
                self.user,
                IgnoredSource.objects.get().pk,
                delay=lambda user_id, strava_id: transaction.on_commit(
                    lambda: sync_strava_activity_task(user_id, strava_id)
                ),
            )

        self.assertEqual((self.days(), Trip.objects.count()), (1, 1))
        self.badges.assert_called()
        self.assertNotEqual(completeness_cache.user_version(self.user.id), version)
