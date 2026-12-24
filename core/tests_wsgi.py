import hashlib
import hmac
import io
import json
import logging
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import signals
from django.db import close_old_connections
from django.test import TestCase, override_settings
from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart

from core import wsgi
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
class RequestHeaderTests(TestCase):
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
            "wsgi.url_scheme": "http",
            "wsgi.input": stream or io.BytesIO(body),
            "CONTENT_LENGTH": str(len(body)),
            **extra,
        }
        if content_type is not None:
            environ["CONTENT_TYPE"] = content_type
        started = []
        response = wsgi.application(environ, lambda status, headers: started.append((status, dict(headers))))
        content = b"".join(response)
        if hasattr(response, "close"):
            response.close()
        status, headers = started[0]
        return int(status.split()[0]), headers, content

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
        for content_type in ("application/json", "application/json; charset=utf-8"):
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
