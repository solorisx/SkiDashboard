"""Requests of signed-in users that an address can't understand get a 4xx answer and no error report."""

import json
from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError
from django.test import override_settings
from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart
from django.utils import timezone

from activities.models import Activity, Lap, LiftRide, Trip
from activities.tasks import import_uploaded_file_task
from activities.tests.test_upload_view import make_activity
from core import error_reports
from core.models import UserProfile
from core.tests_wsgi import CSRF_TOKEN, ApplicationTestCase
from cost.models import SeasonPass
from osm.models import Aerialway

JSON = "application/json"
XHR = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
FORM_BODY = encode_multipart(BOUNDARY, {"name": "Invented"})


@override_settings(
    DEBUG=False, ERROR_REPORT_EMAIL="owner@example.com", ALLOWED_HOSTS=["testserver"], BULK_IMPORT_ENABLED=True
)
class RequestTestCase(ApplicationTestCase):
    def setUp(self):
        super().setUp()
        error_reports.reset()
        self.publish = patch("core.error_reports._publish").start()
        self.addCleanup(patch.stopall)
        self.user = User.objects.create_user("skier", "skier@example.com")
        UserProfile.objects.get_or_create(user=self.user)
        self.client.force_login(self.user)
        self.signed_in = {
            "HTTP_COOKIE": f"csrftoken={CSRF_TOKEN}; sessionid={self.client.cookies['sessionid'].value}",
            "HTTP_X_CSRFTOKEN": CSRF_TOKEN,
        }
        self.activity = make_activity(self.user)
        self.trip = Trip.objects.create(
            user=self.user, name="Week", start_date=date(2026, 1, 10), end_date=date(2026, 1, 10)
        )

    def send(self, method, path, body=b"", content_type=JSON, **extra):
        return self.call(path, method, content_type, body, **{**self.signed_in, **extra})

    def assert_answer(self, status, *args, **kwargs):
        with self.assertNoLogs("django.request", "ERROR"), self.assertNoLogs("activities", "ERROR"):
            found = self.send(*args, **kwargs)
        self.assertEqual(found[0], status, found[2][:200])
        self.publish.assert_not_called()
        return found


class FormInsteadOfJsonTests(RequestTestCase):
    def test_a_form_is_a_bad_request(self):
        addresses = (
            ("POST", f"/trips/{self.trip.pk}/rename/"),
            ("POST", "/activities/api/activity-completeness-batch/"),
            ("POST", "/activities/api/activity-piste-completeness-batch/"),
            ("POST", "/api/lift-ride/"),
            ("POST", "/api/profile-timezone/"),
            ("POST", "/api/season-pass/"),
        )
        for method, path in addresses:
            with self.subTest(path):
                self.assert_answer(400, method, path, FORM_BODY, MULTIPART_CONTENT, **XHR)

    @override_settings(NEW_CLIENT_ENABLED=True)
    def test_the_api_answers_in_its_error_shape(self):
        with self.settings(NEW_CLIENT_USER_IDS=frozenset({self.user.pk})):
            for path in ("/api/v1/imports/known", "/api/v1/settings/detected-time-zone", "/api/v1/passes"):
                with self.subTest(path):
                    _, headers, content = self.assert_answer(400, "POST", path, FORM_BODY, MULTIPART_CONTENT)
                    self.assertEqual(headers["Content-Type"], "application/json")
                    self.assertIn("error", json.loads(content))

    def test_methods_that_read_the_body_themselves(self):
        # The CSRF check leaves these forms unread, so they arrive as bytes that are not JSON
        for method, path in (
            ("PATCH", f"/activities/api/activity/{self.activity.pk}/"),
            ("PATCH", "/api/lift-ride/"),
        ):
            with self.subTest(path):
                self.assert_answer(400, method, path, FORM_BODY, MULTIPART_CONTENT)


