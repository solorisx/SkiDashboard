"""Mobile tab bar and navigation state (below 992px: tab bar + drawer, above: sidebar)."""

import re
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import AnonymousUser, User
from django.contrib.gis.geos import Point
from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import resolve, reverse
from django.utils import timezone

from activities.models import Activity, Trip

CSS = Path(settings.BASE_DIR) / "static" / "css" / "layouts"


def old_page(user=None):
    """The frame of the old app without a page in it. Signed out, no address shows it any more."""
    request = RequestFactory().get("/")
    request.user = user or AnonymousUser()
    request.resolver_match = None
    return render_to_string("base/base.html", request=request)


class NavParser(HTMLParser):
    """Collect the elements inside the tab bar and the sidebar <nav>."""

    def __init__(self, html):
        super().__init__()
        self.tabbar, self.sidebar, self.navs = [], [], []
        self.current = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if tag == "nav":
            self.navs.append(attrs)
            if "sl-tabbar" in classes:
                self.current = self.tabbar
            elif "sl-nav" in classes:
                self.current = self.sidebar
        elif self.current is not None and tag in ("a", "button", "i"):
            self.current.append((tag, attrs))

    def handle_endtag(self, tag):
        if tag == "nav":
            self.current = None


def current_hrefs(elements):
    return [a["href"] for _, a in elements if a.get("aria-current") == "page"]


class TabBarTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="tabbar", email="tabbar@example.com", password="x")
        now = timezone.now()
        cls.activity = Activity.objects.create(
            user=cls.user,
            name="Day",
            timestamp=now,
            start_time=now,
            total_elapsed_time=timedelta(hours=1),
            total_timer_time=timedelta(hours=1),
            total_distance=1000,
            start_position=Point(7.1, 46.5, srid=4326),
            sport_profile_name="Ski",
        )
        cls.trip = Trip.objects.create(user=cls.user, name="Trip", start_date=now.date(), end_date=now.date())

    def setUp(self):
        self.client.force_login(self.user)

    def get(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, url)
        return response.content.decode()

    def test_tab_bar_has_four_links_and_more(self):
        html = self.get(reverse("home"))
        page = NavParser(html)
        self.assertEqual([n for n in page.navs if n.get("aria-label") == "Primary"][0]["class"], "sl-tabbar")
        links = [a["href"] for tag, a in page.tabbar if tag == "a"]
        self.assertEqual(links, [reverse(n) for n in ("home", "activity_list", "trip_list", "activity_insights")])
        buttons = [a for tag, a in page.tabbar if tag == "button"]
        self.assertEqual(len(buttons), 1)
        self.assertEqual(buttons[0]["aria-controls"], "sidebar")
        self.assertEqual(buttons[0]["aria-expanded"], "false")
        icons = [a for tag, a in page.tabbar if tag == "i"]
        self.assertEqual([a.get("aria-hidden") for a in icons], ["true"] * 5)
        for label in ("Home", "Activities", "Trips", "Insights", "More"):
            self.assertIn(f"<span>{label}</span>", html)

    def test_current_page_is_marked_in_tab_bar_and_sidebar(self):
        cases = [
            (reverse("home"), "home"),
            (reverse("activity_list"), "activity_list"),
            (reverse("activity_detail", args=[self.activity.id]), "activity_list"),
            (reverse("trip_list"), "trip_list"),
            (reverse("trip_detail", args=[self.trip.id]), "trip_list"),
            (reverse("activity_insights"), "activity_insights"),
        ]
        for url, section in cases:
            with self.subTest(url=url):
                page = NavParser(self.get(url))
                self.assertEqual(current_hrefs(page.tabbar), [reverse(section)])
                self.assertEqual(current_hrefs(page.sidebar), [reverse(section)])

    def test_upload_is_marked_in_sidebar_only(self):
        page = NavParser(self.get(reverse("activity_upload")))
        self.assertEqual(current_hrefs(page.tabbar), [])
        self.assertEqual(current_hrefs(page.sidebar), [reverse("activity_upload")])

    def test_public_navbar_has_no_upload_link(self):
        self.client.logout()
        html = self.get(reverse("landing"))
        self.assertNotIn('href="%s"' % reverse("activity_upload"), html)
        navbar = (Path(settings.BASE_DIR) / "core/templates/base/navbar.html").read_text()
        self.assertNotIn("activity_upload", navbar)

    def test_sidebar_only_section_marks_no_tab(self):
        page = NavParser(self.get(reverse("lift_insights")))
        self.assertEqual(current_hrefs(page.tabbar), [])
        self.assertEqual(current_hrefs(page.sidebar), [reverse("lift_insights")])

    def test_top_bar_has_no_hamburger_and_labels_profile(self):
        html = self.get(reverse("home"))
        self.assertNotIn("Open menu", html)
        self.assertNotIn("bi-list fs-4", html)
        self.assertRegex(html, r'href="%s"[^>]*aria-label="Profile"' % reverse("profile_management"))

    def test_viewport_covers_safe_area_and_stylesheet_loaded(self):
        html = self.get(reverse("home"))
        self.assertIn('initial-scale=1.0, viewport-fit=cover">', html)
        self.assertIn("css/layouts/tabbar.css", html)
        self.assertLess(html.index("css/layouts/sidebar.css"), html.index("css/layouts/tabbar.css"))

    def test_anonymous_landing_is_unchanged(self):
        self.client.logout()
        html = self.get(reverse("landing"))
        self.assertNotIn('class="sl-tabbar"', html)
        self.assertNotIn('id="sidebarMore"', html)
        self.assertNotIn("viewport-fit", html)


class NavSectionTagTests(SimpleTestCase):
    TEMPLATE = Template("{% load nav_tags %}{% nav_section as s %}[{{ s }}]")

    def render(self, request):
        return self.TEMPLATE.render(Context({"request": request}))

    def test_tolerates_unresolved_requests(self):
        request = RequestFactory().get("/nope/")
        request.resolver_match = None  # as on 404 pages
        self.assertEqual(self.render(request), "[]")
        self.assertEqual(self.TEMPLATE.render(Context()), "[]")

    def test_unknown_url_name_has_no_section(self):
        request = RequestFactory().get("/privacy/")
        request.resolver_match = resolve("/privacy/")
        self.assertEqual(self.render(request), "[]")


class TabBarCssTests(SimpleTestCase):
    def setUp(self):
        self.css = re.sub(r"/\*.*?\*/", "", (CSS / "tabbar.css").read_text(), flags=re.S)

    def test_uses_tokens_only(self):
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,6}\b|rgba?\(|html\.dark", self.css))

    def test_hidden_on_wide_screens_and_in_print(self):
        self.assertIn(".sl-tabbar { display: none; }", self.css)
        shown = self.css.index("display: flex")
        self.assertIn("@media screen and (max-width: 991.98px)", self.css[:shown])

    def test_touch_target_safe_area_and_motion(self):
        self.assertIn("--sl-tabbar-height: 3.5rem", self.css)  # 56px
        self.assertIn("min-width: 44px", self.css)
        self.assertIn("env(safe-area-inset-bottom)", self.css)
        self.assertIn("(hover: hover)", self.css)
        self.assertIn("prefers-reduced-motion: reduce", self.css)

    def test_no_inline_styles(self):
        template = (Path(settings.BASE_DIR) / "core/templates/base/tabbar.html").read_text()
        self.assertNotIn("style=", template)
