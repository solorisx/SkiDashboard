"""The language a new account gets: the browser's. An account that is there keeps what it has."""

import os
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from allauth.account.signals import user_signed_up
from allauth.socialaccount.models import SocialApp
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils.crypto import get_random_string

from core.models import UserProfile
from core.tests_strava_signin import _response

PASSWORD = get_random_string(20)  # made up for each run
GERMAN = "de-CH,de;q=0.9,en;q=0.5"


@mock.patch("core.tasks.send_email_async.delay")
@mock.patch("core.account_adapter.queue_first_import")
@mock.patch.dict(os.environ, {"APP_LANGUAGES": ""})  # German isn't live, and is stored all the same
class SignUpLanguageTests(TestCase):
    def setUp(self):
        cache.clear()

    def stored(self, email):
        return UserProfile.objects.get(user__email=email).language

    def by_mail(self, email, header):
        form = {"email": email, "password1": PASSWORD, "password2": PASSWORD}
        response = self.client.post(reverse("account_signup"), form, HTTP_ACCEPT_LANGUAGE=header)
        self.assertEqual(response.status_code, 302)

    def by_strava(self, email, header):
        SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        headers = {"HTTP_ACCEPT_LANGUAGE": header}
        away = self.client.get(reverse("strava_login"), **headers)
        state = parse_qs(urlsplit(away["Location"]).query)["state"][0]
        replies = [
            _response(200, {"access_token": "a", "refresh_token": "r", "expires_in": 3600}),
            _response(200, {"id": 7, "firstname": "In", "lastname": "Vented"}),
        ]
        with mock.patch("requests.Session.request", side_effect=replies):
            back = self.client.get(reverse("strava_callback"), {"code": "x", "state": state}, **headers)
        self.assertEqual(back["Location"], reverse("socialaccount_signup"))
        response = self.client.post(reverse("socialaccount_signup"), {"email": email}, **headers)
        self.assertEqual(response.status_code, 302)

    def test_by_mail(self, *_):
        for number, (header, expected) in enumerate(((GERMAN, "de"), ("es-ES,es;q=0.9", "en"), ("", "en"))):
            with self.subTest(header):
                self.client.logout()
                cache.clear()
                self.by_mail(f"new{number}@example.com", header)
                self.assertEqual(self.stored(f"new{number}@example.com"), expected)

    def test_through_strava(self, *_):
        self.by_strava("german@example.com", GERMAN)

        self.assertEqual(self.stored("german@example.com"), "de")

    def test_through_strava_with_another_browser(self, *_):
        self.by_strava("spanish@example.com", "es")

        self.assertEqual(self.stored("spanish@example.com"), "en")

    def test_a_second_run_of_the_signal_changes_nothing(self, *_):
        self.by_mail("new@example.com", GERMAN)
        user = User.objects.get(email="new@example.com")
        request = RequestFactory().get("/", HTTP_ACCEPT_LANGUAGE="fr")
        request.session = {}

        user_signed_up.send(sender=User, request=request, user=user)

        self.assertEqual(self.stored("new@example.com"), "de")

    @override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({"all"}))
    def test_an_existing_account_is_english_whatever_the_browser_says(self, *_):
        user = User.objects.create_user("old", "old@example.com", PASSWORD)
        user.emailaddress_set.create(email=user.email, verified=True, primary=True)
        UserProfile.objects.update_or_create(user=user)
        headers = {"HTTP_ACCEPT_LANGUAGE": GERMAN}

        with mock.patch.dict(os.environ, {"APP_LANGUAGES": "de"}):
            form = {"login": user.email, "password": PASSWORD}
            self.assertEqual(self.client.post(reverse("account_login"), form, **headers).status_code, 302)
            body = self.client.get("/api/v1/settings", **headers).json()

        self.assertEqual((body["language"], self.stored(user.email)), ("en", "en"))
