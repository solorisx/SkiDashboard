"""The new client's page at /app/ (core/client_shell.py)."""

import tempfile
from pathlib import Path
from unittest import mock

from allauth.socialaccount.models import SocialApp
from django.conf import settings
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings
from whitenoise.middleware import WhiteNoiseMiddleware

from core import client_shell
from core.models import UserProfile

SOURCE = Path(settings.BASE_DIR) / "web" / "index.html"


@override_settings(NEW_CLIENT_ENABLED=True)
class ClientShellTests(TestCase):
    def setUp(self):
        # The source page has the same <html> tag as the build, so no build is needed here
        self.enterContext(mock.patch.object(client_shell, "INDEX", SOURCE))
        self.user = User.objects.create_user("lea", "lea@example.com", "pw")
        self.enterContext(override_settings(NEW_CLIENT_USER_IDS=frozenset({self.user.pk})))

    def test_flag_off_is_404_for_everyone(self):
        with override_settings(NEW_CLIENT_ENABLED=False):
            self.assertEqual(self.client.get("/app/").status_code, 404)
            self.client.force_login(self.user)
            self.assertEqual(self.client.get("/app/").status_code, 404)

    def test_unlisted_user_gets_404(self):
        self.client.force_login(User.objects.create_user("max", "max@example.com", "pw"))
        self.assertEqual(self.client.get("/app/").status_code, 404)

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
        self.assertContains(self.client.get("/app/"), client_shell.HTML_TAG)
        UserProfile.objects.create(user=self.user, dark_mode=True)
        self.assertContains(self.client.get("/app/"), '<html lang="en" class="dark">')

    def test_missing_build_is_503(self):
        self.client.force_login(self.user)
        with (
            mock.patch.object(client_shell, "INDEX", Path("/nonexistent")),
            self.assertLogs("core.client_shell", "ERROR"),
        ):
            self.assertEqual(self.client.get("/app/").status_code, 503)


class AssetTests(SimpleTestCase):
    def test_only_hashed_assets_are_cached_for_good(self):
        with tempfile.TemporaryDirectory() as root:
            for name in ("app/assets/index-abc.js", "app/index.html", "css/design-tokens.css"):
                file = Path(root) / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("x")
            with override_settings(STATIC_ROOT=root, DEBUG=False):
                files = WhiteNoiseMiddleware(lambda request: None).files
            for url, cache in (
                ("/static/app/assets/index-abc.js", "max-age=315360000, public, immutable"),
                ("/static/app/index.html", "max-age=60, public"),
                ("/static/css/design-tokens.css", "max-age=60, public"),
            ):
                with self.subTest(url):
                    headers = dict(files[url].get_response("HEAD", {}).headers)
                    self.assertEqual(headers["Cache-Control"], cache)
