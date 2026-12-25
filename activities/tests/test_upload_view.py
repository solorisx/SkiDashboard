from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities import forms
from activities.ingest.uploads import BUSY, DELETED, DUPLICATE, QUEUED, REJECTED, UploadResult
from activities.models import Activity, ActivitySource, UploadedFile
from activities.sources import ensure_source

User = get_user_model()

URL = reverse("activity_upload")
START = datetime(2026, 1, 10, 9, 0, tzinfo=timezone.utc)


def gpx_file(name="day.gpx", content=b"<gpx/>"):
    return SimpleUploadedFile(name, content, content_type="application/gpx+xml")


def make_activity(user, name="Morning run"):
    return Activity.objects.create(
        user=user,
        name=name,
        timestamp=START,
        start_time=START,
        total_elapsed_time=timedelta(minutes=10),
        total_timer_time=timedelta(minutes=10),
        total_distance=1000,
        start_position=Point(8.0, 46.0),
    )


def make_upload(user, name="day.gpx", status=UploadedFile.Status.PENDING, sha="a" * 64, **kwargs):
    return UploadedFile.objects.create(
        user=user,
        sha256=sha,
        original_name=name,
        data=b"x",
        size_bytes=1,
        compressed_bytes=1,
        status=status,
        **kwargs,
    )


def message_list(response):
    return [(message.level_tag, str(message)) for message in get_messages(response.wsgi_request)]


class UploadViewTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("uploader", "uploader@example.com")
        self.client.force_login(self.user)
        patcher = patch("activities.views.upload.store_upload")
        self.store = patcher.start()
        self.addCleanup(patcher.stop)
        self.store.return_value = UploadResult(QUEUED, "Queued.")
        # A fixed clock keeps the rate limit windows from rolling over mid-test
        patcher = patch("core.ratelimit.time")
        patcher.start().time.return_value = 1_800_000_000.0
        self.addCleanup(patcher.stop)

    def post(self, file=None):
        return self.client.post(URL, {"file": file or gpx_file()})


