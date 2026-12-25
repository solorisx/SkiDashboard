"""The import task calls Strava before it takes the user's import lock."""

import json
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from stravalib.exc import ObjectNotFound, RateLimitExceeded

from activities import sync_status
from activities.activity_parser import ActivityParser, sync_strava_activity
from activities.ingest.track import track_to_streams
from activities.models import Activity, IgnoredSource
from activities.sources import delete_strava_import, ensure_source, find_strava_import, lock_user_imports
from activities.tasks import (
    delete_strava_activity_task,
    queue_strava_check_task,
    remove_non_ski_activity_task,
    sync_strava_activity_task,
)
from core.models import UserProfile

from .test_process_track import make_track
from .test_strava_attach import CACHES, StravaApiMixin, make_activity, make_upload, strava_payload
from .test_strava_quota import worker_request
from .test_strava_webhook import SUB_ID, TOKEN, URL, event

User = get_user_model()


@override_settings(CACHES=CACHES)
class ImportPrefetchTests(StravaApiMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        UserProfile.objects.get_or_create(user=self.user)
        self.patch_strava()
        # The task's own loaders; the parser's must stay unused
        self.detail = self.start_patch("activities.tasks.load_activity", return_value=strava_payload())
        self.fetch_streams = self.start_patch(
            "activities.tasks.load_activity_streams", return_value=track_to_streams(make_track())
        )
        self.load.side_effect = self.streams.side_effect = AssertionError("Strava called from the parser")

    def assert_no_strava_call(self):
        self.detail.assert_not_called()
        self.fetch_streams.assert_not_called()

    def test_the_parser_makes_no_strava_call_with_prefetched_data(self):
        prefetched = (strava_payload(), track_to_streams(make_track()))

        sync_strava_activity(self.user, 42, prefetched=prefetched)
        ActivityParser().sync_strava_activity(self.user, 42, update=True, prefetched=prefetched)

        self.assertEqual(Activity.objects.get().strava_id, 42)

    def test_strava_is_called_before_the_lock_and_outside_its_transaction(self):
        calls = []
        depth = len(connection.atomic_blocks)  # the test's own transactions

        def record(name, result):
            def side_effect(*args):
                calls.append((name, len(connection.atomic_blocks) - depth))
                return result

            return side_effect

        self.detail.side_effect = record("detail", strava_payload())
        self.fetch_streams.side_effect = record("streams", track_to_streams(make_track()))

        def locked(user_id):
            calls.append(("lock", None))
            lock_user_imports(user_id)

        with mock.patch("activities.tasks.lock_user_imports", side_effect=locked):
            sync_strava_activity_task(self.user.id, 42)

        self.assertEqual(calls, [("detail", 0), ("streams", 0), ("lock", None)])
        self.assertEqual(Activity.objects.get().strava_id, 42)

    def test_an_id_ignored_during_the_fetch_is_not_imported(self):
        def delete_meanwhile(*args):
            IgnoredSource.objects.create(user=self.user, provider="strava", external_id="42")
            return track_to_streams(make_track())

        self.fetch_streams.side_effect = delete_meanwhile

        sync_strava_activity_task(self.user.id, 42)

        self.assertEqual(Activity.objects.count(), 0)

    def test_an_id_imported_during_the_fetch_is_not_imported_twice(self):
        def import_meanwhile(*args):
            sync_strava_activity(self.user, 42, prefetched=(strava_payload(), track_to_streams(make_track())))
            return track_to_streams(make_track())

        self.fetch_streams.side_effect = import_meanwhile

        with mock.patch("activities.tasks.sync_strava_activity") as second_import:
            sync_strava_activity_task(self.user.id, 42)

        second_import.assert_not_called()
        self.assertEqual(Activity.objects.get().strava_id, 42)

    def test_ignored_and_imported_ids_make_no_strava_call(self):
        IgnoredSource.objects.create(user=self.user, provider="strava", external_id="41")
        sync_strava_activity(self.user, 42, prefetched=(strava_payload(), track_to_streams(make_track())))

        for strava_id, update in ((41, False), (41, True), (42, False)):
            sync_strava_activity_task(self.user.id, strava_id, update)

        self.assert_no_strava_call()

    def test_a_non_ski_activity_makes_only_the_detail_call(self):
        self.detail.return_value = strava_payload()
        self.detail.return_value.type = "Run"

        sync_strava_activity_task(self.user.id, 42)

        self.detail.assert_called_once()
        self.fetch_streams.assert_not_called()
        self.assertEqual(Activity.objects.count(), 0)

    def test_a_429_during_the_fetch_defers_the_task(self):
        for failing in (self.detail, self.fetch_streams):
            failing.side_effect = RateLimitExceeded("429")
            with (
                mock.patch.object(sync_strava_activity_task, "retry") as retry,
                mock.patch("activities.strava_quota.worker_defer_seconds", side_effect=[None, 60]),
                mock.patch("activities.strava_quota.mark_exhausted"),
                worker_request(sync_strava_activity_task),
            ):
                sync_strava_activity_task.run(self.user.id, 42)
            self.assertEqual(retry.call_args.kwargs["countdown"], 60)
            failing.side_effect = None

        self.assertEqual(Activity.objects.count(), 0)

    def test_an_update_reprocesses_an_existing_activity(self):
        sync_strava_activity_task(self.user.id, 42)
        version = Activity.objects.get().version

        sync_strava_activity_task(self.user.id, 42, True)

        self.assertEqual(Activity.objects.get().version, version + 1)
        self.assertEqual(self.detail.call_count, 2)

    def test_an_import_removed_during_the_fetch_stays_removed(self):
        def remove_meanwhile(*args):
            delete_strava_import(self.user, 42)  # a Strava delete or non-ski removal: no ignore row
            return track_to_streams(make_track())

        for force in (False, True):
            with self.subTest(force=force):
                self.fetch_streams.side_effect = None
                sync_strava_activity_task(self.user.id, 42)
                self.fetch_streams.side_effect = remove_meanwhile

                sync_strava_activity_task(self.user.id, 42, True, force=force)

                self.assertEqual(Activity.objects.count(), 0)

    def test_an_id_held_by_another_account_makes_no_strava_call(self):
        make_activity(User.objects.create_user("b", "b@example.com"), strava_id=42)

        sync_strava_activity_task(self.user.id, 42)

        self.assert_no_strava_call()

    def test_an_update_of_an_id_held_by_another_account_makes_no_strava_call(self):
        make_activity(User.objects.create_user("b", "b@example.com"), strava_id=42)

        for force in (False, True):
            sync_strava_activity_task(self.user.id, 42, True, force=force)

        self.assert_no_strava_call()

    def test_an_id_held_by_another_account_is_not_counted_as_imported(self):
        make_activity(User.objects.create_user("b", "b@example.com"), strava_id=42)

        for update in (False, True):
            with self.subTest(update=update):
                sync_status.listed(self.user.id, 2, {})

                sync_strava_activity_task(self.user.id, 42, update, track=True)

                entry = sync_status.get(self.user.id)
                self.assertEqual((entry["ok"], entry["failed"]), (0, 1))

    def test_an_id_another_account_imports_during_the_fetch_is_not_counted(self):
        other = User.objects.create_user("b", "b@example.com")

        def import_meanwhile(*args):
            make_activity(other, strava_id=42)
            return track_to_streams(make_track())

        self.fetch_streams.side_effect = import_meanwhile
        sync_status.listed(self.user.id, 2, {})

        sync_strava_activity_task(self.user.id, 42, track=True)

        entry = sync_status.get(self.user.id)
        self.assertEqual((entry["ok"], entry["failed"]), (0, 1))
        self.assertEqual(Activity.objects.get().user, other)

    def test_a_numbered_import_counts_for_its_own_listing_only(self):
        sync_status.start(self.user.id, sync_status.LISTING, run=2000)
        sync_status.listed(self.user.id, 2, {}, run=2000)

        for track in (1000, True):
            sync_strava_activity_task(self.user.id, 42, track=track)
        self.assertEqual(sync_status.get(self.user.id)["ok"], 0)
        sync_strava_activity_task(self.user.id, 42, track=2000)

        self.assertEqual(sync_status.get(self.user.id)["ok"], 1)

    def test_an_attached_source_makes_no_strava_call_on_update(self):
        activity = make_activity(self.user)
        ensure_source(activity, "strava", "42", canonical=False)

        for force in (False, True):
            sync_strava_activity_task(self.user.id, 42, True, force=force)

        self.assert_no_strava_call()

    def test_a_manually_modified_activity_makes_no_strava_call_unless_forced(self):
        activity = make_activity(self.user, strava_id=42)
        Activity.objects.filter(pk=activity.pk).update(manually_modified=True)

        sync_strava_activity_task(self.user.id, 42, True)
        self.assert_no_strava_call()

        sync_strava_activity_task(self.user.id, 42, True, force=True)
        self.detail.assert_called_once()


@override_settings(
    CACHES=CACHES,
    STRAVA_WEBHOOK_PATH_TOKEN=TOKEN,
    STRAVA_WEBHOOK_SUBSCRIPTION_ID=SUB_ID,
    STRAVA_WEBHOOK_SIGNING_SECRET="",
    STRAVA_WEBHOOK_REQUIRE_SIGNATURE=False,
)
class EventDuringImportTests(StravaApiMixin, TestCase):
    """A Strava delete or sport change that arrives while the first import is still fetching."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("a", "a@example.com")
        UserProfile.objects.get_or_create(user=self.user)
        self.user.socialaccount_set.create(provider="strava", uid="111")
        self.patch_strava()
        self.detail = self.start_patch("activities.tasks.load_activity", return_value=strava_payload())
        self.fetch_streams = self.start_patch("activities.tasks.load_activity_streams")

    def import_while_sending(self, **overrides):
        """Import activity 42, sending the event during the fetch; return the args of the delayed check."""
        queued = self.start_patch("activities.views.webhook.queue_strava_check_task")

        def send_meanwhile(*args):
            body = json.dumps(event(object_id=42, **overrides))
            self.assertEqual(self.client.post(URL, body, content_type="application/json").status_code, 200)
            return track_to_streams(make_track())

        self.fetch_streams.side_effect = send_meanwhile
        sync_strava_activity_task(self.user.id, 42)
        queued.apply_async.assert_called_once()
        self.assertEqual(queued.apply_async.call_args.kwargs["countdown"], 900)
        return queued.apply_async.call_args.kwargs["args"]

    def run_check(self, task, args):
        """Run the delayed check, and ``task`` as soon as it queues it."""
        with mock.patch.object(task, "delay", side_effect=task) as delay:
            queue_strava_check_task(*args)
        delay.assert_called_once()

    def test_a_delete_during_the_first_import_removes_the_activity(self):
        args = self.import_while_sending(aspect_type="delete")
        self.assertTrue(Activity.objects.filter(strava_id=42).exists())
        self.detail.side_effect = ObjectNotFound("gone")

        self.run_check(delete_strava_activity_task, args)

        self.assertFalse(Activity.objects.exists())

    def test_a_sport_change_during_the_first_import_removes_the_activity(self):
        args = self.import_while_sending(aspect_type="update", updates={"type": "Run"})
        self.assertTrue(Activity.objects.filter(strava_id=42).exists())
        self.detail.return_value = strava_payload(type="Run")

        self.run_check(remove_non_ski_activity_task, args)

        self.assertFalse(Activity.objects.exists())

    def test_a_sport_change_during_an_import_onto_a_file_day_keeps_the_day(self):
        day = make_upload(self.user)
        args = self.import_while_sending(aspect_type="update", updates={"type": "Run"})
        self.assertEqual(find_strava_import(self.user, 42), day)
        self.detail.return_value = strava_payload(type="Run")

        self.run_check(remove_non_ski_activity_task, args)

        self.assertTrue(Activity.objects.filter(pk=day.pk).exists())
        self.assertIsNone(find_strava_import(self.user, 42))

    def test_a_check_for_an_unknown_id_calls_nothing(self):
        other = User.objects.create_user("b", "b@example.com")
        theirs = make_activity(other, strava_id=42)
        for task in (delete_strava_activity_task, remove_non_ski_activity_task):
            with self.subTest(task=task.name):
                with (
                    mock.patch("activities.tasks.strava_quota.worker_defer_seconds", return_value=600) as usage,
                    mock.patch.object(task, "retry") as retry,
                    worker_request(task),
                ):
                    task.run(self.user.id, 42)
                usage.assert_not_called()
                retry.assert_not_called()
        self.detail.assert_not_called()
        self.assertTrue(Activity.objects.filter(pk=theirs.pk).exists())
