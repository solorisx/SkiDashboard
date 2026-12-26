"""The import endpoints of /api/v1/: send a file, follow it, remove it."""

import gzip
import threading
import time
from datetime import timedelta
from itertools import count
from unittest.mock import patch

from allauth.account.models import EmailAddress
from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from activities.ingest import files, fit, uploads
from activities.ingest.uploads import import_upload
from activities.models import Activity, ActivitySource, IgnoredSource, UploadedFile
from activities.sources import ensure_source
from activities.tasks import import_uploaded_file_task
from activities.tests.test_ingest_uploads import START, make_fit, make_gpx
from api import imports
from core.ratelimit import _windows

from .support import make_activity, make_area

SEND = "/api/v1/imports/files"
LIST = "/api/v1/imports"
Status = UploadedFile.Status
numbers = count()


def make_file(user, status=Status.PENDING, age=timedelta(), activity=None, canonical=True, **fields):
    """A row as the import leaves it; ``age`` is the time since it was sent, and since it finished."""
    number = next(numbers)
    when = timezone.now() - age
    values = {
        "sha256": f"{number:064}",
        "original_name": f"{number}.gpx",
        "data": b"x",
        "size_bytes": 1,
        "compressed_bytes": 1,
        "processed_on": None if status == Status.PENDING else when,
    }
    if activity is not None:
        values["source"] = ensure_source(activity, "file", values["sha256"], canonical=canonical)
    upload = UploadedFile.objects.create(user=user, status=status, **{**values, **fields})
    UploadedFile.objects.filter(pk=upload.pk).update(created_on=when)
    return upload


class ImportsMixin:
    def sign_in(self):
        cache.clear()
        self.user = User.objects.create_user("a", "a@example.com")
        enabled = override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({self.user.pk}))
        enabled.enable()
        self.addCleanup(enabled.disable)
        self.client.force_login(self.user)
        patcher = patch.object(import_uploaded_file_task, "delay")
        self.delay = patcher.start()
        self.addCleanup(patcher.stop)

    def send(self, data=None, name="day.gpx", client=None):
        data = make_gpx() if data is None else data
        return (client or self.client).post(SEND, {"file": SimpleUploadedFile(name, data)})

    def listed(self):
        response = self.client.get(LIST)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def used(self, action):
        """What the user's hourly window of ``action`` counts."""
        key = next(iter(_windows(action, self.user, time.time())))[0]
        return cache.get(key) or 0


