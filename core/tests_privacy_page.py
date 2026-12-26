import re
from html.parser import HTMLParser
from urllib.parse import urlparse

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.html import strip_tags

from core.models import UserProfile

# The name the article uses for each host the page loads files from. A new host fails until it is added to both.
HOST_NAMES = {
    "fonts.googleapis.com": "Google Fonts",
    "fonts.gstatic.com": "Google Fonts",
    "cdn.jsdelivr.net": "jsDelivr",
    "cdnjs.cloudflare.com": "cdnjs",
    "unpkg.com": "unpkg",
    "code.jquery.com": "jQuery",
    "kit.fontawesome.com": "Font Awesome",
}
OSM_POLICY = "https://wiki.osmfoundation.org/wiki/Privacy_Policy"
DEFAULT_TILES = {"MAP_TILE_URL": "https://tile.openstreetmap.org/{z}/{x}/{y}.png", "MAP_TILE_API_KEY": ""}
TURNSTILE = {"TURNSTILE_SITE_KEY": "site-key", "TURNSTILE_SECRET_KEY": "secret-key"}
NO_TURNSTILE = {"TURNSTILE_SITE_KEY": "", "TURNSTILE_SECRET_KEY": ""}


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hosts = set()
        self.headings = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "link"):
            attrs = dict(attrs)
            host = urlparse(attrs.get("src") or attrs.get("href") or "").hostname
            if host:
                self.hosts.add(host)
        elif re.fullmatch(r"h[1-6]", tag):
            self.headings.append(int(tag[1]))


