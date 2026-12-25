"""Strava sign-in through the login and callback URLs, with the requests to Strava stubbed."""

import json
import logging
import re
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import requests
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from core import error_reports
from core.models import UserProfile

PROBE = "signin_probe_text"


def _response(status, payload):
    response = requests.Response()
    response.status_code = status
    response.headers["content-type"] = "application/json"
    response._content = json.dumps(payload).encode()
    return response


class StravaSignInTests(TestCase):
    def setUp(self):
        self.app = SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")

    def start(self, **query):
        """Open the login URL and return the query of the redirect to Strava."""
        response = self.client.get(reverse("strava_login"), query)
        self.assertEqual(response.status_code, 302)
        return {name: values[0] for name, values in parse_qs(urlsplit(response["Location"]).query).items()}

    def callback(self, **query):
        """Call the callback URL and return the response with every record that any logger was given."""
        records = []
        with mock.patch.object(logging.Logger, "isEnabledFor", return_value=True):
            with mock.patch.object(logging.Logger, "handle", autospec=True, side_effect=lambda _, r: records.append(r)):
                response = self.client.get(reverse("strava_callback"), query)
        # Django's template logger dumps the whole context at DEBUG for every missing variable. The "django" logger is
        # fixed at WARNING in the settings, so this is never written.
        records = [r for r in records if (r.name, r.levelno) != ("django.template", logging.DEBUG)]
        formatter = logging.Formatter()
        # The formatted text holds any traceback; the attributes hold what was passed as `extra`
        return response, "\n".join(f"{formatter.format(record)} {record.__dict__}" for record in records)

    def assert_logged(self, output, error, exception="NoneType", level="WARNING"):
        message = f"Strava authentication error: provider=strava, error={error}, exception={exception}"
        lines = [line for line in output.splitlines() if line.startswith(message)]
        self.assertEqual(len(lines), 1, output)
        self.assertIn(f"'levelname': '{level}'", lines[0])
        self.assertNotIn(PROBE, output)

    def test_cancelled_sign_in(self):
        state = self.start()["state"]
        response, output = self.callback(error="access_denied", error_description=PROBE, state=state)
        self.assertRedirects(response, reverse("socialaccount_login_cancelled"))
        self.assertTemplateUsed(self.client.get(response["Location"]), "base/account.html")
        self.assert_logged(output, "cancelled", level="INFO")

    @override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({"all"}))
    def test_cancelled_sign_in_from_the_import_screen_is_as_before(self):
        state = self.start(next="/app/import")["state"]
        response, _ = self.callback(error="access_denied", state=state)
        self.assertRedirects(response, reverse("socialaccount_login_cancelled"))

    def test_wrong_state(self):
        self.start()
        response, output = self.callback(code="x", state="unknown-state")
        self.assertContains(response, "Sign-in failed", status_code=401)
        self.assertTemplateUsed(response, "base/account.html")
        self.assert_logged(output, "unknown")

    def test_token_error(self):
        state = self.start()["state"]
        with mock.patch("requests.Session.request", return_value=_response(400, {"message": PROBE})):
            response, output = self.callback(code="x", state=state)
        self.assertContains(response, "Sign-in failed", status_code=401)
        self.assertNotContains(response, PROBE, status_code=401)
        self.assert_logged(output, "unknown", "OAuth2Error")

    def test_only_a_refused_app_is_an_error(self):
        def answer(resource, field, code, message=PROBE):
            return {"message": message, "errors": [{"resource": resource, "field": field, "code": code}]}

        pages = set()
        for status, payload, level in (
            (400, answer("Application", "client_id", "invalid"), "ERROR"),
            (401, answer("Application", "client_secret", "invalid"), "ERROR"),
            (400, answer("AuthorizationCode", "code", "expired"), "WARNING"),
            (429, answer("Application", "rate limit", "exceeded", f"Rate Limit Exceeded {PROBE}"), "WARNING"),
            (429, answer("Application", "rate limit", "Exceeded"), "WARNING"),
            (503, {"message": f"Application Error {PROBE}"}, "WARNING"),
        ):
            with self.subTest(status=status, payload=payload):
                state = self.start()["state"]
                with mock.patch("requests.Session.request", return_value=_response(status, payload)):
                    response, output = self.callback(code="x", state=state)
                self.assertContains(response, "Sign-in failed", status_code=401)
                self.assert_logged(output, "unknown", "OAuth2Error", level=level)
                page = response.content.decode()
                pages.add(re.sub(r'(csrfmiddlewaretoken" value="|csrfToken["\': ]+)\w+', r"\1", page))
        self.assertEqual(len(pages), 1)

    @override_settings(ERROR_REPORT_EMAIL="owner@example.com")
    def test_the_report_of_a_refused_app_holds_nothing_of_the_answer(self):
        payload = {"message": PROBE, "errors": [{"resource": "Application", "field": PROBE, "code": "invalid"}]}
        error_reports.reset()
        self.addCleanup(error_reports.reset)
        queued = []
        state = self.start()["state"]
        with (
            mock.patch("requests.Session.request", return_value=_response(401, payload)),
            mock.patch.object(logging.StreamHandler, "emit"),
            mock.patch.object(error_reports, "_publish", queued.append),
        ):
            self.client.get(reverse("strava_callback"), {"code": "x", "state": state})
        (report,) = queued
        self.assertEqual(report["logger"], "core.strava_adapter")
        self.assertNotIn(PROBE, json.dumps(report))

    def test_refused_profile_request(self):
        token = _response(200, {"access_token": "new-access", "refresh_token": "r", "expires_in": 3600})
        user = User.objects.create_user(username="invented", password="x")
        for signed_in in (False, True):
            for status, payload in (
                (401, {"message": PROBE}),
                (429, {"message": PROBE}),
                (200, {"name": PROBE}),
                (401, {"id": 7, "firstname": PROBE}),  # refused, although it names an athlete
                (429, {"id": 7, "firstname": PROBE}),
            ):
                with self.subTest(signed_in=signed_in, status=status):
                    if signed_in:
                        self.client.force_login(user)
                    state = self.start(process="connect" if signed_in else "login")["state"]
                    with mock.patch("requests.Session.request", side_effect=[token, _response(status, payload)]):
                        response, output = self.callback(code="x", state=state)
                    self.assertContains(response, "Sign-in failed", status_code=401)
                    self.assert_logged(output, "unknown", "OAuth2Error")
                    self.assertFalse(SocialAccount.objects.exists())

    def test_successful_sign_in(self):
        user = User.objects.create_user(username="invented", email="invented@example.com", password="x")
        EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
        SocialAccount.objects.create(user=user, provider="strava", uid="7")
        session = self.client.session
        session["strava_reauth_needed"] = True
        session.save()
        state = self.start()["state"]

        replies = [
            _response(200, {"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 3600}),
            _response(200, {"id": 7, "firstname": "In", "lastname": "Vented"}),
        ]
        with mock.patch("requests.Session.request", side_effect=replies):
            response, _ = self.callback(code="x", state=state)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.session["_auth_user_id"], str(user.id))
        self.assertNotIn("strava_reauth_needed", self.client.session)
        token = SocialToken.objects.get(account__user=user)
        self.assertEqual((token.app, token.token, token.token_secret), (self.app, "new-access", "new-refresh"))

    def test_requested_scopes(self):
        self.assertEqual(self.start()["scope"], "read,activity:read")
        user = User.objects.create_user(username="invented", password="x")
        profile, _ = UserProfile.objects.get_or_create(user=user)
        self.client.force_login(user)
        for opted_in, scope in ((False, "read,activity:read"), (True, "read,activity:read,activity:write")):
            with self.subTest(opted_in=opted_in):
                profile.opt_in_strava_write = opted_in
                profile.save()
                with self.assertLogs("core.strava_adapter", "INFO") as logs:
                    self.assertEqual(self.start(process="connect")["scope"], scope)
                output = "\n".join(logs.output)
                self.assertNotIn(user.username, output)
                if opted_in:
                    self.assertIn(f"Adding activity:write scope for user {user.id}", output)

    def test_scope_lookup_failure_logs_the_type_only(self):
        user = User.objects.create_user(username="invented", password="x")
        self.client.force_login(user)
        with mock.patch("core.models.UserProfile.objects.get", side_effect=RuntimeError(PROBE)):
            with self.assertLogs("core.strava_adapter", "WARNING") as logs:
                self.assertEqual(self.start(process="connect")["scope"], "read,activity:read")
        self.assertIn("Strava scopes: RuntimeError", logs.output[0])
        self.assertNotIn(PROBE, "\n".join(logs.output))
