"""The mails about the account: each is sent the way it is in life, in each language."""

import re
from unittest import mock

from allauth.account import app_settings
from allauth.account.models import EmailAddress
from django.contrib.auth.models import AnonymousUser, User
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from core.account_adapter import AsyncEmailAccountAdapter
from core.languages import KNOWN
from core.models import UserProfile
from core.tests_account_languages import ADDRESS, NEW, PASSWORD
from core.tests_languages import live_languages
from core.tests_sign_up_code import CODE, PAGE
from core.tests_translations import ALLAUTH, NOT_SENT_MAILS, SENT_MAILS

WELCOME = "account/email/welcome"
WITHOUT_USER = {"account/email/account_already_exists", "account/email/unknown_account", "account/email/login_code"}
LINK = re.compile(r"https?://[^\s\"<]+")
NAMES = ("localhost", "testserver", "Slopelog", ADDRESS, "skier", "contact@slopelog.com")
WORDS = {  # one of each mail, in its subject
    "account/email/account_already_exists": ("Already Exists", "schon ein Konto", "existe déjà"),
    "account/email/email_confirmation": ("Please Confirm", "Bestätige deine", "Confirmez votre"),
    "account/email/email_confirmation_signup": ("Please Confirm", "Bestätige deine", "Confirmez votre"),
    "account/email/login_code": ("Confirm it's you", "Bestätige, dass du", "Confirmez que"),
    "account/email/password_reset_key": ("Password Reset", "Passwort zurücksetzen", "Réinitialiser"),
    "account/email/unknown_account": ("Unknown", "Kein Konto", "Aucun compte"),
    WELCOME: ("is ready", "ist bereit", "est prêt"),
}


def same_links(text):
    """The links without what is new in each mail."""
    return [re.sub(r"key/[^/]+/", "key/KEY/", link) for link in LINK.findall(text)]


def lines(text):
    """What a mail says, line by line, without tags and links; names and figures don't count."""
    text = LINK.sub("", re.sub(r"<[^>]+>", "\n", text))
    said = (line.strip() for line in text.splitlines())
    return {line for line in said if re.search(r"[a-z]{3}", line) and line not in NAMES}