class SendTests(ImportsMixin, TestCase):
    def setUp(self):
        self.sign_in()

    def test_gpx_and_fit_plain_and_gzipped_are_imported_and_listed_with_their_day(self):
        cases = [
            ("a.gpx", make_gpx(start=START)),
            ("b.GPX.GZ", gzip.compress(make_gpx(start=START + timedelta(days=1)))),
            ("c.fit", make_fit(start=START + timedelta(days=2))),
            ("d.fit.gz", gzip.compress(make_fit(start=START + timedelta(days=3)))),
        ]
        for bulk_setting in (False, True):
            for name, data in cases:
                with self.subTest(name=name, bulk=bulk_setting), override_settings(BULK_IMPORT_ENABLED=bulk_setting):
                    UploadedFile.objects.all().delete()
                    Activity.objects.all().delete()
                    with self.captureOnCommitCallbacks(execute=True):
                        response = self.send(data, name)
                    upload = UploadedFile.objects.get()
                    self.assertEqual(
                        response.json(), {"result": "queued", "reason": None, "id": upload.pk, "day_id": None}
                    )
                    self.delay.assert_called_with(upload.pk)
                    self.assertFalse(upload.bulk)

                    import_upload(upload.pk)

                    found = self.listed()
                    day = Activity.objects.get()
                    row = found["files"][0]
                    self.assertEqual(
                        (row["id"], row["name"], row["state"], row["reason"]), (upload.pk, name, "done", None)
                    )
                    self.assertEqual((row["day"]["id"], row["day"]["date"]), (day.pk, str(day.start_time.date())))
                    self.assertEqual((found["bulk"], found["done"], found["newest_day_id"]), (bulk_setting, 1, day.pk))

    def test_a_large_file_is_sent_gzipped_whatever_its_name(self):
        big = make_gpx().replace(b"</gpx>", b"<!--" + b"x" * 6_000_000 + b"--></gpx>")
        self.assertEqual(self.send(big).status_code, 413)

        response = self.send(gzip.compress(big), "day.gpx")

        self.assertEqual(response.json()["result"], "queued")
        self.assertEqual(UploadedFile.objects.get().size_bytes, len(big))

    def test_a_small_body_that_unpacks_past_the_file_limit_is_rejected(self):
        response = self.send(gzip.compress(b"0" * (files.MAX_FILE_BYTES + 1)), "day.gpx.gz")

        self.assertEqual(response.json(), {"result": "rejected", "reason": "wrong_format", "id": None, "day_id": None})
        self.assertFalse(UploadedFile.objects.exists())
        self.assertEqual(self.used("file_upload"), 0)

    def test_a_known_file_names_its_day_and_does_not_count(self):
        day = make_activity(self.user)
        data = make_gpx()
        with self.captureOnCommitCallbacks(execute=True):
            first = self.send(data).json()
        UploadedFile.objects.filter(pk=first["id"]).update(
            status=Status.DONE, source=ensure_source(day, "file", "x" * 64, canonical=True)
        )

        response = self.send(data)

        self.assertEqual(
            response.json(), {"result": "duplicate", "reason": "known", "id": first["id"], "day_id": day.pk}
        )
        self.assertEqual((self.used("file_upload"), self.used("file_import_request")), (1, 2))

    def test_another_users_equal_file_is_not_known(self):
        other = User.objects.create_user("b")
        theirs = uploads.store_upload(other, "theirs.gpx", make_gpx()).upload

        response = self.send().json()

        self.assertEqual(response["result"], "queued")
        self.assertNotEqual(response["id"], theirs.pk)

    def test_no_storage_limit(self):
        make_file(self.user, compressed_bytes=300 * 1024 * 1024)  # no such data is stored

        response = self.send()

        self.assertEqual(response.json()["result"], "queued")
        self.assertEqual(UploadedFile.objects.count(), 2)

    def test_names_with_paths_and_control_characters_are_cleaned(self):
        response = self.send(name="../../et\x07c/da\u202ey.gpx")

        self.assertEqual(UploadedFile.objects.get(pk=response.json()["id"]).original_name, "day.gpx")

    def test_limits_answer_429_with_retry_after(self):
        for action in ("file_import_request", "file_upload"):
            limits = {**settings.USER_ACTION_RATE_LIMITS, action: [(0, 3600)]}
            with self.subTest(action), override_settings(USER_ACTION_RATE_LIMITS=limits):
                response = self.send()

                self.assertEqual((response.status_code, response.json()["error"]["code"]), (429, "rate_limited"))
                self.assertGreater(int(response["Retry-After"]), 0)
        self.assertFalse(UploadedFile.objects.exists())

    def test_a_failure_is_refunded_and_logs_the_type_only(self):
        with patch.object(uploads, "store_upload", side_effect=RuntimeError("secret-name.gpx")):
            with self.assertLogs("api.imports", "ERROR") as logs:
                response = self.send(name="secret-name.gpx")

        self.assertEqual((response.status_code, response.json()["error"]["code"]), (500, "server_error"))
        self.assertEqual(
            [record.getMessage() for record in logs.records],
            [f"Storing an upload failed for user {self.user.pk}: RuntimeError"],
        )
        self.assertIsNone(logs.records[0].exc_info)
        self.assertEqual(self.used("file_upload"), 0)

    def test_requests_without_a_usable_file_store_nothing(self):
        multipart = "multipart/form-data; boundary=B"
        part = '--B\r\nContent-Disposition: form-data; name="file"; filename="{}"\r\n{}\r\nx\r\n--B--\r\n'
        post = lambda body, kind: self.client.generic("POST", SEND, body, content_type=kind)  # noqa: E731
        cases = [
            ("wrong name", self.send(name="day.txt"), 422, "wrong_type"),
            ("gz of another type", self.send(name="day.zip.gz"), 422, "wrong_type"),
            ("no name", self.client.post(SEND, {"file": SimpleUploadedFile("x", b"x")}), 422, "wrong_type"),
            ("no file", self.client.post(SEND, {}), 422, "validation_error"),
            ("text field", self.client.post(SEND, {"file": "day.gpx"}), 422, "validation_error"),
            ("empty name", post(part.format("", ""), multipart), 422, "validation_error"),
            ("json", post(b"{}", "application/json"), 422, "validation_error"),
            ("no content type", post(b"x", ""), 422, "validation_error"),
            ("no boundary", post(b"x", "multipart/form-data"), 400, "bad_request"),
            (
                "bad base64",
                post(
                    part.format("day.gpx", "Content-Transfer-Encoding: base64\r\n").replace("x\r\n--", "a\r\n--"),
                    multipart,
                ),
                400,
                "bad_request",
            ),
            (
                "too many files",
                self.client.post(SEND, {f"f{i}": SimpleUploadedFile("a", b"") for i in range(101)}),
                400,
                "bad_request",
            ),
            ("too many fields", self.client.post(SEND, {f"f{i}": "1" for i in range(1001)}), 400, "bad_request"),
            (
                "charset of a form",
                post(b"a=1", "application/x-www-form-urlencoded; charset=latin-1"),
                400,
                "bad_request",
            ),
        ]
        for label, response, status, code in cases:
            with self.subTest(label):
                self.assertEqual((response.status_code, response.json()["error"]["code"]), (status, code))
        self.assertFalse(UploadedFile.objects.exists())

    def test_cut_off_multipart_never_fails_the_server(self):
        whole = b'--B\r\nContent-Disposition: form-data; name="file"; filename="a.gpx"\r\n\r\nxyz\r\n--B--\r\n'
        for length in range(len(whole)):
            with self.subTest(length):
                response = self.client.generic(
                    "POST", SEND, whole[:length], content_type="multipart/form-data; boundary=B"
                )

                self.assertLess(response.status_code, 500)

    def test_csrf_anonymous_and_not_on_the_list(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        upload = make_file(self.user)
        for response in (self.send(client=strict), strict.delete(f"{LIST}/{upload.pk}")):
            self.assertEqual((response.status_code, response.json()["error"]["code"]), (403, "csrf_failed"))
        other = Client()
        for status in (401, 404):
            for response in (self.send(client=other), other.get(LIST), other.delete(f"{LIST}/{upload.pk}")):
                self.assertEqual(response.status_code, status)
            other.force_login(User.objects.get_or_create(username="c")[0])
        self.assertEqual(UploadedFile.objects.count(), 1)


KNOWN, CANCEL = f"{LIST}/known", f"{LIST}/cancel"


@override_settings(BULK_IMPORT_ENABLED=True)
class BulkTests(ImportsMixin, TestCase):
    def setUp(self):
        self.sign_in()

    def bulk(self, data=None, name="day.gpx", client=None, **fields):
        file = SimpleUploadedFile(name, make_gpx() if data is None else data)
        return (client or self.client).post(SEND, {"file": file, "bulk": "true", **fields})

    def known(self, ids):
        return self.client.post(KNOWN, {"strava_activities": ids}, content_type="application/json")

    def held(self, user, strava_id):
        day = make_activity(user)
        ensure_source(day, ActivitySource.Provider.STRAVA, strava_id)
        return day

    @override_settings(BULK_IMPORT_ENABLED=False)
    def test_off_answers_404_and_takes_no_details(self):
        waiting = make_file(self.user, bulk=True)
        for response in (self.bulk(), self.known(["1"]), self.client.post(CANCEL)):
            self.assertEqual(response.status_code, 404)
        self.assertEqual(list(UploadedFile.objects.all()), [waiting])
        self.assertEqual(self.used("file_import"), 0)
        for field, value in (("strava_activity", "1"), ("title", "x"), ("title", ""), ("sport_type", "Snowboard")):
            file = SimpleUploadedFile("day.gpx", make_gpx())
            response = self.client.post(SEND, {"file": file, field: value})
            self.assertEqual(response.status_code, 422, field)
        response = self.client.post(SEND, {"file": SimpleUploadedFile("day.gpx", make_gpx()), "bulk": "false"})
        self.assertEqual(response.json()["result"], "queued")

    def test_a_file_waits_its_turn_with_what_the_export_says(self):
        with patch("activities.ingest.bulk.kick") as kick, self.captureOnCommitCallbacks(execute=True):
            response = self.bulk(strava_activity="77", title="  Morning\x00 ", sport_type="Snowboard")

        upload = UploadedFile.objects.get()
        self.assertEqual(response.json(), {"result": "queued", "reason": None, "id": upload.pk, "day_id": None})
        stored = (upload.bulk, upload.strava_id, upload.title, upload.sport_type)
        self.assertEqual(stored, (True, 77, "Morning", "Snowboard"))
        kick.assert_called()
        self.delay.assert_not_called()
        self.assertEqual((self.used("file_import"), self.used("file_upload")), (1, 0))
        self.assertEqual(self.used("file_import_request"), 1)

    def test_loose_files_send_empty_details(self):
        response = self.bulk(title="", sport_type="")

        self.assertEqual(response.json()["result"], "queued")
        self.assertIsNone(UploadedFile.objects.get().strava_id)

    def test_bad_details_store_nothing(self):
        cases = [{"strava_activity": value} for value in ("abc", "0", "-1", "+5", " 5", str(2**63))]
        cases.append({"sport_type": "Hike"})
        for fields in cases:
            with self.subTest(fields):
                response = self.bulk(**fields)
                self.assertEqual((response.status_code, response.json()["error"]["code"]), (422, "validation_error"))
        self.assertFalse(UploadedFile.objects.exists())
        self.assertEqual(self.used("file_import"), 0)

    def test_the_import_limit_is_its_own(self):
        with override_settings(
            USER_ACTION_RATE_LIMITS={**settings.USER_ACTION_RATE_LIMITS, "file_import": [(1, 3600)]}
        ):
            self.assertEqual(self.bulk().json()["result"], "queued")
            # Already there, so it costs nothing and is refused only by the full window
            refused = self.bulk(make_gpx(start=START + timedelta(days=1)))
            self.assertEqual(refused.status_code, 429)
            self.assertIn("Retry-After", refused)
            self.assertEqual(self.send(make_gpx(start=START + timedelta(days=2))).json()["result"], "queued")

    def test_deleted_and_busy_are_answers(self):
        IgnoredSource.objects.create(user=self.user, provider="strava", external_id="5")
        response = self.bulk(strava_activity="5")
        self.assertEqual((response.json()["result"], response.json()["reason"]), ("deleted", "deleted"))

        self.assertEqual(self.bulk(strava_activity="6").json()["result"], "queued")
        response = self.bulk(strava_activity="7")
        self.assertEqual((response.json()["result"], response.json()["reason"]), ("busy", "busy"))

    def test_a_day_the_user_has_is_a_duplicate(self):
        day = self.held(self.user, "8")

        response = self.bulk(strava_activity="8")

        self.assertEqual((response.json()["result"], response.json()["day_id"]), ("duplicate", day.pk))
        self.assertEqual(self.used("file_import"), 0)

    def test_known_answers_for_the_caller_only_and_each_id_once(self):
        other = User.objects.create_user("b", "b@example.com")
        self.held(self.user, "1")
        self.held(other, "2")
        IgnoredSource.objects.create(user=self.user, provider="strava", external_id="3")
        IgnoredSource.objects.create(user=other, provider="strava", external_id="4")

        response = self.known(["1", "1", "2", "3", "3", "4", "001"])

        self.assertEqual(response.json(), {"imported": ["1"], "deleted": ["3"]})
        self.assertEqual(self.used("file_import_request"), 1)

    def test_known_takes_digits_only_and_at_most_2000(self):
        for ids in (["x"], ["0"], ["-1"], [""], [5], [str(2**63)], ["1"] * 2001, "1", None):
            with self.subTest(str(ids)[:20]):
                self.assertEqual(self.known(ids).status_code, 422)
        self.assertEqual(self.known([str(n) for n in range(1, 2001)]).status_code, 200)

    def test_cancel_drops_the_caller_s_waiting_bulk_files_and_keeps_days(self):
        other = User.objects.create_user("b", "b@example.com")
        day = make_activity(self.user)
        kept = [
            make_file(self.user, Status.DONE, activity=day, bulk=True),
            make_file(self.user),  # sent on its own: it has its task
            make_file(other, bulk=True),
        ]
        make_file(self.user, bulk=True)
        make_file(self.user, bulk=True)

        response = self.client.post(CANCEL)

        self.assertEqual(response.json(), {"cancelled": 2})
        self.assertEqual(set(UploadedFile.objects.all()), set(kept))
        self.assertTrue(Activity.objects.filter(pk=day.pk).exists())

    def test_csrf_and_sign_in(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        for response in (
            self.bulk(client=strict),
            strict.post(KNOWN, {"strava_activities": []}, content_type="application/json"),
            strict.post(CANCEL),
        ):
            self.assertEqual((response.status_code, response.json()["error"]["code"]), (403, "csrf_failed"))
        for response in (self.bulk(client=Client()), Client().post(CANCEL)):
            self.assertEqual(response.status_code, 401)
        self.assertFalse(UploadedFile.objects.exists())


class AccountSwitchTests(TestCase):
    """The client sends a file with the CSRF token from before it asked who is signed in."""

    PASSWORD = "a-long-test-password-1"

    def setUp(self):
        cache.clear()
        self.users = [User.objects.create_user(name, f"{name}@example.com", self.PASSWORD) for name in ("a", "b")]
        for user in self.users:
            EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
        enabled = override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS={user.pk for user in self.users})
        enabled.enable()
        self.addCleanup(enabled.disable)
        self.client = Client(enforce_csrf_checks=True)

    def token(self):
        return self.client.cookies[settings.CSRF_COOKIE_NAME].value

    def sign_in(self, user):
        """Through the sign-in form, as in a second tab."""
        self.client.get("/accounts/login/")
        response = self.client.post(
            "/accounts/login/", {"login": user.email, "password": self.PASSWORD, "csrfmiddlewaretoken": self.token()}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get("/api/v1/me").json()["id"], user.pk)

    def send(self, token):
        file = SimpleUploadedFile("day.gpx", make_gpx())
        return self.client.post(SEND, {"file": file}, HTTP_X_CSRFTOKEN=token)

    def test_a_token_from_before_another_sign_in_stores_nothing(self):
        first, second = self.users
        self.sign_in(first)
        old = self.token()
        self.client.post("/accounts/logout/", {"csrfmiddlewaretoken": old})
        self.sign_in(second)

        self.assertEqual(self.send(old).status_code, 403)
        self.assertFalse(UploadedFile.objects.exists())
        # The second user's own token is accepted
        self.assertEqual(self.send(self.token()).status_code, 200)
        self.assertEqual(UploadedFile.objects.get().user, second)


class ReasonTests(TestCase):
    def test_every_message_has_a_code(self):
        found = {
            getattr(module, name)
            for module in (files, fit, uploads)
            for name in dir(module)
            if name.startswith("MSG_") and name != "MSG_QUEUED"  # the success message
        }
        self.assertEqual(found - imports.REASONS.keys(), set())
        self.assertEqual(set(imports.MESSAGES), set(imports.Reason.__args__))


class ListTests(ImportsMixin, TestCase):
    def setUp(self):
        self.sign_in()

    def test_states_reasons_order_and_what_is_left_out(self):
        area = make_area("Hill")
        older = make_activity(self.user, ski_area=area, start_time=START)
        newer = make_activity(self.user, start_time=START + timedelta(days=1))
        lost = timedelta(minutes=121)
        rows = {
            "pending": make_file(self.user, age=timedelta(minutes=119)),
            "bulk": make_file(self.user, bulk=True, age=timedelta(days=9)),
            "done": make_file(self.user, Status.DONE, activity=older),
            "attached": make_file(self.user, Status.ATTACHED, activity=newer, canonical=False, age=timedelta(hours=1)),
            "failed": make_file(self.user, Status.FAILED, error=files.MSG_NO_ELEVATION, age=timedelta(hours=2)),
            "odd": make_file(self.user, Status.FAILED, error="something /path", age=timedelta(hours=3)),
            "lost": make_file(self.user, age=lost),
        }
        make_file(self.user, Status.FAILED, age=timedelta(hours=49))
        make_file(self.user, Status.FAILED, compressed_bytes=0, data=b"", error=uploads.MSG_BUSY)  # a note
        make_file(User.objects.create_user("b"))

        found = self.listed()

        self.assertEqual(
            [(row["id"], row["state"], row["reason"]) for row in found["files"]],
            [
                (rows["lost"].pk, "failed", "failed"),
                (rows["attached"].pk, "attached", None),
                (rows["failed"].pk, "failed", "no_elevation"),
                (rows["odd"].pk, "failed", "failed"),
                (rows["done"].pk, "done", None),
                (rows["pending"].pk, "pending", None),
                (rows["bulk"].pk, "pending", None),
            ],
        )
        self.assertEqual([found[key] for key in ("pending", "done", "attached", "failed")], [2, 1, 1, 3])
        self.assertEqual(found["newest_day_id"], newer.pk)
        done = found["files"][4]
        self.assertEqual(done["day"], {"id": older.pk, "date": "2026-01-10", "area": "Hill"})
        self.assertEqual(done["name"], rows["done"].original_name)
        self.assertTrue(done["sent_at"])
        self.assertNotIn("/path", str(found))
        # Reading changes nothing
        self.assertEqual(UploadedFile.objects.get(pk=rows["lost"].pk).status, Status.PENDING)

    def test_an_old_file_that_waits_for_its_turn_is_still_pending(self):
        waiting = make_file(self.user, age=timedelta(minutes=181))
        lost = make_file(self.user, age=timedelta(minutes=181))
        uploads.note_waiting(waiting.pk)

        found = self.listed()

        self.assertEqual(
            {row["id"]: row["state"] for row in found["files"]}, {waiting.pk: "pending", lost.pk: "failed"}
        )
        self.assertEqual((found["pending"], found["failed"]), (1, 1))

    def test_nothing_sent(self):
        self.assertEqual(
            self.listed(),
            {"bulk": False, "pending": 0, "done": 0, "attached": 0, "failed": 0, "newest_day_id": None, "files": []},
        )

    def test_fifty_rows_and_a_constant_number_of_queries(self):
        area = make_area()

        def add():
            activity = make_activity(self.user, ski_area=area, start_time=START + timedelta(days=next(numbers)))
            make_file(self.user, Status.DONE, activity=activity)

        def measure():
            with CaptureQueriesContext(connection) as queries:
                found = self.listed()
            sql = " ".join(query["sql"] for query in queries)
            for column in ('"data"', '"geom"', '"start_position"'):
                self.assertNotIn(column, sql)
            return len(queries), found

        add()
        one, _ = measure()
        for _ in range(50):
            add()
        many, found = measure()

        self.assertEqual(many, one)
        self.assertEqual((len(found["files"]), found["done"]), (50, 51))


class RemoveTests(ImportsMixin, TestCase):
    def setUp(self):
        self.sign_in()

    def remove(self, pk):
        return self.client.delete(f"{LIST}/{pk}")

    def test_failed_pending_and_attached_files_go_and_a_day_stays(self):
        day = make_activity(self.user)
        made = make_file(self.user, Status.DONE, activity=day)
        gone = [
            make_file(self.user),
            make_file(self.user, Status.FAILED),
            make_file(self.user, Status.ATTACHED, activity=day, canonical=False),
        ]
        for upload in gone:
            response = self.remove(upload.pk)
            self.assertEqual((response.status_code, response.content), (204, b""))

        response = self.remove(made.pk)

        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "is_day"))
        self.assertEqual(list(UploadedFile.objects.values_list("pk", flat=True)), [made.pk])
        self.assertTrue(Activity.objects.filter(pk=day.pk).exists())

    def test_a_foreign_a_missing_and_an_impossible_id(self):
        theirs = make_file(User.objects.create_user("b"))
        for pk in (theirs.pk, 10**9, 10**30, -1):
            with self.subTest(pk):
                self.assertEqual(self.remove(pk).status_code, 404)
        self.assertTrue(UploadedFile.objects.filter(pk=theirs.pk).exists())


