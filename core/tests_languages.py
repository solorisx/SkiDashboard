import os
import re
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth.models import User
from django.db import connection
from django.http import HttpResponse
from django.template import engines
from django.template.response import TemplateResponse
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import include, path, reverse
from django.utils import translation

from activities.models import Activity
from activities.tests.test_activity_completeness import WHEN, make_activity
from core import languages, middleware
from core.models import UserProfile
from osm.models import SkiArea


def page(request):
    template = engines["django"].from_string(
        '{% load i18n %}{% get_current_language as code %}{{ code }} {% translate "Yes" %}'
    )
    return TemplateResponse(request, template)


def broken(request):
    raise ValueError("as asked")


def language_now(request):
    return HttpResponse(translation.get_language())


urlpatterns = [
    path("page/", page, name="page"),
    path("broken/", broken, name="broken"),
    path("now/", language_now, name="now"),
    path("other/", include(([path("page/", page, name="page")], "app"), namespace="other")),
]


def live_languages(value):
    return mock.patch.dict(os.environ, {"APP_LANGUAGES": value})


def listed(*names):
    return mock.patch.object(middleware, "TRANSLATED", frozenset(names))


def asking(header):
    return RequestFactory().get("/", HTTP_ACCEPT_LANGUAGE=header)


class LiveTests(SimpleTestCase):
    def test_english_and_the_named_ones(self):
        for value, expected in (
            ("", ("en",)),
            ("de", ("en", "de")),
            (" FR , de,es,,en", ("en", "de", "fr")),
            ("all", ("en",)),
        ):
            with self.subTest(value), live_languages(value):
                self.assertEqual(languages.live(), expected)

    def test_the_browser_language(self):
        for header, expected in (
            ("de-CH, en;q=0.8", "de"),
            ("es, en", "en"),
            ("en;q=0.5, fr-FR;q=0.9", "fr"),
            ("de;q=0, fr", "fr"),
            ("*", "en"),
            ("", "en"),
            (";;de;q=many", "en"),
            ("dé", "en"),
            ("de" * 10_000, "en"),
            ("es, " * 10_000 + "de", "en"),
        ):
            with self.subTest(header[:40]):
                self.assertEqual(languages.browser_language(asking(header)), expected)

    def test_a_second_choice_that_is_live_is_not_lost(self):
        request = asking("fr-CH, de;q=0.8")
        with live_languages("de"):
            self.assertEqual(languages.browser_language(request, languages.live()), "de")
        self.assertEqual(languages.browser_language(request), "fr")

    def test_staff_are_offered_every_language(self):
        with live_languages(""):
            self.assertEqual(languages.offered(SimpleNamespace(is_staff=True)), languages.KNOWN)
            self.assertEqual(languages.offered(SimpleNamespace(is_staff=False)), ("en",))


@override_settings(ROOT_URLCONF=__name__)
class TranslatedPageTests(TestCase):
    def signed_in(self, language=None, **user):
        person = User.objects.create_user("anna", "anna@example.com", "pw", **user)
        UserProfile.objects.filter(user=person).delete()
        if language:
            UserProfile.objects.create(user=person, language=language)
        self.client.force_login(person)

    def text(self, header="", address="/page/"):
        return self.client.get(address, HTTP_ACCEPT_LANGUAGE=header).content.decode()

    def test_signed_out_by_the_browser(self):
        with live_languages("de"), listed("page"):
            response = self.client.get("/page/", HTTP_ACCEPT_LANGUAGE="de-CH")
            self.assertEqual(response.content.decode(), "de Ja")
            self.assertEqual(response["Content-Language"], "de")
            self.assertIn("Accept-Language", response["Vary"])
            self.assertEqual(self.text("fr-CH, de;q=0.8"), "de Ja")
            self.assertEqual(self.text("fr"), "en Yes")

    def test_the_profile_comes_before_the_browser(self):
        self.signed_in("de")
        with live_languages("de,fr"), listed("page"):
            self.assertEqual(self.text("fr"), "de Ja")

    def test_a_language_that_is_not_live_is_english(self):
        self.signed_in("fr")
        with live_languages("de"), listed("page"):
            response = self.client.get("/page/", HTTP_ACCEPT_LANGUAGE="de")
        self.assertEqual(response.content.decode(), "en Yes")
        self.assertEqual(response["Content-Language"], "en")

    def test_staff_get_a_language_before_it_is_live(self):
        self.signed_in("fr", is_staff=True)
        with live_languages(""), listed("page"):
            self.assertEqual(self.text(), "fr Oui")

    def test_without_a_profile_it_is_english(self):
        self.signed_in()
        with live_languages("de"), listed("page"):
            self.assertEqual(self.text("de"), "en Yes")

    def test_only_the_listed_one_of_two_routes_with_one_name(self):
        with live_languages("de"), listed("other:page"):
            self.assertEqual(self.text("de", "/other/page/"), "de Ja")
            self.assertEqual(self.text("de"), "en Yes")
        with live_languages("de"), listed("page"):
            self.assertEqual(self.text("de", "/other/page/"), "en Yes")

    def test_the_next_request_is_english_again(self):
        self.client.raise_request_exception = False
        with live_languages("de"), listed("page", "broken"):
            for address, status in (("/page/", 200), ("/broken/", 500)):
                with self.subTest(address):
                    translation.activate("it")
                    response = self.client.get(address, HTTP_ACCEPT_LANGUAGE="de")
                    self.assertEqual(response.status_code, status)
                    self.assertEqual(response["Content-Language"], "en" if status == 500 else "de")
                    # What the unlisted pages' middleware had chosen, not the page's German
                    self.assertEqual(translation.get_language(), "en")
                    self.assertEqual(self.text("de", "/now/"), "en")

    def test_restored_when_the_exception_gets_through(self):
        def get_response(request):
            translation.activate("de")
            request.page_language = "de"
            raise RuntimeError

        translation.activate("en-us")
        with self.assertRaises(RuntimeError):
            middleware.ProfileConfirmationMiddleware(get_response)(asking("de"))
        self.assertEqual(translation.get_language(), "en-us")

    def test_no_query_more_on_a_page_that_is_not_listed(self):
        self.signed_in("de")
        self.client.get("/page/")
        with CaptureQueriesContext(connection) as without:
            self.client.get("/page/")
        with listed("broken"), CaptureQueriesContext(connection) as with_another:
            self.client.get("/page/")
        self.assertEqual(len(with_another), len(without))
        with listed("page"), CaptureQueriesContext(connection) as translated:
            self.client.get("/page/")
        self.assertEqual(len(translated), len(without) + 1)


