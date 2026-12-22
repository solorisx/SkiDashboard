"""The import task calls Strava before it takes the user's import lock."""

from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from stravalib.exc import RateLimitExceeded

from activities.activity_parser import ActivityParser, sync_strava_activity
from activities.ingest.track import track_to_streams
from activities.models import Activity, IgnoredSource
from activities.sources import delete_strava_import, ensure_source, lock_user_imports
from activities.tasks import sync_strava_activity_task
from core.models import UserProfile

from .test_process_track import make_track
from .test_strava_attach import CACHES, StravaApiMixin, make_activity, strava_payload
from .test_strava_quota import worker_request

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