@override_settings(TURNSTILE_SITE_KEY="")
class AccountMailTests(TestCase):
    def setUp(self):
        self.mails = {}
        original = AsyncEmailAccountAdapter.send_mail

        def send_mail(adapter, template_prefix, email, context):
            with mock.patch("core.tasks.send_email_async.delay") as delay:
                original(adapter, template_prefix, email, context)
            self.mails[template_prefix] = delay.call_args.kwargs

        patcher = mock.patch.object(AsyncEmailAccountAdapter, "send_mail", send_mail)
        patcher.start()
        self.addCleanup(patcher.stop)

    def person(self, profile, browser, verified=True):
        cache.clear()  # allauth's limits
        self.client = Client(HTTP_ACCEPT_LANGUAGE=browser)
        User.objects.filter(email=ADDRESS).delete()
        user = User.objects.create_user("skier", ADDRESS, PASSWORD)
        EmailAddress.objects.create(user=user, email=ADDRESS, verified=verified, primary=True)
        UserProfile.objects.update_or_create(user=user, defaults={"profile_confirmed": True, "language": profile})
        return user

    def post(self, name, data=None):
        response = self.client.post(reverse(name), data or {})
        self.assertIn(response.status_code, (200, 302))
        return response

    def send_all(self, profile, browser):
        """Every mail, for somebody whose profile and browser may differ. Returns them by their template."""
        self.mails.clear()
        self.person(profile, browser)
        self.post("account_signup", {"email": ADDRESS, "password1": NEW, "password2": NEW})
        self.post("account_reset_password", {"email": "nobody@example.com"})
        self.post("account_reset_password", {"email": ADDRESS})
        self.client.force_login(
            User.objects.get(email=ADDRESS), backend="allauth.account.auth_backends.AuthenticationBackend"
        )
        self.post("account_request_reauthentication_code", {"recipient": ADDRESS})

        # Somebody who has been signed in before gets the other of the two confirmation mails
        user = self.person(profile, browser, verified=False)
        User.objects.filter(pk=user.pk).update(last_login=timezone.now())
        self.post("account_login", {"login": ADDRESS, "password": PASSWORD})
        code = CODE.search(self.mails["account/email/email_confirmation"]["body"])[0]
        self.post(PAGE, {"code": code})

        User.objects.filter(email=ADDRESS).delete()
        self.client.cookies.clear()
        cache.clear()
        self.post("account_signup", {"email": ADDRESS, "password1": NEW, "password2": NEW})
        return dict(self.mails)

    def assertLanguage(self, prefix, mail, language):
        number = KNOWN.index(language)
        with self.subTest(prefix, language=language):
            self.assertIn(WORDS[prefix][number], mail["subject"])
            self.assertNotRegex(mail["subject"], r"[\r\n]")
            if mail["html_body"]:
                self.assertIn(f'<html lang="{language}">', mail["html_body"])
                self.assertIn(WORDS[prefix][number], mail["html_body"])

    def test_every_mail_in_every_language(self):
        with live_languages("de,fr"):
            sent = {language: self.send_all(language, language) for language in KNOWN}
        for language, mails in sent.items():
            self.assertEqual(set(mails), SENT_MAILS | {WELCOME})
            for prefix, mail in mails.items():
                self.assertLanguage(prefix, mail, language)
                english = sent["en"][prefix]
                self.assertEqual(bool(mail["html_body"]), prefix == WELCOME)
                for part in ("body", "html_body"):
                    text, original = mail[part] or "", english[part] or ""
                    with self.subTest(prefix, language=language, part=part):
                        self.assertEqual(same_links(text), same_links(original))
                        self.assertNotIn("lang=de", text)
                        if language != "en":
                            self.assertEqual(lines(text) & lines(original), set(), "left in English")
                if prefix == "account/email/login_code":
                    self.assertRegex(mail["body"], r"\n\n[A-Z0-9-]{6,}\n\n")

    def test_every_mail_of_allauth_is_sent_or_not(self):
        found = {
            str(path.relative_to(ALLAUTH / "templates")).removesuffix("_message.txt")
            for path in (ALLAUTH / "templates").glob("*account/email/*_message.txt")
            if path.name != "base_message.txt"
        }
        self.assertEqual(found, SENT_MAILS | set(NOT_SENT_MAILS))
        self.assertEqual(SENT_MAILS & set(NOT_SENT_MAILS), set())
        self.assertFalse(app_settings.EMAIL_NOTIFICATIONS)
        self.assertFalse(app_settings.PASSWORD_RESET_BY_CODE_ENABLED)
        self.assertTrue(app_settings.EMAIL_VERIFICATION_BY_CODE_ENABLED)

    def test_profile_german_browser_french(self):
        with live_languages("de,fr"):
            mails = self.send_all("de", "fr")
        # Who is new has no other language than the browser's; the code is asked for on a page in the profile's
        french = {
            "account/email/account_already_exists",
            "account/email/unknown_account",
            "account/email/email_confirmation_signup",
        }
        for prefix, mail in mails.items():
            self.assertLanguage(prefix, mail, "fr" if prefix in french else "de")

    def test_a_language_that_is_not_live(self):
        with live_languages(""):
            for prefix, mail in self.send_all("de", "fr").items():
                self.assertLanguage(prefix, mail, "en")

    def test_the_page_says_nothing_about_the_profile(self):
        """Asking for a new password: the mail is German, the page is as for an unknown address."""
        self.person("de", "fr")
        with live_languages("de,fr"):
            pages = []
            for address in (ADDRESS, "nobody@example.com"):
                answer = self.post("account_reset_password", {"email": address})
                pages.append((answer.status_code, answer["Location"], self.client.get(answer["Location"])))
        self.assertLanguage("account/email/password_reset_key", self.mails["account/email/password_reset_key"], "de")
        known, unknown = (
            (status, address, page["Content-Language"], re.sub(r"\w{64}", "TOKEN", page.content.decode()))
            for status, address, page in pages
        )
        self.assertEqual(known, unknown)
        self.assertEqual(known[2], "fr")

    def test_the_mail_without_a_user_asks_nothing_about_the_address(self):
        self.person("de", "fr")
        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        for prefix in WITHOUT_USER:
            with self.subTest(prefix), translation.override("fr"), self.assertNumQueries(0):
                AsyncEmailAccountAdapter().send_mail(prefix, ADDRESS, {"request": request, "code": "ABC"})
            self.assertLanguage(prefix, self.mails[prefix], "fr")

    def test_the_request_goes_on_in_its_own_language(self):
        user = self.person("de", "fr")
        with live_languages("de,fr"), translation.override("fr"):
            AsyncEmailAccountAdapter().send_mail(WELCOME, ADDRESS, {"user": user})
            self.assertLanguage(WELCOME, self.mails[WELCOME], "de")
            self.assertEqual(translation.get_language(), "fr")

            with mock.patch("core.account_adapter.render_to_string", side_effect=RuntimeError):
                with self.assertRaises(RuntimeError):
                    AsyncEmailAccountAdapter().send_mail(WELCOME, ADDRESS, {"user": user})
            self.assertEqual(translation.get_language(), "fr")
