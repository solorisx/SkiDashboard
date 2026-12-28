"""The German and French texts of the account pages, the mails, the pictures and the public pages (core/locale).

Complete, in the right tone, and compiled.
"""

import gettext as plain_gettext
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import allauth
import django
from allauth.socialaccount.models import SocialApp
from babel.messages.extract import extract_from_file
from babel.messages.pofile import read_po
from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.template import engines
from django.template.loader import render_to_string
from django.templatetags.i18n import BlockTranslateNode, TranslateNode
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import get_resolver, reverse
from django.utils import translation

from core.languages import KNOWN
from core.management.commands import compile_texts
from core.management.commands.compile_texts import LOCALE
from core.middleware import TRANSLATED
from core.models import UserProfile
from core.ratelimit import RateLimitResult, wait_text
from core.tests_languages import live_languages

LANGUAGES = [language for language in KNOWN if language != "en"]
CORE = Path(settings.BASE_DIR) / "core"
TEMPLATES = CORE / "templates"
ALLAUTH = Path(allauth.__file__).parent
DJANGO = Path(django.__file__).parent

# Every address under /accounts/ that isn't in TRANSLATED, and why
ENGLISH = {
    "profile_management": "a page of the old app",
    "strava-connection": "a page of the old app",
    "strava-unlink": "only redirects; its messages show on strava-connection",
    "data_export_delete": "only redirects",
    "socialaccount_connections": "only redirects",
    "polar_callback": "only redirects",
    "social/login/cancelled/": "only redirects",
    "social/login/error/": "only redirects",
    "social/signup/": "only redirects",
    "social/connections/": "only redirects",
    "mfa_index": "for staff",
    "mfa_authenticate": "for staff",
    "mfa_reauthenticate": "for staff",
    "mfa_activate_totp": "for staff",
    "mfa_deactivate_totp": "for staff",
    "mfa_view_recovery_codes": "for staff",
    "mfa_generate_recovery_codes": "for staff",
    "mfa_download_recovery_codes": "for staff",
}

# The mails of allauth we send (core/tests_account_mails.py sends each), and why not the others
SENT_MAILS = {
    "account/email/account_already_exists",
    "account/email/email_confirmation",
    "account/email/email_confirmation_signup",
    "account/email/login_code",
    "account/email/password_reset_key",
    "account/email/unknown_account",
}
CHANGE = "ACCOUNT_EMAIL_NOTIFICATIONS is off"
NOT_SENT_MAILS = {
    "account/email/email_changed": CHANGE,
    "account/email/email_confirm": CHANGE,
    "account/email/email_deleted": CHANGE,
    "account/email/password_changed": CHANGE,
    "account/email/password_reset": CHANGE,
    "account/email/password_set": CHANGE,
    "socialaccount/email/account_connected": CHANGE,
    "socialaccount/email/account_disconnected": CHANGE,
    "account/email/password_reset_code": "a link is sent, no code",
}
ERROR_PAGES = ("400", "403", "403_csrf", "404")

