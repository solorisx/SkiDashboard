import json
import re
from pathlib import Path

from allauth.socialaccount.models import SocialApp
from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core.models import UserProfile

PWA_DIR = Path(settings.BASE_DIR) / "static" / "pwa"
MANIFEST_TEMPLATE = Path(settings.BASE_DIR) / "core" / "templates" / "pwa" / "manifest.webmanifest"
ICON_FILES_ORDERED = ["icon-192.png", "icon-512.png", "icon-maskable-512.png", "apple-touch-icon.png"]
ICON_FILES = ICON_FILES_ORDERED


def make_user(email, confirmed):
    user = User.objects.create_user(username=email, email=email, password="pw-not-a-secret")
    profile, _ = UserProfile.objects.get_or_create(user=user)
    profile.profile_confirmed = confirmed
    profile.save()
    return user


class ServiceWorkerViewTests(TestCase):
    def fetch_all_states(self):
        confirmed = make_user("confirmed@example.test", True)
        unconfirmed = make_user("unconfirmed@example.test", False)
        responses = {"anonymous": self.client.get("/sw.js")}
        for label, user in (("confirmed", confirmed), ("unconfirmed", unconfirmed)):
            client = Client()
            client.force_login(user)
            responses[label] = client.get("/sw.js")
        return responses

    def test_status_and_headers_for_all_user_states(self):
        for label, response in self.fetch_all_states().items():
            with self.subTest(user=label):
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["Content-Type"].split(";")[0], "application/javascript")
                self.assertEqual(response["Cache-Control"], "no-cache")

    def test_body_identical_for_all_user_states(self):
        bodies = {label: r.content for label, r in self.fetch_all_states().items()}
        self.assertEqual(len(set(bodies.values())), 1, bodies.keys())

    def test_url_name_resolves_to_root(self):
        self.assertEqual(reverse("service_worker"), "/sw.js")

    def test_precache_list_is_exactly_offline_page_and_icons(self):
        body = self.client.get("/sw.js").content.decode()
        block = re.search(r"PRECACHE_URLS = \[(.*?)\];", body, re.S).group(1)
        urls = re.findall(r'"([^"]+)"|\b(OFFLINE_URL)\b', block)
        urls = [quoted or "/static/pwa/offline.html" for quoted, _ in urls]
        self.assertEqual(urls, ["/static/pwa/offline.html"] + [f"/static/pwa/{i}" for i in ICON_FILES_ORDERED])

    def test_leaves_the_client_and_its_caches_alone(self):
        body = self.client.get("/sw.js").content.decode()
        self.assertIn('path.startsWith("/app/")', body)
        self.assertIn('keys.filter((key) => key.startsWith("slopelog-shell-") && key !== CACHE_NAME)', body)

    def test_worker_policy(self):
        body = self.client.get("/sw.js").content.decode()
        self.assertIn("CACHE_VERSION", body)
        self.assertIn("caches.delete", body)  # old caches removed in activate
        self.assertIn("/static/pwa/offline.html", body)
        for icon in ICON_FILES:
            self.assertIn(f"/static/pwa/{icon}", body)
        # only navigations are answered; non-GET and other paths are left to the browser
        self.assertIn('request.method !== "GET"', body)
        self.assertEqual(body.count("respondWith("), 1)
        for prefix in ("/app/", "/api/", "/admin/", "/accounts/", "/static/"):
            self.assertIn(prefix, body)
        # nothing is ever written to the cache at runtime
        self.assertNotIn("cache.put", body)


class ForEveryoneTests(TestCase):
    """Once the client is for all, the site's own worker and manifest make way for the client's."""

    CASES = (
        # NEW_CLIENT_ENABLED, NEW_CLIENT_USER_IDS, for everyone
        (True, frozenset({"all"}), True),
        (True, frozenset({"all", 5}), True),
        (True, frozenset({5}), False),
        (True, frozenset(), False),
        (False, frozenset({"all"}), False),
    )

    def states(self):
        self.enterContext(override_settings())  # a failing case would else leave its settings on
        for enabled, ids, everyone in self.CASES:
            with (
                self.subTest(enabled=enabled, ids=ids),
                override_settings(NEW_CLIENT_ENABLED=enabled, NEW_CLIENT_USER_IDS=ids),
            ):
                yield everyone

    def test_the_root_worker_removes_itself_and_comes_back(self):
        signed_in = Client()
        signed_in.force_login(make_user("a@example.test", True))
        for everyone in self.states():
            responses = [self.client.get("/sw.js"), signed_in.get("/sw.js")]
            self.assertEqual(responses[0].content, responses[1].content)
            for response in responses:
                self.assertEqual((response.status_code, response["Cache-Control"]), (200, "no-cache"))
                body = response.content.decode()
                self.assertEqual("registration.unregister()" in body, everyone)
                self.assertEqual("PRECACHE_URLS" in body, not everyone)

    def test_both_layouts_link_the_manifest_of_the_client(self):
        SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        signed_in = Client()
        signed_in.force_login(make_user("a@example.test", True))
        for everyone in self.states():
            expected = reverse("client_manifest" if everyone else "web_manifest")
            pages = [
                self.client.get(reverse("account_login")),  # base/account.html
                self.client.get(reverse("privacy_policy")),  # base/head.html
                signed_in.get(reverse("account_email")),
                signed_in.get(reverse("coverage")),
            ]
            for page in pages:
                self.assertEqual(re.findall(r'<link rel="manifest" href="([^"]+)"', page.content.decode()), [expected])
            # Apps installed from it go on working
            self.assertEqual(self.client.get(reverse("web_manifest")).json()["start_url"], "/home/")


