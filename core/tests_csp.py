"""The new client's Content-Security-Policy (core/csp.py)."""

import json
import os
import re
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings

from core import client_shell, csp, map_tiles

SOURCE = Path(settings.BASE_DIR) / "web" / "index.html"
ENFORCE = "Content-Security-Policy"
REPORT_ONLY = "Content-Security-Policy-Report-Only"
POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https://tiles.example.org; connect-src 'self' https://tiles.example.org; "
    "worker-src 'self' blob:; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


def tiles(url="https://tiles.example.org/{z}/{x}/{y}.png", subdomains="", apikey=""):
    return override_settings(MAP_TILE_URL=url, MAP_TILE_SUBDOMAINS=subdomains, MAP_TILE_API_KEY=apikey)


@override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({"all"}))
@tiles()
class HeaderTests(TestCase):
    def setUp(self):
        # The source page does for the build here (see tests_client_shell)
        self.enterContext(mock.patch.object(client_shell, "INDEX", SOURCE))
        self.enterContext(mock.patch.dict(os.environ, {"NEW_CLIENT_WORKER": ""}))
        self.client.force_login(User.objects.create_user("lea", password="pw-not-a-secret"))

    def headers(self, path, mode):
        with mock.patch.dict(os.environ, {"NEW_CLIENT_CSP": mode}):
            response = self.client.get(path)
        self.assertEqual(response.status_code, 200, path)
        return {name: response[name] for name in (ENFORCE, REPORT_ONLY) if name in response}

    def test_the_page_and_the_worker_by_the_variable(self):
        for path in ("/app/", "/app/days/3", "/app/sw.js"):
            for mode, expected in (
                ("", {REPORT_ONLY: POLICY}),
                ("enforced", {REPORT_ONLY: POLICY}),
                ("enforce", {ENFORCE: POLICY}),
                (" Enforce ", {ENFORCE: POLICY}),
                ("off", {}),
                ("OFF", {}),
            ):
                with self.subTest(path=path, mode=mode):
                    self.assertEqual(self.headers(path, mode), expected)
        with mock.patch.dict(os.environ):
            os.environ.pop("NEW_CLIENT_CSP", None)
            self.assertEqual(self.client.get("/app/")[REPORT_ONLY], POLICY)

    def test_the_worker_that_removes_itself_has_it_too(self):
        with mock.patch.dict(os.environ, {"NEW_CLIENT_WORKER": "off"}):
            self.assertEqual(self.headers("/app/sw.js", "enforce"), {ENFORCE: POLICY})

    def test_the_built_in_page_has_the_same_header_as_the_server_s(self):
        with mock.patch.dict(os.environ, {"NEW_CLIENT_CSP": "enforce"}):
            page = self.client.get("/app/")
            body = self.client.get("/app/sw.js").content.decode()
        built_in = json.loads(re.search(r"^const POLICY = (.*?); //", body, re.M).group(1))
        self.assertEqual(built_in, {ENFORCE: page[ENFORCE]})

    def test_no_other_page_has_it(self):
        with mock.patch.dict(os.environ, {"NEW_CLIENT_CSP": "enforce"}), override_settings(NEW_CLIENT_USER_IDS=[]):
            for path in ("/accounts/signup/", "/accounts/login/", "/home/", "/sw.js"):
                with self.subTest(path):
                    response = self.client.get(path, follow=True)
                    self.assertEqual(response.status_code, 200)
                    self.assertNotIn(ENFORCE, response)
                    self.assertNotIn(REPORT_ONLY, response)


class TileOriginTests(SimpleTestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(csp, "_warned", False))
        self.enterContext(mock.patch.object(map_tiles, "_warned", False))

    def test_follow_the_setting(self):
        for url, subdomains, apikey, expected in (
            ("https://maps.example.net/{z}/{x}/{y}.png", "", "", ["https://maps.example.net"]),
            ("http://127.0.0.1:8080/{z}/{x}/{y}.png", "", "", ["http://127.0.0.1:8080"]),
            (
                "https://{s}.example.net/{z}/{x}/{y}{r}.png",
                "xy",
                "",
                ["https://x.example.net", "https://y.example.net"],
            ),
            (
                "https://{s}.example.net/{z}/{x}/{y}.png",
                "",
                "",
                ["https://a.example.net", "https://b.example.net", "https://c.example.net"],
            ),
            ("https://maps.example.net/{s}/{z}.png", "ab", "", ["https://maps.example.net"]),
            ("https://maps.example.net/{z}.png?key={apikey}", "", "k3y", ["https://maps.example.net"]),
            # Without its key the map takes the default tiles, and the policy with it
            ("https://maps.example.net/{z}.png?key={apikey}", "", "", ["https://tile.openstreetmap.org"]),
        ):
            with self.subTest(url=url, subdomains=subdomains, apikey=apikey), tiles(url, subdomains, apikey):
                self.assertEqual(csp.tile_origins(), expected)

    def test_an_unusable_address_is_left_out_with_one_warning_without_it(self):
        for url in (
            "ftp://maps.example.net/{z}",
            "//maps.example.net/{z}",
            "/tiles/{z}",
            "https://name:secret@maps.example.net/{z}",
            "https://maps.example.net;script-src *//{z}",
            "https://*.example.net/{z}",
            "https://maps.example.net:x/{z}",
            "https://[::1]/{z}",
            "https://[/{z}",
        ):
            with self.subTest(url), tiles(url), mock.patch.object(csp, "_warned", False):
                with self.assertLogs("core.csp", "WARNING") as logs:
                    self.assertEqual(csp.tile_origins(), [])
                    csp.tile_origins()
                self.assertEqual(len(logs.output), 1)
                self.assertNotIn("example.net", logs.output[0])
                header = next(iter(csp.policy_header().values()))
                self.assertIn("connect-src 'self';", header)

    def test_one_bad_subdomain_keeps_the_others(self):
        with tiles("https://{s}.example.net/{z}", "a,b"), self.assertLogs("core.csp", "WARNING"):
            self.assertEqual(csp.tile_origins(), ["https://a.example.net", "https://b.example.net"])