OLD_APP = {"profile.html", "strava.html"}
OUR_TEMPLATES = [
    *(path for path in sorted((TEMPLATES / "account").glob("*.html")) if path.name not in OLD_APP),
    *sorted((TEMPLATES / "account/messages").glob("*.txt")),
    *sorted((TEMPLATES / "socialaccount").rglob("*.html")),
    TEMPLATES / "base/account.html",
    TEMPLATES / "includes/device_owner.html",
    TEMPLATES / "429.html",
    *(TEMPLATES / f"errors/{name}.html" for name in ERROR_PAGES),
    *sorted((TEMPLATES / "emails").glob("unsubscribe*.html")),
    *sorted((TEMPLATES / "emails").glob("activity_summary.*")),
    *sorted((TEMPLATES / "account/email").glob("*")),
    TEMPLATES / "landing.html",
    *sorted((TEMPLATES / "base").glob("coverage*.html")),
    TEMPLATES / "includes/languages.html",
    CORE.parent / "cost/templates/cost/calculator.html",
]
OUR_PYTHON = [
    *(CORE / f"{name}.py" for name in ("forms", "views", "ratelimit", "signals", "signup_forms", "public_pages")),
    *(
        CORE.parent / f"activities/{name}.py"
        for name in ("summary_mail", "utils/counts", "utils/day_image", "utils/season_image")
    ),
    *(CORE.parent / f"cost/{name}.py" for name in ("calculator", "views")),
]
ALLAUTH_TEMPLATES = [
    *sorted((ALLAUTH / "templates/account/messages").glob("*.txt")),
    *sorted((ALLAUTH / "templates/socialaccount/messages").glob("*.txt")),
    ALLAUTH / "templates/account/email/base_message.txt",
    # Our own file of the same name is sent instead
    *(
        path
        for name in sorted(SENT_MAILS)
        for path in (ALLAUTH / f"templates/{name}_subject.txt", ALLAUTH / f"templates/{name}_message.txt")
        if not (TEMPLATES / path.relative_to(ALLAUTH / "templates")).exists()
    ),
]
ALLAUTH_PYTHON = [
    ALLAUTH / name
    for name in ("account/adapter.py", "account/fields.py", "account/forms.py")
    + ("socialaccount/adapter.py", "socialaccount/forms.py")
]
PASSWORD_ERRORS = DJANGO / "contrib/auth/password_validation.py"
# What the fields of these pages can say, and the sizes of a download
DJANGO_TEXTS = {
    "This field is required.",
    "Enter a valid email address.",
    "Ensure this value has at most %(limit_value)d character (it has %(show_value)d).",
    "Null characters are not allowed.",
    "Select a valid choice. %(value)s is not one of the available choices.",
    "email address",
    "username",
    "first name",
    "last name",
    "%(size)d byte",
    "%s KB",
    "%s MB",
}
# Texts of allauth that no page of ours shows. A new one of allauth's is on no list, and fails until somebody looks
NOT_SHOWN = {
    # There are no phone numbers and no names to sign in with
    "Enter a phone number including country code (e.g. +1 for the US).",
    "Phone",
    "The phone number and/or password you specified are not correct.",
    "A user is already registered with this phone number.",
    "The phone number is not assigned to any user account.",
    "A verification code has been sent to %(phone)s.",
    "You have verified phone number %(phone)s.",
    "Username",
    "Username (optional)",
    "Username, email or phone",
    "Username or email",
    "Username or phone",
    "Email or phone",
    "Username can not be used. Please use other username.",
    "The username and/or password you specified are not correct.",
    # An address is always asked for, once
    "Email (optional)",
    "Email (again)",
    "Email address confirmation",
    "You must type the same email each time.",
    # Ways to confirm: our pages have their own words, and there is no second factor
    "Use your password",
    "Send me a sign-in code",
    "Use authenticator app or code",
    "Use a security key",
    # Our own files of the same name are shown instead
    "Successfully signed in as %(name)s.",
    "A sign-in code has been sent to %(recipient)s.",
    "You have signed out.",
    # Mails: addresses are confirmed with a link, and there are no names to sign in with
    "Your email verification code is listed below. Please enter it in your open browser window.",
    "In case you forgot, your username is %(username)s.",
    # Only other providers, and only allauth's page of connected accounts
    "Invalid token.",
    "You cannot disconnect your last remaining third-party account.",
    "The third-party account has been disconnected.",
}
# The same on purpose
SAME = {
    "de": {
        "Code",
        "Piste %(ref)s",
        "%(label)s: %(error)s",
        "%(first)s: %(first_cost)s. %(second)s: %(second_cost)s.",
        "%s KB",
        "%s MB",
        "%s GB",
        "%s TB",
        "%s PB",
    },
    "fr": {"Code", "Piste %(ref)s", "%(count)s piste", "%(count)s pistes"},
}
# English -> the text's name in the app, and how the app's sentence holds it
SHARED = {
    "Connect with Strava": "strava.thenEmail",
    "Forgot your password?": "strava.orForgot",
}
SCRIPT_TEXTS = ("You signed out here, but Slopelog didn't answer.", "Try again")
FIELD = re.compile(r"%\(\w+\)[sd]|%[sd]|<[^>]+>|(?:https?|mailto):\S+?(?=\")")


def texts_of_template(path):
    """The English texts a template marks, a plural as a pair. Asked of Django's own parser."""
    template = engines["django"].from_string(path.read_text()).template
    for node in template.nodelist.get_nodes_by_type(TranslateNode):
        yield str(node.filter_expression.var.literal)
    for node in template.nodelist.get_nodes_by_type(BlockTranslateNode):
        singular = node.render_token_list(node.singular)[0]
        yield (singular, node.render_token_list(node.plural)[0]) if node.plural else singular


def texts_of_python(path):
    keywords = {"_": None, "gettext": None, "gettext_lazy": None, "ngettext": (1, 2), "ngettext_lazy": (1, 2)}
    return [text for _line, text, _comments, _context in extract_from_file("python", path, keywords=keywords)]


def ours():
    for path in OUR_TEMPLATES:
        yield from texts_of_template(path)
    for path in OUR_PYTHON:
        yield from texts_of_python(path)


