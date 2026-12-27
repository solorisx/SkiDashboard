"""Deleting the days of one source, for one user and for all. All days, ids and tokens are made up."""

import gzip
import hashlib
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache, caches
from django.core.management import CommandError, call_command
from django.db import OperationalError, connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from activities import polar_history, polar_sync, source_removal, tasks
from activities.delete_day import delete_day
from activities.ingest import bulk, uploads
from activities.models import (
    Activity,
    ActivitySource,
    IgnoredSource,
    Lap,
    LiftRide,
    PisteRide,
    PolarConnection,
    RideCorrection,
    StoredTrack,
    Trip,
    UploadedFile,
)
from activities.sources import ensure_source, ignored_external_ids
from activities.utils import completeness_cache
from api.tests.support import make_lap
from api.tests.test_areas import at, make_covered_area, make_lift, make_piste
from api.tests.test_gone import run
from core.models import DataDownload, DataDownloadPart, UserProfile
from osm import topology
from osm.models import Piste

from .test_area_badges import CHAIN, on_the_map
from .test_badges import DAY, WHEN, RefreshTestCase, reassign_all_badges
from .test_ride_edits import QueuedTestCase
from .test_ingest_uploads import START, imports_locked, make_activity, make_gpx, run_as_worker
from .test_polar_sync import HOUR, SyncTestCase, simple_session
from .test_process_track import admin_email_on
from .test_strava_attach import CACHES, StravaApiMixin, strava_payload
from .test_strava_quota import QuotaTestMixin

User = get_user_model()

MODELS = (
    Activity,
    ActivitySource,
    IgnoredSource,
    PolarConnection,
    RideCorrection,
    StoredTrack,
    Trip,
    UploadedFile,
    DataDownload,
    DataDownloadPart,
)


def snapshot(**filters):
    return {model.__name__: list(model.objects.filter(**filters).order_by("pk").values()) for model in MODELS}


def user_rows(user):
    models = (Activity, ActivitySource, IgnoredSource, PolarConnection, Trip, UploadedFile, DataDownload)
    return {model.__name__: list(model.objects.filter(user=user).order_by("pk").values()) for model in models}


def make_day(user, number, provider, start=None):
    """A day made from ``provider``, with a correction. A Strava day has Strava's id ``number``."""
    fields = {"strava_id": number} if provider == "strava" else {}
    activity = make_activity(user, start=start or START + timedelta(days=5 * number), **fields)
    external_id = str(number) if provider == "strava" else f"{provider}-{user.pk}-{number}"
    source = ensure_source(activity, provider, external_id, canonical=True)
    if provider == "polar":
        StoredTrack.objects.create(source=source, data=b"invented", avg_heart_rate=120)
    RideCorrection.objects.create(activity=activity, kind="lift_delete", ride_id=1, activity_version=1)
    return activity


def add_file(activity, content=None, strava_id=None):
    content = content or make_gpx(activity.start_time, name=f"File {activity.pk}")
    sha256 = hashlib.sha256(content).hexdigest()
    data = gzip.compress(content)
    return UploadedFile.objects.create(
        user=activity.user,
        sha256=sha256,
        original_name="Private name.gpx",
        data=data,
        size_bytes=len(content),
        compressed_bytes=len(data),
        status="attached",
        source=ensure_source(activity, "file", sha256),
        processed_on=START + timedelta(days=30),
        strava_id=strava_id,
    )


def make_user(name, **profile):
    user = User.objects.create_user(name, f"{name}@example.com")
    UserProfile.objects.update_or_create(user=user, defaults={"opt_in_summary_email": True, **profile})
    return user


def link_strava(user):
    user.socialaccount_set.create(provider="strava", uid=str(user.pk))


def connect_polar(user, **fields):
    values = {"access_token": "invented-a", "refresh_token": "invented-r", "expires_at": timezone.now() + HOUR}
    return PolarConnection.objects.create(user=user, **{**values, **fields})


def download(user):
    row = DataDownload.objects.create(user=user, status="ready", requested_on=timezone.now())
    DataDownloadPart.objects.create(download=row, number=1, data=b"zip", size_bytes=3)


class RemovalMixin:
    def start_patch(self, target, **kwargs):
        patcher = mock.patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def patch_queues(self):
        """Everything a removal queues."""
        self.completeness = self.start_patch("activities.source_removal.recalculate_completeness_task.delay")
        self.drain = self.start_patch("activities.source_removal.drain_strava_sync_task.delay")
        self.upload_task = self.start_patch("activities.source_removal.import_uploaded_file_task.delay")
        self.kick = self.start_patch("activities.source_removal.polar_history.kick")