class UnusableJsonTests(RequestTestCase):
    BODIES = (
        b"[1]",
        b"1",
        b"null",
        b"not json",
        b'{"name": 1}',
        b'{"name": null}',
        b'{"name": ["a"]}',
        b'{"name": "\xff"}',
        b'"\xff\xfe\x00"',
        b"[" * 100_000,
        # A NUL character and half of a surrogate pair, escaped or as bytes
        b'{"name": "a\\u0000b"}',
        b'{"name": "a\\ud800"}',
        b'{"name": "\\udc00b"}',
        b'{"name": "a\xed\xa0\x80"}',
    )
    BATCH_BODIES = (
        b"[1]",
        b"1",
        b"not json",
        b'{"activity_ids": 1}',
        b'{"activity_ids": "12"}',
        b'{"activity_ids": {"1": 2}}',
        b'{"activity_ids": [true]}',
        b'{"activity_ids": [1.5]}',
        b'{"activity_ids": ["a"]}',
        b'{"activity_ids": [[1]]}',
        b'{"activity_ids": ["' + b"9" * 5000 + b'"]}',
        b'{"activity_ids": "\xff"}',
        b"[" * 100_000,
    )
    BATCHES = (
        "/activities/api/activity-completeness-batch/",
        "/activities/api/activity-piste-completeness-batch/",
    )

    def test_names(self):
        for method, path in (
            ("PATCH", f"/activities/api/activity/{self.activity.pk}/"),
            ("POST", f"/trips/{self.trip.pk}/rename/"),
        ):
            for body in self.BODIES:
                with self.subTest(path=path, body=body[:30]):
                    self.assert_answer(400, method, path, body)
        self.assertEqual(Trip.objects.get().name, "Week")
        self.assertFalse(Trip.objects.get().name_modified)
        self.assertEqual(Activity.objects.get().name, self.activity.name)

    def test_deeply_nested_json(self):
        now = timezone.now()
        lap = Lap.objects.create(
            activity=self.activity,
            timestamp=now,
            start_time=now,
            start_position=Point(7.1, 46.5, srid=4326),
            end_position=Point(7.2, 46.6, srid=4326),
            total_elapsed_time=timedelta(minutes=5),
            total_timer_time=timedelta(minutes=5),
            total_distance=1000,
        )
        ride = LiftRide.objects.create(
            lap=lap, aerialway=Aerialway.objects.create(aerialway="chair_lift", name="Invented lift"), timestamp=now
        )
        for method, path in (
            ("POST", "/api/lift-ride/"),
            ("PATCH", f"/api/lift-ride/{ride.pk}/"),
            ("POST", "/api/profile-timezone/"),
        ):
            for body in (b"[" * 100_000, b'{"timezone": ' + b"[" * 100_000):
                with self.subTest(path=path, body=body[:20]):
                    self.assert_answer(400, method, path, body)
        self.assertEqual(LiftRide.objects.get(), ride)
        self.assertEqual(UserProfile.objects.get(user=self.user).timezone, "UTC")

    def test_activity_ids(self):
        for path in self.BATCHES:
            for body in self.BATCH_BODIES:
                with self.subTest(path=path, body=body[:30]):
                    self.assert_answer(400, "POST", path, body, **XHR)


class SearchTests(RequestTestCase):
    def test_area_search(self):
        for path in (
            "/osm/skiarea-autocomplete/",
            "/cost/skiarea-autocomplete/",
            "/cost/home/skiarea-autocomplete/",
        ):
            with self.subTest(path), self.assertNoLogs("django.request", "ERROR"):
                response = self.client.get(path, {"q": "a\x00b"})
                self.assertEqual((response.status_code, response.json()["results"]), (200, []))
                self.publish.assert_not_called()


class MethodAndAddressTests(RequestTestCase):
    def test_season_pass_methods(self):
        season_pass = f"/api/season-pass/{self.activity.pk}/"
        for method, path in (
            ("GET", "/api/season-pass/"),
            ("PATCH", "/api/season-pass/"),
            ("DELETE", "/api/season-pass/"),
            ("GET", season_pass),
            ("HEAD", season_pass),
            ("POST", season_pass),
            ("PUT", season_pass),
        ):
            with self.subTest(method=method, path=path):
                self.assert_answer(405, method, path, b"{}")
        self.assertEqual(SeasonPass.objects.count(), 0)

    def test_strava_addresses(self):
        for value in ("\x00", "1\x00", "abc", "-1", "1.5", "\u0661", "9" * 5000):
            with self.subTest(value=value[:20]):
                path = f"/activities/strava/{value}/".encode().decode("latin-1")
                self.assert_answer(404, "GET", path)
        for value in ("123", "9" * 40):
            with self.subTest(value=value):
                self.assert_answer(404, "GET", f"/activities/strava/{value}/")

    def test_own_strava_id_leads_to_the_day(self):
        Activity.objects.filter(pk=self.activity.pk).update(strava_id=12345678901)
        headers = self.assert_answer(302, "GET", "/activities/strava/12345678901/")[1]
        self.assertEqual(headers["Location"], f"/activities/{self.activity.pk}/")