def of_allauth():
    for path in ALLAUTH_TEMPLATES:
        yield from texts_of_template(path)
    for path in ALLAUTH_PYTHON:
        yield from texts_of_python(path)


def singular(text):
    return text if isinstance(text, str) else text[0]


def forms(text):
    return [text] if isinstance(text, str) else list(text)


def catalog(language):
    with (LOCALE / language / "LC_MESSAGES/django.po").open("rb") as file:
        return read_po(file, locale=language)


def entries(language):
    return [message for message in catalog(language) if message.id]


class CatalogTests(SimpleTestCase):
    def each(self):
        """(language, English, translation), one for each form of a plural."""
        for language in LANGUAGES:
            for message in entries(language):
                english, translated = forms(message.id), forms(message.string)
                self.assertEqual(len(translated), len(english), message.id)
                for pair in zip(english, translated):
                    yield language, *pair

    def test_every_marked_text_has_german_and_french(self):
        needed = [*ours(), *texts_of_python(PASSWORD_ERRORS)]
        needed += [text for text in of_allauth() if singular(text) not in NOT_SHOWN]
        self.assertGreater(len(needed), 200)
        for language in LANGUAGES:
            there = {singular(message.id): message.id for message in entries(language) if all(forms(message.string))}
            for text in needed:
                with self.subTest(language=language, text=text):
                    self.assertIn(singular(text), there)
                    if not isinstance(text, str):
                        self.assertEqual(there[text[0]], tuple(text))
            self.assertEqual(DJANGO_TEXTS - set(there), set())

    def test_no_text_that_nothing_shows(self):
        used = {singular(text) for text in [*ours(), *of_allauth(), *texts_of_python(PASSWORD_ERRORS)]}
        used |= DJANGO_TEXTS | {"%s GB", "%s TB", "%s PB"}
        for language in LANGUAGES:
            self.assertEqual({singular(message.id) for message in entries(language)} - used, set())

    def test_the_lists_are_up_to_date(self):
        found = {singular(text) for text in of_allauth()}
        self.assertEqual(NOT_SHOWN - found, set())
        files = ("forms/fields.py", "core/validators.py", "contrib/auth/models.py", "template/defaultfilters.py")
        django_has = {singular(text) for name in files for text in texts_of_python(DJANGO / name)}
        self.assertEqual(DJANGO_TEXTS - django_has, set())

    def test_the_same_names_and_tags_in_each(self):
        for language, english, translated in self.each():
            with self.subTest(language=language, text=english):
                self.assertEqual(sorted(FIELD.findall(translated)), sorted(FIELD.findall(english)))
                self.assertEqual(translated, translated.strip())

    def test_nothing_is_left_in_english(self):
        same = {language: set() for language in LANGUAGES}
        for language, english, translated in self.each():
            if english == translated:
                same[language].add(english)
        self.assertEqual(same, SAME)

    def test_the_tone(self):
        for language, _english, translated in self.each():
            with self.subTest(language=language, text=translated):
                if language == "de":
                    self.assertNotRegex(translated, r"ß|\bSie\b|\bIhr(e[mnrs]?)?\b|\bIhnen\b|„|“|« | »")
                else:
                    self.assertNotRegex(translated, r"\b([Tt]u|[Tt]on|[Tt]es|[Tt]a|[Tt]oi)\b|'")
                    # A narrow no-break space before ; : ! ? and inside « »
                    self.assertNotRegex(
                        re.sub(r"<[^>]+>", "", translated), r"[^\u202f][;:!?](\s|$)|«[^\u202f]|[^\u202f]»"
                    )

    def test_the_word_to_type_is_the_same(self):
        for language in LANGUAGES:
            with translation.override(language):
                self.assertIn("DELETE", translation.gettext("Type DELETE to confirm."))

    def test_the_phrases_the_app_names(self):
        for language in LANGUAGES:
            app = (Path(settings.BASE_DIR) / f"web/src/messages/{language}/settings.ts").read_text()
            for english, name in SHARED.items():
                with self.subTest(language=language, phrase=english):
                    sentence = re.search(rf'"{re.escape(name)}":\s*"([^"]+)"', app)[1]
                    (named,) = re.findall("«\u202f?(.+?)\u202f?»", sentence)
                    self.assertEqual(catalog(language)[english].string, named)

    def test_compiled(self):
        for language in LANGUAGES:
            with self.subTest(language):
                compiled = {}
                for message in entries(language):
                    if isinstance(message.id, str):
                        compiled[message.id] = message.string
                    else:
                        compiled |= {(message.id[0], number): text for number, text in enumerate(message.string)}
                with (LOCALE / language / "LC_MESSAGES/django.mo").open("rb") as file:
                    found = plain_gettext.GNUTranslations(file)._catalog
                found.pop("")
                self.assertEqual(found, compiled, "run manage.py compile_texts")

    def test_the_command_writes_what_is_there(self):
        folder = Path(self.enterContext(TemporaryDirectory())) / "locale"
        shutil.copytree(LOCALE, folder)
        for path in folder.rglob("*.mo"):
            path.unlink()
        with mock.patch.object(compile_texts, "LOCALE", folder):
            call_command("compile_texts", stdout=mock.Mock())
        for language in LANGUAGES:
            file = f"{language}/LC_MESSAGES/django.mo"
            self.assertEqual((folder / file).read_bytes(), (LOCALE / file).read_bytes())

    def test_our_words_win_over_those_of_allauth_and_django(self):
        for language in LANGUAGES:
            with translation.override(language):
                for message in entries(language):
                    with self.subTest(language=language, text=message.id):
                        if isinstance(message.id, str):
                            self.assertEqual(translation.gettext(message.id), message.string)
                        else:
                            for number, text in ((1, message.string[0]), (2, message.string[1])):
                                self.assertEqual(translation.ngettext(*message.id, number), text)

    def test_waiting_times(self):
        cases = (
            (1, "about 1 minute", "etwa 1 Minute", "environ 1 minute"),
            (89 * 60, "about 89 minutes", "etwa 89 Minuten", "environ 89 minutes"),
            (5 * 3600, "about 5 hours", "etwa 5 Stunden", "environ 5 heures"),
        )
        for seconds, *expected in cases:
            for language, text in zip(("en", "de", "fr"), expected):
                with self.subTest(text), translation.override(language):
                    self.assertEqual(wait_text(RateLimitResult(False, seconds)), text)


