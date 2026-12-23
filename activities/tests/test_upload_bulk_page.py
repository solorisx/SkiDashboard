"""The "Import many days" card of the upload page."""

import re
from html.parser import HTMLParser

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from core.models import UserProfile

URL = reverse("activity_upload")
SCRIPT = "js/pages/bulk-upload.js"


class _Ids(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.elements[attrs["id"]] = {"tag": tag, **attrs}


class BulkUploadPageTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.create(user=user, profile_confirmed=True)
        self.client.force_login(user)

    def get(self):
        response = self.client.get(URL)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    @override_settings(BULK_IMPORT_ENABLED=False)
    def test_nothing_of_the_import_while_off(self):
        html = self.get()
        self.assertNotIn('id="bulk-', html)
        self.assertNotIn("Import many days", html)
        self.assertNotIn(SCRIPT, html)
        self.assertIn("Upload activity", html)

    @override_settings(BULK_IMPORT_ENABLED=True)
    def test_card_and_script_while_on(self):
        html = self.get()
        self.assertIn("Import many days", html)
        self.assertRegex(html, rf'<script type="module" src="[^"]*{re.escape(SCRIPT)}"></script>')
        page = _Ids()
        page.feed(html)
        card = page.elements["bulk-import"]
        self.assertIn("hidden", card)  # the script shows it, so without JavaScript there is no dead card
        self.assertEqual(card["data-known-url"], reverse("upload_known"))
        self.assertEqual(card["data-file-url"], reverse("upload_file"))
        self.assertEqual(card["data-status-url"], reverse("upload_status"))
        self.assertEqual(card["data-cancel-url"], reverse("upload_cancel"))
        self.assertEqual(card["data-remove-url"], reverse("upload_remove", args=[0]))
        self.assertEqual(card["data-activity-url"], reverse("activity_detail", args=[0]))
        self.assertEqual(page.elements["bulk-files"]["accept"], ".zip,.gpx,.fit,.gz")
        self.assertIn("multiple", page.elements["bulk-files"])
        self.assertIn("webkitdirectory", page.elements["bulk-folder"])
        self.assertEqual(page.elements["bulk-live"]["role"], "status")

    @override_settings(BULK_IMPORT_ENABLED=True)
    def test_every_element_of_the_script_is_on_the_page(self):
        script = (settings.BASE_DIR / "static" / SCRIPT).read_text()
        page = _Ids()
        page.feed(self.get())
        used = set(re.findall(r"(?:byId|show|text)\('([a-z-]+)'", script))
        self.assertIn("start", used)
        self.assertEqual({f"bulk-{name}" for name in used} - page.elements.keys(), set())

    def test_script_never_inserts_html(self):
        script = (settings.BASE_DIR / "static" / SCRIPT).read_text()
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
            self.assertNotIn(sink, script)
