import logging

from django.conf import settings
from django.http import HttpResponse
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings

from activities.ingest.files import MAX_FILE_BYTES
from core.middleware import RequestBodyLimitMiddleware

UPLOAD = "/activities/upload/"
OSM_UPLOAD = "/osm/admin/upload_skiarea_networks/"
DEFAULT = settings.REQUEST_BODY_MAX_BYTES
UPLOAD_LIMIT = settings.REQUEST_BODY_PATH_MAX_BYTES[UPLOAD]


class ExplodingInput:
    def read(self, *args, **kwargs):
        raise AssertionError("body was read")

    readline = readlines = __iter__ = read


class BodyLimitTests(SimpleTestCase):
    def setUp(self):
        self.calls = 0

        def view(request):
            self.calls += 1
            return HttpResponse("ok")

        self.middleware = RequestBodyLimitMiddleware(view)
        self.factory = RequestFactory()

    def post(self, path, length=None):
        request = self.factory.post(path)
        request.META.pop("CONTENT_LENGTH", None)
        request.META["wsgi.input"] = ExplodingInput()
        if length is not None:
            request.META["CONTENT_LENGTH"] = str(length)
        return self.middleware(request)

    def test_default_limit(self):
        self.assertEqual(self.post("/x/", DEFAULT).status_code, 200)
        self.assertEqual(self.post("/x/", DEFAULT - 1).status_code, 200)
        response = self.post("/x/", DEFAULT + 1)
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.content, b"Request body too large.")
        self.assertTrue(response["Content-Type"].startswith("text/plain"))
        self.assertEqual(response["Connection"], "close")
        self.assertEqual(self.calls, 2)

    def test_upload_paths(self):
        for path in (UPLOAD, OSM_UPLOAD):
            self.assertEqual(self.post(path, UPLOAD_LIMIT).status_code, 200)
            self.assertEqual(self.post(path, UPLOAD_LIMIT + 1).status_code, 413)

    def test_path_match_is_exact(self):
        self.assertEqual(self.post(UPLOAD + "x", DEFAULT + 1).status_code, 413)

    def test_every_method(self):
        for method in ("get", "put", "patch", "delete"):
            request = getattr(self.factory, method)("/x/")
            request.META["CONTENT_LENGTH"] = str(DEFAULT + 1)
            request.META["wsgi.input"] = ExplodingInput()
            self.assertEqual(self.middleware(request).status_code, 413)

    def test_huge_digit_string_is_oversize(self):
        self.assertEqual(self.post("/x/", "9" * 5000).status_code, 413)
        self.assertEqual(self.post("/x/", "0" * 5000 + "5").status_code, 413)  # padded zeros: conservative

    def test_head_and_options(self):
        for method in ("head", "options"):
            request = getattr(self.factory, method)("/x/")
            request.META["CONTENT_LENGTH"] = str(DEFAULT + 1)
            request.META["wsgi.input"] = ExplodingInput()
            self.assertEqual(self.middleware(request).status_code, 413)

    def test_padded_length_accepted_after_strip(self):
        self.assertEqual(self.post("/x/", " 5 ").status_code, 200)
        self.assertEqual(self.post("/x/", f" {DEFAULT + 1} ").status_code, 413)

    def test_malformed_length(self):
        for value in ("+5", "1_0", "-1", "1.5", "abc", "\u0665"):
            self.assertEqual(self.post("/x/", value).status_code, 400, value)
        self.assertEqual(self.calls, 0)

    def test_missing_length_passes(self):
        self.assertEqual(self.post("/x/").status_code, 200)

    def test_settings_read_per_request(self):
        with override_settings(REQUEST_BODY_MAX_BYTES=10, REQUEST_BODY_PATH_MAX_BYTES={"/y/": 100}):
            self.assertEqual(self.post("/x/", 11).status_code, 413)
            self.assertEqual(self.post("/y/", 100).status_code, 200)

    def test_one_warning_with_path_and_length_only(self):
        with self.assertLogs("core.middleware", level=logging.WARNING) as logs:
            self.post("/" + "a" * 500, DEFAULT + 1)
        self.assertEqual(len(logs.records), 1)
        message = logs.records[0].getMessage()
        self.assertIn(str(DEFAULT + 1), message)
        self.assertLess(len(message), 400)


class BodyLimitIntegrationTests(TestCase):
    def test_first_in_middleware(self):
        self.assertEqual(settings.MIDDLEWARE[0], "core.middleware.RequestBodyLimitMiddleware")

    def test_path_limits_cover_max_file_bytes(self):
        for limit in settings.REQUEST_BODY_PATH_MAX_BYTES.values():
            self.assertGreaterEqual(limit, MAX_FILE_BYTES + 64 * 1024)

    def test_413_before_csrf(self):
        client = Client(enforce_csrf_checks=True)
        response = client.post("/accounts/login/", data={}, CONTENT_LENGTH=str(DEFAULT + 1))
        self.assertEqual(response.status_code, 413)
        self.assertEqual(client.post("/accounts/login/", data={}).status_code, 403)
