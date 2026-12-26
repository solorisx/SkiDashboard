import hashlib
import hmac
import io
import json
import logging
import re
from unittest.mock import patch
from urllib.parse import urlencode

from allauth.account.models import EmailAddress
from django.contrib.auth.models import User
from django.core import signals
from django.core.cache import cache
from django.core.exceptions import BadRequest, RequestDataTooBig, TooManyFieldsSent, TooManyFilesSent
from django.db import close_old_connections
from django.http import HttpRequest, UnreadablePostError
from django.http.multipartparser import MultiPartParserError
from django.test import TestCase, override_settings
from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart

from activities.models import UploadedFile
from activities.tests.test_ingest_uploads import make_gpx
from core import error_reports, wsgi
from core.formatters import JSONFormatter
from core.tests_body_limit import ExplodingInput

PATHS = ("/", "/api/v1/me", "/static/brand/mark.svg", "/no/such/page/")
FORM = "application/x-www-form-urlencoded"
CSRF_TOKEN = "a" * 32
WEBHOOK_TOKEN = "w" * 32
BMC_SECRET = "invented-signing-value"
MARKER = "zz-marker"
CONTENT_TYPES = (
    # Parameters in the extended syntax that can't be decoded
    "text/plain; name*=nosuch''a",
    "text/plain; name*=idna''a",
    "text/plain; name*=undefined''a",
    "text/plain; name*=punycode''%FF%FE%00",
    "text/plain; name*=ütf''a",
    "text/plain; name*0*=idna''a; name*1*=b",
    "text/plain; name*0; name*",
    "text/plain; name*" + "9" * 5000 + "=a",
    # Character sets that aren't accepted
    "multipart/form-data; boundary=x; charset=base64",
    "multipart/form-data; boundary=x; charset=idna",
    "text/plain; charset=rot13",
    "text/plain; charset=nosuch",
    "text/plain; charset=",
    "application/json; charset*=''zlib",
    "application/json; CharSet=hex",
    f"{FORM}; charset=iso-8859-1",
    f"{FORM}; charset=utf8",
    f"{FORM.upper()}; charset=us-ascii",
)
NUL_COOKIE = 'sessionid="aaaaaaaaaaaa\\000"'


def as_environ(data):
    """Header bytes as a WSGI server passes them on."""
    return data.decode("latin-1")


NUL_COOKIES = (
    NUL_COOKIE,
    f"a=b; {NUL_COOKIE}; c=d",
    'x="\\000"',
    # With space characters outside ASCII around the value
    NUL_COOKIE + as_environ(b"\xe2\x80\x83"),
    NUL_COOKIE + as_environ(b"\xc2\xa0"),
    NUL_COOKIE.replace("=", "=" + as_environ(b"\xe3\x80\x80")),
    # Without the escape
    "sessionid=aaaaaaaa\x00aaaa",
)


@override_settings(ERROR_REPORT_EMAIL="owner@example.com", ALLOWED_HOSTS=["testserver"])
class ApplicationTestCase(TestCase):
    """Calls ``core.wsgi.application``: the test client leaves this module out."""

    def setUp(self):
        # As the test client does: these would close the connection that holds the test's transaction
        for signal in (signals.request_started, signals.request_finished):
            signal.disconnect(close_old_connections)
            self.addCleanup(signal.connect, close_old_connections)

    def call(self, path="/", method="GET", content_type=None, body=b"", stream=None, query="", **extra):
        environ = {
            "REQUEST_METHOD": method,
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "SERVER_NAME": "testserver",
            "SERVER_PORT": "80",
            "REMOTE_ADDR": "127.0.0.1",
            "wsgi.url_scheme": "http",
            "wsgi.input": stream or io.BytesIO(body),
            "CONTENT_LENGTH": str(len(body)),
            **extra,
        }
        if content_type is not None:
            environ["CONTENT_TYPE"] = content_type
        started = []

        def start_response(status, headers):
            self.cookies_set = [value.strip() for name, value in headers if name == "Set-Cookie"]
            started.append((status, dict(headers)))

        response = wsgi.application(environ, start_response)
        content = b"".join(response)
        if hasattr(response, "close"):
            response.close()
        status, headers = started[0]
        return int(status.split()[0]), headers, content