class ParallelTests(ImportsMixin, TransactionTestCase):
    def setUp(self):
        self.sign_in()

    def test_equal_files_at_once_give_one_row_one_task_and_one_counted_upload(self):
        clients = [Client() for _ in range(8)]
        for client in clients:
            client.force_login(self.user)
        data, start, answers = make_gpx(), threading.Barrier(8), []

        def post(client):
            try:
                start.wait()
                answers.append(self.send(data, client=client).json())
            finally:
                connections.close_all()

        # The counters are not atomic, so what is given back is counted here rather than read from the cache
        with patch.object(imports, "refund", wraps=imports.refund) as refunded:
            threads = [threading.Thread(target=post, args=(client,)) for client in clients]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)

        upload = UploadedFile.objects.get()
        self.assertEqual(sorted(answer["result"] for answer in answers), ["duplicate"] * 7 + ["queued"])
        self.assertEqual({answer["id"] for answer in answers}, {upload.pk})
        self.delay.assert_called_once_with(upload.pk)
        self.assertEqual(refunded.call_count, 7)

    def test_a_file_that_is_being_imported_is_busy_without_waiting(self):
        upload = make_file(self.user)
        locked, release = threading.Event(), threading.Event()

        def hold():
            try:
                with transaction.atomic():
                    UploadedFile.objects.select_for_update().get(pk=upload.pk)
                    locked.set()
                    release.wait(10)
            finally:
                connections.close_all()

        holder = threading.Thread(target=hold)
        holder.start()
        try:
            self.assertTrue(locked.wait(10))
            response = self.client.delete(f"{LIST}/{upload.pk}")
            self.assertTrue(holder.is_alive())  # answered while the lock was held
        finally:
            release.set()
            holder.join(10)

        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "busy"))
        self.assertTrue(UploadedFile.objects.filter(pk=upload.pk).exists())
