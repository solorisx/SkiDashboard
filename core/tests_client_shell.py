"""The new client's page at /app/ (core/client_shell.py)."""

import os
import re
import tempfile
from pathlib import Path
from unittest import mock

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialApp
from django.conf import settings
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils.crypto import get_random_string
from whitenoise.middleware import WhiteNoiseMiddleware

from core import client_shell, languages
from core.models import UserProfile
from core import version
from core.shell_texts import SHELL_TEXTS

SOURCE = Path(settings.BASE_DIR) / "web" / "index.html"


@override_settings(NEW_CLIENT_ENABLED=True)
class ClientShellTests(TestCase):
    def setUp(self):
        # The source page has the same <html> tag as the build, so no build is needed here
        self.enterContext(mock.patch.object(client_shell, "INDEX", SOURCE))
        self.user = User.objects.create_user("lea", "lea@example.com", "pw")
        self.enterContext(override_settings(NEW_CLIENT_USER_IDS=frozenset({self.user.pk})))
        self.release = Path(self.enterContext(tempfile.TemporaryDirectory())) / "release.txt"
        self.enterContext(mock.patch.object(version, "RELEASE_FILE", self.release))

    def test_flag_off_serves_nobody(self):
        with override_settings(NEW_CLIENT_ENABLED=False):
            self.assertEqual(self.client.get("/app/").status_code, 302)
            self.assertEqual(self.client.post("/app/").status_code, 404)
            self.client.force_login(self.user)
            self.assertRedirects(self.client.get("/app/"), "/home/", fetch_redirect_response=False)
            self.assertEqual(self.client.post("/app/").status_code, 404)

    def test_unlisted_user_is_led_to_the_old_page(self):
        self.client.force_login(User.objects.create_user("max", "max@example.com", "pw"))
        self.assertRedirects(self.client.get("/app/"), "/home/", fetch_redirect_response=False)
        self.assertEqual(self.client.post("/app/").status_code, 404)

    def test_anonymous_signs_in_and_returns(self):
        SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        response = self.client.get("/app/days/3?tab=map")
        self.assertRedirects(response, "/accounts/login/?next=/app/days/3%3Ftab%3Dmap", fetch_redirect_response=False)
        page = self.client.get(response["Location"])
        self.assertContains(page, '<input type="hidden" name="next" value="/app/days/3?tab=map">', html=True)
        self.assertContains(page, "/accounts/strava/login/?process=login&amp;next=%2Fapp%2Fdays%2F3%3Ftab%3Dmap")

    def test_every_path_gets_the_page_uncached(self):
        self.client.force_login(self.user)
        for path in ("/app/", "/app/days/3", "/app/unknown"):
            with self.subTest(path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["Cache-Control"], "private, no-cache")
        self.assertEqual(self.client.post("/app/").status_code, 405)

    def test_theme_is_set_before_the_first_paint(self):
        self.client.force_login(self.user)
        self.assertContains(self.client.get("/app/"), '<html lang="en">')
        UserProfile.objects.create(user=self.user, dark_mode=True)
        self.assertContains(self.client.get("/app/"), '<html lang="en" class="dark">')

    def test_the_page_links_its_manifest_and_has_the_theme_colour(self):
        self.client.force_login(self.user)
        light = self.client.get("/app/").content.decode()
        self.assertIn('<link rel="manifest" href="/app/manifest.webmanifest" />', light.split("</head>")[0])
        self.assertIn('<meta name="theme-color" content="#f8fafc" />', light)
        UserProfile.objects.create(user=self.user, dark_mode=True)
        self.assertContains(self.client.get("/app/"), '<meta name="theme-color" content="#0f172a" />')

    def test_the_page_names_the_first_8_characters_of_the_commit(self):
        self.client.force_login(self.user)
        with mock.patch.dict(os.environ, {"RAILWAY_GIT_COMMIT_SHA": "d0d24d30" + "a1" * 16}):
            head = self.client.get("/app/").content.decode().split("</head>")[0]
        self.assertIn('<meta name="app-commit" content="d0d24d30" />', head)

    def test_the_page_and_the_worker_name_the_release(self):
        self.client.force_login(self.user)
        self.release.write_text("1.3.2\n")
        tag = '<meta name="app-commit" content="1.3.2 (d0d24d30)" />'
        with mock.patch.dict(os.environ, {"RAILWAY_GIT_COMMIT_SHA": "d0d24d30" + "a1" * 16}):
            self.assertIn(tag, self.client.get("/app/").content.decode().split("</head>")[0])
            # In the worker it is a JSON string
            self.assertIn("1.3.2 (d0d24d30)", self.client.get("/app/sw.js").content.decode())

    def test_no_commit_tag_without_a_hexadecimal_commit(self):
        self.client.force_login(self.user)
        for commit in (None, "", "main", 'd0d24d30"><script>', "d0d24d30\n"):
            with self.subTest(commit), mock.patch.dict(os.environ):
                os.environ.pop("RAILWAY_GIT_COMMIT_SHA", None)
                if commit is not None:
                    os.environ["RAILWAY_GIT_COMMIT_SHA"] = commit
                self.assertNotContains(self.client.get("/app/"), "app-commit")

    def test_the_worker_carries_the_same_page(self):
        body = self.client.get("/app/sw.js").content.decode()
        self.assertIn("manifest.webmanifest", body)
        self.assertIn("theme-color", body)

    def test_the_theme_colours_are_the_page_colours_of_the_tokens(self):
        css = (Path(settings.BASE_DIR) / "static" / "css" / "design-tokens.css").read_text()
        light, dark = re.findall(r"--sl-bg-page:\s*(#[0-9a-f]{6})", css)[:2]
        self.assertEqual(client_shell.PAGE_COLOURS, {False: light, True: dark})

    def test_the_page_has_one_place_for_the_client_and_a_note_in_it_until_it_starts(self):
        # web/index.html: the note goes into the one empty root, which the client's first render replaces
        source = SOURCE.read_text(encoding="utf-8")
        self.assertEqual((source.count('id="root"'), source.count(client_shell.ROOT)), (1, 1))
        self.client.force_login(self.user)
        page = self.client.get("/app/").content.decode()
        self.assertIn(f'<div id="root">{client_shell.BOOT_NOTE["en"]}</div>', page)
        self.assertEqual(page.count("boot-note{to{visibility:visible}}"), 1)
        # Hidden, so also not read out, until the animation shows it after 8 s
        self.assertIn(".boot-note{visibility:hidden;animation:boot-note 0s 8s forwards;", page)
        self.assertIn(f'<a href="{reverse("old_app")}">Open the old app</a>', page)

    def test_the_worker_page_of_no_answer_leads_to_the_old_app_too(self):
        worker = (Path(settings.BASE_DIR) / "core/templates/pwa/app-sw.js").read_text(encoding="utf-8")
        note = worker[worker.index("const NOTE") : worker.index("const match")]
        self.assertIn(f'<a href="{reverse("old_app")}"', note)

    def test_the_sentences_are_there_in_every_language_and_fit_into_html_and_a_script(self):
        self.assertEqual(tuple(SHELL_TEXTS), languages.KNOWN)
        for language, texts in SHELL_TEXTS.items():
            with self.subTest(language):
                self.assertEqual(texts.keys(), SHELL_TEXTS["en"].keys())
                for text in texts.values():
                    self.assertNotRegex(text, r"[<&`\\]")
                    self.assertTrue(text)

    def test_missing_build_is_503(self):
        self.client.force_login(self.user)
        with (
            mock.patch.object(client_shell, "INDEX", Path("/nonexistent")),
            self.assertLogs("core.client_shell", "ERROR"),
        ):
            self.assertEqual(self.client.get("/app/").status_code, 503)


