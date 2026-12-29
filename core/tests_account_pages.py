"""Signing in, signing up and the pages around them: one layout, nothing from other hosts, and back to where one was."""

import re
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, unquote, urlsplit

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp
from django.conf import settings
from django.contrib.auth.models import AnonymousUser, User
from django.core.cache import cache
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils.crypto import get_random_string

from core.models import UserProfile
from core.tests_heading_order import heading_levels
from core.tests_strava_signin import _response
from core.unsubscribe import make_token

PASSWORD = get_random_string(20)  # made up for each run
BOT_CHECK = "https://challenges.cloudflare.com/turnstile/v0/api.js"
NEXT = "/app/areas"
OTHERS = ("https://example.org/x", "//example.org/x", "javascript:alert(1)")


class Page(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.elements = []
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def all(self, tag):
        return [attrs for name, attrs in self.elements if name == tag]

    def links(self):
        return [a.get("href", "") for a in self.all("a")]

    def link_to(self, path):
        return next(href for href in self.links() if urlsplit(href).path == path)

    def fetched(self):
        """Everything the browser would load for the page. An address for search engines isn't."""
        urls = [a.get("src") for tag in ("script", "img", "iframe", "source") for a in self.all(tag)]
        urls += [a.get("href") for a in self.all("link") if a.get("rel") not in ("canonical", "alternate")]
        return [url for url in urls if url]

    def hidden_next(self):
        return [a["value"] for a in self.all("input") if a.get("name") == "next"]


@mock.patch("core.tasks.send_email_async.delay")
class AccountPageTests(TestCase):
    def setUp(self):
        cache.clear()
        SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")

    def user(self, email="skier@example.com", verified=True, **extra):
        user = User.objects.create_user(username=email.split("@")[0], email=email, password=PASSWORD, **extra)
        address = EmailAddress.objects.create(user=user, email=email, verified=verified, primary=True)
        UserProfile.objects.update_or_create(user=user, defaults={"profile_confirmed": True})
        return user, address

    def assert_page(self, response, heading, status=200, token=True, outside=()):
        self.assertEqual(response.status_code, status)
        self.assertTemplateUsed(response, "base/account.html")
        self.assertTemplateNotUsed(response, "base/base.html")
        page = Page(response)
        self.assertEqual(len(page.all("h1")), 1)
        self.assertInHTML(f"<h1>{heading}</h1>", response.content.decode())
        self.assertEqual([u for u in page.fetched() if urlsplit(u).netloc], list(outside))
        stylesheets = [a["href"] for a in page.all("link") if a.get("rel") == "stylesheet"]
        self.assertEqual(stylesheets, ["/static/css/design-tokens.css", "/static/css/account.css"])
        self.assertIn(reverse("privacy_policy"), page.links())
        self.assertIn(reverse("terms_of_service"), page.links())
        forms = [a for a in page.all("form") if a.get("method") == "post"]
        tokens = [a for a in page.all("input") if a.get("name") == "csrfmiddlewaretoken"]
        self.assertEqual(len(tokens), len(forms) if token else 0)
        return page

    def code_page(self, client=None):
        """The page that waits for a code, after a sign-up with it."""
        client = client or self.client
        form = {"email": "new@example.com", "password1": PASSWORD, "password2": PASSWORD}
        client.post(reverse("account_signup"), form)
        return client.get(reverse("account_email_verification_sent"))

    def assert_errors_are_tied_to_fields(self, page):
        ids = {a.get("id") for _, a in page.elements}
        invalid = [a for a in page.all("input") if a.get("aria-invalid") == "true"]
        self.assertTrue(invalid)
        for field in invalid:
            described = field["aria-describedby"].split()
            self.assertIn(f"{field['id']}_error", described)
            self.assertLessEqual(set(described), ids)

    def assert_summary_takes_the_focus(self, page):
        summaries = [a for a in page.all("div") if "summary" in a.get("class", "").split()]
        self.assertEqual(len(summaries), 1)
        self.assertEqual((summaries[0]["role"], summaries[0]["tabindex"]), ("alert", "-1"))
        self.assertIn("autofocus", summaries[0])
        for field in page.all("input"):
            if field.get("aria-invalid") == "true":
                self.assertIn(f"#{field['id']}", page.links())

    # ── Every page in every state ──

    def test_sign_in(self, _mail):
        url = reverse("account_login")
        page = self.assert_page(self.client.get(url), "Sign in")
        inputs = {a.get("name"): a for a in page.all("input")}
        self.assertEqual(inputs["login"]["autocomplete"], "email")
        self.assertEqual(inputs["password"]["autocomplete"], "current-password")
        self.assertEqual(page.links().count(reverse("account_reset_password")), 1)

        self.user()
        wrong = self.client.post(url, {"login": "skier@example.com", "password": "not-it"})
        unknown = self.client.post(url, {"login": "nobody@example.com", "password": "not-it"})
        for response in (wrong, unknown):
            self.assert_page(response, "Sign in")
            self.assertContains(response, "The email address and/or password you specified are not correct.")
            self.assert_summary_takes_the_focus(Page(response))
        self.assert_errors_are_tied_to_fields(Page(self.client.post(url, {})))

    def test_sign_up(self, _mail):
        url = reverse("account_signup")
        page = self.assert_page(self.client.get(url), "Create account")
        self.assertEqual(
            [a["autocomplete"] for a in page.all("input") if a.get("type") == "password"],
            ["new-password", "new-password"],
        )
        website = next(a for a in page.all("input") if a.get("name") == "website")
        self.assertIn("right: -99999px", website["style"])
        self.assertNotIn(website["id"], [a.get("for") for a in page.all("label")])

        self.assertNotContains(self.client.get(url), "autofocus")
        response = self.client.post(url, {"email": "not-an-address", "password1": "a", "password2": "b"})
        page = self.assert_page(response, "Create account")
        self.assert_errors_are_tied_to_fields(page)
        self.assert_summary_takes_the_focus(page)
        self.assertContains(response, ">Email: Enter a valid email address.</a>")

    @override_settings(TURNSTILE_SITE_KEY="site", TURNSTILE_SECRET_KEY="secret")
    def test_sign_up_with_the_bot_check(self, _mail):
        response = self.client.get(reverse("account_signup"))
        self.assert_page(response, "Create account", outside=[BOT_CHECK])
        self.assertContains(response, 'data-sitekey="site"')

    def test_too_many_sign_ups(self, _mail):
        url = reverse("account_signup")
        for i in range(5):
            self.client.post(url, {"email": f"a{i}@example.com", "password1": PASSWORD, "password2": PASSWORD})
        self.assert_page(self.client.post(url, {}), "Too many tries", status=429)

    def test_sign_out(self, _mail):
        self.client.force_login(self.user()[0])
        page = self.assert_page(self.client.get(reverse("account_logout")), "Sign out")
        self.assertIn("_auth_user_id", self.client.session)
        self.assertEqual(page.hidden_next(), [])

    def test_the_code_page(self, _mail):
        url = reverse("account_email_verification_sent")
        response = self.client.get(url)
        self.assertRedirects(response, reverse("account_login"), fetch_redirect_response=False)

        response = self.code_page()
        page = self.assert_page(response, "Enter the code")
        inputs = {a.get("name"): a for a in page.all("input")}
        self.assertEqual(inputs["code"]["autocomplete"], "one-time-code")
        self.assertContains(response, "new@example.com")
        self.assertContains(response, "Use a different address")
        self.assertContains(response, "You have 15 minutes")

        wrong = self.assert_page(self.client.post(url, {"code": "x"}), "Enter the code")
        self.assert_errors_are_tied_to_fields(wrong)
        self.assert_summary_takes_the_focus(wrong)

    def test_password_reset(self, sent):
        url = reverse("account_reset_password")
        self.assert_page(self.client.get(url), "Forgot password")
        self.assert_errors_are_tied_to_fields(Page(self.client.post(url, {"email": "x"})))
        self.user()
        for email in ("skier@example.com", "nobody@example.com"):
            response = self.client.post(url, {"email": email})
            self.assertRedirects(response, reverse("account_reset_password_done"), fetch_redirect_response=False)
        self.assert_page(self.client.get(reverse("account_reset_password_done")), "Check your inbox")

        body = sent.call_args_list[0].kwargs["body"]
        link = urlsplit(next(word for word in body.split() if "/password/reset/key/" in word)).path
        form_url = self.client.get(link)["Location"]
        self.assert_page(self.client.get(form_url), "New password")
        response = self.client.post(form_url, {"password1": "a", "password2": "b"})
        self.assert_errors_are_tied_to_fields(self.assert_page(response, "New password"))
        self.client.post(form_url, {"password1": PASSWORD + "-new", "password2": PASSWORD + "-new"})
        done = reverse("account_reset_password_from_key_done")
        self.assert_page(self.client.get(done), "Password changed")
        self.assert_page(self.client.get(link), "Link not valid")

    def test_inactive_cancelled_and_failed(self, _mail):
        self.assert_page(self.client.get(reverse("account_inactive")), "Account inactive")
        self.assert_page(self.client.get(reverse("socialaccount_login_cancelled")), "Sign-in cancelled")
        self.assert_page(self.client.get(reverse("socialaccount_login_error")), "Sign-in failed", status=401)
        self.client.force_login(self.user()[0])
        response = self.client.get(reverse("socialaccount_login_cancelled"))
        self.assertIn(reverse("strava-connection"), self.assert_page(response, "Sign-in cancelled").links())

    def test_unsubscribe(self, _mail):
        url = reverse("summary_email_unsubscribe", args=[make_token(self.user()[0].pk)])
        self.assert_page(self.client.get(url), "Activity summary emails", token=False)
        self.assert_page(self.client.post(url), "You're unsubscribed")

    def test_messages_are_announced(self, _mail):
        request = RequestFactory().get("/")
        request.user = self.user()[0]
        html = render_to_string("account/account_inactive.html", {"messages": ["Saved."]}, request)
        self.assertInHTML('<div role="status"><p class="notice">Saved.</p></div>', html)

    def test_theme(self, _mail):
        def shown():
            html = self.client.get(reverse("account_inactive")).content.decode()
            return 'class="dark"' in html, "prefers-color-scheme: dark" in html

        self.assertEqual(shown(), (False, True))
        user = self.user()[0]
        self.client.force_login(user)
        self.assertEqual(shown(), (False, False))
        UserProfile.objects.filter(user=user).update(dark_mode=True)
        self.assertEqual(shown(), (True, False))

    # ── Back to where one was ──

    def strava(self, link, **athlete):
        """Follow the Strava button to the callback, with the requests to Strava stubbed."""
        away = self.client.get(link)
        state = parse_qs(urlsplit(away["Location"]).query)["state"][0]
        replies = [
            _response(200, {"access_token": "a", "refresh_token": "r", "expires_in": 3600}),
            _response(200, {"id": 7, "firstname": "In", "lastname": "Vented", **athlete}),
        ]
        with mock.patch("requests.Session.request", side_effect=replies):
            return self.client.get(reverse("strava_callback"), {"code": "x", "state": state})

    @override_settings(NEW_CLIENT_ENABLED=True)
    def test_sign_in_leads_back(self, _mail):
        self.user()
        to_sign_in = self.client.get(NEXT)["Location"]
        page = self.assert_page(self.client.get(to_sign_in), "Sign in")
        self.assertEqual(page.hidden_next(), [NEXT])
        response = self.client.post(
            reverse("account_login"), {"login": "skier@example.com", "password": PASSWORD, "next": NEXT}
        )
        self.assertEqual(response["Location"], NEXT)

    def test_strava_leads_back(self, _mail):
        user, _ = self.user()
        SocialAccount.objects.create(user=user, provider="strava", uid="7")
        page = Page(self.client.get(reverse("account_login"), {"next": NEXT}))
        self.assertEqual(self.strava(page.link_to(reverse("strava_login")))["Location"], NEXT)

    def test_next_goes_along_to_sign_up_and_back(self, _mail):
        page = Page(self.client.get(reverse("account_login"), {"next": NEXT}))
        signup = self.client.get(page.link_to(reverse("account_signup")))
        page = self.assert_page(signup, "Create account")
        self.assertEqual(page.hidden_next(), [NEXT])
        for path in (reverse("account_login"), reverse("strava_login")):
            self.assertEqual(parse_qs(urlsplit(page.link_to(path)).query)["next"], [NEXT])

    def test_social_sign_up_form(self, _mail):
        page = Page(self.client.get(reverse("account_signup"), {"next": NEXT}))
        response = self.strava(page.link_to(reverse("strava_login")))
        self.assertEqual(response["Location"], reverse("socialaccount_signup"))
        page = self.assert_page(self.client.get(response["Location"]), "Finish signing up")
        self.assertIn("email", [a.get("name") for a in page.all("input")])
        response = self.client.post(reverse("socialaccount_signup"), {})
        self.assert_errors_are_tied_to_fields(self.assert_page(response, "Finish signing up"))

    def test_no_next_on_the_way_to_a_new_password(self, _mail):
        page = Page(self.client.get(reverse("account_login"), {"next": NEXT}))
        self.assertIn(reverse("account_reset_password"), page.links())
        url = reverse("account_reset_password") + f"?next={NEXT}"
        page = self.assert_page(self.client.get(url), "Forgot password")
        self.assertEqual(page.hidden_next(), [])

    def test_no_next_in_the_new_password_form(self, sent):
        self.user()
        self.client.post(reverse("account_reset_password"), {"email": "skier@example.com"})
        body = sent.call_args.kwargs["body"]
        link = urlsplit(next(word for word in body.split() if "/password/reset/key/" in word)).path
        url = self.client.get(link)["Location"] + f"?next={NEXT}"
        self.assertEqual(self.assert_page(self.client.get(url), "New password").hidden_next(), [])

    def test_no_next_in_the_sign_out_form(self, _mail):
        self.client.force_login(self.user()[0])
        response = self.client.get(reverse("account_logout"), {"next": NEXT})
        self.assertEqual(self.assert_page(response, "Sign out").hidden_next(), [])

    def test_other_addresses_are_in_no_link(self, _mail):
        waiting = self.client_class()
        self.assertEqual(self.code_page(waiting).status_code, 200)
        urls = [
            reverse("account_login"),
            reverse("account_signup"),
            reverse("account_reset_password"),
            reverse("account_email_verification_sent"),
            reverse("socialaccount_login_cancelled"),
            reverse("socialaccount_login_error"),
            reverse("account_inactive"),
        ]
        for url in urls:
            for other in OTHERS:
                with self.subTest(url=url, other=other):
                    client = waiting if url == reverse("account_email_verification_sent") else self.client
                    links = Page(client.get(url, {"next": other})).links()
                    self.assertEqual([x for x in links if "example.org" in unquote(x) or "script" in unquote(x)], [])

    def test_other_addresses_are_never_the_way_on(self, _mail):
        user, _ = self.user()
        SocialAccount.objects.create(user=user, provider="strava", uid="7")
        for other in OTHERS:
            with self.subTest(other=other):
                response = self.client.post(
                    reverse("account_login"), {"login": "skier@example.com", "password": PASSWORD, "next": other}
                )
                self.assertEqual(response["Location"], "/")
                self.client.logout()
                response = self.strava(reverse("strava_login") + f"?process=login&next={other}")
                self.assertEqual(response["Location"], "/")
                self.client.logout()


# The approved words, in the order of the page
LANDING = [
    "Slopelog",
    "Sign in",
    "Which lifts and pistes did you ride?",
    "Slopelog reads the recording of your ski day. It names the lifts and pistes, and marks the ones that were new "
    "to you.",
    "Example",
    "2 new lifts · 1 new piste",
    "Marmot Gondola",
    "gondola",
    "Larch Chairlift",
    "chairlift",
    "7",
    "Chamois Run",
    "red",
    "Create account",
    "What is left",
    "A map of each ski area shows what you have ridden and which lifts and pistes are still to come.",
    "Did your pass pay off?",
    "Enter what your season pass and the day tickets cost, and see on which day it paid off, or how many days are "
    "missing.",
    "From your watch or Strava",
    "Connect Strava, or add GPX or FIT files. Works with Garmin, Apple Watch, Polar, Suunto and COROS.",
    "Is my ski area covered? See the list",
    "Season passes and their ski areas",
    "Privacy",
    "Terms",
]


class Words(HTMLParser):
    """The text of the body, one entry per element, without the scripts."""

    def __init__(self, html):
        super().__init__()
        self.words, self.skip = [], False
        self.feed(html[html.index("<body") :])

    def handle_starttag(self, tag, attrs):
        self.skip = self.skip or tag == "script"

    def handle_endtag(self, tag):
        self.skip = self.skip and tag != "script"

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.words.append(" ".join(data.split()))


class LandingPageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.response = self.client.get(reverse("landing"))
        self.html = self.response.content.decode()
        self.page = Page(self.response)

    def test_look_of_the_sign_in_pages(self):
        self.assertTemplateUsed(self.response, "base/account.html")
        self.assertTemplateNotUsed(self.response, "base/base.html")
        stylesheets = [a["href"] for a in self.page.all("link") if a.get("rel") == "stylesheet"]
        self.assertEqual(stylesheets, [f"/static/css/{name}.css" for name in ("design-tokens", "account", "landing")])

    def test_nothing_from_another_host_and_nothing_inline(self):
        self.assertEqual([url for url in self.page.fetched() + self.page.links() if urlsplit(url).netloc], [])
        self.assertEqual([tag for tag, attrs in self.page.elements if "style" in attrs or tag == "style"], [])
        template = (Path(settings.BASE_DIR) / "core/templates/landing.html").read_text()
        self.assertNotRegex(template, r"style=|<style|<script")
        css = (Path(settings.BASE_DIR) / "static/css/landing.css").read_text()
        css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        for forbidden in (r"gradient", r"shadow:", r"#[0-9a-fA-F]{3}", r"rgba?\(", r"hsla?\(", r"url\(", r"@import"):
            with self.subTest(forbidden=forbidden):
                self.assertIsNone(re.search(forbidden, css))
        self.assertIsNone(re.search(r'(fill|stroke)="(?!none|round)[a-z#]', template))

    def test_approved_words(self):
        self.assertEqual(Words(self.html).words, LANDING)

    def test_title_and_description_for_search_engines(self):
        self.assertIn("<title>Slopelog · Which lifts and pistes did you ride?</title>", self.html)
        descriptions = [a["content"] for a in self.page.all("meta") if a.get("name") == "description"]
        self.assertEqual(descriptions, [LANDING[3]])
        self.assertEqual([a for a in self.page.all("meta") if a.get("name") == "robots"], [])

    def test_headings_and_order_of_the_links(self):
        self.assertEqual(heading_levels(self.html), [1, 2, 2, 2])
        self.assertEqual(
            self.page.links(),
            ["/"]
            + [reverse(name) for name in ("account_login", "account_signup", "coverage", "coverage_passes")]
            + [reverse(name) for name in ("privacy_policy", "terms_of_service")],
        )

    def test_signed_out_dark_as_the_device_and_the_device_is_cleared(self):
        self.assertIn("prefers-color-scheme: dark", self.html)
        self.assertIn("slopelog-owner", self.html)

    def test_messages_are_announced(self):
        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        html = render_to_string("landing.html", {"messages": ["Account successfully deleted"]}, request)
        self.assertInHTML('<div role="status"><p class="notice">Account successfully deleted</p></div>', html)

    def test_signed_in_leads_into_the_app(self):
        self.client.force_login(User.objects.create_user(username="in", email="in@example.com", password=PASSWORD))
        response = self.client.get(reverse("landing"))
        self.assertEqual((response.status_code, response["Location"]), (302, reverse("home")))
