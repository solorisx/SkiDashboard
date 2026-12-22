"""A deleted activity stays deleted until its owner restores it (ADR-0009)."""

from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from stravalib.exc import ObjectNotFound

from activities.models import Activity, IgnoredSource
from activities.sources import ensure_source, lock_user_imports
from activities.tasks import (
    _list_and_queue_strava_activities,
    delete_strava_activity_task,
    drain_strava_sync_task,
    sync_strava_activity_task,
)
from activities.tests.test_strava_attach import CACHES, StravaApiMixin, make_activity
from activities.tests.test_strava_webhook import WebhookBase, event
from core.models import UserProfile

User = get_user_model()


def listed(user, *ids, update=False, all=False):
    """The ids the listing would queue when Strava lists ``ids``."""
    activities = [SimpleNamespace(id=i, type="AlpineSki") for i in ids]
    with (
        mock.patch("activities.tasks.load_activities", return_value=activities),
        mock.patch("activities.tasks.drain_strava_sync_task") as drain,
    ):
        _list_and_queue_strava_activities(user.id, all, update)
    return drain.delay.call_args.args[1] if drain.delay.called else []


def ignored_ids(user):
    return sorted(IgnoredSource.objects.filter(user=user).values_list("provider", "external_id"))


@override_settings(CACHES=CACHES)
class DeleteTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        UserProfile.objects.get_or_create(user=self.user)
        self.client.force_login(self.user)

    def delete(self, activity):
        with mock.patch("activities.tasks.recalculate_completeness_task"):
            return self.client.delete(reverse("activity_api", args=[activity.pk]))

    def test_a_deleted_activity_is_not_queued_again(self):
        activity = make_activity(self.user, strava_id=42)
        ensure_source(activity, "strava", "42", canonical=True)

        self.assertEqual(self.delete(activity).status_code, 204)

        self.assertEqual(listed(self.user, 42, 43), [43])

    def test_every_strava_id_is_recorded_and_file_ids_are_not(self):
        activity = make_activity(self.user, strava_id=42)
        ensure_source(activity, "file", "sha", canonical=True)
        ensure_source(activity, "strava", "42")
        ensure_source(activity, "strava", "43")

        self.delete(activity)

        self.assertEqual(ignored_ids(self.user), [("strava", "42"), ("strava", "43")])

    def test_a_strava_id_without_a_source_row_is_recorded(self):
        self.delete(make_activity(self.user, strava_id=42))
        self.assertEqual(ignored_ids(self.user), [("strava", "42")])

    def test_update_listing_and_drain_skip_a_deleted_id(self):
        self.delete(make_activity(self.user, strava_id=42))

        self.assertEqual(listed(self.user, 42, 43, update=True, all=True), [43])
        for update in (False, True):
            with (
                mock.patch("activities.tasks.sync_strava_activity_task") as sync_task,
                mock.patch.object(drain_strava_sync_task, "apply_async"),
            ):
                drain_strava_sync_task(self.user.id, [42, 43], update)
            sync_task.delay.assert_called_once_with(self.user.id, 43, update)

    def test_another_users_deletion_does_not_hide_the_id(self):
        other = User.objects.create_user("b", "b@example.com")
        UserProfile.objects.get_or_create(user=other)
        self.delete(make_activity(self.user, strava_id=42))

        self.assertEqual(listed(other, 42), [42])

    def test_delete_takes_the_user_lock(self):
        activity = make_activity(self.user, strava_id=42)
        with mock.patch("activities.views.activity.lock_user_imports", wraps=lock_user_imports) as lock:
            self.delete(activity)
        lock.assert_called_once_with(self.user.id)

    def test_deleting_another_users_activity_records_nothing(self):
        other = User.objects.create_user("b", "b@example.com")
        theirs = make_activity(other, strava_id=42)

        self.assertEqual(self.delete(theirs).status_code, 404)

        self.assertTrue(Activity.objects.filter(pk=theirs.pk).exists())
        self.assertEqual(IgnoredSource.objects.count(), 0)

    def test_reset_all_records_nothing(self):
        make_activity(self.user, strava_id=42)
        User.objects.filter(pk=self.user.pk).update(is_staff=True)

        self.assertEqual(self.client.post(reverse("reset_all")).status_code, 200)

        self.assertEqual((Activity.objects.count(), IgnoredSource.objects.count()), (0, 0))

    def test_a_delete_from_strava_records_nothing(self):
        make_activity(self.user, strava_id=42)
        with mock.patch("activities.tasks.load_activity", side_effect=ObjectNotFound("gone")):
            delete_strava_activity_task(self.user.id, 42)

        self.assertEqual((Activity.objects.count(), IgnoredSource.objects.count()), (0, 0))

    def test_deleting_the_account_removes_the_rows(self):
        self.delete(make_activity(self.user, strava_id=42))
        self.user.delete()
        self.assertEqual(IgnoredSource.objects.count(), 0)


