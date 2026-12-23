"""The requests of the import page (ADR-0013)."""

import gzip
import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection, connections, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from activities.ingest import bulk, uploads
from activities.models import Activity, IgnoredSource, UploadedFile
from activities.sources import ensure_source
from activities.tasks import import_bulk_file_task, import_uploaded_file_task

from .test_ingest_uploads import START, fake_process_track, make_activity, make_fit, make_gpx
from .test_strava_attach import CACHES
from .test_upload_view import make_upload

User = get_user_model()

KNOWN = reverse("upload_known")
FILE = reverse("upload_file")
STATUS = reverse("upload_status")
CANCEL = reverse("upload_cancel")
POSTS = (KNOWN, FILE, CANCEL)
NOW = 1_800_000_000.0


def upload_of(name, data):
    from django.core.files.uploadedfile import SimpleUploadedFile

    return SimpleUploadedFile(name, data)


class Setup:
    """A signed-in user, no broker, and a fixed clock for the rate limit windows."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("a", "a@example.com")
        self.other = User.objects.create_user("b", "b@example.com")
        self.client.force_login(self.user)
        self.queue = []
        self.patch(import_bulk_file_task, "delay", side_effect=lambda *a, **kw: self.queue.append((a, kw)))
        self.single_delay = self.patch(import_uploaded_file_task, "delay")
        self.patch(uploads, "process_track", side_effect=lambda user, track, **quiet: fake_process_track(user, track))
        self.patch("core.ratelimit.time", None).time.return_value = NOW

    def patch(self, target, name, **kwargs):
        patcher = patch(target) if name is None else patch.object(target, name, **kwargs)
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        return mock

    def send(self, data=None, name="day.gpx", **fields):
        with self.captureOnCommitCallbacks(execute=True):
            file = upload_of(name, make_gpx() if data is None else data)
            return self.client.post(FILE, {"file": file, **fields})

    def known(self, ids):
        return self.client.post(KNOWN, json.dumps({"strava_ids": ids}), content_type="application/json")

    def run_one(self):
        (token,), kwargs = self.queue.pop(0)
        bulk.step(token, **kwargs)


@override_settings(CACHES=CACHES, BULK_IMPORT_ENABLED=True)
class BulkRequestTestCase(Setup, TestCase):
    pass


class SwitchTests(BulkRequestTestCase):
    def test_off_every_url_is_404(self):
        with override_settings(BULK_IMPORT_ENABLED=False):
            responses = [self.send(), self.known([1]), self.client.get(STATUS), self.client.post(CANCEL)]
            self.client.logout()
            responses += [self.client.get(url) for url in (*POSTS, STATUS)]

        self.assertEqual({response.status_code for response in responses}, {404})
        self.assertFalse(UploadedFile.objects.exists())

    def test_off_nothing_starts_and_on_again_the_files_continue(self):
        self.send()
        self.send(make_gpx(start=START + timedelta(days=1)))
        self.assertEqual(len(self.queue), 1)

        with override_settings(BULK_IMPORT_ENABLED=False):
            self.run_one()  # a step that was already queued imports nothing
            bulk.kick()
        self.assertEqual((self.queue, cache.get(bulk.LEASE_KEY)), ([], None))
        self.assertEqual(UploadedFile.objects.filter(status="pending").count(), 2)

        bulk.kick()
        while self.queue:
            self.run_one()
        self.assertEqual(UploadedFile.objects.filter(status="done").count(), 2)

    def test_a_running_step_stops_after_its_file(self):
        self.send()
        self.send(make_gpx(start=START + timedelta(days=1)))
        switch = override_settings(BULK_IMPORT_ENABLED=False)
        real = bulk.import_upload

        def switch_off_midway(pk):
            switch.enable()
            self.addCleanup(switch.disable)
            real(pk)

        with patch.object(bulk, "import_upload", side_effect=switch_off_midway):
            self.run_one()

        self.assertEqual((self.queue, cache.get(bulk.LEASE_KEY)), ([], None))
        self.assertEqual(
            list(UploadedFile.objects.order_by("pk").values_list("status", flat=True)), ["done", "pending"]
        )

    def test_off_single_uploads_work(self):
        with override_settings(BULK_IMPORT_ENABLED=False), self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("activity_upload"), {"file": upload_of("day.gpx", make_gpx())})

        self.single_delay.assert_called_once_with(UploadedFile.objects.get(bulk=False).pk)


class AccessTests(BulkRequestTestCase):
    def test_anonymous_users_are_sent_to_the_login(self):
        self.client.logout()

        for response in (self.send(), self.known([1]), self.client.get(STATUS), self.client.post(CANCEL)):
            self.assertEqual(response.status_code, 302)
            self.assertIn("/accounts/login/", response["Location"])
        self.assertFalse(UploadedFile.objects.exists())

    def test_methods(self):
        for url in POSTS:
            self.assertEqual(self.client.get(url).status_code, 405, url)
        self.assertEqual(self.client.post(STATUS).status_code, 405)

    def test_posts_need_the_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)

        for url in POSTS:
            self.assertEqual(client.post(url).status_code, 403, url)

    def test_a_form_instead_of_json_is_a_bad_request(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        client.cookies["csrftoken"] = "a" * 32

        response = client.post(KNOWN, {"strava_ids": "1"}, HTTP_X_CSRFTOKEN="a" * 32)

        self.assertEqual(response.status_code, 400)

    def test_answers_are_not_stored(self):
        for response in (self.send(), self.known([1]), self.client.get(STATUS), self.client.post(CANCEL)):
            self.assertEqual((response.status_code, response["Cache-Control"]), (200, "no-store"))
        self.assertEqual(self.client.get(FILE)["Cache-Control"], "no-store")


class FileTests(BulkRequestTestCase):
    def test_queued_with_the_details(self):
        response = self.send(strava_id="42", title="Powder day", sport_type="Snowboard")

        self.assertEqual(response.json(), {"status": "queued", "message": uploads.MSG_QUEUED})
        upload = UploadedFile.objects.get()
        self.assertEqual(
            (upload.user, upload.bulk, upload.strava_id, upload.title, upload.sport_type),
            (self.user, True, 42, "Powder day", "Snowboard"),
        )
        self.single_delay.assert_not_called()
        self.assertEqual(len(self.queue), 1)

    def test_every_extension(self):
        files = [
            ("a.GPX", make_gpx()),
            ("b.fit", make_fit()),
            ("c.gpx.gz", gzip.compress(make_gpx(start=START + timedelta(days=1)))),
            ("d.fit.gz", gzip.compress(make_fit(START + timedelta(days=2)))),
        ]
        for name, data in files:
            self.assertEqual(self.send(data, name).json()["status"], "queued", name)

    def test_duplicate_deleted_busy_and_rejected(self):
        self.send(strava_id="1")
        IgnoredSource.objects.create(user=self.user, provider="strava", external_id="2")

        answers = [
            self.send(strava_id="1"),
            self.send(make_gpx(name="x"), strava_id="2"),
            self.send(strava_id="3"),  # the waiting row already holds another id
            self.send(b"\x1f\x8bbroken", "e.gpx.gz"),
        ]

        self.assertEqual([a.json()["status"] for a in answers], ["duplicate", "deleted", "busy", "rejected"])
        self.assertEqual([a.status_code for a in answers], [200] * 4)
        self.assertFalse(any("stop" in a.json() for a in answers))
        # ``busy`` leaves a note without data for the id it could not store
        self.assertEqual(
            list(UploadedFile.objects.values_list("strava_id", "status").order_by("strava_id")),
            [(1, "pending"), (3, "failed")],
        )

    def test_full_storage_says_stop(self):
        with patch.object(uploads, "USER_STORAGE_CAP_BYTES", 1):
            response = self.send()

        self.assertEqual(response.json(), {"status": "rejected", "message": uploads.MSG_STORAGE_FULL, "stop": True})
        self.assertFalse(UploadedFile.objects.exists())

    def test_bad_fields_store_nothing(self):
        cases = [
            {"strava_id": "abc"},
            {"strava_id": "-1"},
            {"strava_id": "0"},
            {"strava_id": "1_000"},
            {"strava_id": "٣"},
            {"strava_id": str(2**63)},
            {"strava_id": "9" * 5000},
            {"sport_type": "Run"},
        ]
        for fields in cases:
            with self.subTest(fields=str(fields)[:40]):
                self.assertEqual(self.send(**fields).status_code, 400)
        for name in ("day.tcx", "day.gz", "day.zip", "gpx"):
            with self.subTest(name):
                self.assertEqual(self.send(name=name).status_code, 400)
        self.assertEqual(self.client.post(FILE, {}).status_code, 400)
        self.assertFalse(UploadedFile.objects.exists())

    def test_body_limit(self):
        response = self.client.generic(
            "POST", FILE, b"", content_type="multipart/form-data", CONTENT_LENGTH=str(27_262_977)
        )
        self.assertEqual(response.status_code, 413)
        # Above the default limit of other paths
        self.assertEqual(self.send(b"x" * 3_000_000).status_code, 200)

    def test_a_storing_error_is_answered_without_details(self):
        with patch("activities.views.upload_bulk.store_upload", side_effect=RuntimeError("secret.gpx content")):
            with self.assertLogs("activities.views.upload_bulk", "ERROR") as logs:
                response = self.send(name="secret.gpx")

        self.assertEqual(response.status_code, 500)
        self.assertNotIn("secret", "".join(logs.output) + response.content.decode())
        self.assertFalse(cache.get(f"zz-rl:file_import:{self.user.id}:3600:{int(NOW // 3600)}"))


LIMITS = {"file_import": [(400, 3600), (800, 86400)], "file_import_request": [(1200, 3600), (3000, 86400)]}


class LimitTests(BulkRequestTestCase):
    def use(self, action):
        """How much of the hourly window of ``action`` is used."""
        return cache.get(f"zz-rl:{action}:{self.user.id}:3600:{int(NOW // 3600)}") or 0

    def fill(self, action, value):
        cache.set(f"zz-rl:{action}:{self.user.id}:3600:{int(NOW // 3600)}", value, 3600)

    def test_configured_limits(self):
        from django.conf import settings

        for action, windows in LIMITS.items():
            self.assertEqual(settings.USER_ACTION_RATE_LIMITS[action], windows)

    def test_only_queued_files_count_as_imports(self):
        self.send()
        self.send()  # duplicate
        self.send(b"\x1f\x8bbroken")  # rejected
        self.send(sport_type="Run")  # 400
        self.known([1])

        self.assertEqual((self.use("file_import"), self.use("file_import_request")), (1, 5))

    def test_the_401st_file_in_an_hour_is_refused(self):
        self.fill("file_import", 399)
        self.assertEqual(self.send().json()["status"], "queued")

        with patch("activities.views.upload_bulk.store_upload") as store:
            response = self.send(make_gpx(name="x"))

        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response["Retry-After"]), 0)
        store.assert_not_called()

    def test_the_request_limit_covers_both_posts_and_is_checked_first(self):
        self.fill("file_import_request", 1200)

        with patch("activities.views.upload_bulk.store_upload") as store:
            for response in (self.send(), self.send(sport_type="Run"), self.known([1])):
                self.assertEqual(response.status_code, 429)
                self.assertGreater(int(response["Retry-After"]), 0)

        store.assert_not_called()
        self.assertEqual(self.client.get(STATUS).status_code, 200)
        self.assertEqual(self.client.post(CANCEL).status_code, 200)

    def test_staff_are_exempt(self):
        User.objects.filter(pk=self.user.pk).update(is_staff=True)
        self.fill("file_import_request", 1200)

        self.assertEqual(self.send().status_code, 200)


class KnownTests(BulkRequestTestCase):
    def test_imported_and_deleted_ids_of_this_user_only(self):
        make_activity(self.user, strava_id=1)
        attached = make_activity(self.user, start=START + timedelta(days=1))
        ensure_source(attached, "strava", "2")
        IgnoredSource.objects.create(user=self.user, provider="strava", external_id="3")
        make_activity(self.other, strava_id=4)
        IgnoredSource.objects.create(user=self.other, provider="strava", external_id="5")

        response = self.known(["1", 2, "3", "4", "5", "6", "1"])

        self.assertEqual(response.json(), {"imported": ["1", "2"], "deleted": ["3"]})

    def test_the_number_of_queries_does_not_grow(self):
        with CaptureQueriesContext(connection) as one:
            self.assertEqual(self.known([1]).status_code, 200)
        cache.clear()
        with CaptureQueriesContext(connection) as many:
            self.assertEqual(self.known(list(range(1, 2001))).status_code, 200)

        self.assertEqual(len(one), len(many))

    def test_bad_requests(self):
        for ids in (list(range(1, 2002)), ["a"], [-1], [1.5], [True], [None], [2**63], ["9" * 5000], "1", {"1": 1}):
            with self.subTest(str(ids)[:40]):
                self.assertEqual(self.known(ids).status_code, 400)
        for body in ("", "not json", "[1]", "1", "{}", "[" * 100_000):
            with self.subTest(body[:20]):
                response = self.client.post(KNOWN, body, content_type="application/json")
                self.assertEqual(response.status_code, 400)


class StatusTests(BulkRequestTestCase):
    def bulk_row(self, number, status="pending", user=None, **kwargs):
        return make_upload(
            user or self.user, name=f"{number}.gpx", status=status, sha=f"{number:064}", bulk=True, **kwargs
        )

    def test_counts_and_files(self):
        self.bulk_row(1)
        self.bulk_row(2, "done", processed_on=timezone.now())
        activity = make_activity(self.user)
        source = ensure_source(activity, "file", "3" * 64)
        attached = self.bulk_row(3, "attached", source=source, processed_on=timezone.now() - timedelta(minutes=1))
        failed = self.bulk_row(4, "failed", error="Broken.", processed_on=timezone.now())
        self.bulk_row(5, "failed", user=self.other)
        make_upload(self.user, name="single.gpx", status="failed", sha="6" * 64)
        self.bulk_row(7, "failed", processed_on=timezone.now() - timedelta(hours=49))

        response = self.client.get(STATUS)

        self.assertEqual(
            response.json(),
            {
                "waiting": 1,
                "done": 1,
                "attached": 1,
                "failed": 1,
                "files": [
                    {"id": failed.pk, "name": "4.gpx", "message": "Broken.", "activity_id": None},
                    {"id": attached.pk, "name": "3.gpx", "message": bulk.MSG_ATTACHED, "activity_id": activity.pk},
                ],
            },
        )

    def test_old_rows_count_while_they_wait_and_after_they_finish_lately(self):
        waiting = self.bulk_row(1)
        late = self.bulk_row(2, "failed", error="Broken.", processed_on=timezone.now())
        UploadedFile.objects.filter(pk__in=(waiting.pk, late.pk)).update(created_on=timezone.now() - timedelta(days=5))

        data = self.client.get(STATUS).json()

        self.assertEqual((data["waiting"], data["failed"]), (1, 1))
        self.assertEqual([file["id"] for file in data["files"]], [late.pk])

    def test_the_latest_50_files(self):
        now = timezone.now()
        for number in range(52):
            self.bulk_row(number, "failed", processed_on=now + timedelta(seconds=number))

        data = self.client.get(STATUS).json()

        self.assertEqual((data["failed"], len(data["files"])), (52, 50))
        self.assertEqual(data["files"][0]["name"], "51.gpx")


class CancelTests(BulkRequestTestCase):
    def test_only_own_waiting_bulk_files_go(self):
        make_upload(self.user, sha="1" * 64, bulk=True)
        make_upload(self.user, sha="2" * 64, bulk=True, status="done")
        make_upload(self.user, sha="3" * 64)
        make_upload(self.other, sha="4" * 64, bulk=True)

        response = self.client.post(CANCEL)

        self.assertEqual(response.json(), {"cancelled": 1})
        self.assertEqual(sorted(UploadedFile.objects.values_list("sha256", flat=True)), ["2" * 64, "3" * 64, "4" * 64])

    def test_a_file_cancelled_while_it_is_parsed_is_gone(self):
        self.send()
        real = uploads.parse_activity_file

        def cancel_then_parse(raw):
            self.client.post(CANCEL)
            return real(raw)

        with patch.object(uploads, "parse_activity_file", side_effect=cancel_then_parse):
            self.run_one()

        self.assertFalse(UploadedFile.objects.exists())
        self.assertFalse(Activity.objects.exists())


@override_settings(CACHES=CACHES, BULK_IMPORT_ENABLED=True)
class CancelLockedRowTests(Setup, TransactionTestCase):
    def test_cancel_does_not_wait_for_the_file_being_imported(self):
        locked = make_upload(self.user, sha="1" * 64, bulk=True)
        make_upload(self.user, sha="2" * 64, bulk=True)
        other = connections.create_connection("default")
        self.addCleanup(other.close)
        other.set_autocommit(False)
        with other.cursor() as cursor:
            cursor.execute("SELECT id FROM activities_uploadedfile WHERE id = %s FOR UPDATE", [locked.pk])
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                # A wait for the row would fail the request
                cursor.execute("SET LOCAL lock_timeout = '2s'")
                response = self.client.post(CANCEL)
        finally:
            other.rollback()

        self.assertEqual(response.json(), {"cancelled": 1})
        self.assertEqual(list(UploadedFile.objects.values_list("pk", flat=True)), [locked.pk])
