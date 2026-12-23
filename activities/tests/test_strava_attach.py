"""A Strava import that overlaps an activity from another source attaches to it instead of duplicating it."""

import threading
import time
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point
from django.core import mail
from django.db import IntegrityError, connection, connections
from django.test import TestCase, TransactionTestCase, override_settings
from stravalib.exc import ObjectNotFound

from activities import sources as sources_module
from activities.activity_parser import ActivityParser, ProfileManager, sync_strava_activity
from activities.models import Activity, ActivitySource
from activities.sources import (
    backfill_strava_sources,
    count_missing_strava_sources,
    delete_strava_import,
    ensure_source,
    find_strava_import,
)
from activities.tasks import (
    _list_and_queue_strava_activities,
    delete_strava_activity_task,
    drain_strava_sync_task,
    remove_non_ski_activity_task,
    sync_strava_activity_task,
)
from activities.tests.test_process_track import START, make_track, track_to_streams
from activities.tests.test_strava_webhook import WebhookBase, event
from core.models import UserProfile

User = get_user_model()

HOUR = timedelta(hours=1)
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def make_activity(user, start=START, duration=HOUR, strava_id=None, **kwargs):
    return Activity.objects.create(
        user=user,
        strava_id=strava_id,
        name="Upload",
        timestamp=start,
        start_time=start,
        total_elapsed_time=duration,
        total_timer_time=duration,
        total_distance=1000.0,
        start_position=Point(8.0, 46.0),
        sport_profile_name="Ski",
        **kwargs,
    )


def make_upload(user, start=START, duration=HOUR, **kwargs):
    activity = make_activity(user, start, duration, **kwargs)
    ensure_source(activity, "file", f"sha-{activity.pk}", canonical=True)
    return activity


def strava_payload(start=START, duration=HOUR, type="AlpineSki"):
    return SimpleNamespace(
        type=type,
        name="Strava day",
        start_date=start,
        start_date_local=start.replace(tzinfo=None),
        timezone=None,
        map=SimpleNamespace(summary_polyline=None),
        elapsed_time=int(duration.total_seconds()),
        moving_time=int(duration.total_seconds()),
        distance=2000.0,
        total_elevation_gain=800.0,
        average_speed=2.0,
        max_speed=10.0,
        calories=None,
        average_heartrate=None,
        max_heartrate=None,
        device_name=None,
    )


class StravaApiMixin:
    """Patch every Strava call the import makes, and the notification to admins."""

    def patch_strava(self):
        self.load = self.start_patch("activities.activity_parser.load_activity", return_value=strava_payload())
        self.streams = self.start_patch(
            "activities.activity_parser.load_activity_streams", return_value=track_to_streams(make_track())
        )
        # The import task loads them itself, before it calls the parser
        self.start_patch("activities.tasks.load_activity", new=self.load)
        self.start_patch("activities.tasks.load_activity_streams", new=self.streams)
        self.write_back = self.start_patch("activities.activity_parser.update_activity_description")
        self.describe = self._patch(mock.patch.object(ActivityParser, "update_strava_description"))
        self.badges = self.start_patch("activities.activity_parser.assign_badges")
        self.notify = self._patch(mock.patch.object(ProfileManager, "notify_admin"))

    def _patch(self, patcher):
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def start_patch(self, target, **kwargs):
        return self._patch(mock.patch(target, **kwargs))

    def sync(self, user, strava_id, start=START, duration=HOUR, update=False, **kwargs):
        self.load.return_value = strava_payload(start, duration, **kwargs)
        return sync_strava_activity(user, strava_id, update=update)


