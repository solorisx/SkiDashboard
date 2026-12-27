"""Taking all of Polar's data out, and bringing back the days that have another copy. All days are made up."""

import gzip
import hashlib
import threading
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.db import OperationalError, connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from stravalib.exc import ObjectNotFound

from activities import polar_removal
from activities.ingest import uploads
from activities.models import (
    Activity,
    ActivitySource,
    IgnoredSource,
    Lap,
    PolarConnection,
    RideCorrection,
    StoredTrack,
    Trip,
    UploadedFile,
)
from activities.sources import ensure_source, ignored_external_ids, lock_user_imports
from core.account_deletion import delete_account
from core.models import DataDownload, DataDownloadPart, UserProfile

from .test_badges import DAY, WHEN, RefreshTestCase, reassign_all_badges
from .test_ingest_uploads import START, imports_locked, make_activity, make_gpx
from .test_process_track import admin_email_on
from .test_restore import fault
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
KEYS = ("zz-polar:look:%s", "zz-polar:history:%s")


def snapshot():
    return {model.__name__: list(model.objects.order_by("pk").values()) for model in MODELS}


def make_polar(activity, number=1):
    source = ensure_source(activity, "polar", f"polar-{activity.pk}-{number}", canonical=True)
    StoredTrack.objects.create(source=source, data=b"invented", avg_heart_rate=120)
    RideCorrection.objects.create(activity=activity, kind="lift_delete", ride_id=1, activity_version=1)
    return activity


class RemovalMixin(QuotaTestMixin, StravaApiMixin):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.user = self.make_user("a")
        self.user.socialaccount_set.create(provider="strava", uid="1")
        self.patch_strava()
        self.completeness = self.start_patch("activities.polar_removal.recalculate_completeness_task.delay")
        self.start_patch("activities.tasks.refresh_badges_task.delay")

    def make_user(self, name):
        user = User.objects.create_user(name, f"{name}@example.com")
        UserProfile.objects.update_or_create(user=user, defaults={"opt_in_summary_email": True})
        return user

    def polar_day(self, days=0, user=None, files=(), strava=()):
        """A day from Polar, ``days`` after START. ``files`` are the Strava ids of its files, or None."""
        start = START + timedelta(days=days)
        activity = make_polar(make_activity(user or self.user, start=start))
        for number, strava_id in enumerate(files):
            self.add_file(activity, make_gpx(start, name=f"File {number}"), strava_id)
        for strava_id in strava:
            ensure_source(activity, "strava", str(strava_id))
        return activity

    def add_file(self, activity, content, strava_id=None):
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

    def connect(self, user=None):
        return PolarConnection.objects.create(
            user=user or self.user, access_token="invented-a", refresh_token="invented-r", expires_at=timezone.now()
        )

    def download(self, user, status):
        row = DataDownload.objects.create(user=user, status=status, requested_on=timezone.now())
        DataDownloadPart.objects.create(download=row, number=1, data=b"zip", size_bytes=3)

    def command(self, *args):
        out = StringIO()
        with self.captureOnCommitCallbacks(execute=True):
            call_command("remove_polar_data", *args, stdout=out)
        return out.getvalue()

    def numbers(self, *args):
        lines = [line.rsplit(": ", 1) for line in self.command(*args).splitlines() if ": " in line]
        return {label.strip(): int(number) for label, number in lines}

    def kept_rows(self):
        rows = IgnoredSource.objects.filter(provider="strava", ignored_on=polar_removal.KEPT_ON, start=None, end=None)
        return sorted(rows.values_list("external_id", flat=True))

    def waiting_files(self):
        return list(UploadedFile.objects.filter(status="pending").order_by("pk").values_list("pk", flat=True))


