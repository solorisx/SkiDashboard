"""Branded error pages (400, 403, CSRF 403, 404, 500)."""

import re

from django.contrib.auth.models import AnonymousUser, User
from django.core.exceptions import PermissionDenied, SuspiciousOperation
from django.template.loader import get_template
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse
from django.views import defaults

MARKER = "secret-marker-d41d8"
TEMPLATES = ("errors/minimal_base.html", "400.html", "403.html", "403_csrf.html", "404.html", "500.html")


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
        self.assertRegex(html, rf'<a class="btn btn-primary" href="{home_url}">')
        self.assertNotIn(MARKER, html)
        self.assertNotIn("Traceback", html)

    def test_404_anonymous_gets_public_navbar_and_landing_link(self):
        response = self.client.get(f"/{MARKER}/")
        self.assertTemplateUsed(response, "404.html")
        self.assertErrorPage(response, 404, "Page not found", reverse("landing"))
        self.assertContains(response, 'id="navbarContent"', status_code=404)
        self.assertNotContains(response, 'id="sidebar"', status_code=404)

    def test_404_logged_in_gets_sidebar_and_dashboard_link(self):
        self.client.force_login(self.user)
        response = self.client.get(f"/{MARKER}/")
        self.assertErrorPage(response, 404, "Page not found", reverse("home"))
        self.assertContains(response, 'id="sidebar"', status_code=404)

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
        self.assertContains(response, "css/bootstrap-tokens.css", status_code=500)

    def test_500_renders_without_context(self):
        self.assertIn('href="/"', get_template("500.html").render())

    def test_templates_have_no_colour_literals_or_inline_styles(self):
        for name in TEMPLATES:
            with self.subTest(template=name):
                with open(get_template(name).origin.name, encoding="utf-8") as source:
                    text = source.read()
                self.assertNotRegex(text, r"#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?\b|rgba?\(|hsla?\(|style=|<style")