class RequestHeaderTests(ApplicationTestCase):
    def assertRefused(self, **request):
        request.setdefault("method", "POST")
        with (
            patch.object(wsgi, "django_application") as django_application,
            patch("core.error_reports._publish") as publish,
            self.assertNoLogs(level=logging.DEBUG),
            self.assertNoLogs("django", level=logging.DEBUG),
        ):
            status, headers, content = self.call(stream=ExplodingInput(), body=MARKER.encode(), **request)
        self.assertEqual(status, 400, request)
        self.assertEqual(content, b"Bad request.")
        self.assertEqual(headers, {"Content-Type": "text/plain", "Content-Length": "12", "Connection": "close"})
        django_application.assert_not_called()
        publish.assert_not_called()

    def test_content_types(self):
        for content_type in CONTENT_TYPES:
            for path in PATHS:
                for method, query in (("GET", ""), ("POST", ""), ("POST", "a=1")):
                    with self.subTest(content_type=content_type[:60], path=path, method=method, query=query):
                        self.assertRefused(path=path, method=method, query=query, content_type=content_type)

    def test_cookie_with_nul(self):
        for cookie in NUL_COOKIES:
            for path in PATHS:
                with self.subTest(cookie=cookie, path=path):
                    self.assertRefused(path=path, method="GET", HTTP_COOKIE=cookie)

    def test_form_with_csrf_cookie_and_header(self):
        self.assertRefused(
            content_type=f"{FORM}; charset=iso-8859-1",
            HTTP_COOKIE=f"csrftoken={CSRF_TOKEN}",
            HTTP_X_CSRFTOKEN=CSRF_TOKEN,
        )

    def test_answer_and_logs_hold_nothing_of_the_request(self):
        self.assertRefused(content_type=f"text/plain; charset={MARKER}", HTTP_COOKIE=f'{MARKER}="\\000"')

    def test_django_gets_readable_requests(self):
        readable = (
            {},
            {"content_type": ""},
            {"content_type": "application/json"},
            {"content_type": "application/json; charset=utf-8"},
            {"content_type": 'application/json; charset="US-ASCII"'},
            {"content_type": "text/xml; charset=ISO-8859-1"},
            {"content_type": "text/plain; charset=utf8"},
            {"content_type": "text/plain; name*=utf-8''%C3%A9"},
            {"content_type": FORM},
            {"content_type": f"{FORM}; charset=UTF-8"},
            {"content_type": MULTIPART_CONTENT},
            {"HTTP_COOKIE": 'a="x\\054y"; b=\\000'},
        )
        for request in readable:
            with self.subTest(**request), patch.object(wsgi, "django_application") as django_application:
                django_application.side_effect = lambda environ, start_response: start_response("200 OK", []) or []
                self.assertEqual(self.call(**request)[0], 200)
                django_application.assert_called_once()

    @override_settings(BULK_IMPORT_ENABLED=True)
    def test_forms_and_upload(self):
        self.client.force_login(User.objects.create_user("skier", "skier@example.com"))
        session = self.client.cookies["sessionid"].value
        signed_in = {
            "HTTP_COOKIE": f'csrftoken={CSRF_TOKEN}; sessionid={session}; other="x\\054y"',
            "HTTP_X_CSRFTOKEN": CSRF_TOKEN,
        }
        for content_type in (FORM, f"{FORM}; charset=UTF-8"):
            with self.subTest(content_type=content_type):
                status = self.call("/api/toggle-dark-mode/", "POST", content_type, b'{"dark_mode": true}', **signed_in)[
                    0
                ]
                self.assertEqual(status, 200)
        # The file is read and refused for its name, so the multipart body arrived
        upload = io.BytesIO(b"x")
        upload.name = "notes.txt"
        body = encode_multipart(BOUNDARY, {"file": upload})
        status, _, content = self.call("/activities/upload/file/", "POST", MULTIPART_CONTENT, body, **signed_in)
        self.assertEqual(status, 400)
        self.assertIn("message", json.loads(content))

    @override_settings(
        PREMIUM_ENABLED=True,
        BUYMEACOFFEE_WEBHOOK_SECRET=BMC_SECRET,
        STRAVA_WEBHOOK_PATH_TOKEN=WEBHOOK_TOKEN,
        STRAVA_WEBHOOK_SIGNING_SECRET="",
        STRAVA_WEBHOOK_REQUIRE_SIGNATURE=False,
    )
    def test_webhooks(self):
        body = json.dumps({"type": "donation.created", "live_mode": False, "data": {}}).encode()
        signature = hmac.new(BMC_SECRET.encode(), body, hashlib.sha256).hexdigest()
        strava = json.dumps({"object_type": "none"}).encode()
        charsets = ("", "; charset=utf-8", "; charset=utf8", "; charset=us-ascii", "; charset=iso-8859-1")
        for content_type in (f"application/json{charset}" for charset in charsets):
            with self.subTest(content_type=content_type):
                status = self.call(
                    "/webhooks/buymeacoffee/", "POST", content_type, body, HTTP_X_SIGNATURE_SHA256=signature
                )[0]
                self.assertEqual(status, 200)
                # The view's own answer to an event it does not know
                status, _, content = self.call(
                    f"/activities/strava/webhook/{WEBHOOK_TOKEN}/", "POST", content_type, strava
                )
                self.assertEqual((status, content == b"Bad request."), (400, False))