@override_settings(
    PREMIUM_ENABLED=False, BULK_IMPORT_ENABLED=False, ERROR_REPORT_EMAIL="", **DEFAULT_TILES, **NO_TURNSTILE
)
class PrivacyPageTests(TestCase):
    def get(self):
        response = self.client.get(reverse("privacy_policy"))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def article(self, html=None):
        return re.search(r'<article id="privacy-text".*?</article>', html or self.get(), re.S).group(0)

    def text(self):
        return " ".join(strip_tags(self.article()).split())

    def parse(self, html):
        page = _Page()
        page.feed(html)
        return page

    def test_every_external_host_is_named(self):
        html = self.get()
        hosts = self.parse(html).hosts
        self.assertIn("unpkg.com", hosts)
        self.assertEqual(hosts - HOST_NAMES.keys(), set())
        text = self.text()
        for host in hosts:
            with self.subTest(host):
                self.assertIn(HOST_NAMES[host], text)

    def test_date_is_fixed(self):
        self.assertIn("Last changed: 26 December 2026", self.text())

    def test_what_the_download_leaves_out(self):
        self.assertIn(
            "You can download your data, with your original uploads (without some recording details, uploads above "
            "10 MB on request), correct it, disconnect Strava and delete your account.",
            self.text(),
        )

    def test_how_long_a_prepared_download_is_kept(self):
        self.assertIn(
            "A prepared download is kept for 24 hours and then deleted. Until then it holds what you had when you "
            "prepared it, even if you delete a day. Backups made in that time can contain it.",
            self.text(),
        )

    def test_what_happens_to_an_activity_deleted_or_made_private_on_strava(self):
        self.assertIn(
            "If you delete an imported activity on Strava or make it private there, it is deleted here too. "
            "With private activities on, and until you connect again after switching them off, those made private stay. "
            "Days imported from your own file stay.",
            self.text(),
        )
        self.assertNotIn("stay until you delete them", self.text())

    def test_private_activities_come_only_if_switched_on(self):
        self.assertIn(
            "Activities only you can see are requested only if you switch that on. Tracks then include the start and end "
            "you hide on Strava, even after switching it off, until you connect again. Tracks already here keep them.",
            self.text(),
        )
        self.assertNotIn("does not request access", self.text())

    def test_bulk_import_sentence_follows_the_setting(self):
        sentence = (
            "From a Strava export, only files counted as ski or snowboard days are sent, with their name, type and "
            "Strava number. This includes private activities. "
            "Without the export's activity list, all chosen GPX and FIT files are sent."
        )
        self.assertNotIn("From a Strava export", self.text())
        with override_settings(BULK_IMPORT_ENABLED=True):
            text = self.text()
        self.assertIn(f"only the file's details and the error are kept. {sentence}", text)
        self.assertIn("Last changed: 26 December 2026", text)

    def test_error_report_sentence_and_date_follow_the_setting(self):
        sentence = "It also sends the operator error reports: type, code location, page or job."
        self.assertNotIn(sentence, self.text())
        with override_settings(ERROR_REPORT_EMAIL="owner@example.com"):
            text = self.text()
        self.assertIn(f"the feedback you send. {sentence}", text)
        self.assertIn("Last changed: 26 December 2026", text)

    def test_feedback_is_stated(self):
        text = self.text()
        self.assertIn("receives your address, the messages sent to you and the feedback you send.", text)
        self.assertIn("Server logs, any backups, feedback you sent and the operator's sign-up notice", text)

    def test_storage_in_the_browser_is_stated(self):
        self.assertIn(
            "Your browser stores display choices and your account number. Your browser may keep copies of your ski days "
            "and areas for offline use. Signing out deletes them.",
            self.text(),
        )

    def test_usage_counting_is_stated(self):
        self.assertIn(
            "This data shows your ski days, helps improve lift detection and is used to count how many people use "
            "Slopelog. It is not sold.",
            self.text(),
        )

    def test_default_tiles_are_openstreetmap(self):
        self.assertIn(f'tiles from <a href="{OSM_POLICY}">OpenStreetMap</a>.', self.article())

    def test_other_tile_hosts_are_named_without_key_or_url(self):
        for url, key, host in [
            ("https://{s}.tiles.example.com/{z}/{x}/{y}.png", "", "tiles.example.com"),
            ("https://{s}-t.example.com/{z}/{x}/{y}.png", "", "t.example.com"),
            ("https://tiles-{s}.example.com/{z}/{x}/{y}.png", "", "tiles.example.com"),
            ("https://maps.example.net/{z}/{x}/{y}.png?key={apikey}", "tile-key-123", "maps.example.net"),
            ("https://maps.example.net/{z}/{x}/{y}.png?key=literal-key-456", "", "maps.example.net"),
            ("https://notopenstreetmap.org/{z}/{x}/{y}.png", "", "notopenstreetmap.org"),
        ]:
            with self.subTest(url), override_settings(MAP_TILE_URL=url, MAP_TILE_API_KEY=key):
                article = self.article()
                self.assertIn(f"tiles from {host}.", article)
                self.assertNotIn(OSM_POLICY, article)
                for secret in ("tile-key-123", "literal-key-456", "{s}", "{z}"):
                    self.assertNotIn(secret, article)

    def test_missing_key_falls_back_to_openstreetmap(self):
        with override_settings(MAP_TILE_URL="https://maps.example.net/{z}/{x}/{y}.png?key={apikey}"):
            article = self.article()
        self.assertIn(OSM_POLICY, article)
        self.assertNotIn("maps.example.net", article)

    def test_turnstile_follows_the_settings(self):
        self.assertNotIn("Turnstile", self.text())
        with override_settings(**TURNSTILE):
            self.assertIn("Sign-up uses Cloudflare Turnstile", self.text())

    def test_payment_follows_the_premium_switch(self):
        self.assertNotIn("Buy Me a Coffee", self.text())
        with override_settings(PREMIUM_ENABLED=True):
            self.assertIn("Buy Me a Coffee", self.text())
            self.assertNotIn("premium", self.text().lower())

    @override_settings(UNVERIFIED_USER_RETENTION_DAYS=12)
    def test_retention_days(self):
        self.assertIn("are deleted after 12 days.", self.text())

    @override_settings(
        PREMIUM_ENABLED=True, BULK_IMPORT_ENABLED=True, ERROR_REPORT_EMAIL="owner@example.com", **TURNSTILE
    )
    def test_short_and_impersonal(self):
        text = self.text()
        self.assertIsNone(re.search(r"\b(we|us|our)\b", text, re.I))
        self.assertLessEqual(len(text.split()), 575)

    def test_headings_signed_out_and_in(self):
        user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.create(user=user, profile_confirmed=True)
        for signed_in in (False, True):
            with self.subTest(signed_in=signed_in):
                if signed_in:
                    self.client.force_login(user)
                html = self.get()
                # The footer's hidden cookie dialog is on every page and has its own heading levels
                levels = self.parse(html.split('id="cookieInfoModal"')[0]).headings
                self.assertEqual(levels.count(1), 1)
                for previous, level in zip(levels, levels[1:]):
                    self.assertLessEqual(level, previous + 1, levels)