@override_settings(NEW_CLIENT_ENABLED=True)
class LanguageTests(TestCase):
    """Which build a person gets. The profile and who is offered what: core/tests_languages.py."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        source = SOURCE.read_text(encoding="utf-8")
        self.index = Path(folder.name) / "index.html"
        self.index.write_text(source, encoding="utf-8")
        self.german = self.index.with_name("de.html")
        self.german.write_text(source.replace('<html lang="en">', '<html lang="de">'), encoding="utf-8")
        self.enterContext(mock.patch.object(client_shell, "INDEX", self.index))
        self.enterContext(mock.patch.dict(os.environ, {"APP_LANGUAGES": "de"}))
        self.user = User.objects.create_user("lea", "lea@example.com", "pw")
        self.profile = UserProfile.objects.create(user=self.user, language="de")
        self.enterContext(override_settings(NEW_CLIENT_USER_IDS=frozenset({self.user.pk})))
        self.client.force_login(self.user)

    def page(self):
        response = self.client.get("/app/")
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def assert_english(self, page):
        self.assertIn('<html lang="en">', page)
        self.assertIn(SHELL_TEXTS["en"]["slow"], page)

    def test_the_build_of_the_profile_with_its_sentences(self):
        page = self.page()
        self.assertIn('<html lang="de">', page)
        self.assertIn(SHELL_TEXTS["de"]["slow"], page)
        self.assertNotIn(SHELL_TEXTS["en"]["old_app"], page)

    def test_the_answer_names_the_language_of_the_page(self):
        self.assertEqual(self.client.get("/app/", HTTP_ACCEPT_LANGUAGE="fr")["Content-Language"], "de")
        self.german.unlink()
        with self.assertLogs("core.client_shell", "ERROR"):
            self.assertEqual(self.client.get("/app/", HTTP_ACCEPT_LANGUAGE="de")["Content-Language"], "en")

    def test_dark_from_the_first_paint(self):
        self.profile.dark_mode = True
        self.profile.save()
        self.assertIn('<html lang="de" class="dark">', self.page())

    def test_not_live_is_english_but_for_staff(self):
        with mock.patch.dict(os.environ, {"APP_LANGUAGES": ""}):
            self.assert_english(self.page())
            self.user.is_staff = True
            self.user.save()
            self.assertIn('<html lang="de">', self.page())

    def test_without_that_build_english_and_an_error_in_the_log(self):
        self.german.unlink()
        with self.assertLogs("core.client_shell", "ERROR") as logs:
            self.assert_english(self.page())
        self.assertEqual([record.getMessage() for record in logs.records], ["The client has no build in de"])

    def test_without_any_build_503(self):
        self.german.unlink()
        self.index.unlink()
        with self.assertLogs("core.client_shell", "ERROR"):
            self.assertEqual(self.client.get("/app/").status_code, 503)

    def test_the_client_knows_the_same_languages(self):
        source = (Path(settings.BASE_DIR) / "web/src/messages/language.ts").read_text(encoding="utf-8")
        named = re.search(r"LANGUAGES = \[(.*?)\]", source).group(1)
        self.assertEqual(tuple(re.findall(r'"(\w+)"', named)), languages.KNOWN)


@override_settings(NEW_CLIENT_ENABLED=True)
class WaitingMessageTests(TestCase):
    WAITING = "Connect your Strava account first."

    def setUp(self):
        self.enterContext(mock.patch.object(client_shell, "INDEX", SOURCE))
        SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        password = get_random_string(20)
        self.user = User.objects.create_user("visitorqzx", "visitorqzx@example.com", password)
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True, primary=True)
        UserProfile.objects.update_or_create(user=self.user, defaults={"profile_confirmed": True})
        self.credentials = {"login": self.user.email, "password": password}
        self.enterContext(override_settings(NEW_CLIENT_USER_IDS=frozenset({self.user.pk})))

    def sign_in(self):
        response = self.client.post(reverse("account_login"), {**self.credentials, "next": "/app/"})
        self.assertRedirects(response, "/app/", fetch_redirect_response=False)

    def end_session(self):
        """The session runs out; the browser keeps its other cookies."""
        del self.client.cookies[settings.SESSION_COOKIE_NAME]

    def leave_a_message(self):
        # An old page's form; the message waits because the redirect is not followed
        self.client.force_login(self.user)
        self.client.post(reverse("sync_strava"))

    def assert_names_nobody(self):
        page = self.client.get(reverse("account_login"))
        self.assertNotContains(page, self.user.username)
        self.assertNotContains(page, 'role="status"')

    def test_sign_in_page_names_nobody_after_the_client(self):
        self.sign_in()
        self.assertEqual(self.client.get("/app/").status_code, 200)
        self.end_session()
        self.assert_names_nobody()

    def test_sign_in_page_names_nobody_without_the_client(self):
        self.sign_in()
        self.end_session()
        self.assert_names_nobody()

    def test_the_client_drops_other_waiting_messages(self):
        self.leave_a_message()
        self.client.get("/app/")
        # Nothing waits any more: the old page leads to the client
        self.assertRedirects(
            self.client.get(reverse("strava-connection")), "/app/settings/strava", fetch_redirect_response=False
        )

    def test_a_redirect_to_sign_in_drops_none(self):
        self.leave_a_message()
        self.end_session()
        self.assertEqual(self.client.get("/app/").status_code, 302)
        self.assertContains(self.client.get(reverse("account_login")), self.WAITING)

    def test_a_missing_build_drops_none(self):
        self.leave_a_message()
        with (
            mock.patch.object(client_shell, "INDEX", Path("/nonexistent")),
            self.assertLogs("core.client_shell", "ERROR"),
        ):
            self.client.get("/app/")
        self.assertContains(self.client.get(reverse("strava-connection")), self.WAITING)

    def test_old_pages_show_messages_once(self):
        self.leave_a_message()
        self.assertContains(self.client.get(reverse("strava-connection")), self.WAITING)
        self.assertRedirects(
            self.client.get(reverse("strava-connection")), "/app/settings/strava", fetch_redirect_response=False
        )

    def test_signing_out_still_says_so(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("account_logout"), follow=True)
        self.assertContains(response, "You have signed out.")


class AssetTests(SimpleTestCase):
    def test_only_hashed_assets_are_cached_for_good(self):
        with tempfile.TemporaryDirectory() as root:
            for name in (
                "app/assets/index-abc.js",
                "app/assets/de/index-abc.js",
                "app/index.html",
                "css/design-tokens.css",
            ):
                file = Path(root) / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("x")
            with override_settings(STATIC_ROOT=root, DEBUG=False):
                files = WhiteNoiseMiddleware(lambda request: None).files
            for url, cache in (
                ("/static/app/assets/index-abc.js", "max-age=315360000, public, immutable"),
                ("/static/app/assets/de/index-abc.js", "max-age=315360000, public, immutable"),
                ("/static/app/index.html", "max-age=60, public"),
                ("/static/css/design-tokens.css", "max-age=60, public"),
            ):
                with self.subTest(url):
                    headers = dict(files[url].get_response("HEAD", {}).headers)
                    self.assertEqual(headers["Cache-Control"], cache)