@override_settings(CACHES=CACHES)
class QueuedImportTests(StravaApiMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        UserProfile.objects.get_or_create(user=self.user)
        self.patch_strava()

    def test_an_import_already_queued_for_a_deleted_id_creates_nothing(self):
        IgnoredSource.objects.create(user=self.user, provider="strava", external_id="42")

        for update in (False, True):
            sync_strava_activity_task(self.user.id, 42, update)

        self.assertEqual(Activity.objects.count(), 0)
        self.load.assert_not_called()

    def test_the_check_runs_under_the_user_lock(self):
        with mock.patch("activities.tasks.lock_user_imports", wraps=lock_user_imports) as lock:
            sync_strava_activity_task(self.user.id, 42)

        lock.assert_called_once_with(self.user.id)
        self.assertEqual(Activity.objects.get().strava_id, 42)


class WebhookIgnoredTests(WebhookBase):
    def setUp(self):
        super().setUp()
        IgnoredSource.objects.create(user=self.owner, provider="strava", external_id="999")

    def test_create_and_type_change_to_ski_are_skipped(self):
        self.post(event())
        self.post(event(aspect_type="update", updates={"type": "AlpineSki"}))
        self.assert_no_side_effects()


@override_settings(CACHES=CACHES)
class RestoreTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        self.user.socialaccount_set.create(provider="strava", uid="111")
        self.ignored = IgnoredSource.objects.create(user=self.user, provider="strava", external_id="42")
        self.client.force_login(self.user)
        patcher = mock.patch("activities.views.sync.sync_strava_activity_task")
        self.task = patcher.start()
        self.addCleanup(patcher.stop)

    def restore(self, pk=None):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse("restore_deleted_activity", args=[pk or self.ignored.pk]))

    def test_restore_removes_the_row_and_queues_the_import_after_commit(self):
        with self.captureOnCommitCallbacks() as callbacks:
            response = self.client.post(reverse("restore_deleted_activity", args=[self.ignored.pk]))
        self.task.delay.assert_not_called()

        callbacks[0]()

        self.assertRedirects(response, reverse("strava-connection"), fetch_redirect_response=False)
        self.assertEqual(IgnoredSource.objects.count(), 0)
        self.task.delay.assert_called_once_with(self.user.id, 42)

    def test_another_users_row_is_not_found(self):
        other = User.objects.create_user("b", "b@example.com")
        other.socialaccount_set.create(provider="strava", uid="222")
        self.client.force_login(other)

        self.assertEqual(self.restore().status_code, 404)

        self.assertTrue(IgnoredSource.objects.filter(pk=self.ignored.pk).exists())
        self.task.delay.assert_not_called()

    def test_get_is_not_allowed(self):
        response = self.client.get(reverse("restore_deleted_activity", args=[self.ignored.pk]))
        self.assertEqual(response.status_code, 405)

    def test_the_row_stays_when_strava_is_not_connected(self):
        self.user.socialaccount_set.all().delete()

        self.restore()

        self.assertTrue(IgnoredSource.objects.filter(pk=self.ignored.pk).exists())
        self.task.delay.assert_not_called()

    def test_the_row_comes_back_when_the_import_cannot_be_queued(self):
        self.task.delay.side_effect = OSError("broker down")

        self.restore()

        self.assertTrue(IgnoredSource.objects.filter(user=self.user, external_id="42").exists())

    def test_the_strava_page_lists_only_own_deleted_activities(self):
        other = User.objects.create_user("b", "b@example.com")
        IgnoredSource.objects.create(user=other, provider="strava", external_id="77")

        response = self.client.get(reverse("strava-connection"))

        self.assertContains(response, "https://www.strava.com/activities/42")
        self.assertContains(response, reverse("restore_deleted_activity", args=[self.ignored.pk]))
        self.assertNotContains(response, "https://www.strava.com/activities/77")