class UnchangedTests(RequestTestCase):
    def test_valid_requests(self):
        path = f"/activities/api/activity/{self.activity.pk}/"
        self.assert_answer(200, "PATCH", path, b'{"name": " New "}')
        self.assertEqual(Activity.objects.get().name, "New")
        self.assert_answer(200, "POST", f"/trips/{self.trip.pk}/rename/", b'{"name": "Trip"}')
        self.assertEqual(Trip.objects.get().name, "Trip")
        # Accents and emoji, sent as they are or as escapes (an emoji is a surrogate pair there)
        name = "Zürs café \U0001f3bf"
        for ensure_ascii in (True, False):
            body = json.dumps({"name": name}, ensure_ascii=ensure_ascii).encode()
            for method, url, model in (("PATCH", path, Activity), ("POST", f"/trips/{self.trip.pk}/rename/", Trip)):
                with self.subTest(url=url, ensure_ascii=ensure_ascii):
                    model.objects.update(name="Old")
                    self.assert_answer(200, method, url, body)
                    self.assertEqual(model.objects.get().name, name)
        for url in UnusableJsonTests.BATCHES:
            # The activity list sends the ids as text
            for ids in ([self.activity.pk], [str(self.activity.pk)]):
                with self.subTest(url=url, ids=ids):
                    body = json.dumps({"activity_ids": ids}).encode()
                    content = self.assert_answer(200, "POST", url, body, **XHR)[2]
                    self.assertIn(str(self.activity.pk), json.loads(content)["results"])
            for body in (b"{}", b'{"activity_ids": []}'):
                content = self.assert_answer(400, "POST", url, body, **XHR)[2]
                self.assertEqual(json.loads(content), {"error": "No activity IDs provided"})

    def test_the_new_api_takes_uploads_and_json(self):
        upload = encode_multipart(BOUNDARY, {"file": SimpleUploadedFile("day.gpx", b"x" * 2_000_000)})
        with self.settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({self.user.pk})):
            with patch.object(import_uploaded_file_task, "delay"):
                content = self.assert_answer(200, "POST", "/api/v1/imports/files", upload, MULTIPART_CONTENT)[2]
            self.assertEqual(json.loads(content)["result"], "queued")
            content = self.assert_answer(200, "POST", "/api/v1/imports/known", b'{"strava_activities": []}')[2]
            self.assertEqual(json.loads(content), {"imported": [], "deleted": []})

    def test_a_fault_of_ours_is_still_500(self):
        cases = (
            ("PATCH", f"/activities/api/activity/{self.activity.pk}/", b'{"name": "New"}', Activity),
            ("POST", f"/trips/{self.trip.pk}/rename/", b'{"name": "Trip"}', Trip),
        )
        for method, path, body, model in cases:
            for error in (DatabaseError, ValueError):
                error_reports.reset()
                self.publish.reset_mock()
                with (
                    self.subTest(path=path, error=error.__name__),
                    patch.object(model, "save", side_effect=error("invented")),
                    patch("logging.StreamHandler.emit"),
                ):
                    self.assertEqual(self.send(method, path, body)[0], 500)
                    self.publish.assert_called()

    def test_a_fault_in_a_batch_is_still_500(self):
        for url, name in zip(
            UnusableJsonTests.BATCHES,
            ("calculate_batch_activity_completeness", "calculate_batch_activity_piste_completeness"),
        ):
            with (
                self.subTest(url),
                patch(f"activities.views.api.{name}", side_effect=ValueError("invented")),
                patch("logging.StreamHandler.emit"),
            ):
                body = json.dumps({"activity_ids": [self.activity.pk]}).encode()
                self.assertEqual(self.send("POST", url, body, **XHR)[0], 500)
