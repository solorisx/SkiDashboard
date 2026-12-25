import json
import os
import re
import tempfile
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings

from core import client_shell

URL = "/app/sw.js"
SHELL = '<!doctype html><html lang="en"><script type="module" src="/static/app/assets/index-a1.js"></script></html>'


def value(body, name):
    return json.loads(re.search(rf"^const {name} = (.*?);(?: //.*)?$", body, re.M).group(1))


@override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset())
class ClientWorkerTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.index = self.root / "app" / "index.html"
        (self.index.parent / "assets").mkdir(parents=True)
        (self.root / "brand").mkdir()
        self.index.write_text(SHELL)
        for name in ("index-a1.js", "index-a1.js.gz", "index-a1.js.br", "map-b2.css", "worker-c3.mjs"):
            (self.index.parent / "assets" / name).write_text("x")
        for name in ("mark.svg", "mark-dark.svg", "mark-dark.png", "tab.svg"):
            (self.root / "brand" / name).write_text("x")
        for patch in (
            mock.patch.object(client_shell, "INDEX", self.index),
            mock.patch.object(client_shell, "MARKS", self.root / "brand"),
            mock.patch.dict(os.environ, {"NEW_CLIENT_WORKER": ""}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def body(self):
        response = self.client.get(URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/javascript")
        self.assertEqual(response["Cache-Control"], "no-cache")
        return response.content.decode()

    def test_the_built_in_page_gets_the_policy_the_server_sends(self):
        for mode, name in (("", "Content-Security-Policy-Report-Only"), ("enforce", "Content-Security-Policy")):
            with self.subTest(mode=mode), mock.patch.dict(os.environ, {"NEW_CLIENT_CSP": mode}):
                response = self.client.get(URL)
                self.assertEqual(value(response.content.decode(), "POLICY"), {name: response[name]})
                self.assertIn("...POLICY,", response.content.decode())
        with mock.patch.dict(os.environ, {"NEW_CLIENT_CSP": "off"}):
            self.assertEqual(value(self.body(), "POLICY"), {})

    def test_holds_the_built_page_and_exactly_the_program_files(self):
        body = self.body()
        self.assertEqual(value(body, "SHELL"), SHELL)
        self.assertEqual(
            value(body, "ASSETS"),
            [
                "/static/app/assets/index-a1.js",
                "/static/app/assets/map-b2.css",
                "/static/app/assets/worker-c3.mjs",
                "/static/brand/mark-dark.svg",
                "/static/brand/mark.svg",
            ],
        )
        self.assertTrue(value(body, "CACHE").startswith("slopelog-app-"))

    def test_every_change_of_the_build_names_another_cache(self):
        names = [value(self.body(), "CACHE")]
        for change in (
            lambda: self.index.write_text(SHELL + "\n"),
            lambda: (self.index.parent / "assets" / "new-d4.js").write_text("x"),
            lambda: (self.root / "brand" / "mark.svg").write_text("y"),
        ):
            change()
            names.append(value(self.body(), "CACHE"))
        self.assertEqual(len(set(names)), 4)

    def test_same_for_everyone_and_reads_no_user(self):
        listed = User.objects.create_user("listed", password="pw-not-a-secret")
        unlisted = User.objects.create_user("unlisted", password="pw-not-a-secret")
        bodies = {self.body()}
        with override_settings(NEW_CLIENT_USER_IDS=frozenset([listed.pk])):
            for user in (listed, unlisted):
                client = Client()
                client.force_login(user)
                response = client.get(URL)
                self.assertNotIn("Cookie", response.get("Vary", ""))
                bodies.add(response.content.decode())
        self.assertEqual(len(bodies), 1)

    def test_only_get_and_head(self):
        self.assertEqual(self.client.post(URL).status_code, 405)
        self.assertEqual(self.client.head(URL).status_code, 200)

    def assert_off(self):
        body = self.body()
        self.assertIn("self.registration.unregister()", body)
        self.assertNotIn("fetch", body)
        self.assertNotIn("SHELL", body)

    def test_switched_off_by_its_own_variable(self):
        for spelling in ("off", "OFF", " off "):
            with self.subTest(spelling=spelling), mock.patch.dict(os.environ, {"NEW_CLIENT_WORKER": spelling}):
                self.assert_off()

    def test_switched_off_with_the_client(self):
        with override_settings(NEW_CLIENT_ENABLED=False):
            self.assert_off()

    def test_switched_off_needs_no_build(self):
        self.index.unlink()
        with override_settings(NEW_CLIENT_ENABLED=False):
            self.assert_off()

    def test_without_a_build_the_old_worker_stays(self):
        self.index.unlink()
        with self.assertLogs("core.client_shell", "ERROR"):
            self.assertEqual(self.client.get(URL).status_code, 503)

    def test_the_client_pages_keep_their_gate(self):
        unlisted = User.objects.create_user("unlisted", password="pw-not-a-secret")
        self.assertRedirects(
            self.client.get("/app/areas"), "/accounts/login/?next=/app/areas", fetch_redirect_response=False
        )
        self.client.force_login(unlisted)
        self.assertRedirects(
            self.client.get("/app/areas"), "/activities/ski-area-completeness/all/", fetch_redirect_response=False
        )


SHARE = "/app/share"


@override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset())
class ClientShareTests(TestCase):
    """The share address without a worker: it reads and stores nothing, and never answers 403."""

    def assert_goes(self, response, address):
        self.assertEqual((response.status_code, response["Location"]), (303, address))

    def post(self, client):
        file = SimpleUploadedFile("day.gpx", b"<gpx/>")
        return client.post(SHARE, {"files": file}, HTTP_ORIGIN="https://elsewhere.invalid")

    def test_says_that_the_file_did_not_arrive(self):
        user = User.objects.create_user("listed", password="pw-not-a-secret")
        client = Client(enforce_csrf_checks=True)
        self.assert_goes(self.post(client), "/app/import?shared=0")
        client.force_login(user)
        with override_settings(NEW_CLIENT_USER_IDS=frozenset([user.pk])):
            self.assert_goes(self.post(client), "/app/import?shared=0")

    def test_reads_nothing(self):
        with mock.patch("django.core.handlers.wsgi.WSGIRequest._load_post_and_files") as read:
            self.assert_goes(self.post(Client(enforce_csrf_checks=True)), "/app/import?shared=0")
        read.assert_not_called()

    def test_without_the_client_to_the_upload_page(self):
        with override_settings(NEW_CLIENT_ENABLED=False):
            self.assert_goes(self.post(Client(enforce_csrf_checks=True)), "/activities/upload/")
        self.client.force_login(User.objects.create_user("unlisted", password="pw-not-a-secret"))
        self.assert_goes(self.post(self.client), "/activities/upload/")

    def test_a_visit_goes_to_the_import_screen(self):
        self.assert_goes(self.client.get(SHARE), "/app/import")
