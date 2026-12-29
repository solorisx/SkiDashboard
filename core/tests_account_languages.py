"""Every account page in every state, in each language: the same page, and nothing left in English."""

import re
from datetime import timedelta
from html.parser import HTMLParser
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp
from django.contrib.auth.models import User
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.db import OperationalError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.crypto import get_random_string

from activities.models import ActivitySource, StoredTrack, UploadedFile
from activities.tests.test_activity_completeness import WHEN, make_activity
from core.export import MAX_UPLOAD_BYTES
from core.middleware import TRANSLATED
from core.models import DataDownload, DataDownloadPart, UserProfile
from core.ratelimit import hit
from core.tests_account_deletion import confirmed
from core.tests_languages import live_languages
from core.tests_sign_up_code import PAGE, code_in
from core.tests_strava_signin import _response
from core.tests_translations import LANGUAGES, entries, forms

PASSWORD = get_random_string(20)  # made up for each run
NEW = get_random_string(20)
ADDRESS = "skier@example.com"
SECOND = "second@example.com"
A_DAY = [(1, 86400)]
SAID = ("alt", "aria-label", "placeholder", "title")
# The same in every language: names, what the test typed, figures. "Code" is a German and a French word too
NAMES = re.compile(r"Slopelog|Strava|Code|DELETE|\S+@\S+\.\w+|contact@slopelog\.com|skier|big\.gpx|[\d\W]*")

# What differs between two answers to the same page: the address as typed, and the tokens
TYPED = re.compile(r'(?<=value=")[^"]*|\w+@example\.com')


def said_of_both(response):
    """A page without what was typed, and without the part for another address, which only a new account has."""
    page = re.sub(r"<details.*?</details>", "", response.content.decode(), flags=re.S)
    return TYPED.sub("", " ".join(page.split()))


class Said(HTMLParser):
    """What a page says: texts and the attributes that are read out, without scripts. And its elements."""

    def __init__(self, html):
        super().__init__()
        self.texts, self.elements, self.script = [], [], False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, [(name, None if name in (*SAID, "value") else v) for name, v in attrs]))
        self.script = tag == "script"
        self.texts += [value for name, value in attrs if name in SAID and value]

    def handle_endtag(self, _tag):
        self.script = False

    def handle_data(self, data):
        if data.strip() and not self.script:
            self.texts.append(" ".join(data.split(" ")).strip())