class ManifestTests(TestCase):
    def test_manifest_is_valid_and_complete(self):
        manifest = json.loads(MANIFEST_TEMPLATE.read_text())
        for key in ("name", "short_name", "start_url", "scope", "display", "theme_color", "background_color", "icons"):
            self.assertIn(key, manifest)
        self.assertEqual(manifest["start_url"], "/home/")
        self.assertEqual(manifest["scope"], "/")
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["theme_color"], "#0f172a")
        sizes = {(i["sizes"], i["purpose"]) for i in manifest["icons"]}
        self.assertIn(("192x192", "any"), sizes)
        self.assertIn(("512x512", "any"), sizes)
        self.assertIn(("512x512", "maskable"), sizes)

    def test_icon_files_exist(self):
        manifest = json.loads(MANIFEST_TEMPLATE.read_text())
        for icon in manifest["icons"]:
            self.assertTrue((PWA_DIR / Path(icon["src"]).name).is_file(), icon["src"])
        for name in ICON_FILES:
            self.assertTrue((PWA_DIR / name).is_file(), name)

    def test_offline_page_is_self_contained(self):
        html = (PWA_DIR / "offline.html").read_text()
        self.assertNotIn("http://", html)
        self.assertNotIn("https://", html)
        self.assertIn("<style>", html)


class ManifestViewTests(TestCase):
    def test_served_with_exact_content_type(self):
        response = self.client.get("/manifest.webmanifest")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/manifest+json")
        self.assertIn("max-age", response["Cache-Control"])
        manifest = json.loads(response.content)
        for key in ("name", "start_url", "display", "icons"):
            self.assertIn(key, manifest)

    def test_available_to_unconfirmed_user_without_redirect(self):
        self.client.force_login(make_user("unconfirmed2@example.test", False))
        self.assertEqual(self.client.get("/manifest.webmanifest").status_code, 200)


class UnconfirmedProfileRoutingTests(TestCase):
    def test_unconfirmed_user_is_never_redirected_to_settings(self):
        self.client.force_login(make_user("unconfirmed3@example.test", False))
        for path, status in (("/home/", 200), ("/sw.js.evil", 404), ("/manifest.webmanifest.x", 404)):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, status)


class HeadMarkupTests(TestCase):
    def assert_pwa_markup(self, html):
        self.assertIn('rel="manifest" href="/manifest.webmanifest"', html)
        self.assertIn('rel="apple-touch-icon" href="/static/pwa/apple-touch-icon.png"', html)
        self.assertIn('name="theme-color" content="#0f172a"', html)
        self.assertIn('name="apple-mobile-web-app-capable"', html)
        self.assertIn("'serviceWorker' in navigator", html)
        self.assertIn("register(\"/sw.js\", { scope: '/' })", html)

    def test_landing_page(self):
        self.assert_pwa_markup(self.client.get("/").content.decode())

    def test_home_page(self):
        user = make_user("home@example.test", True)
        self.client.force_login(user)
        response = self.client.get("/home/")
        self.assertEqual(response.status_code, 200)
        self.assert_pwa_markup(response.content.decode())


class ClientManifestTests(TestCase):
    """The new client's own manifest, so that it installs as an app beside the current one."""

    def fetch(self):
        response = self.client.get("/app/manifest.webmanifest")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/manifest+json")
        self.assertEqual(response["Cache-Control"], "public, max-age=3600")
        return json.loads(response.content)

    def test_public_and_there_with_the_client_off(self):
        with override_settings(NEW_CLIENT_ENABLED=False):
            off = self.fetch()
        self.client.force_login(make_user("m@example.test", True))
        with override_settings(NEW_CLIENT_ENABLED=True):
            self.assertEqual(self.fetch(), off)

    def test_an_app_of_its_own_with_the_look_of_the_current_one(self):
        new, old = self.fetch(), json.loads(self.client.get("/manifest.webmanifest").content)
        self.assertEqual((new["id"], new["start_url"], new["scope"]), ("/app/", "/app/", "/"))
        # The current app has no id, so the browser takes its start address
        self.assertNotEqual(new["id"], old.get("id", old["start_url"]))
        for key in ("name", "short_name", "display", "theme_color", "icons"):
            self.assertEqual(new[key], old[key])
        css = (Path(settings.BASE_DIR) / "static" / "css" / "design-tokens.css").read_text()
        self.assertEqual(new["background_color"], re.search(r"--sl-bg-page:\s*(#[0-9a-f]{6})", css).group(1))

    def test_other_apps_can_share_gpx_and_fit_files_with_it(self):
        target = self.fetch()["share_target"]
        self.assertEqual(
            (target["action"], target["method"], target["enctype"]), ("/app/share", "POST", "multipart/form-data")
        )
        files = target["params"]["files"]
        self.assertEqual([entry["name"] for entry in files], ["files"])
        for kind in (".gpx", ".fit", "application/gpx+xml", "application/vnd.ant.fit", "application/octet-stream"):
            self.assertIn(kind, files[0]["accept"])