class BodyTests(ApplicationTestCase):
    """``Request.body``: a form that is already read can't be had as bytes."""

    def request(self, content_type, body):
        environ = {"REQUEST_METHOD": "POST", "CONTENT_TYPE": content_type, "CONTENT_LENGTH": str(len(body))}
        return wsgi.Request({**environ, "wsgi.input": io.BytesIO(body)})

    def test_a_large_upload_is_parsed_without_being_read_as_bytes(self):
        upload = io.BytesIO(b"x" * 3_000_000)  # over the limit for a body in memory
        upload.name = "day.gpx"
        request = self.request(MULTIPART_CONTENT, encode_multipart(BOUNDARY, {"file": upload}))

        self.assertEqual(request.FILES["file"].size, 3_000_000)
        self.assertFalse(hasattr(request, "_body"))
        with self.assertRaisesMessage(BadRequest, "Unexpected form"):
            request.body

    def test_other_bodies_are_as_before(self):
        for content_type, body in (("application/json", b'{"a": 1}'), (FORM, b"a=1"), (MULTIPART_CONTENT, b"abc")):
            with self.subTest(content_type):
                self.assertEqual(self.request(content_type, body).body, body)
        request = self.request(FORM, b"a=1")
        self.assertEqual((request.POST["a"], request.body), ("1", b"a=1"))

    def test_limit_and_broken_connection_are_as_before(self):
        with self.assertRaises(RequestDataTooBig):
            self.request("application/json", b"x" * 3_000_000).body
        request = self.request("application/json", b"x")
        with patch.object(request._stream, "read", side_effect=OSError("gone")):
            with self.assertRaises(UnreadablePostError):
                request.body


def multipart(*parts):
    """A multipart body of ``(part headers, value)`` pairs, with the boundary ``b``."""
    return "".join(f"--b\r\n{headers}\r\n\r\n{value}\r\n" for headers, value in parts).encode() + b"--b--\r\n"


FIELD = 'Content-Disposition: form-data; name="x"'
FILE = 'Content-Disposition: form-data; name="f"; filename="a.gpx"'
MULTIPART = "multipart/form-data; boundary=b"
ODD = f"a*0={MARKER}; a*={MARKER}"
# name: (content type, body). The last three are over the limits of the tests below
BAD_FORMS = {
    "disposition parameter": (MULTIPART, multipart((f"{FIELD}; {ODD}", MARKER))),
    "part type parameter": (MULTIPART, multipart((f"{FIELD}\r\nContent-Type: text/plain; {ODD}", MARKER))),
    "file type parameter": (MULTIPART, multipart((f"{FILE}\r\nContent-Type: text/plain; {ODD}", MARKER))),
    "no boundary": ("multipart/form-data", multipart((FIELD, MARKER))),
    "unusable boundary": ("multipart/form-data; boundary=\x01", multipart((FIELD, MARKER))),
    "non-ASCII type": (f"{MULTIPART}; x=\xe9", multipart((FIELD, MARKER))),
    "capitals": ("Multipart/Form-Data; boundary=b", multipart((FIELD, MARKER))),
    "files": (MULTIPART, multipart((FILE, MARKER), (FILE, MARKER))),
    "multipart fields": (MULTIPART, multipart((FIELD, "1"), (FIELD, "2"), (FIELD, "3"), (FIELD, "4"))),
    "fields": (FORM, b"a=1&b=2&c=3&d=4"),
}
UNKNOWN = "/no/such/page/"
FORM_PATHS = ("/", "/accounts/login/", "/activities/upload/", "/api/toggle-dark-mode/", UNKNOWN)
CSRF = {"HTTP_COOKIE": f"csrftoken={CSRF_TOKEN}"}
PASSWORD = "x" * 16  # Only for the user these tests make


