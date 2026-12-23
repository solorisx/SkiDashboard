import hashlib
import json
import re
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from PIL import Image, ImageChops, ImageDraw

from core.account_adapter import AsyncEmailAccountAdapter
from core.models import UserProfile
from core.tasks import send_premium_expiry_reminders

ROOT = Path(settings.BASE_DIR)
BRAND = ROOT / "static" / "brand"
PWA = ROOT / "static" / "pwa"
THEME_COLOUR = "#0f172a"
TILE = (0xB5, 0xE0, 0xDE)
TAB_ICONS = [
    'rel="icon" href="/static/brand/tab-48.png" sizes="48x48"',
    'rel="icon" href="/static/brand/tab.svg" type="image/svg+xml" sizes="any"',
    'rel="apple-touch-icon" href="/static/pwa/apple-touch-icon.png"',
]


class MarkFileTests(SimpleTestCase):
    def test_svg_checksums(self):
        for name, digest in (
            ("mark.svg", "1012803583c46f5e310e28381c9c83c1be7efb56583c3dce5fea25d2191989c1"),
            ("tab.svg", "98b7658643bc7ded4abccc56808ccfea1ef44615660f645d9e3b0b48362e0db7"),
        ):
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256((BRAND / name).read_bytes()).hexdigest(), digest)

    def test_dark_mark_differs_in_one_colour_only(self):
        light = (BRAND / "mark.svg").read_text()
        self.assertEqual(light.count("#0F172A"), 1)
        self.assertEqual((BRAND / "mark-dark.svg").read_text(), light.replace("#0F172A", "#14808A"))

    def test_png_sizes_and_opaque_home_screen_icons(self):
        for name, size in (
            ("icon-192.png", 192),
            ("icon-512.png", 512),
            ("icon-maskable-512.png", 512),
            ("apple-touch-icon.png", 180),
        ):
            with self.subTest(name=name), Image.open(PWA / name) as image:
                self.assertEqual(image.size, (size, size))
                self.assertEqual(image.convert("RGBA").getchannel("A").getextrema(), (255, 255))
        with Image.open(BRAND / "tab-48.png") as image:
            self.assertEqual(image.size, (48, 48))
        with Image.open(BRAND / "mark-dark.png") as image:
            self.assertEqual(image.getpixel((0, 0))[3], 0)
            self.assertEqual(image.getbbox(), (0, 0, *image.size))  # cut to its content

    def test_maskable_icon_stays_inside_the_safe_circle(self):
        with Image.open(PWA / "icon-maskable-512.png") as image:
            icon = image.convert("RGB")
        difference = ImageChops.difference(icon, Image.new("RGB", icon.size, TILE))
        centre, radius = icon.width / 2, icon.width * 0.4
        ImageDraw.Draw(difference).ellipse((centre - radius, centre - radius, centre + radius, centre + radius), fill=0)
        self.assertIsNone(difference.getbbox())


class MarkUsageTests(TestCase):
    def assert_static_files_exist(self, urls):
        self.assertTrue(urls)
        for url in urls:
            with self.subTest(url=url):
                self.assertTrue((ROOT / url.lstrip("/")).is_file())

    def test_client_shell_links_the_icons(self):
        html = (ROOT / "web" / "index.html").read_text()
        for link in TAB_ICONS:
            self.assertIn(link, html)
        self.assertIn('name="apple-mobile-web-app-title" content="Slopelog"', html)
        self.assert_static_files_exist(re.findall(r'"(/static/[^"]+)"', html))

    def test_django_pages_link_the_icons(self):
        html = self.client.get("/").content.decode()
        for link in TAB_ICONS:
            self.assertIn(link, html)
        self.assertIn(f'name="theme-color" content="{THEME_COLOUR}"', html)
        self.assertIn('name="apple-mobile-web-app-title" content="Slopelog"', html)

    def test_manifest_and_offline_page(self):
        manifest = json.loads(self.client.get("/manifest.webmanifest").content)
        self.assertEqual((manifest["name"], manifest["short_name"]), ("Slopelog", "Slopelog"))
        self.assertEqual(manifest["theme_color"], THEME_COLOUR)
        self.assert_static_files_exist([icon["src"] for icon in manifest["icons"]])
        offline = (PWA / "offline.html").read_text()
        self.assertIn(f'name="theme-color" content="{THEME_COLOUR}"', offline)
        self.assertIn("<title>Offline – Slopelog</title>", offline)
        self.assertNotIn("SlopeLog", offline)

    def test_mail_site_name(self):
        with (
            mock.patch("core.account_adapter.render_to_string", return_value="x") as render,
            mock.patch("core.tasks.send_email_async.delay"),
        ):
            AsyncEmailAccountAdapter().send_mail("account/email/any", "a@example.test", {})
        self.assertEqual(render.call_args.args[1]["current_site"].name, "Slopelog")

    @override_settings(PREMIUM_ENABLED=True)
    def test_both_reminders_use_the_name(self):
        user = User.objects.create_user("expiring", "expiring@example.test", "pw-not-a-secret")
        UserProfile.objects.update_or_create(
            user=user, defaults={"is_premium": True, "premium_expires_at": timezone.now() + timedelta(days=5)}
        )
        with mock.patch("core.tasks.send_email_async.delay") as delay:
            send_premium_expiry_reminders()
        self.assertEqual(delay.call_count, 2)
        for call in delay.call_args_list:
            subject, body = call.args[0], call.args[1]
            self.assertIn("Slopelog", subject)
            self.assertIn("The Slopelog Team", body)
            self.assertNotIn("SlopeLog", subject + body)
