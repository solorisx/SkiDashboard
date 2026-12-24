"""Gate, order of checks and the single error shape."""

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpResponse, HttpResponseForbidden, HttpResponseRedirect, JsonResponse
from django.test import Client, SimpleTestCase, TestCase, override_settings
from ninja import Schema, Status

from activities.models import Badge
from api.base import shared_data
from api.errors import ApiError
from core.new_client import client_enabled_for, parse_user_ids

from .support import Num, build

PRIVATE = "private, no-store"
ROW_VALUE = "SECRET"  # by name, so it is not part of a logged source line
METHODS = ("get", "post", "put", "patch", "delete", "options", "head")


class UserIds(SimpleTestCase):
    def test_parse(self):
        self.assertEqual(parse_user_ids(""), frozenset())
        self.assertEqual(parse_user_ids(" 1, 2,,x,-3,4.5,\u00b2,a@b.c, 7 "), frozenset({1, 2, 7}))


class ClientEnabled(TestCase):
    def test_flag_and_list(self):
        user = User.objects.create_user("u")
        for enabled, ids, expected in ((False, {user.pk}, False), (True, set(), False), (True, {user.pk}, True)):
            with override_settings(NEW_CLIENT_ENABLED=enabled, NEW_CLIENT_USER_IDS=frozenset(ids)):
                self.assertEqual(client_enabled_for(user), expected)


@override_settings(NEW_CLIENT_ENABLED=False)
class Gate(TestCase):
    """The real URLconf: every path and method, in JSON."""

    URLS = ("/api/v1", "/api/v1/", "/api/v1/me", "/api/v1/me/", "/api/v1/me%0A", "/api/v1/x%0Ay", "/api/v1/nope/")

    def check_all(self, client, status):
        for url in self.URLS:
            for method in METHODS:
                with self.subTest(url=url, method=method):
                    response = getattr(client, method)(url)
                    self.assertEqual(response.status_code, status)
                    self.assertTrue(response["Content-Type"].startswith("application/json"))
                    self.assertEqual(response["Cache-Control"], PRIVATE)

    def check_owner(self, client, user):
        """An answer about somebody names them; one for everyone doesn't, also when it fails."""
        for path, status, named in (
            ("me", 200, True),
            ("days", 200, True),
            ("days/1", 404, True),
            ("nope", 404, True),
            ("map-config", 200, False),
            ("networks", 200, False),
            ("areas/1/map", 404, False),
        ):
            with self.subTest(path=path):
                response = client.get(f"/api/v1/{path}")
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.get("X-Slopelog-User"), str(user.pk) if named else None)
        self.assertEqual(client.post("/api/v1/feedback")["X-Slopelog-User"], str(user.pk))

    def test_gate(self):
        listed, other = User.objects.create_user("listed"), User.objects.create_user("other")
        client = Client(enforce_csrf_checks=True)
        with override_settings(NEW_CLIENT_USER_IDS=frozenset({listed.pk})):
            self.check_all(client, 404)  # flag off
            client.force_login(listed)
            self.check_all(client, 404)
            client.logout()
            with override_settings(NEW_CLIENT_ENABLED=True):
                self.check_all(client, 401)
                self.assertNotIn("X-Slopelog-User", client.get("/api/v1/me"))
                client.force_login(other)
                self.check_all(client, 404)
                client.force_login(listed)
                self.assertEqual(client.get("/api/v1/me").status_code, 200)
                self.check_owner(client, listed)
                self.assertEqual(client.get("/api/v1/x%0Ay").status_code, 404)


class Strict(Schema):
    model_config = {"extra": "forbid"}
    n: int