@override_settings(DEBUG=False, DATA_UPLOAD_MAX_NUMBER_FILES=1, DATA_UPLOAD_MAX_NUMBER_FIELDS=3)
class FormTests(ApplicationTestCase):
    def setUp(self):
        super().setUp()
        error_reports.reset()
        cache.clear()
        self.publish = patch("core.error_reports._publish").start()
        self.addCleanup(patch.stopall)

    def signed_in(self, csrf=True):
        user = User.objects.create_user("skier", "skier@example.com", PASSWORD)
        EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
        self.client.force_login(user)
        cookie = f"sessionid={self.client.cookies['sessionid'].value}"
        if not csrf:
            return {"HTTP_COOKIE": cookie}
        return {"HTTP_COOKIE": f"csrftoken={CSRF_TOKEN}; {cookie}", "HTTP_X_CSRFTOKEN": CSRF_TOKEN}

    def post(self, path, name, **extra):
        content_type, body = BAD_FORMS[name]
        return self.call(path, "POST", content_type, body, **extra)

    def test_bad_forms(self):
        for name in BAD_FORMS:
            for path in FORM_PATHS:
                with self.subTest(form=name, path=path), self.assertLogs(level="DEBUG") as logs:
                    logging.getLogger().debug("assertLogs needs a record")
                    with self.assertNoLogs("django.request", "ERROR"):
                        status, _, content = self.post(path, name, **CSRF)
                    self.assertEqual(status, 400)
                    self.assertIn(b"Bad request", content)
                    self.assertNotIn(MARKER.encode(), content)
                    self.assertNotIn(MARKER, "".join(JSONFormatter().format(record) for record in logs.records))
        self.publish.assert_not_called()

    def test_bad_forms_without_csrf_cookie(self):
        for name in BAD_FORMS:
            for path in FORM_PATHS:
                with self.subTest(form=name, path=path), self.assertNoLogs("django.request", "ERROR"):
                    self.assertIn(self.post(path, name)[0], (400, 403))
                    if path == UNKNOWN:
                        self.assertEqual(self.post(path, name)[0], 400)
        self.publish.assert_not_called()

    def test_unknown_address_is_still_not_found(self):
        requests = (
            {},
            {"method": "POST", "content_type": FORM, "body": b"a=1"},
            {"method": "POST", "content_type": MULTIPART, "body": multipart((FIELD, "1"))},
            {"method": "POST", "content_type": "application/json", "body": b'{"a": 1}'},
        )
        for signed_in in (False, True):
            extra = self.signed_in() if signed_in else CSRF
            for request in requests:
                with self.subTest(signed_in=signed_in, **request):
                    status, _, content = self.call(UNKNOWN, **request, **extra)
                    self.assertEqual(status, 404)
                    self.assertIn(b"Page not found", content)
                    self.assertEqual(b"Go to your dashboard" in content, signed_in)

    @override_settings(NEW_CLIENT_ENABLED=True)
    def test_api_answers_as_json(self):
        signed_in = self.signed_in()
        allowed = override_settings(NEW_CLIENT_USER_IDS={User.objects.get().pk})
        allowed.enable()
        self.addCleanup(allowed.disable)
        for name in ("disposition parameter", "no boundary", "multipart fields"):
            with self.subTest(form=name), self.assertNoLogs("django.request", "ERROR"):
                status, headers, content = self.post("/api/v1/feedback", name, **signed_in)
                self.assertEqual((status, headers["Content-Type"]), (400, "application/json"))
                self.assertNotIn(MARKER, json.dumps(json.loads(content)))
                status, headers, content = self.post("/api/v1/nothing", name, **signed_in)
                self.assertEqual((status, headers["Content-Type"]), (404, "application/json"))
        self.publish.assert_not_called()

    def test_charset_does_not_change_the_encoding(self):
        body = multipart(('Content-Disposition: form-data; name="next"', "+2AA-"))
        for charset in ("utf-7", "hex", "iso-8859-1"):
            with self.subTest(charset=charset):
                request = wsgi.Request(
                    {
                        "REQUEST_METHOD": "POST",
                        "CONTENT_TYPE": f"{MULTIPART}; charset={charset}",
                        "CONTENT_LENGTH": str(len(body)),
                        "QUERY_STRING": "next=%2B2AA-",
                        "wsgi.input": io.BytesIO(body),
                    }
                )
                self.assertIsNone(request.encoding)
                self.assertEqual((request.POST["next"], request.GET["next"]), ("+2AA-", "+2AA-"))

    def test_sign_in_page_reads_utf8(self):
        field = ('Content-Disposition: form-data; name="next"', "/h\u00fctte")
        token = ('Content-Disposition: form-data; name="csrfmiddlewaretoken"', CSRF_TOKEN)
        for charset in ("iso-8859-1", "us-ascii", "utf8"):
            content_type = f"{MULTIPART}; charset={charset}"
            for request in (
                {"method": "POST", "body": multipart(field, token)},
                {"query": "next=%2Fh%C3%BCtte"},
            ):
                with self.subTest(charset=charset, **request):
                    status, _, content = self.call("/accounts/login/", content_type=content_type, **request, **CSRF)
                    self.assertEqual(status, 200)
                    self.assertIn('name="next" value="/h\u00fctte"', content.decode())

    def test_other_charsets_on_the_sign_in_page(self):
        body = multipart(('Content-Disposition: form-data; name="next"', "+2AA-"))
        for charset in ("utf-7", "hex"):
            for request in (
                {"method": "POST", "content_type": f"{MULTIPART}; charset={charset}", "body": body},
                {"content_type": f"text/plain; charset={charset}", "query": "next=%2B2AA-"},
            ):
                with self.subTest(charset=charset, **request):
                    self.assertEqual(self.call("/accounts/login/", **request, **CSRF)[0], 400)

    def test_server_fault_is_still_reported(self):
        for path in ("/", UNKNOWN):
            error_reports.reset()
            self.publish.reset_mock()
            with (
                self.subTest(path=path),
                patch("django.http.request.HttpRequest.parse_file_upload", side_effect=OSError("disk full")),
                patch.object(logging.StreamHandler, "emit"),  # Quiet: assertLogs would take the report's handler away
            ):
                self.assertEqual(self.call(path, "POST", MULTIPART, multipart((FIELD, "1")), **CSRF)[0], 500)
                self.publish.assert_called_once()

    def parser_raises(self, error):
        return patch("django.http.request.HttpRequest.parse_file_upload", side_effect=error)

    def test_parser_errors_become_bad_request(self):
        for error in (TypeError, ValueError, LookupError, AttributeError):
            for path in ("/", UNKNOWN):
                with self.subTest(error=error.__name__, path=path), self.parser_raises(error(MARKER)):
                    with self.assertLogs("django.request") as logs:
                        status = self.call(path, "POST", MULTIPART, multipart((FIELD, "1")), **CSRF)[0]
                    self.assertEqual(status, 400)
                    # The formatted record holds the traceback, with any error that led to it
                    self.assertNotIn(MARKER, "".join(JSONFormatter().format(record) for record in logs.records))
        self.publish.assert_not_called()

    def test_unknown_address_answers_every_form_error_itself(self):
        errors = (
            BadRequest,
            MultiPartParserError,
            RequestDataTooBig,
            TooManyFieldsSent,
            TooManyFilesSent,
            UnreadablePostError,
        )
        for error in errors:
            with self.subTest(error=error.__name__), self.parser_raises(error(MARKER)):
                with self.assertNoLogs("django.security"), self.assertLogs("django.request") as logs:
                    status = self.call(UNKNOWN, "POST", MULTIPART, multipart((FIELD, "1")), **CSRF)[0]
                self.assertEqual(status, 400)
                # Only the line for the status: the error itself did not get as far as Django's error handling
                self.assertEqual([(r.levelname, r.exc_info) for r in logs.records], [("WARNING", None)])
        self.publish.assert_not_called()

    def test_bad_request_page_leads_who_is_signed_in_to_the_dashboard(self):
        signed_in = self.signed_in()
        for path in ("/", UNKNOWN):
            with self.subTest(path=path):
                status, _, content = self.post(path, "disposition parameter", **signed_in)
                self.assertEqual(status, 400)
                self.assertIn(b"Go to your dashboard", content)

    @override_settings(DATA_UPLOAD_MAX_NUMBER_FIELDS=1000)
    def test_charset_with_a_long_query(self):
        query = "&".join(f"a{number}=1" for number in range(1001))
        for path in ("/", "/accounts/login/", "/static/brand/mark.svg", UNKNOWN):
            with self.subTest(path=path):
                expected = self.call(path, query=query)[0]
                self.assertLess(expected, 500)
                status = self.call(path, content_type="application/json; charset=utf-8", query=query)[0]
                self.assertEqual(status, expected)

    def test_latin_1_form_is_read_as_utf8(self):
        field = ('Content-Disposition: form-data; name="next"', "/h\u00fctte")
        token = ('Content-Disposition: form-data; name="csrfmiddlewaretoken"', CSRF_TOKEN)
        body = multipart(field, token).replace("\u00fc".encode(), "\u00fc".encode("latin-1"))
        status, _, content = self.call("/accounts/login/", "POST", f"{MULTIPART}; charset=iso-8859-1", body, **CSRF)
        self.assertEqual(status, 200)
        self.assertIn('name="next" value="/h\ufffdtte"', content.decode())

    def test_form_is_empty_after_an_error(self):
        content_type, body = BAD_FORMS["disposition parameter"]
        request = wsgi.Request(
            {
                "REQUEST_METHOD": "POST",
                "CONTENT_TYPE": content_type,
                "CONTENT_LENGTH": str(len(body)),
                "wsgi.input": io.BytesIO(body),
            }
        )
        self.assertTrue(request.body)  # Kept, so an unmarked form would be parsed again
        with self.assertRaisesMessage(BadRequest, "Unreadable form"):
            request.POST
        self.assertEqual((dict(request.POST), dict(request.FILES)), ({}, {}))

    def test_overridden_methods_exist(self):
        for name in ("_load_post_and_files", "_mark_post_parse_error", "_set_content_type_params"):
            self.assertTrue(callable(getattr(HttpRequest, name, None)), name)
        self.assertIs(wsgi.django_application.request_class, wsgi.Request)

    def test_refused_host(self):
        for path in ("/", "/accounts/login/", "/api/v1/me", "/static/brand/mark.svg", UNKNOWN):
            for method in ("GET", "POST"):
                for host in ("other.example", f"{MARKER}!"):
                    with self.subTest(path=path, method=method, host=host), self.assertLogs("django.security") as logs:
                        with self.assertNoLogs("django.request", "ERROR"):
                            status, _, content = self.call(path, method, HTTP_HOST=host, **CSRF)
                        self.assertEqual(status, 400)
                        self.assertIn(b"Bad request", content)
                        self.assertNotIn(host.encode(), content)
                        self.assertEqual({record.name for record in logs.records}, {"django.security.DisallowedHost"})
        self.publish.assert_not_called()

    def test_sign_in_and_upload(self):
        self.signed_in()
        status, _, content = self.call("/accounts/login/")
        self.assertEqual(status, 200)
        token = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', content).group(1).decode()
        cookie = next(value for value in self.cookies_set if value.startswith("csrftoken=")).split(";")[0]
        form = urlencode({"csrfmiddlewaretoken": token, "login": "skier@example.com", "password": PASSWORD})
        status = self.call("/accounts/login/", "POST", FORM, form.encode(), HTTP_COOKIE=cookie)[0]
        self.assertEqual(status, 302)
        cookies = "; ".join(value.split(";")[0] for value in self.cookies_set)
        self.assertIn("sessionid=", cookies)
        token = re.search("csrftoken=([^;]+)", cookies).group(1)
        file = io.BytesIO(make_gpx())
        file.name = "H\u00fctte \u2013 \u00dcbersicht.gpx"
        status = self.call(
            "/activities/upload/",
            "POST",
            MULTIPART_CONTENT,
            encode_multipart(BOUNDARY, {"file": file}),
            HTTP_COOKIE=cookies,
            HTTP_X_CSRFTOKEN=token,
        )[0]
        self.assertEqual(status, 302)
        self.assertEqual(UploadedFile.objects.get().original_name, file.name)
