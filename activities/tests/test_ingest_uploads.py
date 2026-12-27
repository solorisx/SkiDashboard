import gzip
import hashlib
import random
import time
import zlib
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from celery.exceptions import Retry, SoftTimeLimitExceeded
from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities.delete_day import delete_day
from activities.ingest import files, fit, uploads
from activities.ingest.uploads import import_upload, store_upload
from activities.models import Activity, ActivitySource, IgnoredSource, LiftRide, UploadedFile
from activities.sources import USER_IMPORT_LOCK_NAMESPACE, ensure_source, find_overlapping_activity, is_deleted_day
from activities.tasks import import_uploaded_file_task, reprocess_uploaded_activity_task

from . import fit_builder as fb

User = get_user_model()

START = datetime(2026, 1, 10, 9, 0, tzinfo=timezone.utc)


def make_gpx(start=START, minutes=100, name="Run"):
    """A synthetic track from ``start`` lasting ``minutes``, one point a minute."""
    points = "".join(
        f'<trkpt lat="{46 + i * 0.0001:.4f}" lon="8.0"><ele>{1200 + abs(i % 50 - 25) * 16}</ele>'
        f"<time>{(start + timedelta(minutes=i)).isoformat()}</time></trkpt>"
        for i in range(minutes + 1)
    )
    return (
        '<gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1" creator="test">'
        f"<trk><name>{name}</name><trkseg>{points}</trkseg></trk></gpx>"
    ).encode()


def random_ab(size):
    """``size`` random bytes of ``a`` and ``b``: slow to compress at high levels, quick to make."""
    return random.Random(1).randbytes(size).translate(bytes(ord("a") + i % 2 for i in range(256)))


def without_time(packed):
    """A gzip stream without the time in its header."""
    return packed[:4] + packed[8:]


def gzip_of_size(content, size):
    """A gzip stream of exactly ``size`` bytes: the file name in its header fills it up."""
    packed = gzip.compress(content)
    name = b"n" * (size - len(packed) - 1)
    return packed[:3] + b"\x08" + packed[4:10] + name + b"\0" + packed[10:]


def make_activity(user, start=START, minutes=100, **kwargs):
    fields = dict(
        user=user,
        name="Existing",
        timestamp=start,
        start_time=start,
        total_elapsed_time=timedelta(minutes=minutes),
        total_timer_time=timedelta(minutes=minutes),
        total_distance=1000,
        start_position=Point(8.0, 46.0),
    )
    fields.update(kwargs)
    return Activity.objects.create(**fields)


def fake_process_track(user, track):
    activity = make_activity(user, start=track.start_time)
    ensure_source(activity, track.provider, track.external_id, canonical=True)
    return activity


@contextmanager
def imports_locked(user_id):
    """The user's import lock, held by another connection. A test that waits for it fails instead of hanging."""
    other = connection.copy()
    try:
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", [USER_IMPORT_LOCK_NAMESPACE, user_id])
            assert cursor.fetchone()[0], "the lock is taken already"
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout = '3s'")
        yield
    finally:
        # Closing alone frees the lock only once the server has noticed
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s, %s)", [USER_IMPORT_LOCK_NAMESPACE, user_id])
        other.close()
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout = 0")


def run_as_worker(task, *args, **kwargs):
    """One run of a bound task as a worker does it, after many tries already.

    Returns what ``retry`` queued, as ``(args, kwargs, countdown)``, or None if the task ended.
    """
    task.push_request(args=list(args), kwargs=kwargs, called_directly=False, id="test", retries=1000)
    try:
        with patch.object(task, "apply_async") as queued:
            try:
                task.run(*args, **kwargs)
            except Retry:
                (again_args, again_kwargs), options = queued.call_args
                return tuple(again_args), again_kwargs, options["countdown"]
        queued.assert_not_called()
        return None
    finally:
        task.pop_request()


class UploadTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        patcher = patch.object(import_uploaded_file_task, "delay")
        self.delay = patcher.start()
        self.addCleanup(patcher.stop)

    def patch_process_track(self, **kwargs):
        kwargs.setdefault("side_effect", fake_process_track)
        patcher = patch.object(uploads, "process_track", **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def store(self, data=None, filename="day.gpx", user=None):
        with self.captureOnCommitCallbacks(execute=True):
            return store_upload(user or self.user, filename, make_gpx() if data is None else data)

    def age(self, upload, minutes=uploads.PENDING_STALE_MINUTES + 1):
        created = upload.created_on - timedelta(minutes=minutes)
        UploadedFile.objects.filter(pk=upload.pk).update(created_on=created)


def make_fit(start=START):
    return fb.wrap(
        b"".join(
            fb.record(timestamp=start + timedelta(minutes=i), lat=46 + i * 0.0001, lon=8.0, altitude=1200.0)
            for i in range(3)
        )
    )


class FitUploadTests(UploadTestCase):
    def test_fit_upload_is_imported(self):
        process = self.patch_process_track()
        upload = self.store(make_fit(), filename="day.fit").upload

        import_upload(upload.pk)

        upload.refresh_from_db()
        self.assertEqual(upload.status, "done")
        self.assertEqual(len(process.call_args.args[1]), 3)


class StoreUploadTests(UploadTestCase):
    def test_queued(self):
        data = make_gpx()
        result = self.store(data)

        self.assertEqual((result.status, result.message), ("queued", uploads.MSG_QUEUED))
        upload = UploadedFile.objects.get()
        self.assertEqual(result.upload, upload)
        self.assertEqual(upload.status, "pending")
        self.assertEqual(upload.sha256, hashlib.sha256(data).hexdigest())
        self.assertEqual(gzip.decompress(bytes(upload.data)), data)
        self.assertEqual((upload.size_bytes, upload.compressed_bytes), (len(data), len(bytes(upload.data))))
        self.delay.assert_called_once_with(upload.pk)

    def test_task_is_queued_only_on_commit(self):
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            store_upload(self.user, "day.gpx", make_gpx())
        self.delay.assert_not_called()
        self.assertEqual(len(callbacks), 1)

    def test_original_name_is_cleaned(self):
        result = self.store(filename="..\\dir/sub/a\x00b\n\u202ec" + "x" * 300)
        self.assertEqual(result.upload.original_name, "abc" + "x" * 252)

    def test_same_file_twice(self):
        first = self.store()
        second = self.store(filename="other.gpx")

        self.assertEqual((second.status, second.message), ("duplicate", uploads.MSG_DUPLICATE))
        self.assertEqual(second.upload, first.upload)
        self.assertIsNone(second.activity)
        self.assertEqual(UploadedFile.objects.count(), 1)
        self.delay.assert_called_once()

    def test_file_source_with_the_hash_is_a_duplicate(self):
        data = make_gpx()
        activity = make_activity(self.user)
        ensure_source(activity, "file", hashlib.sha256(data).hexdigest(), canonical=True)

        result = self.store(data)

        self.assertEqual((result.status, result.activity, result.upload), ("duplicate", activity, None))
        self.assertEqual(UploadedFile.objects.count(), 0)

    def test_two_users_same_file(self):
        other = User.objects.create_user("b", "b@example.com")
        self.assertEqual(self.store().status, "queued")
        self.assertEqual(self.store(user=other).status, "queued")
        self.assertEqual(UploadedFile.objects.count(), 2)

    def test_no_storage_limit(self):
        first = self.store().upload
        UploadedFile.objects.filter(pk=first.pk).update(compressed_bytes=300 * 1024 * 1024)  # no such data is stored

        result = self.store(make_gpx(name="Another"))

        self.assertEqual((result.status, result.message), ("queued", uploads.MSG_QUEUED))
        self.assertEqual(UploadedFile.objects.count(), 2)

    def test_oversize(self):
        with patch.object(uploads, "MAX_FILE_BYTES", 10):
            result = self.store()

        self.assertEqual((result.status, result.message), ("rejected", files.MSG_TOO_LARGE))
        self.assertEqual(UploadedFile.objects.count(), 0)

    def test_stored_at_level_4(self):
        data = random_ab(100_000)
        stored = bytes(self.store(data).upload.data)

        self.assertEqual(uploads.COMPRESS_LEVEL, 4)
        self.assertEqual(without_time(stored), without_time(gzip.compress(data, 4)))
        self.assertNotEqual(without_time(stored), without_time(gzip.compress(data, 9)))
        self.assertEqual(gzip.decompress(stored), data)

    def test_a_large_file_is_stored_quickly(self):
        data = random_ab(files.MAX_FILE_BYTES)
        other = User.objects.create_user("b", "b@example.com")
        for user, sent in ((self.user, data), (other, gzip.compress(data, 4))):
            with self.subTest(gzipped=sent is not data):
                started = time.process_time()
                result = self.store(sent, user=user)
                # About a second here; level 9 takes about two minutes
                self.assertLess(time.process_time() - started, 5)
                self.assertEqual(result.status, "queued")

    def test_gzip_over_the_limit_is_not_unpacked(self):
        sent = gzip_of_size(make_gpx(), uploads.MAX_GZIP_BYTES + 1)
        with patch.object(uploads, "gunzip_capped", wraps=files.gunzip_capped) as unpack:
            result = self.store(sent, filename="day.gpx.gz")

        self.assertEqual((result.status, result.message), ("rejected", files.MSG_TOO_LARGE))
        unpack.assert_not_called()
        self.assertEqual(UploadedFile.objects.count(), 0)

    def test_gzip_at_the_limit_is_read(self):
        self.assertEqual(uploads.MAX_GZIP_BYTES, 5 * 1024 * 1024)
        data = make_gpx()
        result = self.store(gzip_of_size(data, uploads.MAX_GZIP_BYTES), filename="day.gpx.gz")

        self.assertEqual(result.status, "queued")
        self.assertEqual(gzip.decompress(bytes(result.upload.data)), data)

    def test_plain_file_over_the_gzip_limit(self):
        data = make_gpx() + b" " * uploads.MAX_GZIP_BYTES
        self.assertEqual(self.store(data).status, "queued")

    def test_file_stored_at_level_9_is_known(self):
        data = make_gpx()
        with patch.object(uploads, "COMPRESS_LEVEL", 9):
            first = self.store(data).upload

        for sent in (data, gzip.compress(data)):
            result = self.store(sent)
            self.assertEqual((result.status, result.upload), ("duplicate", first))
        self.assertEqual(UploadedFile.objects.count(), 1)
        self.assertEqual(gzip.decompress(bytes(first.data)), data)

    def test_locks(self):
        with CaptureQueriesContext(connection) as queries:
            self.store()
        sql = [query["sql"] for query in queries]

        self.assertTrue(any("auth_user" in q and "FOR NO KEY UPDATE" in q for q in sql))
        self.assertTrue(any("activities_uploadedfile" in q and "SKIP LOCKED" in q for q in sql))

    def test_stale_pending_is_failed_and_can_be_uploaded_again(self):
        stale = self.store().upload
        self.age(stale)
        result = self.store(make_gpx(name="Another"))

        self.assertEqual(result.status, "queued")
        stale.refresh_from_db()
        self.assertEqual((stale.status, stale.error, bytes(stale.data)), ("failed", uploads.MSG_STALE, b""))
        self.assertIsNotNone(stale.processed_on)

        self.assertEqual(self.store().status, "queued")
        self.assertFalse(UploadedFile.objects.filter(pk=stale.pk).exists())  # replaced by the new row

    def test_recent_and_other_users_pending_rows_are_kept(self):
        recent = self.store().upload
        self.age(recent, minutes=uploads.PENDING_STALE_MINUTES - 1)
        other = User.objects.create_user("b", "b@example.com")
        theirs = self.store(user=other).upload
        self.age(theirs)

        self.store(make_gpx(name="Another"))

        self.assertEqual(UploadedFile.objects.filter(status="pending").count(), 3)


def in_members(data, count=2):
    """``data`` as a gzip file of ``count`` members."""
    size = len(data) // count + 1
    return b"".join(gzip.compress(data[start : start + size]) for start in range(0, len(data), size))


class GzipMemberTests(UploadTestCase):
    def assert_refused(self, data):
        result = self.store(data, filename="day.gpx.gz")
        self.assertEqual((result.status, result.message), ("rejected", uploads.MSG_BAD_GZIP))
        self.assertEqual(UploadedFile.objects.count(), 0)

    def test_two_members_are_read_as_one_file(self):
        data = make_gpx()
        upload = self.store(in_members(data), filename="day.gpx.gz").upload

        self.assertEqual(gzip.decompress(bytes(upload.data)), data)
        self.assertEqual((upload.size_bytes, upload.sha256), (len(data), hashlib.sha256(data).hexdigest()))
        for sent in (data, gzip.compress(data)):
            result = self.store(sent)
            self.assertEqual((result.status, result.upload), ("duplicate", upload))

    def test_every_upload_way_reads_both_members(self):
        overrides = override_settings(
            BULK_IMPORT_ENABLED=True, NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({self.user.pk})
        )
        overrides.enable()
        self.addCleanup(overrides.disable)
        self.client.force_login(self.user)
        urls = (reverse("activity_upload"), reverse("upload_file"), "/api/v1/imports/files")
        for days, url in enumerate(urls):
            with self.subTest(url):
                data = make_gpx(start=START + timedelta(days=days))
                response = self.client.post(url, {"file": SimpleUploadedFile("day.gpx", in_members(data))})

                self.assertIn(response.status_code, (200, 302))
                upload = UploadedFile.objects.get(sha256=hashlib.sha256(data).hexdigest())
                self.assertEqual(gzip.decompress(bytes(upload.data)), data)
        self.assertEqual(UploadedFile.objects.count(), 3)

    def test_members_over_the_limit_together(self):
        half = gzip.compress(b"0" * (files.MAX_FILE_BYTES // 2 + 1))
        self.assert_refused(half + half)

    def test_damaged_second_member_and_other_bytes(self):
        data = make_gpx()
        first, second = gzip.compress(data[:500]), gzip.compress(data[500:])
        cases = (
            ("cut off", first + second[:-4]),
            ("cut off in the header", first + second[:5]),
            ("damaged", first + second[:-8] + bytes(8)),
            ("other bytes", first + second + b"other bytes"),
        )
        for name, sent in cases:
            with self.subTest(name):
                self.assert_refused(sent)

    def test_many_empty_members_are_answered_quickly(self):
        empty = gzip.compress(b"")
        sent = empty * (uploads.MAX_GZIP_BYTES // len(empty))
        started = time.process_time()
        result = self.store(sent, filename="day.gpx.gz")

        self.assertLess(time.process_time() - started, 5)
        self.assertEqual((result.status, result.upload.size_bytes), ("queued", 0))  # an empty file, as before


class ImportUploadTests(UploadTestCase):
    def assert_failed(self, upload, error):
        upload.refresh_from_db()
        self.assertEqual((upload.status, upload.error, bytes(upload.data)), ("failed", error, b""))
        self.assertIsNone(upload.source)
        self.assertIsNotNone(upload.processed_on)

    def test_new_activity(self):
        process = self.patch_process_track()
        upload = self.store().upload

        import_uploaded_file_task(upload.pk)

        upload.refresh_from_db()
        self.assertEqual(upload.status, "done")
        self.assertIsNotNone(upload.processed_on)
        self.assertEqual((upload.source.provider, upload.source.external_id), ("file", upload.sha256))
        self.assertTrue(upload.source.canonical)
        process.assert_called_once()
        duplicate = self.store()
        self.assertEqual((duplicate.status, duplicate.activity), ("duplicate", upload.source.activity))

    def test_real_process_track(self):
        upload = self.store().upload

        import_upload(upload.pk)

        upload.refresh_from_db()
        self.assertEqual(upload.status, "done")
        self.assertEqual(upload.source.activity.type, "AlpineSki")

    def test_second_run_does_nothing(self):
        process = self.patch_process_track()
        upload = self.store().upload

        import_upload(upload.pk)
        import_upload(upload.pk)
        import_upload(upload.pk + 1000)

        process.assert_called_once()

    def test_locks_are_taken_before_processing(self):
        def process(user, track):
            with connection.cursor() as cursor:
                # pg_locks spans the whole server, and parallel test databases reuse user ids
                cursor.execute(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND objid = %s "
                    "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())",
                    [user.pk],
                )
                self.assertEqual(cursor.fetchone()[0], 1)
            return fake_process_track(user, track)

        self.patch_process_track(side_effect=process)
        upload = self.store().upload

        with CaptureQueriesContext(connection) as queries:
            import_upload(upload.pk)

        sql = [query["sql"] for query in queries]
        row = next(i for i, q in enumerate(sql) if "activities_uploadedfile" in q and "FOR UPDATE" in q)
        # The try under the row lock, not the one before the parsing
        lock = next(i for i, q in enumerate(sql) if i > row and "pg_try_advisory_xact_lock" in q)
        overlap = next(i for i, q in enumerate(sql) if 'FROM "activities_activity"' in q)
        self.assertLess(lock, overlap)
        upload.refresh_from_db()
        self.assertEqual(upload.status, "done")

    def test_overlap_attaches_without_parsing_the_activity_again(self):
        process = self.patch_process_track()
        activity = make_activity(self.user, start=START + timedelta(minutes=40), strava_id=1)
        ensure_source(activity, "strava", "1", canonical=True)
        upload = self.store().upload  # 60 % of the shorter span

        import_upload(upload.pk)

        upload.refresh_from_db()
        self.assertEqual(upload.status, "attached")
        self.assertIsNotNone(upload.processed_on)
        self.assertEqual((upload.source.activity, upload.source.canonical), (activity, False))
        self.assertEqual(Activity.objects.count(), 1)
        process.assert_not_called()

    def test_small_overlap_creates_an_activity(self):
        self.patch_process_track()
        make_activity(self.user, start=START + timedelta(minutes=60))  # 40 %
        upload = self.store().upload

        import_upload(upload.pk)

        upload.refresh_from_db()
        self.assertEqual((upload.status, Activity.objects.count()), ("done", 2))

    def test_parse_error(self):
        upload = self.store(b"not xml").upload

        import_upload(upload.pk)

        self.assert_failed(upload, files.MSG_MALFORMED)
        self.assertEqual(self.store(b"not xml").status, "queued")

    def test_other_error_logs_only_the_upload_id(self):
        self.patch_process_track(side_effect=RuntimeError("secret detail"))
        upload = self.store().upload

        with self.assertLogs(uploads.logger, "ERROR") as logs:
            import_upload(upload.pk)

        self.assert_failed(upload, uploads.MSG_IMPORT_FAILED)
        self.assertEqual(logs.output, [f"ERROR:{uploads.__name__}:Import of upload {upload.pk} failed"])

    def test_integrity_error_in_ensure_source(self):
        activity = make_activity(self.user)
        ensure_source(activity, "strava", "1", canonical=True)

        def violate(*args, **kwargs):
            ActivitySource.objects.create(activity=activity, user=self.user, provider="strava", external_id="1")

        upload = self.store().upload
        with patch.object(uploads, "ensure_source", side_effect=violate), self.assertLogs(uploads.logger, "ERROR"):
            import_upload(upload.pk)

        self.assert_failed(upload, uploads.MSG_IMPORT_FAILED)

    def test_stored_data_over_the_limit_is_not_parsed(self):
        upload = self.store().upload

        with patch.object(files, "MAX_FILE_BYTES", 100):
            with patch.object(uploads, "parse_activity_file") as parse, self.assertLogs(uploads.logger, "ERROR"):
                import_upload(upload.pk)

        parse.assert_not_called()
        self.assert_failed(upload, uploads.MSG_IMPORT_FAILED)

    def test_gunzip_capped(self):
        with patch.object(files, "MAX_FILE_BYTES", 100):
            self.assertEqual(files.gunzip_capped(gzip.compress(b"x" * 100)), b"x" * 100)
            self.assertIsNone(files.gunzip_capped(gzip.compress(b"x" * 102)))
            self.assertIsNone(files.gunzip_capped(gzip.compress(b"x" * 100)[:-4]))

    def test_gunzip_capped_reads_all_members(self):
        two = gzip.compress(b"x" * 60) + gzip.compress(b"y" * 40)
        with patch.object(files, "MAX_FILE_BYTES", 100):
            self.assertEqual(files.gunzip_capped(two), b"x" * 60 + b"y" * 40)
            self.assertEqual(files.gunzip_capped(two + bytes(512)), b"x" * 60 + b"y" * 40)
            self.assertIsNone(files.gunzip_capped(two + gzip.compress(b"z")))
            self.assertIsNone(files.gunzip_capped(two[:-4]))
            self.assertIsNone(files.gunzip_capped(b""))
            for damaged in (two + b"other bytes", two[:-8] + bytes(8), b"not gzip"):
                with self.subTest(damaged=damaged[-12:]), self.assertRaises(zlib.error):
                    files.gunzip_capped(damaged)

    def test_upload_tasks_have_time_limits(self):
        for task in (import_uploaded_file_task, reprocess_uploaded_activity_task):
            self.assertEqual((task.soft_time_limit, task.time_limit), (180, 240), task.name)

    def test_parser_time_limit(self):
        upload = self.store().upload

        with patch.object(uploads, "parse_activity_file", side_effect=SoftTimeLimitExceeded("secret detail")):
            with self.assertLogs(uploads.logger, "WARNING") as logs:
                import_upload(upload.pk)

        self.assert_failed(upload, uploads.MSG_TOO_SLOW)
        self.assertEqual(logs.output, [f"WARNING:{uploads.__name__}:Import of upload {upload.pk} took too long"])

    def test_time_limit_while_decoding_fit(self):
        upload = self.store(make_fit(), filename="day.fit").upload

        with patch.object(fit, "_decode", side_effect=SoftTimeLimitExceeded()):
            import_upload(upload.pk)

        self.assert_failed(upload, uploads.MSG_TOO_SLOW)

    def test_processing_time_limit_rolls_back(self):
        def process(user, track):
            fake_process_track(user, track)
            raise SoftTimeLimitExceeded()

        self.patch_process_track(side_effect=process)
        upload = self.store().upload

        with self.assertLogs(uploads.logger, "WARNING") as logs:
            import_upload(upload.pk)

        self.assert_failed(upload, uploads.MSG_TOO_SLOW)
        self.assertEqual(logs.output, [f"WARNING:{uploads.__name__}:Import of upload {upload.pk} took too long"])
        self.assertEqual((Activity.objects.count(), ActivitySource.objects.count()), (0, 0))

    def test_parse_runs_outside_the_transaction(self):
        self.patch_process_track()
        upload = self.store().upload
        baseline = len(connection.atomic_blocks)
        depths = []

        def parse(data):
            depths.append(len(connection.atomic_blocks))
            return files.parse_activity_file(data)

        with patch.object(uploads, "parse_activity_file", side_effect=parse):
            import_upload(upload.pk)

        self.assertEqual(depths, [baseline])

    def test_row_failed_while_parsing_is_left_alone(self):
        process = self.patch_process_track()
        upload = self.store().upload

        def parse(data):
            UploadedFile.objects.filter(pk=upload.pk).update(status="failed", error=uploads.MSG_STALE, data=b"")
            return files.parse_activity_file(data)

        with patch.object(uploads, "parse_activity_file", side_effect=parse):
            import_upload(upload.pk)

        upload.refresh_from_db()
        self.assertEqual((upload.status, upload.error), ("failed", uploads.MSG_STALE))
        process.assert_not_called()

    def test_reprocess_time_limit(self):
        upload = self.store().upload
        import_upload(upload.pk)
        activity = Activity.objects.get()
        before = Activity.objects.filter(pk=activity.pk).values().get()
        logger = reprocess_uploaded_activity_task.__module__

        with patch("activities.reprocess.process_track", side_effect=SoftTimeLimitExceeded()):
            with self.assertLogs(logger, "WARNING") as logs:
                reprocess_uploaded_activity_task(activity.pk)

        self.assertEqual(logs.output, [f"WARNING:{logger}:Reprocess of activity {activity.pk} took too long"])
        self.assertEqual(Activity.objects.filter(pk=activity.pk).values().get(), before)

    def test_cascades(self):
        self.patch_process_track()
        upload = self.store().upload
        import_upload(upload.pk)
        upload.refresh_from_db()

        upload.source.activity.delete()
        self.assertEqual(UploadedFile.objects.count(), 0)

        self.store(make_gpx(name="Another"))
        self.user.delete()
        self.assertEqual(UploadedFile.objects.count(), 0)


class SecondFileTests(UploadTestCase):
    """A second file of a ski day is attached to the activity of the first."""

    def upload(self, offset=0, minutes=100):
        data = make_gpx(start=START + timedelta(minutes=offset), minutes=minutes)
        upload = self.store(data).upload
        import_upload(upload.pk)
        upload.refresh_from_db()
        return upload

    def snapshot(self, activity):
        return (
            Activity.objects.filter(pk=activity.pk).values().get(),
            list(activity.laps.order_by("pk").values()),
            list(LiftRide.objects.filter(lap__activity=activity).order_by("pk").values()),
        )

    def test_overlapping_files_are_attached_to_one_activity(self):
        first = self.upload()
        activity = first.source.activity
        before = self.snapshot(activity)
        self.assertTrue(before[1])

        second = self.upload(offset=40)  # 60 %
        third = self.upload(offset=10, minutes=30)

        self.assertEqual([u.status for u in (first, second, third)], ["done", "attached", "attached"])
        self.assertEqual([u.source.activity for u in (second, third)], [activity, activity])
        self.assertEqual(Activity.objects.count(), 1)
        self.assertEqual(
            list(activity.sources.order_by("pk").values_list("provider", "external_id", "canonical")),
            [("file", first.sha256, True), ("file", second.sha256, False), ("file", third.sha256, False)],
        )
        self.assertEqual(self.snapshot(activity), before)

    def test_small_overlap_creates_a_second_activity(self):
        self.upload()
        afternoon = self.upload(offset=60)  # 40 %

        self.assertEqual((afternoon.status, Activity.objects.count()), ("done", 2))

    def test_another_users_day_never_matches(self):
        self.upload()
        other = User.objects.create_user("b", "b@example.com")
        upload = self.store(user=other).upload
        import_upload(upload.pk)

        upload.refresh_from_db()
        self.assertEqual((upload.status, upload.source.activity.user), ("done", other))

    def test_reprocessing_uses_the_canonical_file(self):
        first = self.upload()
        self.upload(offset=10)

        with patch("activities.reprocess.process_track") as process:
            reprocess_uploaded_activity_task(first.source.activity_id)

        track = process.call_args.args[1]
        self.assertEqual(track.external_id, first.sha256)

    def test_deleting_the_day_deletes_all_files_and_the_longer_one_can_be_imported_again(self):
        short = self.upload(minutes=30)
        longer = self.upload()
        self.assertEqual(longer.status, "attached")

        self.client.force_login(self.user)
        with patch("activities.tasks.recalculate_completeness_task.delay"):
            response = self.client.delete(reverse("activity_api", args=[short.source.activity_id]))
        self.assertEqual(response.status_code, 204)
        self.assertEqual((UploadedFile.objects.count(), ActivitySource.objects.count()), (0, 0))

        again = self.upload()

        self.assertEqual(again.status, "done")
        self.assertEqual(again.source.activity.total_elapsed_time, timedelta(minutes=100))


class DeletedFileTests(UploadTestCase):
    """A deleted day from a file never blocks a file, and its row goes once the day is here again."""

    def setUp(self):
        super().setUp()
        self.patch_process_track()
        patcher = patch("activities.tasks.recalculate_completeness_task")
        patcher.start()
        self.addCleanup(patcher.stop)

    def upload(self, **kwargs):
        upload = self.store(make_gpx(**kwargs)).upload
        import_upload(upload.pk)
        upload.refresh_from_db()
        return upload

    def delete_it(self, **kwargs):
        upload = self.upload(**kwargs)
        self.assertTrue(delete_day(self.user, upload.source.activity_id))
        self.assertEqual(self.rows(), [("file", upload.sha256)])
        return upload.sha256

    def rows(self):
        return list(IgnoredSource.objects.order_by("pk").values_list("provider", "external_id"))

    def test_the_same_file_again_brings_the_day_back_and_its_row_goes(self):
        self.delete_it()
        self.assertTrue(is_deleted_day(self.user, START, START + timedelta(minutes=100)))

        self.assertEqual(self.upload().status, "done")

        self.assertEqual((Activity.objects.count(), self.rows()), (1, []))

    def test_also_when_the_row_has_lost_its_times(self):
        self.delete_it()
        IgnoredSource.objects.update(start=None, end=None)

        self.upload()

        self.assertEqual(self.rows(), [])

    def test_another_file_of_the_day_and_one_that_is_attached(self):
        for attached in (False, True):
            with self.subTest(attached=attached):
                Activity.objects.all().delete()
                self.delete_it()
                if attached:
                    make_activity(self.user)

                upload = self.upload(start=START + timedelta(minutes=10), name="Longer", minutes=120 + attached)

                self.assertEqual((upload.status, self.rows()), ("attached" if attached else "done", []))

    def test_other_days_providers_and_users_keep_theirs(self):
        self.delete_it()
        times = {"start": START, "end": START + timedelta(minutes=100)}
        other = User.objects.create_user("b", "b@example.com")
        IgnoredSource.objects.create(user=self.user, provider="strava", external_id="42", **times)
        IgnoredSource.objects.create(user=self.user, provider="polar", external_id="p-1", **times)
        IgnoredSource.objects.create(user=other, provider="file", external_id="theirs", **times)
        late = {key: value + timedelta(minutes=60) for key, value in times.items()}
        IgnoredSource.objects.create(user=self.user, provider="file", external_id="afternoon", **late)

        self.upload()

        self.assertEqual(self.rows(), [("strava", "42"), ("polar", "p-1"), ("file", "theirs"), ("file", "afternoon")])

    def test_a_failed_import_leaves_the_row(self):
        sha256 = self.delete_it()
        with (
            patch.object(uploads, "ensure_source", side_effect=ValueError("broken")),
            patch.object(uploads, "find_overlapping_activity", return_value=make_activity(self.user)),
        ):
            self.assertEqual(self.upload().status, "failed")
        self.assertEqual(self.rows(), [("file", sha256)])

        with patch.object(UploadedFile, "save", autospec=True, side_effect=self.fails_when_finished(UploadedFile.save)):
            self.assertEqual(self.upload().status, "failed")  # after the row had gone
        self.assertEqual(self.rows(), [("file", sha256)])

    def fails_when_finished(self, save):
        """``save`` that breaks when the finished file is written, but not when it is marked failed."""

        def saved(upload, *args, **kwargs):
            if upload.status in ("done", "attached"):
                raise ValueError("broken")
            return save(upload, *args, **kwargs)

        return saved


class FindOverlappingActivityTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")

    def find(self, offset=0, minutes=100, provider="file"):
        start = START + timedelta(minutes=offset)
        return find_overlapping_activity(self.user, start, start + timedelta(minutes=minutes), provider)

    def test_threshold(self):
        activity = make_activity(self.user)

        self.assertEqual(self.find(offset=40), activity)  # 60 %
        self.assertEqual(self.find(offset=-50), activity)  # exactly 50 %
        self.assertIsNone(self.find(offset=60))  # 40 %
        self.assertIsNone(self.find(offset=200))  # 0 %
        self.assertEqual(self.find(offset=10, minutes=10), activity)  # measured against the shorter span

    def test_zero_length_never_matches(self):
        make_activity(self.user, minutes=0)
        self.assertIsNone(self.find())
        make_activity(self.user)
        self.assertIsNone(self.find(offset=10, minutes=0))

    def test_other_users_activity(self):
        make_activity(User.objects.create_user("b", "b@example.com"))
        self.assertIsNone(self.find())

    def test_largest_overlap_wins_then_lowest_id(self):
        make_activity(self.user, start=START + timedelta(minutes=30))
        first = make_activity(self.user, start=START + timedelta(minutes=10))
        make_activity(self.user, start=START - timedelta(minutes=10))

        self.assertEqual(self.find(), first)

    def test_long_activity_started_before_the_import(self):
        activity = make_activity(self.user, start=START - timedelta(hours=30), minutes=40 * 60)
        self.assertEqual(self.find(), activity)

    def test_file_matches_an_activity_that_has_a_file_source(self):
        activity = make_activity(self.user)
        ensure_source(activity, "file", "a" * 64, canonical=True)

        self.assertEqual(self.find(), activity)
        self.assertEqual(self.find(provider="strava"), activity)

    def test_polar_matches_an_activity_with_a_polar_source(self):
        activity = make_activity(self.user)
        ensure_source(activity, "polar", "1", canonical=True)

        self.assertEqual(self.find(provider="polar"), activity)
        self.assertEqual(self.find(), activity)

    def test_strava_skips_activities_with_a_strava_id_only(self):
        activity = make_activity(self.user)
        ensure_source(activity, "strava", "2")
        self.assertEqual(self.find(provider="strava"), activity)

        activity.strava_id = 1
        activity.save()
        self.assertIsNone(self.find(provider="strava"))


def database_error(sqlstate):
    """A real database error of that SQLSTATE, as a lock that was not had raises it."""
    with connection.cursor() as cursor:
        cursor.execute(f"DO $$ BEGIN RAISE EXCEPTION USING ERRCODE = '{sqlstate}'; END $$")


class LockErrorTests(UploadTestCase):
    """A deadlock or lock timeout says nothing about the file: it waits for another try."""

    def assert_waits(self, upload):
        before = UploadedFile.objects.values().get(pk=upload.pk)
        with self.assertLogs("activities.ingest.uploads", "WARNING") as logs:
            import_upload(upload.pk)

        self.assertEqual(
            logs.output,
            [f"WARNING:activities.ingest.uploads:Import of upload {upload.pk} met another write: it stays pending"],
        )
        row = UploadedFile.objects.values().get(pk=upload.pk)
        self.assertEqual(row, before)
        self.assertEqual(row["status"], UploadedFile.Status.PENDING)
        self.assertTrue(row["data"])

    def test_deadlock_and_lock_timeout_keep_the_file_for_the_next_try(self):
        for number, sqlstate in enumerate(("40P01", "55P03")):
            with self.subTest(sqlstate=sqlstate):
                upload = self.store(make_gpx(start=START + timedelta(days=number))).upload

                def fail(user, track, **quiet):
                    fake_process_track(user, track)
                    database_error(sqlstate)

                activities = Activity.objects.count()
                with patch.object(uploads, "process_track", side_effect=fail):
                    self.assert_waits(upload)
                self.assertEqual(Activity.objects.count(), activities)

                with patch.object(uploads, "process_track", side_effect=fake_process_track):
                    import_upload(upload.pk)
                self.assertEqual(UploadedFile.objects.get(pk=upload.pk).status, UploadedFile.Status.DONE)
                self.assertEqual(Activity.objects.count(), activities + 1)

    def test_another_database_error_still_fails_the_file(self):
        upload = self.store().upload
        self.patch_process_track(side_effect=lambda user, track, **quiet: database_error("22012"))

        with self.assertLogs("activities.ingest.uploads", "ERROR"):
            import_upload(upload.pk)

        self.assertEqual(UploadedFile.objects.get(pk=upload.pk).status, UploadedFile.Status.FAILED)


class WaitingUploadTests(UploadTestCase):
    """A file whose user's import lock is taken is queued again."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.patch_process_track()

    def assert_queued_again(self, again, upload):
        args, kwargs, countdown = again
        self.assertEqual((args, kwargs), ((upload.pk,), {}))
        self.assertTrue(20 <= countdown <= 40, countdown)
        row = UploadedFile.objects.get(pk=upload.pk)
        self.assertEqual((row.status, row.error, row.processed_on), ("pending", "", None))
        self.assertEqual(bytes(row.data), bytes(upload.data))
        self.assertEqual(uploads.waiting_ids([upload.pk]), {upload.pk})

    def test_it_is_queued_again_unparsed_and_imported_once_the_lock_is_free(self):
        upload = self.store().upload

        with imports_locked(self.user.pk), patch.object(uploads, "parse_activity_file") as parse:
            started = time.monotonic()
            again = run_as_worker(import_uploaded_file_task, upload.pk)
            self.assertLess(time.monotonic() - started, 1)

        parse.assert_not_called()
        self.assert_queued_again(again, upload)
        self.assertIsNone(import_uploaded_file_task.max_retries)

        self.assertIsNone(run_as_worker(import_uploaded_file_task, upload.pk))
        self.assertEqual(UploadedFile.objects.get().status, "done")
        self.assertEqual(Activity.objects.count(), 1)

    def test_a_file_or_account_deleted_meanwhile_ends_quietly(self):
        for delete in (lambda: UploadedFile.objects.all().delete(), lambda: self.user.delete()):
            upload = self.store().upload
            with imports_locked(self.user.pk):
                self.assertIsNotNone(run_as_worker(import_uploaded_file_task, upload.pk))
                delete()
                with self.assertNoLogs("activities", "WARNING"):
                    self.assertIsNone(run_as_worker(import_uploaded_file_task, upload.pk))
            self.assertFalse(Activity.objects.exists())


class LockTakenDuringParsingTests(TransactionTestCase):
    def test_the_file_stays_pending_with_its_data(self):
        cache.clear()
        user = User.objects.create_user("a", "a@example.com")
        with patch.object(import_uploaded_file_task, "delay"):
            upload = store_upload(user, "day.gpx", make_gpx()).upload
        real = uploads.parse_activity_file
        lock = imports_locked(user.pk)

        def parse(raw):
            lock.__enter__()  # free: the try before the parsing has ended with its transaction
            self.addCleanup(lock.__exit__, None, None, None)
            return real(raw)

        with patch.object(uploads, "parse_activity_file", side_effect=parse) as parsed:
            with self.assertNoLogs("activities", "WARNING"):
                again = run_as_worker(import_uploaded_file_task, upload.pk)

        parsed.assert_called_once()
        self.assertEqual(again[0], (upload.pk,))
        row = UploadedFile.objects.get()
        self.assertEqual((row.status, row.error), ("pending", ""))
        self.assertTrue(bytes(row.data))
        self.assertFalse(Activity.objects.exists())


class CommitDeadlockTests(TransactionTestCase):
    """Foreign keys are checked at the commit, so a deadlock can come that late."""

    def test_the_file_stays_pending(self):
        user = User.objects.create_user("a", "a@example.com")
        with patch.object(import_uploaded_file_task, "delay"):
            upload = store_upload(user, "day.gpx", make_gpx()).upload
        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE FUNCTION test_deadlock() RETURNS trigger AS "
                "$$ BEGIN RAISE EXCEPTION USING ERRCODE = '40P01'; END $$ LANGUAGE plpgsql"
            )
            cursor.execute(
                "CREATE CONSTRAINT TRIGGER test_deadlock AFTER UPDATE ON activities_uploadedfile "
                "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION test_deadlock()"
            )
        self.addCleanup(self.drop_trigger)

        with (
            patch.object(uploads, "process_track", side_effect=fake_process_track),
            self.assertLogs("activities.ingest.uploads", "WARNING"),
        ):
            import_upload(upload.pk)

        row = UploadedFile.objects.get(pk=upload.pk)
        self.assertEqual(row.status, UploadedFile.Status.PENDING)
        self.assertTrue(bytes(row.data))
        self.assertFalse(Activity.objects.exists())

    def drop_trigger(self):
        with connection.cursor() as cursor:
            cursor.execute("DROP FUNCTION IF EXISTS test_deadlock() CASCADE")