@override_settings(NEW_CLIENT_ENABLED=False)
class OtherPagesTests(TestCase):
    """With a language live and asked for, a page that isn't listed is as it was."""

    TOKEN = re.compile(rb"""(csrf[\w-]*["']?[^<>]{0,40}?["'])[A-Za-z0-9]{32,64}(["'])""", re.IGNORECASE)

    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_superuser("root", "root@example.com", "pw")
        UserProfile.objects.update_or_create(user=cls.staff, defaults={"language": "de", "profile_confirmed": True})
        area = SkiArea.objects.create(osm_id=1, name="Test Area")
        activity = make_activity(cls.staff, WHEN, 1)
        Activity.objects.filter(pk=activity.pk).update(ski_area=area)

    def answer(self, address, **headers):
        response = self.client.get(address, **headers)
        compared = dict(response.headers)
        # A never-cached page says the second it was sent
        compared.pop("Expires", None)
        return response.status_code, self.TOKEN.sub(rb"\1TOKEN\2", response.content), compared

    def assert_unchanged(self, address):
        with live_languages(""):
            before = self.answer(address)
        with live_languages("de"):
            after = self.answer(address, HTTP_ACCEPT_LANGUAGE="de")
        self.assertEqual(before[0], 200)
        self.assertEqual(after, before)
        return before[1].decode()

    def test_the_front_page(self):
        """Only its links to the other languages are new (core/tests_public_pages.py)."""
        with live_languages(""):
            before = self.answer(reverse("landing"))
        with live_languages("de"):
            status, html, headers = self.answer(reverse("landing"), HTTP_ACCEPT_LANGUAGE="de")
        html = re.sub(rb'\s*<link rel="alternate" hreflang[^>]*>', b"", html)
        html = re.sub(rb'<nav class="languages".*?</nav>', b"", html, flags=re.S)
        self.assertEqual((status, html), before[:2])
        self.assertEqual(headers.keys(), before[2].keys())

    def test_an_old_page_with_a_percentage_in_a_style_and_the_admin(self):
        self.client.force_login(self.staff)
        completeness = {"completion_percentage": 45.5}
        with mock.patch("activities.views.lift_insights.calculate_ski_area_completeness", return_value=completeness):
            self.assertIn("width: 45.5%", self.assert_unchanged(reverse("ski_area_completeness_all")))
        self.assert_unchanged(reverse("admin:index"))

    def test_a_page_of_allauth_is_translated_only_when_asked_for_and_live(self):
        with live_languages(""):
            before = self.answer(reverse("account_login"))
            self.assertEqual(self.answer(reverse("account_login"), HTTP_ACCEPT_LANGUAGE="de"), before)
        with live_languages("de"):
            self.assertEqual(self.answer(reverse("account_login"), HTTP_ACCEPT_LANGUAGE="fr"), before)
        # allauth answers with a TemplateResponse, rendered after the view has returned
        with live_languages("de"):
            response = self.client.get(reverse("account_login"), HTTP_ACCEPT_LANGUAGE="de")
        self.assertEqual(response["Content-Language"], "de")
        self.assertIn("Passwort", response.content.decode())