@override_settings(TURNSTILE_SITE_KEY="", USER_ACTION_RATE_LIMITS={"data_export": A_DAY})
@mock.patch("core.tasks.prepare_data_download.delay")
@mock.patch("core.tasks.send_email_async.delay")
class EveryPageTests(TestCase):
    """Walks through all pages once per language, always with the same data, and compares them with the English ones."""

    def get(self, name, address=None, **kwargs):
        self.keep(name, self.client.get(address or reverse(name.split(":")[0]), **kwargs))

    def post(self, name, data=None, address=None):
        self.keep(name, self.client.post(address or reverse(name.split(":")[0]), data or {}))

    def keep(self, name, response, address=None):
        """Remember a page. A redirect is followed; the page it leads to is the one that counts."""
        while response.status_code == 302:
            response = self.client.get(response["Location"])
        self.assertNotIn(name, self.pages)
        self.assertIn(response.resolver_match.view_name, TRANSLATED, name)
        self.assertEqual(response["Content-Language"], self.language, name)
        self.reached.add(response.resolver_match.view_name)
        self.pages[name] = response

    def person(self, email=ADDRESS, password=PASSWORD, verified=True, sign_in=False, **extra):
        self.client = Client(HTTP_ACCEPT_LANGUAGE=self.language)
        cache.clear()
        User.objects.filter(email=email).delete()
        user = User.objects.create_user(email.split("@")[0], email, password, **extra)
        EmailAddress.objects.create(user=user, email=email, verified=verified, primary=True)
        UserProfile.objects.update_or_create(user=user, defaults={"profile_confirmed": True, "language": self.language})
        if sign_in:
            self.client.force_login(user, backend="allauth.account.auth_backends.AuthenticationBackend")
        return user

    def link(self, sent, part):
        body = sent.call_args.kwargs["body"]
        return urlsplit(next(word for word in body.split() if part in word)).path

    def walk(self, language, sent):
        self.language, self.pages, self.reached = language, {}, set()
        for part in (self.signing_in, self.signing_up, self.new_password, self.confirming, self.addresses):
            part(sent)
        for part in (self.strava, self.downloading, self.deleting):
            part()
        return self.pages

    def signing_in(self, _sent):
        self.person()
        self.get("account_login")
        self.post("account_login:empty")
        self.post("account_login:no address", {"login": "x", "password": "x"})
        self.post("account_login:wrong", {"login": ADDRESS, "password": "x"})
        self.post("account_login:unknown", {"login": "nobody@example.com", "password": "x"})
        for _ in range(12):
            self.client.post(reverse("account_login"), {"login": ADDRESS, "password": "x"})
        self.post("account_login:too many", {"login": ADDRESS, "password": "x"})
        self.person(is_active=False)
        self.post("account_login:inactive", {"login": ADDRESS, "password": PASSWORD})
        self.get("account_inactive")
        self.person(sign_in=True)
        self.get("account_logout")

    def signing_up(self, sent):
        self.person()
        url = reverse("account_signup")
        self.get("account_signup")
        for state, email, password, again in (
            ("empty", "", "", ""),
            ("short and different", "x", "a", "b"),
            ("figures, common", "new@example.com", "12345678", "12345678"),
            ("like the address", "invented-name@example.com", "invented-name", "invented-name"),
        ):
            self.post(f"account_signup:{state}", {"email": email, "password1": password, "password2": again})
        cache.clear()
        with override_settings(TURNSTILE_SITE_KEY="site", TURNSTILE_SECRET_KEY="secret"):
            data = {"email": "x" * 400 + "@example.com", "password1": "a\x00", "password2": "a"}
            self.post("account_signup:bot check, long", data)
        for state, email in (("taken", ADDRESS), ("new", "new@example.com")):
            self.client.cookies.clear()  # or the way leads on to the code of the one before
            self.post(f"account_signup:{state}", {"email": email, "password1": PASSWORD, "password2": PASSWORD})
        self.get("account_email_verification_sent")
        self.post("account_email_verification_sent:wrong", {"code": "x"})
        self.post("account_email_verification_sent:no address", {"action": "change", "email": "x"})
        cache.clear()  # allauth's pause between two codes to one address
        self.post("account_email_verification_sent:sent again", {"action": "resend"})
        self.post("account_email_verification_sent:elsewhere", {"action": "change", "email": SECOND})
        for _ in range(3):
            response = self.client.post(reverse(PAGE), {"code": "x"})
        self.keep("account_email_verification_sent:too many", response)
        self.client.cookies.clear()
        for _ in range(5):
            self.client.post(url, {})
        self.post("account_signup:too many")

    def new_password(self, sent):
        self.person()
        self.get("account_reset_password")
        self.post("account_reset_password:no address", {"email": "x"})
        self.post("account_reset_password:unknown", {"email": "nobody@example.com"})
        self.post("account_reset_password:known", {"email": ADDRESS})
        address = self.link(sent, "/password/reset/key/")
        self.get("account_reset_password_from_key", address)
        form = self.client.get(address)["Location"]
        self.post("account_reset_password_from_key:short", {"password1": "a", "password2": "b"}, form)
        self.post("account_reset_password_from_key:done", {"password1": NEW, "password2": NEW}, form)
        self.get("account_reset_password_from_key:used", address)

        self.person(sign_in=True)
        self.get("account_change_password")
        wrong = {"oldpassword": "x", "password1": "a", "password2": "b"}
        self.post("account_change_password:wrong", wrong)
        self.post("account_change_password:done", {"oldpassword": PASSWORD, "password1": NEW, "password2": NEW})
        self.person(password=None, sign_in=True)
        confirmed(self.client, 0)
        self.get("account_set_password")
        self.post("account_set_password:short", {"password1": "a", "password2": "b"})
        self.post("account_set_password:done", {"password1": NEW, "password2": NEW})

    def confirming(self, sent):
        self.person(sign_in=True)
        self.get("account_reauthenticate")
        self.get("account_reauthenticate:strava", reverse("account_reauthenticate") + "?next=/app/import")
        self.post("account_reauthenticate:wrong", {"password": "x"})
        self.get("account_request_reauthentication_code")
        strava = reverse("account_request_reauthentication_code") + "?next=/app/import"
        self.get("account_request_reauthentication_code:strava", strava)
        self.post("account_request_reauthentication_code:other", {"recipient": "nobody@example.com"})
        self.post("account_request_reauthentication_code:sent", {"recipient": ADDRESS})
        self.post("account_confirm_reauthentication_code:wrong", {"code": "x"})
        self.post("account_confirm_reauthentication_code:again", {"action": "resend"})
        for _ in range(10):
            response = self.client.post(reverse("account_confirm_reauthentication_code"), {"code": "x"})
            if response.status_code == 302:
                break
        self.keep("account_confirm_reauthentication_code:too many", response)
        for _ in range(12):
            response = self.client.post(reverse("account_reauthenticate"), {"password": "x"})
        self.keep("account_reauthenticate:too many", response)
        self.person(verified=False, password=None, sign_in=True)
        self.get("account_set_password:refused")

    def addresses(self, _sent):
        user = self.person(sign_in=True)
        confirmed(self.client, 0)
        self.get("account_email")
        self.post("account_email:no address", {"action_add": "", "email": "x"})
        self.post("account_email:own", {"action_add": "", "email": ADDRESS})
        self.post("account_email:added", {"action_add": "", "email": SECOND})
        EmailAddress.objects.create(user=user, email=SECOND, verified=False)  # as one from before
        self.post("account_email:not confirmed", {"action_primary": "", "email": SECOND})
        cache.clear()
        self.post("account_email:sent again", {"action_send": "", "email": SECOND})
        self.post("account_email:main", {"action_primary": "", "email": ADDRESS})
        self.post("account_email:main stays", {"action_remove": "", "email": ADDRESS})
        self.post("account_email:removed", {"action_remove": "", "email": SECOND})
        with mock.patch("allauth.account.app_settings.AppSettings.MAX_EMAIL_ADDRESSES", 1):
            self.post("account_email:enough", {"action_add": "", "email": SECOND})
        EmailAddress.objects.filter(user=user).delete()
        self.get("account_email:none")

        self.person(verified=False)
        self.client.post(reverse("account_login"), {"login": ADDRESS, "password": PASSWORD})
        other = User.objects.create_user("other")
        theirs = EmailAddress.objects.create(user=other, email=ADDRESS, verified=True)
        self.post("account_email_verification_sent:taken", {"code": code_in(_sent)})
        theirs.delete()

    def callback(self, *replies, **athlete):
        away = self.client.get(reverse("strava_login"))
        state = parse_qs(urlsplit(away["Location"]).query)["state"][0]
        with mock.patch("requests.Session.request", side_effect=replies):
            return self.client.get(reverse("strava_callback"), {"code": "x", "state": state})

    def strava(self):
        self.person()
        self.get("socialaccount_login_cancelled")
        self.get("socialaccount_login_error")
        self.get("strava_callback:cancelled", reverse("strava_callback") + "?error=access_denied")
        self.keep("strava_callback:refused", self.callback(_response(401, {})))
        with mock.patch("core.strava_adapter.get_dynamic_strava_scope", side_effect=lambda _request: ["read"]):
            token = _response(200, {"access_token": "a", "refresh_token": "r", "expires_in": 3600})
            athlete = _response(200, {"id": 7, "firstname": "In", "lastname": "Vented"})
            self.keep("socialaccount_signup", self.callback(token, athlete))
        self.post("socialaccount_signup:empty")
        self.post("socialaccount_signup:taken", {"email": ADDRESS})
        user = self.person(sign_in=True)
        self.get("socialaccount_login_cancelled:signed in")
        with override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset([user.pk])):
            self.get("socialaccount_login_error:signed in")

    def downloading(self):
        user = self.person(sign_in=True)
        confirmed(self.client, 0)
        now = timezone.now()

        def state(status, parts=(), ago=0, **values):
            DataDownload.objects.filter(user=user).delete()
            asked = now - timedelta(minutes=ago)
            download = DataDownload.objects.create(user=user, status=status, requested_on=asked, **values)
            for number, size in enumerate(parts, 1):
                DataDownloadPart.objects.create(download=download, number=number, data=b"x", size_bytes=size)

        self.get("data_export")
        state("waiting")
        self.get("data_export:waiting")
        state("waiting", ago=13)
        self.get("data_export:waiting long")
        state("failed")
        self.get("data_export:failed")
        state("too_large")
        self.get("data_export:too large")
        until = now.replace(month=12, day=27, year=now.year + 1)
        state("ready", parts=(1, 2, 3000, 5 << 20), expires_on=until)
        for name, size in (("a.gpx", 5), ("big.gpx", MAX_UPLOAD_BYTES + 1)):
            UploadedFile.objects.create(
                user=user, sha256=name, original_name=name, data=b"x", size_bytes=1, compressed_bytes=size
            )
        self.get("data_export:ready")
        source = ActivitySource.objects.create(
            activity=make_activity(user, WHEN, 1), user=user, provider="polar", external_id="invented", canonical=True
        )
        StoredTrack.objects.create(source=source, data=b"x")
        self.get("data_export:ready with tracks")
        with mock.patch("core.views.add_if_free", return_value=False):
            self.get("data_export_part:another", reverse("data_export_part", args=[1]))
        file = UploadedFile.objects.get(user=user, original_name="a.gpx").pk
        with mock.patch("core.views.PART_LIMITS", [(0, 3600)]):
            self.get("data_export_files:too many", reverse("data_export_files", args=[file, file]))
            self.get("data_export_polar:too many", reverse("data_export_polar", args=[source.pk, source.pk]))
        hit("data_export", user)
        self.post("data_export:too many")

    def deleting(self):
        user = self.person(sign_in=True)
        confirmed(self.client, 0)
        self.get("account_delete")
        for days in (1, 2):
            make_activity(user, WHEN + timedelta(days=days), days)
            self.get(f"account_delete:{days}")
        self.post("account_delete:wrong", {"confirm": "yes"})
        self.post("account_delete:empty")
        with (
            mock.patch("core.views.delete_account", side_effect=OperationalError),
            mock.patch("core.views.is_busy", return_value=True),
        ):
            self.post("account_delete:busy", {"confirm": "DELETE"})
        with (
            mock.patch("core.views.disconnect_strava", return_value=False),
            mock.patch("core.views.clean_up_deleted_user.delay"),
        ):
            self.post("account_delete:done", {"confirm": " delete "})
        self.assertFalse(User.objects.filter(pk=user.pk).exists())

    def walked(self, language, sent):
        SocialAccount.objects.all().delete()
        with transaction.atomic():
            pages = self.walk(language, sent)
            transaction.set_rollback(True)
        return pages

    @classmethod
    def setUpTestData(cls):
        SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")

    def test_every_page_in_every_state(self, sent, _delay):
        with live_languages("de,fr"):
            english = self.walked("en", sent)
            self.compare_known_and_unknown(english)
            # The two that only lead on, and the one that only sends a file but for its errors
            self.assertEqual(TRANSLATED - self.reached, {"account_confirm_login_code", "strava_login"})
            marked = {text for message in entries("de") for text in forms(message.id) if len(text) > 12}
            for language in LANGUAGES:
                pages = self.walked(language, sent)
                self.compare_known_and_unknown(pages)
                self.assertEqual(list(pages), list(english))
                for name, response in pages.items():
                    with self.subTest(language=language, page=name):
                        self.compare(language, response, english[name], marked)

    def compare(self, language, response, english, marked):
        self.assertEqual(response.status_code, english.status_code)
        html = response.content.decode()
        self.assertIn(f'<html lang="{language}"', html)
        said, said_in_english = Said(html), Said(english.content.decode())
        self.assertEqual([tag for tag, _ in said.elements], [tag for tag, _ in said_in_english.elements])
        same = {text for text in set(said.texts) & set(said_in_english.texts) if not NAMES.fullmatch(text)}
        self.assertEqual(same, set())
        text = "\n".join(said.texts)
        self.assertEqual([english_text for english_text in marked if english_text in text], [])
        if language == "de":
            self.assertNotRegex(text, r"ß|\bSie\b|\bIhr(e[mnrs]?)?\b|\bIhnen\b")
        # Nothing from another host
        for tag, attrs in Said(html).elements:
            for attribute, value in attrs:
                if attribute == "src" or (tag, attribute) == ("link", "href"):
                    if "cloudflare" not in value:
                        self.assertEqual(urlsplit(value).netloc, "")

    def compare_known_and_unknown(self, pages):
        """What a page says about an address with an account is what it says about one without."""
        for known, unknown in (
            ("account_login:wrong", "account_login:unknown"),
            ("account_signup:taken", "account_signup:new"),
            ("account_reset_password:known", "account_reset_password:unknown"),
        ):
            first, second = pages[known], pages[unknown]
            with self.subTest(language=self.language, page=known):
                self.assertEqual(first.status_code, second.status_code)
                self.assertEqual(said_of_both(first), said_of_both(second))

    def test_signing_in_leaves_no_message(self, _sent, _delay):
        for self.language in ("en", *LANGUAGES):
            with self.subTest(self.language), live_languages("de,fr"):
                self.person()
                response = self.client.post(reverse("account_login"), {"login": ADDRESS, "password": PASSWORD})
                self.assertEqual(response["Location"], "/")
                self.assertEqual([str(message) for message in get_messages(response.wsgi_request)], [])

    def test_a_message_is_in_the_language_of_the_page_it_ends_on(self, _sent, _delay):
        """The front page and the old app are English; the sign-in page follows the browser."""
        for self.language in ("en", *LANGUAGES):
            with self.subTest(self.language), live_languages("de,fr"):
                self.person(sign_in=True)
                response = self.client.post(reverse("account_logout"))
                self.assertEqual(response["Location"], "/")
                self.assertContains(self.client.get("/"), "You have signed out.")

                self.person(verified=False)
                self.client.post(reverse("account_login"), {"login": ADDRESS, "password": PASSWORD})
                page = self.client.post(reverse(PAGE), {"code": code_in(_sent)}, follow=True)
                # The code signs in, so the message is for a page of the old app
                self.assertContains(page, "You have confirmed skier@example.com.")
                self.assertIn("_auth_user_id", self.client.session)

    def test_an_address_that_was_taken_meanwhile(self, sent, _delay):
        self.language = "de"
        with live_languages("de"):
            self.person(verified=False)
            self.client.post(reverse("account_login"), {"login": ADDRESS, "password": PASSWORD})
            EmailAddress.objects.create(user=User.objects.create_user("other"), email=ADDRESS, verified=True)
            page = self.client.post(reverse(PAGE), {"code": code_in(sent)})
            with translation.override("de"):
                said = translation.gettext("A user is already registered with this email address.")
        self.assertContains(page, said)
        self.assertFalse(EmailAddress.objects.get(user__username="skier").verified)

    @mock.patch("core.views.clean_up_deleted_user.delay")
    @mock.patch("core.views.disconnect_strava", return_value=False)
    def test_the_last_message_is_in_the_language_of_the_browser(self, *_mocks):
        self.language = "de"
        for header, expected in (("en", "Account successfully deleted"), ("de", "Dein Konto wurde gelöscht")):
            with self.subTest(header), live_languages("de"):
                self.person(sign_in=True)
                confirmed(self.client, 0)
                page = self.client.post(
                    reverse("account_delete"), {"confirm": "DELETE"}, follow=True, headers={"accept-language": header}
                )
                self.assertContains(page, expected)
                self.assertEqual(page["Content-Language"], header)

    def test_while_no_language_is_live_all_is_english(self, _sent, _delay):
        self.language = "de"
        with live_languages(""):
            self.person(sign_in=True)
            confirmed(self.client, 0)
            for name in ("account_delete", "account_email", "data_export", "account_logout"):
                with self.subTest(name):
                    response = self.client.get(reverse(name))
                    self.assertEqual(response["Content-Language"], "en")
                    self.assertContains(response, '<html lang="en"')
        self.assertEqual(translation.get_language()[:2], "en")