@override_settings(CACHES=CACHES, DEFAULT_FROM_EMAIL="from@example.com")
class AttachTests(StravaApiMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        UserProfile.objects.update_or_create(user=self.user, defaults={"opt_in_summary_email": True})
        self.patch_strava()

    def assert_attached(self, activity, strava_id):
        source = activity.sources.get(provider="strava", external_id=str(strava_id))
        self.assertEqual((source.user_id, source.canonical), (activity.user_id, False))
        self.assertIsNotNone(source.last_synced_on)

    def test_overlapping_import_is_attached_and_changes_nothing_else(self):
        upload = make_upload(self.user)
        before = Activity.objects.filter(pk=upload.pk).values().get()

        result = self.sync(self.user, "42", start=START + timedelta(minutes=24))  # 60 %

        self.assertEqual(result.pk, upload.pk)
        self.assertEqual(Activity.objects.count(), 1)
        self.assertEqual(Activity.objects.filter(pk=upload.pk).values().get(), before)
        self.assert_attached(upload, "42")
        self.streams.assert_not_called()
        self.describe.assert_not_called()
        self.write_back.assert_not_called()
        self.badges.assert_not_called()
        self.assertEqual(mail.outbox, [])

    def test_both_halves_of_a_split_day_attach(self):
        upload = make_upload(self.user, duration=7 * HOUR)

        morning = self.sync(self.user, "1", duration=3 * HOUR)
        afternoon = self.sync(self.user, "2", start=START + 4 * HOUR, duration=3 * HOUR)

        self.assertEqual({morning.pk, afternoon.pk}, {upload.pk})
        self.assert_attached(upload, "1")
        self.assert_attached(upload, "2")
        self.assertEqual(Activity.objects.count(), 1)

    def test_small_overlap_creates_a_new_activity(self):
        upload = make_upload(self.user)

        result = self.sync(self.user, "42", start=START + timedelta(minutes=36))  # 40 %

        self.assertNotEqual(result.pk, upload.pk)
        self.assertEqual(Activity.objects.get(pk=result.pk).strava_id, 42)
        self.assertFalse(upload.sources.filter(provider="strava").exists())

    def test_strava_activities_are_never_matched(self):
        first = self.sync(self.user, "1")
        second = self.sync(self.user, "2")

        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(sorted(Activity.objects.values_list("strava_id", flat=True)), [1, 2])

    def test_tie_goes_to_the_lowest_id(self):
        first = make_upload(self.user)
        make_upload(self.user)

        self.assertEqual(self.sync(self.user, "42").pk, first.pk)

    def test_another_users_activity_is_never_matched(self):
        other = User.objects.create_user("b", "b@example.com")
        theirs = make_upload(other)

        result = self.sync(self.user, "42")

        self.assertNotEqual(result.pk, theirs.pk)
        self.assertEqual(result.user_id, self.user.id)
        self.assertFalse(theirs.sources.filter(provider="strava").exists())

    def test_another_users_attached_source_is_not_used(self):
        other = User.objects.create_user("b", "b@example.com")
        theirs = make_upload(other)
        ensure_source(theirs, "strava", "42")

        self.assertIsNone(find_strava_import(self.user, "42"))
        self.assertNotEqual(self.sync(self.user, "42").pk, theirs.pk)

    def test_another_users_strava_id_is_left_alone(self):
        other = User.objects.create_user("b", "b@example.com")
        theirs = self.sync(other, "42")

        def state():
            return (
                Activity.objects.filter(pk=theirs.pk).values().get(),
                list(theirs.sources.values().order_by("pk")),
                list(theirs.laps.values_list("pk", flat=True).order_by("pk")),
            )

        before = state()
        self.load.reset_mock()
        for update in (False, True):
            for force in (False, True):
                with self.subTest(update=update, force=force):
                    with self.assertLogs("core", level="WARNING") as logs:
                        result = sync_strava_activity(self.user, "42", update=update, force=force)

                    self.assertIsNone(result)
                    self.assertIn("42", logs.output[-1])
                    self.assertEqual(state(), before)
        self.assertEqual(Activity.objects.count(), 1)
        self.load.assert_not_called()

    def test_another_users_row_created_during_the_import_is_not_moved(self):
        other = User.objects.create_user("b", "b@example.com")

        for update in (False, True):
            with self.subTest(update=update):
                Activity.objects.all().delete()

                def load(*args):
                    make_activity(other, strava_id=42)
                    return strava_payload()

                self.load.side_effect = load
                with mock.patch.object(ActivityParser, "_finalize_activity_processing") as finalize:
                    with self.assertRaises(IntegrityError):
                        sync_strava_activity(self.user, "42", update=update)

                finalize.assert_not_called()
                self.assertFalse(Activity.objects.filter(user=self.user).exists())

    def test_resync_of_an_attached_id_makes_no_strava_call(self):
        upload = make_upload(self.user)
        self.sync(self.user, "42")
        source = upload.sources.get(provider="strava")

        for update in (False, True):
            ActivitySource.objects.filter(pk=source.pk).update(last_synced_on=None)
            self.load.reset_mock()
            with self.assertNoLogs("activities", level="ERROR"):
                result = sync_strava_activity(self.user, "42", update=update)
            self.assertEqual(result.pk, upload.pk)
            self.load.assert_not_called()
            self.streams.assert_not_called()
            source.refresh_from_db()
            self.assertIsNotNone(source.last_synced_on)

    def test_an_update_of_an_attached_id_leaves_the_activity_alone(self):
        activities = {"strava": self.sync(self.user, "11"), "file": make_upload(self.user, start=START + 24 * HOUR)}
        ensure_source(activities["strava"], "strava", "22")
        ensure_source(activities["file"], "strava", "33")

        for kind, strava_id in (("strava", 22), ("file", 33)):
            for force in (False, True):
                with self.subTest(kind=kind, force=force):
                    self.load.reset_mock()

                    result = sync_strava_activity(self.user, str(strava_id), update=True, force=force)
                    sync_strava_activity_task(self.user.id, strava_id, True, force=force)

                    self.assertEqual(result.pk, activities[kind].pk)
                    self.load.assert_not_called()
                    self.assertEqual(Activity.objects.count(), 2)

    def test_an_update_of_the_own_id_still_reparses_beside_an_attached_id(self):
        activity = self.sync(self.user, "11")
        ensure_source(activity, "strava", "22")

        sync_strava_activity_task(self.user.id, 11, True)

        activity.refresh_from_db()
        self.assertEqual((activity.version, Activity.objects.count()), (2, 1))

    def test_reimport_of_a_strava_activity_does_not_attach_it_elsewhere(self):
        activity = self.sync(self.user, "42")
        make_upload(self.user)

        result = self.sync(self.user, "42", update=True)

        self.assertEqual((result.pk, result.version), (activity.pk, 2))
        self.assertEqual(Activity.objects.count(), 2)

    def test_the_user_lock_is_taken_first(self):
        with mock.patch("activities.activity_parser.lock_user_imports", wraps=sources_module.lock_user_imports) as lock:
            self.load.side_effect = lambda *args: lock.assert_called_once_with(self.user.id) or strava_payload()
            sync_strava_activity(self.user, "42")

        lock.assert_called_once_with(self.user.id)
        self.load.assert_called_once()

    def test_backfill_after_attach_creates_nothing(self):
        make_upload(self.user)
        self.sync(self.user, "42")

        self.assertEqual(count_missing_strava_sources(Activity), 0)
        self.assertEqual(backfill_strava_sources(Activity, ActivitySource), 0)

    def test_deleting_the_activity_lets_the_next_sync_import_again(self):
        make_upload(self.user).delete()
        self.assertIsNone(find_strava_import(self.user, "42"))
        result = self.sync(self.user, "42")
        self.assertEqual(Activity.objects.get(pk=result.pk).strava_id, 42)


@override_settings(CACHES=CACHES)
class SyncSkipTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        UserProfile.objects.get_or_create(user=self.user)
        self.upload = make_upload(self.user)
        ensure_source(self.upload, "strava", "42")

    def listing(self, update=False, all=False):
        activities = [SimpleNamespace(id=42, type="AlpineSki"), SimpleNamespace(id=43, type="AlpineSki")]
        with (
            mock.patch("activities.tasks.load_activities", return_value=activities),
            mock.patch("activities.tasks.drain_strava_sync_task") as drain,
        ):
            _list_and_queue_strava_activities(self.user.id, all, update)
        return drain.delay.call_args.args[1]

    def test_listing_skips_attached_ids(self):
        self.assertEqual(self.listing(), [43])

    def test_update_listing_honours_manually_modified_on_the_holding_activity(self):
        self.assertEqual(self.listing(update=True), [42, 43])
        Activity.objects.filter(pk=self.upload.pk).update(manually_modified=True)
        self.assertEqual(self.listing(update=True, all=True), [43])

    def test_drain_skips_attached_ids(self):
        with (
            mock.patch("activities.tasks.sync_strava_activity_task") as sync_task,
            mock.patch.object(drain_strava_sync_task, "apply_async"),
        ):
            drain_strava_sync_task(self.user.id, [42, 43])
        sync_task.delay.assert_called_once_with(self.user.id, 43, False, track=True)


class WebhookAttachTests(WebhookBase):
    def setUp(self):
        super().setUp()
        self.upload = make_upload(self.owner)
        ensure_source(self.upload, "strava", "999")

    def test_create_and_type_change_to_ski_are_skipped(self):
        self.post(event())
        self.post(event(aspect_type="update", updates={"type": "AlpineSki"}))
        self.assert_no_side_effects()

    def test_delete_is_queued(self):
        self.post(event(aspect_type="delete"))
        self.delete.apply_async.assert_called_once()

    def test_type_change_away_from_ski_is_queued(self):
        self.post(event(aspect_type="update", updates={"type": "Run"}))
        self.remove.apply_async.assert_called_once()
        self.sync.apply_async.assert_not_called()


@override_settings(CACHES=CACHES)
class RemovalTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        self.upload = make_upload(self.user)
        ensure_source(self.upload, "strava", "42")
        ensure_source(self.upload, "strava", "43")

    def assert_only_source_removed(self):
        self.assertTrue(Activity.objects.filter(pk=self.upload.pk).exists())
        self.assertEqual(
            sorted(self.upload.sources.values_list("provider", "external_id")),
            [("file", f"sha-{self.upload.pk}"), ("strava", "43")],
        )

    def test_strava_delete_removes_only_the_source(self):
        with mock.patch("activities.tasks.load_activity", side_effect=ObjectNotFound("gone")):
            delete_strava_activity_task(self.user.id, 42)
        self.assert_only_source_removed()

    def test_type_change_removes_only_the_source(self):
        with mock.patch("activities.tasks.load_activity", return_value=SimpleNamespace(type="Run")):
            remove_non_ski_activity_task(self.user.id, 42)
        self.assert_only_source_removed()

    def test_strava_imported_activity_is_still_deleted(self):
        activity = make_activity(self.user, strava_id=7)
        ensure_source(activity, "strava", "7", canonical=True)

        self.assertGreater(delete_strava_import(self.user, 7), 0)

        self.assertFalse(Activity.objects.filter(pk=activity.pk).exists())
        self.assertTrue(Activity.objects.filter(pk=self.upload.pk).exists())

    def test_delete_takes_the_user_lock(self):
        with mock.patch("activities.sources.lock_user_imports", wraps=sources_module.lock_user_imports) as lock:
            delete_strava_import(self.user, 42)
        lock.assert_called_once_with(self.user.id)

    def test_source_on_another_users_activity_is_not_used(self):
        other = User.objects.create_user("b", "b@example.com")
        ActivitySource.objects.filter(activity=self.upload).update(user=other)

        self.assertIsNone(find_strava_import(other, "42"))

    def test_other_users_data_is_not_touched(self):
        other = User.objects.create_user("b", "b@example.com")
        activity = make_activity(other, strava_id=7)

        self.assertEqual(delete_strava_import(other, 42), 0)
        self.assertEqual(delete_strava_import(self.user, 7), 0)

        self.assertTrue(Activity.objects.filter(pk=activity.pk).exists())
        self.assertEqual(self.upload.sources.count(), 3)


@override_settings(CACHES=CACHES)
class ParallelImportTests(StravaApiMixin, TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        self.patch_strava()

    def wait_for_blocked_lock(self):
        deadline = time.monotonic() + 10
        with connection.cursor() as cursor:
            while time.monotonic() < deadline:
                cursor.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
                if cursor.fetchone()[0]:
                    return True
                time.sleep(0.05)
        return False

    def test_same_id_twice_in_parallel(self):
        upload = make_upload(self.user)
        inside, release = threading.Event(), threading.Event()
        errors, results = [], []

        def slow_load(*args):
            inside.set()
            release.wait(10)
            return strava_payload()

        def run():
            try:
                results.append(sync_strava_activity(self.user, "42").pk)
            except Exception as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        self.load.side_effect = slow_load
        first, second = threading.Thread(target=run), threading.Thread(target=run)
        first.start()
        self.assertTrue(inside.wait(10))
        second.start()
        blocked = self.wait_for_blocked_lock()
        release.set()
        first.join(10)
        second.join(10)

        self.assertTrue(blocked)
        self.assertEqual(errors, [])
        self.assertEqual(results, [upload.pk, upload.pk])
        self.load.assert_called_once()
        self.assertEqual(upload.sources.filter(provider="strava").count(), 1)