@override_settings(CACHES=CACHES)
class RemoveTests(RemovalMixin, TestCase):
    def test_without_a_flag_it_only_counts_and_a_second_apply_finds_nothing(self):
        self.connect()
        self.polar_day(0)
        self.polar_day(10, files=[None], strava=[1])
        self.polar_day(20, strava=[2])
        ensure_source(make_activity(self.user, start=START + timedelta(days=30), strava_id=3), "polar", "attached")
        IgnoredSource.objects.create(user=self.user, provider="polar", external_id="deleted")
        self.download(self.user, "ready")
        cache.set("zz-polar:pause", True)
        before = snapshot()

        numbers = self.numbers()

        self.assertEqual(snapshot(), before)
        self.assertTrue(cache.get("zz-polar:pause"))
        expected = {
            "Connections": 1,
            "Stored tracks": 3,
            "Polar sources": 4,
            "Deleted days noted from Polar": 1,
            "Days that go": 3,
            "with a file": 1,
            "with only Strava": 1,
        }
        self.assertEqual(numbers, expected)

        self.assertEqual(self.numbers("--apply"), expected)
        after = snapshot()
        self.assertEqual(self.numbers("--apply"), dict.fromkeys(expected, 0))
        self.assertEqual(snapshot(), after)

    def test_a_day_from_polar_only_goes_with_all_that_belongs_to_it(self):
        self.polar_day()

        self.command("--apply")

        for model in (Activity, ActivitySource, StoredTrack, RideCorrection, IgnoredSource, Lap):
            self.assertFalse(model.objects.exists(), model)
        self.completeness.assert_called_once_with(user_id=self.user.pk)

    def test_trips_are_clustered_again(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.polar_day(0)
            stays = make_activity(self.user, start=START + timedelta(days=1), strava_id=1)
            self.polar_day(20)
        self.assertEqual(Trip.objects.count(), 2)

        self.command("--apply")

        trip = Trip.objects.get()
        self.assertEqual(list(trip.activities.all()), [stays])
        self.assertEqual(trip.start_date, stays.start_time.date())

    def test_an_attached_copy_goes_alone(self):
        day = make_activity(self.user, strava_id=42)
        ensure_source(day, "strava", "42", canonical=True)
        ensure_source(day, "polar", "attached")
        RideCorrection.objects.create(activity=day, kind="lift_delete", ride_id=1, activity_version=1)
        before = Activity.objects.values().get()

        self.command("--apply")

        self.assertEqual(Activity.objects.values().get(), before)
        self.assertEqual(day.sources.get().provider, "strava")
        self.assertTrue(day.corrections.exists())
        self.assertFalse(IgnoredSource.objects.exists())
        self.completeness.assert_not_called()

    def test_noted_days_of_polar_go_and_their_times_with_them(self):
        def note(provider, external_id, days, user=self.user):
            start = START + timedelta(days=days)
            return IgnoredSource.objects.create(
                user=user, provider=provider, external_id=external_id, start=start, end=start + timedelta(hours=5)
            )

        note("polar", "p", 0)
        same_day, other_day = note("strava", "1", 0), note("strava", "2", 1)
        others = note("strava", "3", 0, self.make_user("b"))

        self.command("--apply")

        rows = {row.pk: (row.start is None, row.end is None) for row in IgnoredSource.objects.all()}
        self.assertEqual(rows, {same_day.pk: (True, True), other_day.pk: (False, False), others.pk: (False, False)})

    def test_nothing_of_polar_is_left_and_other_users_keep_everything(self):
        other = self.make_user("b")
        day = make_activity(other, strava_id=9)
        ensure_source(day, "strava", "9", canonical=True)
        self.add_file(day, b"other")
        self.download(other, "ready")
        IgnoredSource.objects.create(user=other, provider="strava", external_id="8")
        # Only connected, never a day: its download names the connection
        connected = self.make_user("c")
        self.connect(connected)
        self.download(connected, "ready")
        before = snapshot()
        cache.set("other", 1)
        for user in (self.user, connected):
            for key in KEYS:
                cache.set(key % user.pk, True)
        cache.set("zz-polar:pause", True)
        self.connect()
        self.polar_day(strava=[4])
        self.download(self.user, "waiting")

        with self.assertLogs("activities", "INFO") as logs:
            out = self.command("--apply")
            polar_removal.logger.info("so that there is a line")

        self.assertFalse(PolarConnection.objects.exists())
        self.assertFalse(ActivitySource.objects.filter(provider="polar").exists())
        keys = ["zz-polar:pause", *(key % user.pk for key in KEYS for user in (self.user, connected))]
        self.assertEqual(cache.get_many([*keys, "other"]), {"other": 1})
        after = snapshot()
        for name, user_id in (("Activity", other.pk), ("ActivitySource", other.pk), ("UploadedFile", other.pk)):
            self.assertEqual(
                [row for row in after[name] if row["user_id"] == user_id],
                [row for row in before[name] if row["user_id"] == user_id],
            )
        self.assertEqual([row["user_id"] for row in after["DataDownload"]], [other.pk])
        self.assertEqual(self.kept_rows(), ["4"])
        for private in ("example.com", "Private name", "Existing", "2026", "invented", "polar-"):
            self.assertNotIn(private, out + "".join(logs.output))

    def test_all_connections_go_before_the_first_day(self):
        self.connect()
        connected = self.make_user("b")
        self.connect(connected)
        self.polar_day()
        remove_user = polar_removal._remove_user

        def checked(user_id):
            self.assertFalse(PolarConnection.objects.exists())
            remove_user(user_id)

        with mock.patch.object(polar_removal, "_remove_user", side_effect=checked) as removed:
            self.command("--apply")

        # The second one too: a look may still be writing its first day
        self.assertEqual([call.args for call in removed.call_args_list], [(self.user.pk,), (connected.pk,)])

    def test_a_running_import_leaves_that_user_only(self):
        busy = self.make_user("b")
        kept = self.polar_day(user=busy, files=[None])
        self.connect(busy)
        noted = IgnoredSource.objects.create(user=busy, provider="polar", external_id="deleted")
        self.polar_day()

        with imports_locked(busy.pk), mock.patch.object(polar_removal, "LOCK_TIMEOUT", "100ms"):
            with self.assertRaises(CommandError) as raised, self.assertLogs("activities.polar_removal", "WARNING"):
                self.command("--apply")

        self.assertEqual(raised.exception.returncode, 1)
        self.assertEqual(Activity.objects.get(), kept)
        self.assertEqual(IgnoredSource.objects.get(), noted)
        self.assertEqual(UploadedFile.objects.get().status, "attached")
        self.assertFalse(PolarConnection.objects.exists())  # it needs no import lock

        self.command("--apply")
        self.assertFalse(Activity.objects.exists())

    def test_a_file_keeps_only_an_id_that_its_day_holds(self):
        # The id of the first file is another day's, that of the second was deleted by the user
        self.polar_day(files=[7, 8], strava=[6])
        make_activity(self.user, start=START + timedelta(days=9), strava_id=7)
        IgnoredSource.objects.create(user=self.user, provider="strava", external_id="8")

        self.command("--apply")

        self.assertEqual(list(UploadedFile.objects.order_by("pk").values_list("strava_id", flat=True)), [6, None])

    def test_other_lost_uploads_are_not_given_up(self):
        self.polar_day(strava=[1])
        self.polar_day(9, files=[None])
        lost = UploadedFile.objects.create(user=self.user, sha256="lost", data=b"x", size_bytes=1, compressed_bytes=1)
        UploadedFile.objects.filter(pk=lost.pk).update(created_on=timezone.now() - timedelta(hours=1))

        self.command("--apply")
        with mock.patch.object(uploads, "_queue_import") as queued:
            uploads.requeue_lost()

        queued.assert_called_once_with(lost.pk)
        self.assertEqual(set(UploadedFile.objects.values_list("status", flat=True)), {"pending"})


@override_settings(CACHES=CACHES)
class RebuildTests(RemovalMixin, TestCase):
    def test_a_day_comes_back_from_its_files_with_its_strava_id_and_without_mail(self):
        old = self.polar_day(files=[None, None], strava=[42])

        self.command("--apply")
        self.assertFalse(Activity.objects.exists())
        self.assertEqual(len(self.waiting_files()), 2)
        with admin_email_on():
            numbers = self.numbers("--rebuild")

        day = Activity.objects.get()
        self.assertNotEqual(day.pk, old.pk)
        self.assertEqual((day.start_time, day.name), (START, "File 0"))
        sources = sorted(day.sources.values_list("provider", "canonical"))
        self.assertEqual(sources, [("file", False), ("file", True), ("strava", False)])
        self.assertEqual(day.sources.get(provider="strava").external_id, "42")
        self.assertEqual(sorted(UploadedFile.objects.values_list("status", flat=True)), ["attached", "done"])
        self.assertFalse(IgnoredSource.objects.exists())
        self.assertEqual(mail.outbox, [])
        self.load.assert_not_called()
        self.assertEqual(set(numbers.values()), {0})

    def test_a_file_that_cannot_be_read_is_counted(self):
        day = self.polar_day()
        self.add_file(day, b"not a track")
        self.command("--apply")

        numbers = self.numbers("--rebuild")

        self.assertEqual((numbers["Files left"], numbers["Files that failed, in this run"]), (0, 1))
        self.assertFalse(Activity.objects.exists())

    def test_a_day_whose_file_fails_comes_from_strava_instead(self):
        self.polar_day(files=[None], strava=[42])
        self.polar_day(9, files=[43], strava=[43])
        self.command("--apply")
        self.load.side_effect = [strava_payload(), fault(500)]

        with mock.patch.object(uploads, "process_track", side_effect=OperationalError("lost")):
            numbers = self.numbers("--rebuild")

        self.assertEqual(numbers["Files that failed, in this run"], 2)
        self.assertEqual(Activity.objects.get().strava_id, 42)
        self.assertEqual(self.kept_rows(), ["43"])

    def test_a_failed_file_does_not_keep_out_another_with_the_same_strava_id(self):
        user = self.make_user("b")  # without Strava
        self.polar_day(user=user, files=[42, 42], strava=[42])
        self.command("--apply")
        import_upload = uploads.import_upload
        second = self.waiting_files()[1]

        def second_is_busy(pk):
            if pk == second:
                raise uploads.ImportsRunning
            import_upload(pk)

        # The second one has to wait for the next run: until then its id must not be noted either
        with (
            mock.patch.object(uploads, "process_track", side_effect=[OperationalError("lost")]),
            mock.patch.object(polar_removal, "import_upload", side_effect=second_is_busy),
        ):
            self.command("--rebuild")
        self.assertEqual((self.waiting_files(), self.kept_rows()), ([second], []))

        self.command("--rebuild")
        self.assertEqual(Activity.objects.get().sources.get(provider="strava").external_id, "42")
        self.assertEqual((self.waiting_files(), self.kept_rows()), ([], []))

    def test_two_files_with_one_strava_id_of_which_the_first_fails(self):
        self.polar_day(user=self.make_user("b"), files=[42, 42], strava=[42])
        self.command("--apply")
        process_track, answers = uploads.process_track, [OperationalError("lost")]

        def fails_once(*args, **kwargs):
            if answers:
                raise answers.pop()
            return process_track(*args, **kwargs)

        with mock.patch.object(uploads, "process_track", side_effect=fails_once):
            numbers = self.numbers("--rebuild")

        self.assertEqual(numbers["Files that failed, in this run"], 1)
        self.assertEqual(Activity.objects.get().sources.get(provider="strava").external_id, "42")
        self.assertEqual(self.kept_rows(), [])

    def test_a_day_with_only_strava_comes_back_quietly(self):
        self.polar_day(strava=[42])
        self.command("--apply")
        self.assertEqual(self.kept_rows(), ["42"])
        self.assertEqual(ignored_external_ids(self.user, "strava"), {"42"})
        self.completeness.reset_mock()

        with (
            mock.patch("activities.tasks.send_activity_summary_email_task.delay") as summary,
            mock.patch("activities.tasks.update_strava_description_task.delay") as description,
        ):
            numbers = self.numbers("--rebuild")

        self.assertEqual(Activity.objects.get().strava_id, 42)
        self.assertFalse(IgnoredSource.objects.exists())
        summary.assert_not_called()
        description.assert_not_called()
        self.assertEqual(set(numbers.values()), {0})
        self.completeness.assert_called_once_with(user_id=self.user.pk)

    def test_the_row_is_there_again_if_the_day_does_not_come(self):
        self.polar_day(strava=[41])
        self.polar_day(9, strava=[42])
        self.command("--apply")
        private = strava_payload()
        private.private = True
        cases = {
            "error": (fault(500), 2),
            "429": (fault(429), 1),
            "private": (lambda *args: private, 2),
        }
        for name, (answer, calls) in cases.items():
            with self.subTest(name):
                self._reset()
                self.load.reset_mock()
                self.load.side_effect = answer

                out = self.command("--rebuild")

                self.assertEqual(self.kept_rows(), ["41", "42"])
                self.assertIn("Strava days left: 2", out)
                # Only the limit stops it, and says so
                self.assertEqual((self.load.call_count, "Stopped at Strava's limit" in out), (calls, name == "429"))
        # The 429 is remembered for this quarter of an hour
        self._reset()
        self.load.side_effect = fault(429)
        self.command("--rebuild")
        self.load.reset_mock()
        self.assertIn("Stopped", self.command("--rebuild"))
        self.load.assert_not_called()
        self.assertFalse(Activity.objects.exists())

    def test_a_day_gone_from_strava_leaves_no_row(self):
        self.polar_day(strava=[42])
        self.command("--apply")
        self.load.side_effect = ObjectNotFound("404")

        self.assertEqual(self.numbers("--rebuild")["Strava days left"], 0)
        self.assertFalse(IgnoredSource.objects.exists())

    def test_high_usage_stops_strava_but_not_the_files_of_the_next_user(self):
        self.polar_day(strava=[42])
        self.polar_day(user=self.make_user("b"), files=[None])
        self.command("--apply")
        self.observe(read=(95, 10))

        out = self.command("--rebuild")

        self.assertIn("Stopped at Strava's limit", out)
        self.assertEqual(self.kept_rows(), ["42"])
        self.assertEqual(Activity.objects.get().user.username, "b")

    def test_a_user_without_strava_is_counted_and_not_asked_for(self):
        self.polar_day(user=self.make_user("b"), strava=[42])
        self.command("--apply")

        numbers = self.numbers("--rebuild")

        self.assertEqual((numbers["Strava days left"], numbers["of users without Strava"]), (1, 1))
        self.load.assert_not_called()

    def test_stopped_between_two_days_each_open_day_keeps_its_file_or_row(self):
        for number in range(3):
            self.polar_day(number * 5, files=[None])
        self.command("--apply")
        files = self.waiting_files()

        def stopped_at_the_second(pk):
            if pk == files[1]:
                raise KeyboardInterrupt
            uploads.import_upload(pk)

        with mock.patch.object(polar_removal, "import_upload", side_effect=stopped_at_the_second):
            with self.assertRaises(KeyboardInterrupt):
                self.command("--rebuild")
        self.assertEqual((Activity.objects.count(), self.waiting_files()), (1, files[1:]))

        self.command("--rebuild")
        self.assertEqual((Activity.objects.count(), self.waiting_files()), (3, []))

        for number in (3, 4):
            self.polar_day(number * 5, strava=[number])
        self.command("--apply")
        self.load.side_effect = [strava_payload(START + timedelta(days=15)), KeyboardInterrupt]
        with self.assertRaises(KeyboardInterrupt):
            self.command("--rebuild")
        self.assertEqual((Activity.objects.filter(strava_id=3).count(), self.kept_rows()), (1, ["4"]))

    def test_while_an_import_runs_nothing_changes(self):
        # As --apply leaves them; it would hold the lock itself until the end of the test
        file = self.add_file(make_activity(self.user), make_gpx())
        UploadedFile.objects.update(source=None, bulk=True, status="pending")
        Activity.objects.all().delete()
        IgnoredSource.objects.create(
            user=self.user, provider="strava", external_id="42", ignored_on=polar_removal.KEPT_ON
        )
        self.assertEqual((self.waiting_files(), self.kept_rows()), ([file.pk], ["42"]))
        before = snapshot()

        with imports_locked(self.user.pk):
            numbers = self.numbers("--rebuild")

        self.assertEqual(snapshot(), before)
        self.assertEqual((numbers["Files left"], numbers["Strava days left"]), (1, 1))

    def test_uploads_and_deleted_days_that_are_not_ours_stay(self):
        waiting = UploadedFile.objects.create(
            user=self.user, sha256="new", data=b"x", size_bytes=1, compressed_bytes=1, bulk=True
        )
        IgnoredSource.objects.create(user=self.user, provider="strava", external_id="5")

        numbers = self.numbers("--rebuild")

        self.assertEqual(set(numbers.values()), {0})
        self.assertEqual(self.waiting_files(), [waiting.pk])
        self.assertTrue(IgnoredSource.objects.exists())
        self.load.assert_not_called()


@override_settings(CACHES=CACHES)
class BesideOthersTests(RemovalMixin, TransactionTestCase):
    def run_beside(self, target):
        """Run ``target`` in a thread with a connection of its own. Its errors are added to the returned list."""
        errors = []

        def run():
            try:
                target()
            except Exception as exc:
                errors.append(exc)
            finally:
                connection.close()

        thread = threading.Thread(target=run)
        thread.start()
        self.addCleanup(thread.join)
        return thread, errors

    def test_a_first_day_that_a_look_is_still_writing_goes_too(self):
        self.connect()
        written, release = threading.Event(), threading.Event()

        def look():
            with transaction.atomic():
                lock_user_imports(self.user.pk)
                self.polar_day()
                written.set()
                release.wait(10)

        thread, errors = self.run_beside(look)
        self.assertTrue(written.wait(10))
        timer = threading.Timer(1, release.set)
        timer.start()
        self.addCleanup(timer.cancel)

        left = polar_removal.remove()

        thread.join()
        self.assertEqual((left, errors, Activity.objects.count()), (0, [], 0))

    def test_deleting_the_account_meanwhile_waits_and_succeeds(self):
        self.polar_day()
        beside = []

        def locked(user_id):
            lock_user_imports(user_id)
            beside.append(self.run_beside(lambda: delete_account(user_id)))
            beside[0][0].join(0.5)  # it waits by now

        with mock.patch.object(polar_removal, "lock_user_imports", side_effect=locked):
            left = polar_removal.remove()

        thread, errors = beside[0]
        thread.join()
        self.assertEqual((left, errors, User.objects.count()), (0, [], 0))


class BadgeTests(RefreshTestCase):
    def test_a_first_visit_moves_to_the_next_day(self):
        first, second = self._activity(WHEN, self.lifts[:2]), self._activity(WHEN + 7 * DAY, self.lifts[1:3])
        make_polar(first)
        reassign_all_badges(self.user)
        self.assertIn("FIRST_SKI_AREA", self._keys(first))

        with (
            self.captureOnCommitCallbacks(execute=True),
            mock.patch("activities.polar_removal.recalculate_completeness_task.delay"),
        ):
            call_command("remove_polar_data", "--apply", stdout=StringIO())

        self.assertEqual(Activity.objects.get(), second)
        self.assertIn("FIRST_SKI_AREA", self._keys(second))
        self._assert_settled()