def addresses(patterns, prefix=""):
    """The names of all URLs, or the route of an unnamed one, with their whole route."""
    for pattern in patterns:
        route = prefix + str(pattern.pattern)
        if hasattr(pattern, "url_patterns"):
            yield from addresses(pattern.url_patterns, route)
        else:
            yield route, pattern.name


class AddressTests(SimpleTestCase):
    def test_every_address_is_translated_or_has_a_reason(self):
        found = {
            name or route.removeprefix("accounts/")
            for route, name in addresses(get_resolver().url_patterns)
            if route.startswith("accounts/")
        }
        self.assertGreater(len(found), 30)
        self.assertEqual(found - TRANSLATED - set(ENGLISH), set(), "add it to TRANSLATED or to ENGLISH")
        self.assertEqual((TRANSLATED | set(ENGLISH)) - found, set(), "no such address")
        self.assertEqual(TRANSLATED & set(ENGLISH), set())


class ScriptTextTests(SimpleTestCase):
    """The two sentences of includes/device_owner.html stand in a string of a script that writes HTML."""

    def script(self, language):
        request = RequestFactory().get("/")
        request.user = mock.Mock(pk=1)
        with translation.override(language):
            return render_to_string("includes/device_owner.html", {"request": request})

    def test_english_as_written_by_hand(self):
        script = self.script("en")
        self.assertIn("'<p id=\"text\">You signed out here, but Slopelog didn\\'t answer.</p>' +", script)
        self.assertIn("font: inherit\">Try again</button>';", script)

    def test_the_other_languages(self):
        for language in LANGUAGES:
            for english in SCRIPT_TEXTS:
                text = catalog(language)[english].string
                with self.subTest(text):
                    self.assertNotRegex(text, "[<>&'\"\\\\\n\u2028\u2029]")
                    self.assertIn(f">{text}</", self.script(language))


class OldPagesTests(TestCase):
    def test_old_pages_and_the_api_stay_english(self):
        SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        user = User.objects.create_user("anna", "anna@example.com", "pw")
        UserProfile.objects.update_or_create(user=user, defaults={"language": "de", "profile_confirmed": True})
        self.client.force_login(user)
        for name in ("home", "profile_management", "strava-connection"):
            with self.subTest(name), live_languages("de,fr"):
                response = self.client.get(reverse(name), HTTP_ACCEPT_LANGUAGE="de")
                self.assertEqual((response.status_code, response["Content-Language"]), (200, "en"))
                self.assertContains(response, '<html lang="en"')
                for german in ("Datenschutz", "Abmelden", "Nochmals", "abgemeldet"):
                    self.assertNotContains(response, german)
