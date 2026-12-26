"""Branded error pages (400, 403, CSRF 403, 404, 500)."""

import re

from unittest import mock

from django.contrib.auth.models import AnonymousUser, User
from django.core.exceptions import PermissionDenied, SuspiciousOperation
from django.db import OperationalError
from django.shortcuts import render
from django.template.loader import get_template
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse
from django.utils import translation
from django.views import defaults

from core.error_pages import bad_request
from core.languages import KNOWN
from core.models import UserProfile
from core.tests_account_deletion import confirmed
from core.tests_account_mails import lines
from core.tests_languages import live_languages

MARKER = "secret-marker-d41d8"
TEMPLATES = ("errors/minimal_base.html", "400.html", "403.html", "403_csrf.html", "404.html", "500.html")
TEMPLATES += tuple(f"errors/{name}.html" for name in ("400", "403", "403_csrf", "404"))


class ErrorPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="errors", email="errors@example.com", password="x")

    def request(self, user=None):
        request = RequestFactory().get("/")
        request.user = user or AnonymousUser()
        return request

    def assertErrorPage(self, response, status, heading, home_url):
        self.assertEqual(response.status_code, status)
        html = response.content.decode()
        self.assertEqual(len(re.findall(r"<h1[\s>]", html)), 1)
        self.assertIn(heading, html)
        self.assertRegex(html, rf'<a class="(btn btn-primary|button)" href="{home_url}">')
        self.assertNotIn(MARKER, html)
        self.assertNotIn("Traceback", html)

    def assertPlainFrame(self, response):
        """The frame of the account pages: no menu of the old app, nothing from other hosts."""
        html = response.content.decode()
        self.assertIn("css/account.css", html)
        for old in ("navbarContent", 'id="sidebar"', "bootstrap"):
            self.assertNotIn(old, html)
        self.assertNotRegex(html, r'(src|href|action)="(https?:)?//')

    def test_404_anonymous_leads_to_the_front_page(self):
        response = self.client.get(f"/{MARKER}/")
        self.assertTemplateUsed(response, "404.html")
        self.assertErrorPage(response, 404, "Page not found", reverse("landing"))
        self.assertPlainFrame(response)

    def test_404_logged_in_leads_to_the_dashboard(self):
        self.client.force_login(self.user)
        response = self.client.get(f"/{MARKER}/")
        self.assertErrorPage(response, 404, "Page not found", reverse("home"))
        self.assertPlainFrame(response)

    def test_403(self):
        for user, url in ((AnonymousUser(), reverse("landing")), (self.user, reverse("home"))):
            with self.subTest(authenticated=user.is_authenticated):
                response = defaults.permission_denied(self.request(user), PermissionDenied(MARKER))
                self.assertErrorPage(response, 403, "Access denied", url)

    def test_400(self):
        response = defaults.bad_request(self.request(), SuspiciousOperation(MARKER))
        self.assertErrorPage(response, 400, "Bad request", reverse("landing"))

    def test_csrf_failure(self):
        response = Client(enforce_csrf_checks=True).post(reverse("account_login"), {"login": MARKER})
        self.assertTemplateUsed(response, "403_csrf.html")
        self.assertErrorPage(response, 403, "This form has expired", reverse("landing"))
        self.assertContains(response, "reload", status_code=403)
        self.assertNotContains(response, "CSRF cookie not set", status_code=403)

    def test_500_is_standalone_and_runs_no_queries(self):
        with self.assertNumQueries(0):
            response = defaults.server_error(RequestFactory().get("/"))
        self.assertErrorPage(response, 500, "Something went wrong", "/")
        self.assertContains(response, "Back to Slopelog", status_code=500)
        self.assertContains(response, "css/design-tokens.css", status_code=500)
        self.assertPlainFrame(response)
        for part in ('class="page"', 'class="brand"', 'class="card"', 'class="button"'):
            self.assertContains(response, part, status_code=500)

    def test_500_renders_without_context(self):
        self.assertIn('href="/"', get_template("500.html").render())

    def test_templates_have_no_colour_literals_or_inline_styles(self):
        for name in TEMPLATES:
            with self.subTest(template=name):
                with open(get_template(name).origin.name, encoding="utf-8") as source:
                    text = source.read()
                self.assertNotRegex(text, r"#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?\b|rgba?\(|hsla?\(|style=|<style")


HEADINGS = {
    "400": ("Bad request", "Ungültige Anfrage", "Requête non valable"),
    "403": ("Access denied", "Kein Zugriff", "Accès refusé"),
    "403_csrf": ("This form has expired", "Dieses Formular ist abgelaufen", "Ce formulaire a expiré"),
    "404": ("Page not found", "Seite nicht gefunden", "Page introuvable"),
    "429": ("Too many tries", "Zu viele Versuche", "Trop de tentatives"),
}


class ErrorPageLanguageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="errors", email="errors@example.com", password="x")

    def profile(self, language):
        UserProfile.objects.update_or_create(
            user=self.user, defaults={"language": language, "profile_confirmed": True, "dark_mode": True}
        )
        self.user = User.objects.get(pk=self.user.pk)

    def draw(self, name, browser, user=None):
        request = RequestFactory().get("/", headers={"accept-language": browser})
        request.user = user or AnonymousUser()
        if name == "429":  # drawn by pages that have set the language already
            with translation.override(user.userprofile.language if user else browser):
                return render(request, "429.html").content.decode()
        before = translation.get_language()
        html = render(request, f"{name}.html").content.decode()
        self.assertEqual(translation.get_language(), before)
        return html

    def test_each_page_in_each_language(self):
        for name, headings in HEADINGS.items():
            for signed_in in (True, False):
                english = None
                for language, heading in zip(KNOWN, headings):
                    with self.subTest(name, signed_in=signed_in, language=language), live_languages("de,fr"):
                        self.profile(language)
                        # Signed in, the browser doesn't count
                        html = self.draw(name, "it" if signed_in else language, self.user if signed_in else None)
                        self.assertIn(f'<html lang="{language}"', html)
                        self.assertIn(f"<h1>{heading}</h1>", html)
                        self.assertIn(f"<title>{heading} - Slopelog</title>", html)
                        said = lines(re.sub(r"(?s)<script.*?</script>", "", html))
                        english = english or said
                        if language != "en":
                            self.assertEqual(said & english, set(), "left in English")

    def test_a_page_that_is_not_there(self):
        for signed_in in (False, True):
            with self.subTest(signed_in=signed_in), live_languages("de,fr"):
                self.profile("de")
                if signed_in:
                    self.client.force_login(self.user)
                response = self.client.get(f"/{MARKER}/", headers={"accept-language": "fr-CH"})
                language, heading = ("de", "Seite nicht gefunden") if signed_in else ("fr", "Page introuvable")
                self.assertContains(response, f"<h1>{heading}</h1>", status_code=404)
                self.assertEqual(response["Content-Language"], language)
                # The next request of this thread
                self.assertContains(self.client.get(reverse("terms_of_service")), '<html lang="en"')

    def test_a_translated_page_that_has_nothing_to_show(self):
        with live_languages("de"):
            self.profile("de")
            self.client.force_login(self.user)
            confirmed(self.client, 0)
            response = self.client.get(reverse("data_export_part", args=[1]))
        self.assertContains(response, "<h1>Seite nicht gefunden</h1>", status_code=404)

    def test_an_expired_form(self):
        client = Client(enforce_csrf_checks=True, headers={"accept-language": "de"})
        with live_languages("de"):
            response = client.post(reverse("account_login"), {"login": MARKER})
        self.assertContains(response, "<h1>Dieses Formular ist abgelaufen</h1>", status_code=403)
        self.assertEqual(response["Content-Language"], "de")

    def test_a_language_that_is_not_live(self):
        self.profile("de")
        with live_languages(""):
            for user in (self.user, None):
                self.assertIn('<html lang="en"', self.draw("404", "de", user))

    def test_400_without_a_user(self):
        request = RequestFactory().get("/", headers={"accept-language": "de"})
        with live_languages("de"), translation.override("de"), self.assertNumQueries(0):
            response = bad_request(request, SuspiciousOperation(MARKER))
        self.assertContains(response, "<h1>Bad request</h1>", status_code=400)
        self.assertContains(response, '<html lang="en"', status_code=400)
        self.assertContains(response, f'href="{reverse("landing")}"', status_code=400)

    def test_a_profile_that_cannot_be_read(self):
        self.profile("de")
        self.client.force_login(self.user)
        failing = mock.patch.object(User.userprofile.__class__, "__get__", side_effect=OperationalError)
        with live_languages("de"), failing as asked, self.assertLogs("core.templatetags.page_language", "WARNING"):
            response = self.client.get(f"/{MARKER}/", headers={"accept-language": "de"})
        asked.assert_called()
        self.assertContains(response, "<h1>Page not found</h1>", status_code=404)
        self.assertContains(response, '<html lang="en">', status_code=404)
        self.assertContains(response, f'href="{reverse("home")}"', status_code=404)

    def test_a_user_without_a_profile(self):
        UserProfile.objects.filter(user=self.user).delete()
        with live_languages("de"):
            self.assertIn("<h1>Page not found</h1>", self.draw("404", "de", User.objects.get(pk=self.user.pk)))

    def test_500_stays_english(self):
        with live_languages("de"), translation.override("de"), self.assertNumQueries(0):
            response = defaults.server_error(RequestFactory().get("/"))
        self.assertContains(response, "Something went wrong", status_code=500)
        self.assertContains(response, '<html lang="en"', status_code=500)