@override_settings(CACHES=CACHES)
class RemoveTests(RemovalMixin, TestCase):
    def setUp(self):
        cache.clear()
        self.patch_queues()
        self.start_patch("activities.tasks.refresh_badges_task.delay")
        self.user = make_user("a")

    def remove(self, provider="polar", **kwargs):
        with self.captureOnCommitCallbacks(execute=True):
            return source_removal.remove(self.user.pk, provider, **kwargs)

    def test_only_the_days_of_the_source_go(self):
        other = make_user("b")
        for number, provider in ((1, "polar"), (2, "strava"), (3, "file")):
            make_day(self.user, number, provider)
            make_day(other, number + 10, provider)
        IgnoredSource.objects.create(user=self.user, provider="polar", external_id="deleted", start=START, end=START)
        IgnoredSource.objects.create(user=self.user, provider="strava", external_id="77")
        download(self.user)
        download(other)

        for provider, left in (("polar", {"strava", "file"}), ("strava", {"file"})):
            with self.subTest(provider):
                before = user_rows(other)
                ignored = list(IgnoredSource.objects.values().order_by("pk"))
                self.completeness.reset_mock()

                removed = self.remove(provider)

                self.assertEqual(removed.days, 1)
                providers = ActivitySource.objects.filter(user=self.user).values_list("provider", flat=True)
                self.assertEqual(set(providers), left)
                self.assertEqual(Activity.objects.filter(user=self.user).count(), len(left))
                self.assertEqual(RideCorrection.objects.filter(activity__user=self.user).count(), len(left))
                # No new ignore row, and the old ones stay
                self.assertEqual(list(IgnoredSource.objects.values().order_by("pk")), ignored)
                self.assertFalse(DataDownload.objects.filter(user=self.user).exists())
                self.assertEqual(user_rows(other), before)
                self.completeness.assert_called_once_with(user_id=self.user.pk)
        self.assertEqual(StoredTrack.objects.count(), 1)
        self.drain.assert_not_called()
        self.kick.assert_not_called()

    def test_rides_go_with_their_days_only(self):
        area = make_covered_area()
        lift, piste = make_lift(area), make_piste(area)

        def ridden(user, number, provider):
            lap = make_lap(make_day(user, number, provider))
            LiftRide.objects.create(lap=lap, aerialway=lift, timestamp=START)
            PisteRide.objects.create(lap=lap, piste=piste, timestamp=START)
            return lap.pk

        ridden(self.user, 1, "polar")
        kept = {ridden(self.user, 2, "strava"), ridden(make_user("b"), 3, "polar")}
        version = completeness_cache.user_version(self.user.pk)

        self.remove()

        for model in (LiftRide, PisteRide):
            self.assertEqual(set(model.objects.values_list("lap_id", flat=True)), kept)
        self.assertNotEqual(completeness_cache.user_version(self.user.pk), version)

    def test_an_attached_copy_goes_alone(self):
        for number, (made_from, attached) in enumerate((("strava", "polar"), ("polar", "strava"), ("file", "strava"))):
            with self.subTest(made_from=made_from, attached=attached):
                day = make_day(self.user, number + 1, made_from)
                external_id = "42" if attached == "strava" else "attached"
                ensure_source(day, attached, external_id)
                # A copy of neither: it stays
                file = add_file(day)
                before = Activity.objects.values().get(pk=day.pk)
                self.completeness.reset_mock()

                self.assertEqual(self.remove(attached).days, 0)

                self.assertEqual(Activity.objects.values().get(pk=day.pk), before)
                providers = sorted(day.sources.values_list("provider", flat=True))
                self.assertEqual(providers, sorted([made_from, "file"]))
                self.assertTrue(UploadedFile.objects.filter(pk=file.pk, status="attached").exists())
                self.assertTrue(day.corrections.exists())
                self.completeness.assert_not_called()
                day.delete()

    def test_everything_takes_the_ignore_rows_and_the_connection_of_that_user_only(self):
        other = make_user("b")
        for user in (self.user, other):
            connect_polar(user)
            make_day(user, 1, "polar")
            IgnoredSource.objects.create(user=user, provider="polar", external_id="deleted")
        before = user_rows(other)

        removed = self.remove(everything=True)

        self.assertEqual(removed.days, 1)
        self.assertFalse(IgnoredSource.objects.filter(user=self.user).exists())
        self.assertFalse(PolarConnection.objects.filter(user=self.user).exists())
        self.assertEqual(user_rows(other), before)

    def test_an_id_on_a_day_that_stays_goes_with_its_attached_copy(self):
        day = make_day(self.user, 1, "file")
        ensure_source(day, "strava", "42")
        Activity.objects.filter(pk=day.pk).update(strava_id=42, strava_description_updated=True)

        self.assertEqual(self.remove("strava").days, 0)

        day.refresh_from_db()
        self.assertEqual((day.strava_id, day.strava_description_updated), (None, False))

    def test_a_strava_day_from_before_there_were_sources_goes(self):
        make_activity(self.user, strava_id=42)

        self.assertEqual(source_removal.day_count(self.user.pk, "strava"), 1)
        self.assertEqual(source_removal.day_count(self.user.pk, "polar"), 0)
        self.assertEqual(self.remove("strava").days, 1)
        self.assertFalse(Activity.objects.exists())

    def test_trips_are_clustered_again(self):
        with self.captureOnCommitCallbacks(execute=True):
            make_day(self.user, 1, "polar", start=START)
            stays = make_day(self.user, 2, "strava", start=START + timedelta(days=1))
            make_day(self.user, 3, "polar", start=START + timedelta(days=20))
        self.assertEqual(Trip.objects.count(), 2)

        self.remove()

        trip = Trip.objects.get()
        self.assertEqual(list(trip.activities.all()), [stays])
        self.assertEqual(trip.start_date, stays.start_time.date())

    def test_while_it_is_connected_nothing_happens(self):
        link_strava(self.user)
        connect_polar(self.user, reconnect=True)
        for number, provider in ((1, "polar"), (2, "strava")):
            make_day(self.user, number, provider)
        download(self.user)
        before = snapshot()

        for provider in ("polar", "strava"):
            self.assertIsNone(self.remove(provider))

        self.assertEqual(snapshot(), before)
        self.completeness.assert_not_called()

    def test_connected_while_the_days_went_nothing_is_deleted(self):
        make_day(self.user, 1, "polar")
        download(self.user)
        before = snapshot()

        with mock.patch.object(source_removal, "is_connected", side_effect=[False, True]):
            self.assertIsNone(self.remove())

        self.assertEqual(snapshot(), before)
        self.completeness.assert_not_called()

    def test_an_error_in_the_middle_changes_nothing(self):
        day = make_day(self.user, 1, "polar")
        add_file(day)
        make_day(self.user, 2, "polar")
        download(self.user)
        before = snapshot()
        delete, calls = Activity.delete, []

        def fails_at_the_second(activity):
            calls.append(activity)
            if len(calls) == 2:
                raise OperationalError("lost")
            return delete(activity)

        with mock.patch.object(Activity, "delete", fails_at_the_second), self.assertRaises(OperationalError):
            self.remove()

        self.assertEqual((snapshot(), len(calls)), (before, 2))
        self.completeness.assert_not_called()

    def test_only_the_two_sources_and_everything_only_for_polar(self):
        for provider, everything in (("file", False), ("strava", True)):
            with self.assertRaises(ValueError):
                source_removal.remove(self.user.pk, provider, everything=everything)

    def test_a_user_who_is_gone(self):
        self.assertIsNone(source_removal.remove(10**9, "polar"))

    def test_a_file_comes_back_with_the_strava_id_only_without_strava(self):
        link_strava(self.user)
        day = make_day(self.user, 1, "polar")
        ensure_source(day, "strava", "42")
        add_file(day)
        with admin_email_on():
            self.remove()

        back = Activity.objects.get()
        sources = sorted(back.sources.values_list("provider", "external_id", "canonical"))
        self.assertEqual([row[0] for row in sources], ["file", "strava"])
        self.assertEqual(sources[1][1], "42")
        self.assertEqual(UploadedFile.objects.get().status, "done")
        self.assertEqual(mail.outbox, [])
        self.drain.assert_not_called()
        self.assertFalse(IgnoredSource.objects.exists())

    def test_of_stravas_days_no_id_is_handed_to_the_file(self):
        connect_polar(self.user)
        day = make_day(self.user, 1, "strava")
        add_file(day, strava_id=1)
        ensure_source(day, "polar", "attached")

        self.remove("strava")

        back = Activity.objects.get()
        self.assertIsNone(back.strava_id)
        self.assertEqual(list(back.sources.values_list("provider", flat=True)), ["file"])
        self.assertIsNone(UploadedFile.objects.get().strava_id)
        # The file is the copy: Polar's history is not started again
        self.kick.assert_not_called()

    def test_a_file_keeps_only_an_id_that_its_day_holds(self):
        # The id of the first file is another day's, that of the second was deleted by the user
        day = make_day(self.user, 1, "polar")
        ensure_source(day, "strava", "6")
        for number, strava_id in enumerate((7, 8)):
            add_file(day, make_gpx(day.start_time, name=f"File {number}"), strava_id)
        make_day(self.user, 7, "strava")
        IgnoredSource.objects.create(user=self.user, provider="strava", external_id="8")

        self.remove()

        back = Activity.objects.exclude(strava_id=7).get()
        self.assertEqual(back.sources.get(provider="strava").external_id, "6")
        self.assertEqual(sorted(back.sources.values_list("provider", flat=True)), ["file", "file", "strava"])

    def test_a_file_that_cannot_be_read_leaves_the_day_to_its_other_copy(self):
        link_strava(self.user)
        day = make_day(self.user, 1, "polar")
        ensure_source(day, "strava", "42")
        add_file(day, b"not a track")

        self.remove()

        self.assertFalse(Activity.objects.exists())
        self.drain.assert_called_once_with(self.user.pk, [42], track=False, quiet=True)

    def test_a_file_that_cannot_be_read_leaves_the_day_to_polar(self):
        row = connect_polar(self.user, history_from=timezone.now().date())
        cache.set(polar_history.user_key(self.user.pk), "window")
        day = make_day(self.user, 1, "strava")
        ensure_source(day, "polar", "attached")
        add_file(day, b"not a track")

        self.remove("strava")

        row.refresh_from_db()
        self.assertIsNone(row.history_from)
        self.assertIsNone(cache.get(polar_history.user_key(self.user.pk)))
        self.kick.assert_called_once_with()

    def test_a_file_that_has_to_wait_goes_to_the_upload_task(self):
        day = make_day(self.user, 1, "polar")
        file = add_file(day)

        with mock.patch.object(source_removal, "import_upload", side_effect=uploads.ImportsRunning):
            self.remove()

        self.upload_task.assert_called_once_with(file.pk)
        self.assertEqual(list(source_removal.waiting_files().values_list("pk", flat=True)), [file.pk])

    def test_files_left_by_a_stopped_run_are_imported_by_the_next_removal(self):
        add_file(make_day(self.user, 1, "polar"))
        with mock.patch.object(source_removal, "bring_back", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.remove()
        self.assertEqual((Activity.objects.count(), source_removal.waiting_files().count()), (0, 1))

        self.remove()

        self.assertEqual((Activity.objects.count(), source_removal.waiting_files().count()), (1, 0))


@override_settings(CACHES=CACHES, DEFAULT_FROM_EMAIL="from@example.com")
class CopiesTests(QuotaTestMixin, StravaApiMixin, SyncTestCase):
    """A day with another copy comes back once, without mail: Strava and Polar are stood in for, the tasks run."""

    def setUp(self):
        super().setUp()
        UserProfile.objects.filter(user=self.user).update(opt_in_summary_email=True)
        link_strava(self.user)
        self.patch_strava()
        self.load.return_value = strava_payload(self.start, duration=HOUR)
        self.description = self.start_patch("activities.tasks.update_strava_description_task.delay")
        self.start_patch("activities.source_removal.recalculate_completeness_task.delay")
        # The imports that the drain queues run at once
        self.imports = self.start_patch(
            "activities.tasks.sync_strava_activity_task.delay", side_effect=tasks.sync_strava_activity_task
        )
        self.start_patch("activities.tasks.drain_strava_sync_task.delay", side_effect=tasks.drain_strava_sync_task)

    def assert_once_and_quiet(self, provider):
        day = Activity.objects.get()
        self.assertEqual(day.sources.get(canonical=True).provider, provider)
        self.mail.assert_not_called()
        self.description.assert_not_called()
        self.write_back.assert_not_called()
        self.assertEqual(mail.outbox, [])
        return day

    def polar_day(self, file=False, strava=False):
        self.connection.delete()
        day = make_day(self.user, 1, "polar", start=self.start)
        if file:
            add_file(day)
        if strava:
            ensure_source(day, "strava", "42")
        return day

    def test_a_polar_day_with_a_file(self):
        self.polar_day(file=True)
        source_removal.remove(self.user.pk, "polar")
        self.assert_once_and_quiet("file")
        self.load.assert_not_called()

    def test_a_polar_day_with_only_strava(self):
        self.polar_day(strava=True)
        source_removal.remove(self.user.pk, "polar")
        self.assertEqual(self.assert_once_and_quiet("strava").strava_id, 42)

    def test_a_polar_day_with_a_file_and_strava(self):
        self.polar_day(file=True, strava=True)
        source_removal.remove(self.user.pk, "polar")
        day = self.assert_once_and_quiet("file")
        self.assertEqual(day.sources.get(provider="strava").external_id, "42")
        self.load.assert_not_called()

    def test_a_strava_day_with_a_file(self):
        self.user.socialaccount_set.all().delete()
        add_file(make_day(self.user, 1, "strava", start=self.start))
        source_removal.remove(self.user.pk, "strava")
        self.assert_once_and_quiet("file")

    def test_a_strava_day_with_polar(self):
        self.user.socialaccount_set.all().delete()
        day = make_day(self.user, 1, "strava", start=self.start)
        ensure_source(day, "polar", "session-1")
        self.sessions = [simple_session(1, self.start)]
        PolarConnection.objects.update(history_from=timezone.now().date())

        source_removal.remove(self.user.pk, "strava")

        self.assertIsNone(self.row().history_from)
        self.steps.assert_called_once()
        tasks.polar_history_step_task(self.steps.call_args[0][0][0])  # lists
        tasks.polar_history_step_task(self.steps.call_args[0][0][0])  # imports
        self.assert_once_and_quiet("polar")

    def test_polar_connected_again_brings_the_days_but_not_those_deleted_one_by_one(self):
        self.sessions = [simple_session(1, self.start), simple_session(2, self.start - timedelta(days=3))]
        self.look_until_done()
        deleted = ActivitySource.objects.get(external_id="session-2").activity
        self.assertTrue(delete_day(self.user, deleted.pk))
        self.row().delete()

        source_removal.remove(self.user.pk, "polar")
        self.assertFalse(Activity.objects.exists())
        self.make_connection(expires_in=HOUR)
        self.look_until_done()

        self.assertEqual([row[1] for row in self.sources()], ["session-1"])

    def test_strava_connected_again_brings_the_days_but_not_those_deleted_one_by_one(self):
        make_day(self.user, 1, "strava", start=self.start)
        deleted = make_day(self.user, 2, "strava", start=self.start - timedelta(days=3))
        self.assertTrue(delete_day(self.user, deleted.pk))
        self.user.socialaccount_set.all().delete()

        source_removal.remove(self.user.pk, "strava")
        link_strava(self.user)

        self.assertEqual(ignored_external_ids(self.user, "strava"), {"2"})
        listed = [SimpleNamespace(id=n, type="AlpineSki", private=False, visibility="everyone") for n in (1, 2)]
        with (
            mock.patch("activities.tasks.load_activities", return_value=listed),
            mock.patch("activities.tasks.drain_strava_sync_task.delay") as drain,
        ):
            tasks.parse_strava_activities_task(self.user.pk, all=True)
        self.assertEqual(drain.call_args[0][1], [1])


class DrainTests(TestCase):
    def test_quiet_is_passed_on_to_each_import(self):
        user = make_user("a")
        with (
            mock.patch("activities.tasks.sync_strava_activity_task.delay") as one,
            mock.patch("activities.tasks.drain_strava_sync_task.apply_async") as rest,
        ):
            tasks.drain_strava_sync_task(user.pk, [1, 2], False, track=False, quiet=True)
        one.assert_called_once_with(user.pk, 1, False, track=False, quiet=True)
        self.assertEqual(rest.call_args.kwargs["kwargs"], {"track": False, "quiet": True})


@override_settings(CACHES=CACHES)
class TaskTests(RemovalMixin, TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.patch_queues()
        self.start_patch("activities.tasks.refresh_badges_task.delay")
        self.queued = self.start_patch("activities.tasks.remove_source_task.delay")
        self.user = make_user("a")
        make_day(self.user, 1, "polar")

    def run_task(self, retries=0):
        """One run as a worker does it. What ``retry`` queued, or None."""
        task = tasks.remove_source_task
        task.push_request(args=[self.user.pk, "polar"], kwargs={}, called_directly=False, id="test", retries=retries)
        try:
            with mock.patch.object(task, "apply_async") as again:
                try:
                    task.run(self.user.pk, "polar")
                except tasks.Retry:
                    return again.call_args[1]["countdown"]
            again.assert_not_called()
            return None
        finally:
            task.pop_request()

    def test_queued_and_done(self):
        source_removal.queue(self.user.pk, "polar")

        self.queued.assert_called_once_with(self.user.pk, "polar")
        self.assertTrue(source_removal.is_removing(self.user.pk, "polar"))
        self.assertIsNone(self.run_task())
        self.assertFalse(source_removal.is_removing(self.user.pk, "polar"))
        self.assertFalse(Activity.objects.exists())

    def test_queuing_that_fails_leaves_no_key(self):
        self.queued.side_effect = OSError("broker")
        with self.assertRaises(OSError):
            source_removal.queue(self.user.pk, "polar")
        self.assertFalse(source_removal.is_removing(self.user.pk, "polar"))

    def test_it_waits_for_a_running_import(self):
        source_removal.queue(self.user.pk, "polar")
        before = snapshot()

        with imports_locked(self.user.pk), mock.patch.object(source_removal, "LOCK_TIMEOUT", "100ms"):
            self.assertEqual(self.run_task(), 60)
            self.assertEqual(snapshot(), before)
            self.assertTrue(source_removal.is_removing(self.user.pk, "polar"))
            self.assertEqual(self.run_task(retries=29), 60)
            with self.assertLogs("activities.tasks", "ERROR") as logs:
                self.assertIsNone(self.run_task(retries=30))

        self.assertIn("OperationalError", logs.output[0])
        self.assertEqual(snapshot(), before)
        self.assertFalse(source_removal.is_removing(self.user.pk, "polar"))
        source_removal.queue(self.user.pk, "polar")  # asked for again
        self.assertIsNone(self.run_task())
        self.assertFalse(Activity.objects.exists())

    def test_another_error_is_logged_by_its_type_only(self):
        source_removal.queue(self.user.pk, "polar")

        with mock.patch.object(source_removal, "remove", side_effect=ValueError("Private name")):
            with self.assertLogs("activities.tasks", "ERROR") as logs:
                self.assertIsNone(self.run_task())

        self.assertNotIn("Private name", logs.output[0])
        self.assertIsNone(logs.records[0].exc_info)
        self.assertFalse(source_removal.is_removing(self.user.pk, "polar"))

    def test_a_file_whose_user_is_importing_comes_from_the_upload_task(self):
        day = Activity.objects.get()
        file = add_file(day)
        bring_back = source_removal.bring_back

        def locked(removed):
            with imports_locked(removed.user_id):
                bring_back(removed)

        with mock.patch.object(source_removal, "bring_back", side_effect=locked):
            source_removal.remove(self.user.pk, "polar")
        self.upload_task.assert_called_once_with(file.pk)
        run_as_worker(tasks.import_uploaded_file_task, file.pk)

        self.assertEqual(Activity.objects.get().sources.get().provider, "file")


@override_settings(CACHES=CACHES)
class KeptFileTests(RemovalMixin, TestCase):
    """A file of a removed day can be its only copy: a failure of ours never empties it."""

    def setUp(self):
        cache.clear()
        self.patch_queues()
        self.start_patch("activities.tasks.refresh_badges_task.delay")
        self.again = self.start_patch("activities.tasks.import_uploaded_file_task.delay")
        self.user = make_user("a")
        day = make_day(self.user, 1, "polar")
        self.file = add_file(day)
        self.data = bytes(self.file.data)

    def remove(self):
        with self.captureOnCommitCallbacks(execute=True):
            source_removal.remove(self.user.pk, "polar")

    def row(self):
        self.file.refresh_from_db()
        return self.file.status, bytes(self.file.data)

    def tick(self, hours=2):
        """A sync tick, ``hours`` after the file was kept and past the gap of the last queuing."""
        UploadedFile.objects.filter(status="pending").update(processed_on=timezone.now() - timedelta(hours=hours))
        again = cache.get(uploads.REQUEUE_KEY) or {}
        old = timezone.now() - timedelta(days=1)
        cache.set(uploads.REQUEUE_KEY, {pk: (tries, old) for pk, (tries, _) in again.items()}, None)
        uploads.requeue_lost()

    def fail(self):
        with mock.patch.object(uploads, "parse_activity_file", side_effect=MemoryError):
            self.remove()

    def send_again(self, **kwargs):
        content = gzip.decompress(self.data)
        with self.captureOnCommitCallbacks(execute=True):
            result = uploads.store_upload(self.user, "again.gpx", content, **kwargs)
        self.assertEqual(result.status, uploads.QUEUED)
        uploads.import_upload(result.upload.pk)
        return UploadedFile.objects.get()

    def test_a_failure_of_ours_keeps_the_file_and_does_not_try_it_again(self):
        failures = (
            ("parse_activity_file", MemoryError),
            ("parse_activity_file", uploads.SoftTimeLimitExceeded),
            ("process_track", OSError),
        )
        with mock.patch.object(source_removal, "bring_back"):
            self.remove()
        for name, error in failures:
            with self.subTest(name=name, error=error.__name__):
                UploadedFile.objects.update(status="pending")
                with mock.patch.object(uploads, name, side_effect=error):
                    uploads.import_upload(self.file.pk)
                self.assertEqual(self.row(), ("failed", self.data))
                self.assertFalse(Activity.objects.exists())
                self.assertEqual(bulk.progress(self.user)["failed"], 1)
                self.tick(hours=25)
                self.again.assert_not_called()

    def test_the_same_file_sent_again_takes_the_place_of_the_failed_one(self):
        self.fail()
        UploadedFile.objects.update(strava_id=77)

        row = self.send_again()

        self.assertEqual((row.status, row.strava_id), ("done", 77))
        self.assertEqual(Activity.objects.count(), 1)

    @override_settings(BULK_IMPORT_ENABLED=True)
    def test_sent_again_in_bulk_it_takes_the_place_too(self):
        self.fail()

        row = self.send_again(bulk=uploads.BulkDetails(strava_id=78))

        self.assertEqual((row.status, row.strava_id), ("done", 78))

    def test_a_day_deleted_while_its_file_waits_stays_deleted(self):
        with mock.patch.object(source_removal, "bring_back"):
            self.remove()
        start = START + timedelta(days=5)
        back = make_activity(self.user, start=start)  # the day came from elsewhere, and the user deleted it
        ensure_source(back, "strava", "5", canonical=True)
        self.assertTrue(delete_day(self.user, back.pk))

        uploads.import_upload(self.file.pk)

        self.assertEqual(self.row(), ("failed", b""))
        self.assertFalse(Activity.objects.exists())

    def test_a_short_recording_of_that_day_deleted_meanwhile_does_not_hold_it_back(self):
        with mock.patch.object(source_removal, "bring_back"):
            self.remove()
        start = START + timedelta(days=5)
        IgnoredSource.objects.create(
            user=self.user, provider="strava", external_id="5", start=start, end=start + timedelta(minutes=20)
        )

        uploads.import_upload(self.file.pk)

        self.assertEqual(self.row(), ("done", self.data))

    def test_a_deleted_day_that_is_here_again_takes_the_file(self):
        with mock.patch.object(source_removal, "bring_back"):
            self.remove()
        start = START + timedelta(days=5)
        IgnoredSource.objects.create(
            user=self.user, provider="strava", external_id="5", start=start, end=start + timedelta(minutes=100)
        )
        here = make_activity(self.user, start=start)

        uploads.import_upload(self.file.pk)

        self.assertEqual(self.row(), ("attached", self.data))
        self.assertEqual(Activity.objects.get(), here)

    def test_a_day_deleted_before_its_file_was_kept_does_not_hold_it_back(self):
        start = START + timedelta(days=5)
        IgnoredSource.objects.create(
            user=self.user, provider="strava", external_id="5", start=start, end=start + timedelta(hours=1)
        )

        self.remove()

        self.assertEqual(self.row()[0], "done")

    def test_a_file_that_kills_the_worker_is_tried_three_times_and_kept(self):
        with mock.patch.object(source_removal, "bring_back"):  # the first try, lost with its worker
            self.remove()
        uploads.requeue_lost()
        self.again.assert_not_called()

        for _ in range(2):
            self.tick()
        self.assertEqual(self.again.call_args_list, [mock.call(self.file.pk)] * 2)
        self.assertEqual(self.row(), ("pending", self.data))
        self.tick()

        self.assertEqual(self.row(), ("failed", self.data))
        self.tick(hours=25)
        self.assertEqual(self.again.call_count, 2)

    @override_settings(BULK_IMPORT_ENABLED=True)
    def test_with_the_bulk_import_on_its_chain_looks_after_it(self):
        with mock.patch.object(source_removal, "bring_back"):
            self.remove()

        self.tick()

        self.again.assert_not_called()

    def test_one_row_that_fails_does_not_stop_the_others(self):
        add_file(make_day(self.user, 2, "polar"))
        with mock.patch.object(source_removal, "bring_back"):
            self.remove()
        with mock.patch.object(uploads, "_give_up", side_effect=[ValueError("Private name"), None]) as give_up:
            cache.set(uploads.REQUEUE_KEY, {row.pk: (2, None) for row in UploadedFile.objects.all()}, None)
            with self.assertLogs("activities.ingest.uploads", "ERROR") as logs:
                self.tick()
        self.assertEqual(give_up.call_count, 2)
        self.assertNotIn("Private name", "".join(logs.output))

    def test_a_file_that_cannot_be_read_is_emptied(self):
        with mock.patch.object(uploads, "parse_activity_file", side_effect=uploads.FileParseError("made up")):
            self.remove()
        self.assertEqual(self.row(), ("failed", b""))

    def test_a_new_upload_that_fails_is_emptied_as_before(self):
        self.remove()
        UploadedFile.objects.update(status="pending", processed_on=None, source=None)
        with mock.patch.object(uploads, "parse_activity_file", side_effect=MemoryError):
            uploads.import_upload(self.file.pk)
        self.assertEqual(self.row(), ("failed", b""))

    def test_cancelling_waiting_imports_leaves_it_waiting_and_it_is_read_later(self):
        with mock.patch.object(source_removal, "bring_back"):
            self.remove()

        self.assertEqual(bulk.cancel_waiting(self.user), 0)

        self.assertEqual(self.row(), ("pending", self.data))
        uploads.import_upload(self.file.pk)
        self.assertEqual(self.row()[0], "done")
        self.assertTrue(Activity.objects.exists())

    @override_settings(BULK_IMPORT_ENABLED=True)
    def test_the_bulk_import_gives_up_without_emptying_it(self):
        with mock.patch.object(source_removal, "bring_back"):
            self.remove()
        new = add_file(make_day(self.user, 2, "polar"))
        UploadedFile.objects.filter(pk=new.pk).update(status="pending", bulk=True, source=None, processed_on=None)
        for pk, kept in ((self.file.pk, self.data), (new.pk, b"")):
            cache.set(bulk.ATTEMPT_KEY, {"pk": pk, "tries": bulk.MAX_TRIES, "held": {}})
            bulk._import_next(0)
            row = UploadedFile.objects.get(pk=pk)
            self.assertEqual((row.status, bytes(row.data)), ("failed", kept))


@override_settings(CACHES=CACHES)
class CommandTests(RemovalMixin, TestCase):
    def setUp(self):
        cache.clear()
        self.patch_queues()
        self.start_patch("activities.tasks.refresh_badges_task.delay")
        self.user = make_user("a")

    def command(self, *args):
        out = StringIO()
        with self.captureOnCommitCallbacks(execute=True):
            call_command("remove_source_data", "polar", *args, stdout=out, stderr=out)
        return out.getvalue()

    def numbers(self, *args):
        lines = [line.rsplit(": ", 1) for line in self.command(*args).splitlines() if ": " in line]
        return {label: int(number) for label, number in lines}

    def keys(self, user):
        keys = [key % user.pk for key in source_removal.POLAR_USER_KEYS]
        return [*keys, source_removal.REMOVING_KEY % (user.pk, "polar")]

    def test_only_polar(self):
        with self.assertRaises(CommandError):
            call_command("remove_source_data", "strava")

    def test_without_the_flag_it_only_counts_and_a_second_apply_finds_nothing(self):
        other = make_user("b")
        day = make_day(other, 9, "strava")
        add_file(day)
        download(other)
        IgnoredSource.objects.create(user=other, provider="strava", external_id="8")
        before = user_rows(other)
        # Only connected, never a day: its download names the connection
        connected = make_user("c")
        connect_polar(connected)
        download(connected)

        connect_polar(self.user)
        link_strava(self.user)
        make_day(self.user, 1, "polar")
        kept = make_day(self.user, 2, "polar")
        add_file(kept)
        ensure_source(make_day(self.user, 3, "strava"), "polar", "attached")
        download(self.user)

        def note(provider, external_id, days, user=self.user):
            start = START + timedelta(days=days)
            return IgnoredSource.objects.create(
                user=user, provider=provider, external_id=external_id, start=start, end=start + timedelta(hours=5)
            )

        note("polar", "p", 40)
        same_day, other_day = note("strava", "4", 40), note("strava", "5", 41)
        keys = [polar_sync.PAUSE_KEY, polar_history.CHAIN_KEY, polar_history.LAST_KEY]
        keys += [*self.keys(self.user), *self.keys(connected)]
        cache.set_many(dict.fromkeys([*keys, "other"], 1))
        rows = snapshot()

        counted = {"Connections": 2, "Days": 2, "Attached copies": 1, "Deleted days noted": 1}
        self.assertEqual(self.numbers(), counted)
        self.assertEqual(snapshot(), rows)
        self.assertEqual(len(cache.get_many(keys)), len(keys))

        with self.assertLogs("activities", "INFO") as logs:
            out = self.command("--apply")

        self.assertFalse(PolarConnection.objects.exists())
        self.assertFalse(ActivitySource.objects.filter(provider="polar").exists())
        self.assertFalse(StoredTrack.objects.exists())
        self.assertFalse(IgnoredSource.objects.filter(provider="polar").exists())
        self.assertFalse(DataDownload.objects.exclude(user=other).exists())
        self.assertEqual(cache.get_many([*keys, "other"]), {"other": 1})
        times = {row.pk: (row.start is None, row.end is None) for row in IgnoredSource.objects.all()}
        self.assertEqual((times[same_day.pk], times[other_day.pk]), ((True, True), (False, False)))
        self.assertEqual(user_rows(other), before)
        # The file day is back, the Strava day stayed
        self.assertEqual(Activity.objects.filter(user=self.user).count(), 2)
        for private in ("example.com", "Private name", "Existing", "2026", "invented", "polar-"):
            self.assertNotIn(private, out + "".join(logs.output))

        rows = snapshot()
        self.assertEqual(self.numbers("--apply"), dict.fromkeys(counted, 0))
        self.assertEqual(snapshot(), rows)

    def test_all_data_goes_before_the_first_file_is_imported(self):
        second = make_user("b")
        for user in (self.user, second):
            connect_polar(user)
            add_file(make_day(user, user.pk, "polar"))
        remove, bring_back, order = source_removal.remove, source_removal.bring_back, []

        def removing(user_id, *args, **kwargs):
            self.assertFalse(PolarConnection.objects.exists())
            order.append("remove")
            return remove(user_id, *args, **kwargs)

        def bringing(removed):
            order.append("bring")
            bring_back(removed)

        with (
            mock.patch.object(source_removal, "remove", side_effect=removing),
            mock.patch.object(source_removal, "bring_back", side_effect=bringing),
        ):
            self.command("--apply")

        self.assertEqual(order, ["remove", "remove", "bring", "bring"])
        self.assertEqual(Activity.objects.count(), 2)

    def test_files_left_by_an_earlier_run_are_imported(self):
        add_file(make_day(self.user, 1, "polar"))
        with mock.patch.object(source_removal, "bring_back"):
            self.command("--apply")
        self.assertFalse(Activity.objects.exists())

        self.command("--apply")

        self.assertEqual(Activity.objects.count(), 1)


@override_settings(CACHES=CACHES)
class CommandLockTests(RemovalMixin, TransactionTestCase):
    def test_a_running_import_leaves_that_user_only_and_exits_with_1(self):
        cache.clear()
        self.patch_queues()
        self.start_patch("activities.tasks.refresh_badges_task.delay")
        busy, free = make_user("a"), make_user("b")
        kept = make_day(busy, 1, "polar")
        connect_polar(busy)
        make_day(free, 2, "polar")

        with imports_locked(busy.pk), mock.patch.object(source_removal, "LOCK_TIMEOUT", "100ms"):
            with self.assertRaises(CommandError) as raised:
                call_command("remove_source_data", "polar", "--apply", stdout=StringIO(), stderr=StringIO())

        self.assertEqual(raised.exception.returncode, 1)
        self.assertEqual(list(Activity.objects.all()), [kept])
        self.assertFalse(PolarConnection.objects.exists())  # it needs no import lock
        self.assertFalse(Lap.objects.exists())

        call_command("remove_source_data", "polar", "--apply", stdout=StringIO())
        self.assertFalse(Activity.objects.exists())


class BadgeTests(RefreshTestCase):
    def test_a_first_visit_moves_to_the_next_day(self):
        first, second = self._activity(WHEN, self.lifts[:2]), self._activity(WHEN + 7 * DAY, self.lifts[1:3])
        ensure_source(first, "polar", "invented", canonical=True)
        reassign_all_badges(self.user)
        self.assertIn("FIRST_SKI_AREA", self._keys(first))

        with (
            self.captureOnCommitCallbacks(execute=True),
            mock.patch("activities.source_removal.recalculate_completeness_task.delay"),
        ):
            source_removal.remove(self.user.pk, "polar")

        self.assertEqual(Activity.objects.get(), second)
        self.assertIn("FIRST_SKI_AREA", self._keys(second))
        self._assert_settled()


class CacheRowTests(RemovalMixin, TransactionTestCase):
    """With the database cache of production, which the other tests here replace."""

    def test_an_import_that_holds_the_users_cached_results_is_waited_for_before_anything_goes(self):
        cache.clear()
        self.patch_queues()
        self.start_patch("activities.tasks.refresh_badges_task.delay")
        user = make_user("a")
        make_day(user, 1, "polar")
        completeness_cache.bump(user.pk)
        before = snapshot()
        other = connection.copy()
        self.addCleanup(other.close)
        other.set_autocommit(False)
        key = caches["default"].make_key(completeness_cache._version_key(user.pk))
        with other.cursor() as cursor:
            cursor.execute(f"SELECT 1 FROM {caches['default']._table} WHERE cache_key = %s FOR UPDATE", [key])
            self.assertIsNotNone(cursor.fetchone())
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout = '5s'")  # so that this can't hang without the lock
        try:
            with mock.patch.object(source_removal, "LOCK_TIMEOUT", "100ms"):
                with self.assertRaises(OperationalError):
                    source_removal.remove(user.pk, "polar")
        finally:
            other.rollback()
            with connection.cursor() as cursor:
                cursor.execute("RESET lock_timeout")

        self.assertEqual(snapshot(), before)


class PisteBadgeTests(QueuedTestCase):
    """Badges of counted pistes of a day that stays, after the days of a source are removed."""

    def removed(self, day):
        ensure_source(day, "polar", f"invented-{day.pk}", canonical=True)
        with (
            self.queued(),
            mock.patch("activities.source_removal.recalculate_completeness_task.delay"),
        ):
            source_removal.remove(self.user.pk, "polar")

    def test_a_badge_that_the_removed_rides_were_needed_for_goes(self):
        ways = [self.way(number) for number in range(3)]
        lost = self.day(at(2026, 1, 1), ways[:2])
        holder = self.day(at(2026, 1, 2), ways[2:])
        self.judge()
        self.assertEqual(self.held()["PISTES:100"], holder.pk)

        self.removed(lost)

        self.assertNotIn("PISTES:100", self.held())
        self.assertNotIn("BLUE", self.held())

    def test_a_badge_that_the_removed_rides_would_not_keep_today_stays(self):
        ways = [run(self.area, None, start, end, piste_difficulty="easy") for start, end in CHAIN]
        on_the_map(*ways)
        holder = self.day(at(2026, 1, 1), ways[:1])
        lost = self.day(at(2026, 1, 2), ways[1:2])
        self.judge()
        self.assertEqual(self.held()["PISTES:100"], holder.pk)
        # One piste, ridden, becomes four, of which the two days rode two
        for way in ways:
            Piste.objects.filter(pk=way.pk).update(name=f"Piste {way.pk}")
        topology.bump_map()

        self.removed(lost)

        held = self.held()
        self.assertEqual(held["PISTES:100"], holder.pk)
        self.assertNotIn("PISTES:50", held)