@override_settings(ROOT_URLCONF="api.tests.support", NEW_CLIENT_ENABLED=True)
class Errors(TestCase):
    def setUp(self):
        user = User.objects.create_user("u")
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(user)
        listed = override_settings(NEW_CLIENT_USER_IDS=frozenset({user.pk}))
        listed.enable()
        self.addCleanup(listed.disable)

    def check(self, status, response, code):
        self.assertEqual(response.status_code, status, response.content)
        self.assertTrue(response["Content-Type"].startswith("application/json"))
        self.assertEqual(response["Cache-Control"], PRIVATE)
        self.assertNotIn(b"SECRET", response.content)
        error = response.json()["error"]
        self.assertEqual(set(error), {"code", "message", "fields"})
        self.assertEqual(error["code"], code)

    def test_statuses(self):
        def html403(request):
            return HttpResponseForbidden("<b>SECRET</b>")

        def html429(request):
            return HttpResponse("SECRET", status=429, headers={"Retry-After": "7"})

        def limited(request):
            raise ApiError(429, headers={"Retry-After": "9"})

        def denied(request):
            raise PermissionDenied("SECRET")

        def missing(request):
            raise Http404("SECRET")

        def redirect(request):
            return HttpResponseRedirect("/login")

        def bad_out(request):
            return {"n": "SECRET"}

        def boom(request):
            raise RuntimeError("SECRET")

        views = (html403, html429, limited, denied, missing, redirect, bad_out, boom)
        build(*[("get", "/" + view.__name__, Num, view) for view in views])
        get = self.client.get
        self.check(403, get("/api/v1/html403"), "forbidden")
        for url, seconds in (("/api/v1/html429", "7"), ("/api/v1/limited", "9")):
            response = get(url)
            self.check(429, response, "rate_limited")
            self.assertEqual(response["Retry-After"], seconds)
        self.check(403, get("/api/v1/denied"), "forbidden")
        self.check(404, get("/api/v1/missing"), "not_found")
        self.check(404, get("/api/v1/nope"), "not_found")
        self.check(500, get("/api/v1/redirect"), "server_error")
        with self.assertLogs("api.errors") as logs:
            self.check(500, get("/api/v1/bad_out"), "server_error")
        self.assertNotIn("SECRET", "".join(logs.output))
        with self.assertLogs("api.errors"):
            self.check(500, get("/api/v1/boom"), "server_error")
        self.client.cookies["csrftoken"] = "a" * 32
        response = self.client.post("/api/v1/boom", headers={"X-CSRFToken": "a" * 32})
        self.check(405, response, "method_not_allowed")
        self.assertEqual(response["Allow"], "GET")

    def test_csrf_comes_before_validation(self):
        def post(request, body: Strict):
            return {"n": body.n}

        build(("post", "/post", Num, post))

        def send(data, **kwargs):
            return self.client.post("/api/v1/post", data, content_type="application/json", **kwargs)

        self.check(403, send("{bad"), "csrf_failed")
        self.check(403, send({"n": "SECRET"}), "csrf_failed")
        self.client.cookies["csrftoken"] = "a" * 32
        token = {"headers": {"X-CSRFToken": "a" * 32}}
        self.check(400, send("{bad", **token), "bad_request")
        response = send({"n": 1, "SECRET": 1}, **token)
        self.check(422, response, "validation_error")
        self.assertEqual(response.json()["error"]["fields"], [{"path": ["body", "body"], "code": "extra_forbidden"}])
        self.assertEqual(send({"n": 1}, **token).status_code, 200)

    def test_only_successful_shared_operations_set_caching(self):
        @shared_data("test")
        def cacheable(request):
            return JsonResponse({"n": 1}, headers={"Cache-Control": "public, max-age=60"})

        @shared_data("test")
        def silent(request):
            return {"n": 1}

        @shared_data("test")
        def failing(request):
            return JsonResponse({}, status=404, headers={"Cache-Control": "public, max-age=60"})

        def own(request, response: HttpResponse):
            response["Cache-Control"] = "public, max-age=60"
            return {"n": 1}

        build(*[("get", "/" + view.__name__, Num, view) for view in (cacheable, silent, failing, own)])
        self.assertEqual(self.client.get("/api/v1/cacheable")["Cache-Control"], "public, max-age=60")
        for url in ("/api/v1/silent", "/api/v1/failing", "/api/v1/own"):
            self.assertEqual(self.client.get(url)["Cache-Control"], PRIVATE, url)

    def test_a_returned_error_is_rebuilt(self):
        def custom(request):
            return JsonResponse({"detail": "SECRET"}, status=400)

        def shaped(request):
            return Status(404, {"error": {"code": "SECRET", "message": "SECRET", "fields": []}})

        build(("get", "/custom", Num, custom), ("get", "/shaped", Num, shaped))
        self.check(400, self.client.get("/api/v1/custom"), "bad_request")
        self.check(404, self.client.get("/api/v1/shaped"), "not_found")

    def test_a_ready_made_success_response_is_rejected(self):
        def raw(request):
            return JsonResponse({"SECRET": 1})

        def empty(request):
            return HttpResponse(status=204)

        build(("get", "/raw", Num, raw), ("get", "/empty", Num, empty))
        for url in ("/api/v1/raw", "/api/v1/empty"):
            with self.assertLogs("api.errors"):
                self.check(500, self.client.get(url), "server_error")

    def test_database_errors_are_logged_without_values(self):
        def clash(request):
            with transaction.atomic():
                for _ in range(2):
                    Badge.objects.create(natural_key=ROW_VALUE, name="n", description="d")
            return {"n": 1}

        build(("get", "/clash", Num, clash))
        with self.assertLogs("api.errors") as logs:
            self.check(500, self.client.get("/api/v1/clash"), "server_error")
        output = "".join(logs.output)
        self.assertIn("IntegrityError (SQL state 23505)", output)
        self.assertNotIn("SECRET", output)
