import hashlib
import json
import re
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.core import mail
from django.core.management import call_command
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from PIL import Image, ImageChops, ImageDraw

from core import signals
from core.account_adapter import AsyncEmailAccountAdapter
from core.models import UserProfile
from core.tasks import send_premium_expiry_reminders
from core.tests_layout import old_page

ROOT = Path(settings.BASE_DIR)
BRAND = ROOT / "static" / "brand"
PWA = ROOT / "static" / "pwa"
THEME_COLOUR = "#0f172a"
TILE = (0xB5, 0xE0, 0xDE)
OFFLINE_PAGES = {"v3": "376d552ede2b9b16f77534bcdf59e508e61434a179099cbe89f3982a53cd1ef3"}
PNG_CHECKSUMS = {
    "apple-touch-icon.png": "d1dbe167e5ccaf2d98298fc2456b1f919f0e525f43f2097735f0c223d130c784",
    "icon-192.png": "0dbea0588c0087230fa17b89aa294dee4149845f916a1e6e2f974d3320223156",
    "icon-512.png": "6e92b9278d4a3501dcacc9dc7fdaa78baf907e2e63b6b7472b7f14c7bff463c3",
    "icon-maskable-512.png": "b0436e1eee619efa5c2951151f2225eeafca691350177bd21b5f61a94e7db631",
}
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

    def test_png_checksums(self):
        digests = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in PWA.glob("*.png")}
        self.assertEqual(digests, PNG_CHECKSUMS)

    def test_offline_page_and_cache_version_change_together(self):
        # The page is cached: a changed page reaches an installed app only under a new version.
        # Change both lines: CACHE_VERSION in sw.js and OFFLINE_PAGES here.
        worker = (ROOT / "core" / "templates" / "pwa" / "sw.js").read_text()
        version = re.search(r'CACHE_VERSION = "(\w+)"', worker).group(1)
        digest = hashlib.sha256((PWA / "offline.html").read_bytes()).hexdigest()
        self.assertEqual({version: digest}, OFFLINE_PAGES)

    def test_offline_button_has_the_apps_blue(self):
        tokens = (ROOT / "static" / "css" / "design-tokens.css").read_text()
        blue = re.search(r"--sl-btn-primary-bg:\s*(#\w+)", tokens).group(1)
        self.assertIn(f"button {{ background: {blue};", (PWA / "offline.html").read_text())


class NameSpellingTests(SimpleTestCase):
    def test_no_template_writes_the_old_spelling(self):
        templates = [path for path in ROOT.glob("*/templates/**/*") if path.is_file()]
        self.assertGreater(len(templates), 50)
        self.assertEqual([str(p.relative_to(ROOT)) for p in templates if "SlopeLog" in p.read_text()], [])

    def test_python_writes_it_only_to_find_the_old_block(self):
        skipped = {"tests", "venv", "node_modules", "staticfiles"}
        found = [
            (str(path.relative_to(ROOT)), line)
            for path in ROOT.rglob("*.py")
            if not path.name.startswith("test")
            and not any(part in skipped or part.startswith(".") for part in path.relative_to(ROOT).parts)
            for line in path.read_text().splitlines()
            if "SlopeLog" in line
        ]
        self.assertEqual(found, [("activities/activity_parser.py", 'OLD_BLOCK_END = "- tracked by SlopeLog.com 🎿"')])


class MailSpellingTests(TestCase):
    def test_test_mail(self):
        call_command("send_test_email", to="a@example.test", stdout=StringIO())
        [message] = mail.outbox
        self.assertEqual(message.subject, "Test Email from Slopelog")
        self.assertIn("your Slopelog Django application", message.body)
        self.assertIn("Slopelog Team", message.body)
        self.assertNotIn("SlopeLog", message.body)

    def test_new_user_mail(self):
        user = User.objects.create_user("new", "new@example.test", "pw-not-a-secret")
        UserProfile.objects.get_or_create(user=user)
        mail.outbox.clear()
        signals.notify_admin_new_user(None, user)
        [message] = mail.outbox
        self.assertEqual(message.subject, f"New Slopelog User: {user.id}")
        self.assertIn("A new user has joined Slopelog!", message.body)


class MarkOnPagesTests(TestCase):
    ICON = '<img class="rounded-3 me-3" src="/static/pwa/icon-192.png" alt="" width="48" height="48">'

    def part(self, html, tag):
        return re.search(rf"<{tag}\b.*?</{tag}>", html, re.S).group(0)

    def test_public_header(self):
        header = self.part(old_page(), "header")
        self.assertEqual(
            re.findall(r"<img[^>]*>", header),
            ['<img class="me-2" src="/static/brand/mark.svg" alt="" width="48" height="48">'],
        )
        self.assertIn(">Slopelog</div>", header)
        self.assertNotIn("bi-snow", header)

    def test_footer_signed_out_and_in(self):
        user = User.objects.create_user("footer", "footer@example.test", "pw-not-a-secret")
        for reader in (None, user):
            with self.subTest(signed_in=bool(reader)):
                footer = self.part(old_page(reader), "footer")
                self.assertIn(self.ICON, footer)
                self.assertNotIn("bi-snow", footer)

    def brand_link(self, html, css_class):
        return re.search(rf'<a [^>]*class="{css_class}">.*?</a>', html, re.S).group(0)

    def test_side_and_top_bar_signed_in(self):
        html = old_page(User.objects.create_user("bars", "bars@example.test", "pw-not-a-secret"))
        for css_class, classes, size in (
            ("sl-sidebar-brand", "rounded-3 flex-shrink-0", 36),
            ("mobile-topbar-brand", "rounded-1 me-1", 16),
        ):
            with self.subTest(css_class=css_class):
                link = self.brand_link(html, css_class)
                self.assertEqual(
                    re.findall(r"<img[^>]*>", link),
                    [f'<img class="{classes}" src="/static/pwa/icon-192.png" alt="" width="{size}" height="{size}">'],
                )
                self.assertNotIn("bi-snow", link)

    def test_summary_mail_has_the_name_and_no_image(self):
        html = render_to_string("emails/activity_summary.html", {"headline": "A day"})
        self.assertLess(html.index(">Slopelog</p>"), html.index(">A day</h1>"))
        self.assertNotIn("<img", html)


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