class AccessTests(UploadViewTestCase):
    def test_anonymous_users_are_redirected_to_login(self):
        self.client.logout()
        for response in (self.client.get(URL), self.post()):
            self.assertEqual(response.status_code, 302)
            self.assertIn(reverse("account_login"), response.url)
        self.store.assert_not_called()

    def test_post_without_csrf_token_is_refused(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(URL, {"file": gpx_file()})
        self.assertEqual(response.status_code, 403)
        self.store.assert_not_called()

    def test_other_methods_are_refused(self):
        self.assertEqual(self.client.put(URL).status_code, 405)
        self.assertEqual(self.client.delete(URL).status_code, 405)


class FormTests(UploadViewTestCase):
    def assert_form_error(self, response, text):
        self.assertContains(response, text, status_code=400)
        self.store.assert_not_called()

    def test_get_shows_the_form(self):
        response = self.client.get(URL)
        self.assertContains(response, 'enctype="multipart/form-data"')
        self.assertContains(response, "No uploads yet.")

    def test_other_extensions_are_rejected(self):
        for name in ("notes.txt", "day.gpx.exe", "gpx"):
            self.assert_form_error(self.post(gpx_file(name)), "Only .gpx and .fit files can be uploaded.")

    def test_extension_check_ignores_case(self):
        self.assertEqual(self.post(gpx_file("DAY.GPX")).status_code, 302)

    def test_fit_files_are_accepted(self):
        for name in ("day.fit", "DAY.FIT"):
            self.assertEqual(self.post(gpx_file(name)).status_code, 302)
        self.assertEqual(self.store.call_count, 2)

    def test_oversize_file_is_rejected(self):
        with patch.object(forms, "MAX_FILE_BYTES", 10):
            self.assert_form_error(self.post(gpx_file(content=b"x" * 11)), "The file is too large.")

    def test_missing_file_is_rejected(self):
        self.assert_form_error(self.client.post(URL, {}), "This field is required.")


class SubmitTests(UploadViewTestCase):
    def test_file_is_stored_for_the_user(self):
        self.post(gpx_file("day.gpx", b"<gpx>data</gpx>"))
        self.store.assert_called_once_with(self.user, "day.gpx", b"<gpx>data</gpx>")

    def test_queued(self):
        response = self.post()
        self.assertRedirects(response, URL, fetch_redirect_response=False)
        self.assertEqual(message_list(response), [("success", "Queued.")])

    def test_duplicate_points_at_the_existing_upload(self):
        upload = make_upload(self.user)
        self.store.return_value = UploadResult(DUPLICATE, "Already there.", upload=upload)
        response = self.post()
        self.assertRedirects(response, f"{URL}?dup={upload.pk}", fetch_redirect_response=False)
        self.assertEqual(message_list(response), [("info", "Already there.")])

    def test_duplicate_without_upload_row(self):
        self.store.return_value = UploadResult(DUPLICATE, "Already there.")
        self.assertRedirects(self.post(), URL, fetch_redirect_response=False)

    def test_rejected(self):
        self.store.return_value = UploadResult(REJECTED, "Storage is full.")
        response = self.post()
        self.assertRedirects(response, URL, fetch_redirect_response=False)
        self.assertEqual(message_list(response), [("error", "Storage is full.")])


class RateLimitTests(UploadViewTestCase):
    def test_limits_are_configured(self):
        self.assertEqual(settings.USER_ACTION_RATE_LIMITS["file_upload"], [(20, 3600), (60, 86400)])

    def test_21st_upload_in_an_hour_is_denied(self):
        for _ in range(20):
            self.post()
        self.client.cookies.pop("messages", None)
        response = self.post()
        self.assertRedirects(response, URL, fetch_redirect_response=False)
        level, text = message_list(response)[-1]
        self.assertEqual(level, "warning")
        self.assertIn("Please try again in about", text)
        self.assertEqual(self.store.call_count, 20)

    def test_only_a_queued_file_counts(self):
        with self.settings(USER_ACTION_RATE_LIMITS={"file_upload": [(1, 3600)], "file_import_request": [(9, 3600)]}):
            for status in (REJECTED, DUPLICATE, DELETED, BUSY):
                self.store.return_value = UploadResult(status, "Not stored.")
                self.post()
            self.store.return_value = UploadResult(QUEUED, "Queued.")
            self.post()
            self.post()
        self.assertEqual(self.store.call_count, 5)

    def test_after_1200_requests_in_an_hour_nothing_is_read(self):
        self.assertEqual(settings.USER_ACTION_RATE_LIMITS["file_import_request"][0], (1200, 3600))
        self.store.return_value = UploadResult(REJECTED, "Not stored.")
        with self.settings(USER_ACTION_RATE_LIMITS={"file_upload": [(9, 3600)], "file_import_request": [(2, 3600)]}):
            self.post()
            self.post()
            self.client.cookies.pop("messages", None)
            response = self.post()
        self.assertRedirects(response, URL, fetch_redirect_response=False)
        level, text = message_list(response)[-1]
        self.assertEqual(level, "warning")
        self.assertIn("Please try again in about", text)
        self.assertEqual(self.store.call_count, 2)

    def test_failure_refunds_the_hit_and_hides_the_cause(self):
        self.store.side_effect = RuntimeError("secret detail")
        with self.settings(USER_ACTION_RATE_LIMITS={"file_upload": [(1, 3600)], "file_import_request": [(9, 3600)]}):
            with self.assertLogs("activities.views.upload", "ERROR") as logs:
                response = self.post()
            self.assertEqual(message_list(response), [("error", "The upload failed. Please try again.")])
            self.assertNotIn("secret detail", "".join(logs.output))
            self.store.side_effect = None
            self.client.cookies.pop("messages", None)
            self.post()
        self.assertEqual(self.store.call_count, 2)


class UploadListTests(UploadViewTestCase):
    def names(self, query=""):
        return [upload.original_name for upload in self.client.get(URL + query).context["uploads"]]

    def test_only_own_rows_are_listed(self):
        other = User.objects.create_user("other", "other@example.com")
        make_upload(self.user, "mine.gpx")
        make_upload(other, "theirs.gpx")
        self.assertEqual(self.names(), ["mine.gpx"])

    def test_latest_20_newest_first(self):
        for i in range(22):
            make_upload(self.user, f"{i}.gpx", sha=f"{i:064}")
        self.assertEqual(self.names(), [f"{i}.gpx" for i in range(21, 1, -1)])

    def test_dup_row_is_listed_first(self):
        old = make_upload(self.user, "old.gpx", sha="1" * 64)
        for i in range(20):
            make_upload(self.user, f"{i}.gpx", sha=f"{i:064}")
        names = self.names(f"?dup={old.pk}")
        self.assertEqual(names[0], "old.gpx")
        self.assertEqual(len(names), 21)

    def test_dup_row_is_not_listed_twice(self):
        first = make_upload(self.user, "first.gpx", sha="1" * 64)
        make_upload(self.user, "second.gpx", sha="2" * 64)
        self.assertEqual(self.names(f"?dup={first.pk}"), ["first.gpx", "second.gpx"])

    def test_foreign_or_invalid_dup_is_ignored(self):
        other = User.objects.create_user("other", "other@example.com")
        theirs = make_upload(other, "theirs.gpx")
        make_upload(self.user, "mine.gpx")
        for value in (theirs.pk, "abc", "", "-1", "9" * 30):
            self.assertEqual(self.names(f"?dup={value}"), ["mine.gpx"], value)

    def test_activity_link_for_done_and_attached_only(self):
        for i, status in enumerate(UploadedFile.Status.values):
            activity = make_activity(self.user, name=f"Activity {status}")
            source = ensure_source(activity, ActivitySource.Provider.FILE.value, f"{i:064}")
            make_upload(self.user, f"{status}.gpx", status=status, sha=f"{i:064}", source=source)
        response = self.client.get(URL)
        for upload in UploadedFile.objects.all():
            url = reverse("activity_detail", args=[upload.source.activity_id])
            if upload.status in (UploadedFile.Status.DONE, UploadedFile.Status.ATTACHED):
                self.assertContains(response, f'href="{url}"')
            else:
                self.assertNotContains(response, f'href="{url}"')

    def test_attached_rows_explain_that_the_day_was_already_there(self):
        sentence = "This day was already there. The file was added to it, and the statistics did not change."
        advice = (
            "If this file is more complete, delete the day and upload the file here again, on its own. "
            "For a day from Strava, deleting it loses your own changes. "
            "The day then comes from this file; Strava sync will not import it again."
        )
        source = ensure_source(make_activity(self.user), ActivitySource.Provider.FILE.value, "a" * 64)
        upload = make_upload(self.user, status=UploadedFile.Status.ATTACHED, source=source)
        response = self.client.get(URL)
        self.assertContains(response, f"{sentence} {advice}", count=1)
        self.assertContains(response, f'href="{reverse("activity_detail", args=[source.activity_id])}"')

        for status in UploadedFile.Status.values:
            if status != UploadedFile.Status.ATTACHED:
                UploadedFile.objects.filter(pk=upload.pk).update(status=status)
                self.assertNotContains(self.client.get(URL), sentence)

    def test_error_text_is_shown(self):
        make_upload(self.user, status=UploadedFile.Status.FAILED, error="Too few points.")
        self.assertContains(self.client.get(URL), "Too few points.")

    def test_user_content_is_escaped(self):
        activity = make_activity(self.user, name="<script>alert(1)</script>")
        source = ensure_source(activity, ActivitySource.Provider.FILE.value, "a" * 64)
        make_upload(
            self.user,
            "<script>alert(2)</script>.gpx",
            status=UploadedFile.Status.DONE,
            source=source,
            error="<script>alert(3)</script>",
        )
        response = self.client.get(URL)
        for i in (1, 2, 3):
            self.assertNotContains(response, f"<script>alert({i})</script>")
            self.assertContains(response, f"&lt;script&gt;alert({i})&lt;/script&gt;")

    def test_file_data_is_not_loaded(self):
        make_upload(self.user)
        with CaptureQueriesContext(connection) as queries:
            self.client.get(URL)
        self.assertFalse([q["sql"] for q in queries if '"activities_uploadedfile"."data"' in q["sql"]])


class NavigationTests(UploadViewTestCase):
    def test_logged_in_pages_link_to_upload(self):
        self.assertContains(self.client.get(reverse("trip_list")), f'href="{URL}"')

    def test_anonymous_pages_do_not(self):
        self.client.logout()
        self.assertNotContains(self.client.get(reverse("account_login")), f'href="{URL}"')
