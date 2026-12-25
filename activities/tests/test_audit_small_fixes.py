"""Navigation, labels and status codes."""

import re
from datetime import timedelta
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.gis.geos import MultiPolygon, Point, Polygon
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from activities.models import Activity
from activities.tasks import recalculate_completeness_task
from core.models import UserProfile
from osm.models import SkiArea


class Elements(HTMLParser):
    """Collect (tag, attrs) pairs, optionally only those inside the first element with a class."""

    def __init__(self, html):
        super().__init__()
        self.elements = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def with_class(self, name):
        return [a for _, a in self.elements if name in (a.get("class") or "").split()]


def make_activity(user):
    now = timezone.now()
    return Activity.objects.create(
        user=user,
        name="Day",
        timestamp=now,
        start_time=now,
        total_elapsed_time=timedelta(hours=1),
        total_timer_time=timedelta(hours=1),
        total_distance=1000,
        start_position=Point(7.1, 46.5, srid=4326),
        sport_profile_name="Ski",
    )


class TemplateLinkTests(SimpleTestCase):
    def test_no_template_links_to_the_issue_tracker(self):
        for template in Path(settings.BASE_DIR).glob("*/templates/**/*.*"):
            with self.subTest(template=str(template)):
                self.assertNotIn("SkiDashboard/issues", template.read_text())


class AnonymousNavbarTests(TestCase):
    def test_brand_and_links_are_public(self):
        html = self.client.get(reverse("privacy_policy")).content.decode()
        navbar = html[html.index("<nav") : html.index("</nav>")]
        links = [a["href"] for tag, a in Elements(navbar).elements if tag == "a"]
        self.assertEqual(links, ["/", reverse("account_login"), reverse("account_signup")])
        for url in links:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertNotIn(reverse("account_login") + "?next=", response.get("Location", ""))


class SkiAreaNavigationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="areas", email="areas@example.com", password="x")
        UserProfile.objects.update_or_create(user=cls.user, defaults={"is_premium": True, "profile_confirmed": True})
        square = Polygon(((7, 46), (7.2, 46), (7.2, 46.2), (7, 46.2), (7, 46)), srid=4326)
        cls.area = SkiArea.objects.create(name="Area", osm_id=1, geom=MultiPolygon(square, srid=4326))

    def setUp(self):
        self.client.force_login(self.user)

    def current_links(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, (url, response.get("Location")))
        elements = Elements(response.content.decode()).elements
        return [a.get("href") for _, a in elements if "sl-nav-item" in (a.get("class") or "") and a.get("aria-current")]

    def test_ski_areas_is_current_on_list_and_detail_pages(self):
        target = reverse("ski_area_completeness_all")
        for name, args in [
            ("ski_area_completeness_all", []),
            ("ski_area_completeness_all_season", ["2025-2026"]),
            ("ski_area_completeness_detail", [self.area.id]),
            ("ski_area_completeness_detail_season", [self.area.id, "2025-2026"]),
            ("ski_area_piste_completeness_all", []),
            ("ski_area_piste_completeness_all_season", ["2025-2026"]),
            ("ski_area_piste_completeness_detail", [self.area.id]),
            ("ski_area_piste_completeness_detail_season", [self.area.id, "2025-2026"]),
            ("skiarea_detail", [self.area.id]),
            ("skiarea_detail_season", [self.area.id, "2025-2026"]),
        ]:
            with self.subTest(name=name):
                self.assertEqual(self.current_links(reverse(name, args=args)), [target])

    def test_sidebar_entry_follows_piste_analysis(self):
        html = self.client.get(reverse("home")).content.decode()
        sidebar = html[html.index('id="sidebar"') : html.index("</aside>")]
        self.assertLess(sidebar.index('data-label="Piste Analysis"'), sidebar.index('data-label="Ski areas"'))
        self.assertLess(sidebar.index('data-label="Ski areas"'), sidebar.index('data-label="Lift Statistics"'))
        self.assertIn("bi-geo-alt", sidebar)


class AccessibleNameTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="a11y", email="a11y@example.com", password="x")
        self.client.force_login(self.user)

    def assert_icon_hidden(self, html, attrs_start):
        element = html[html.index(attrs_start) :]
        self.assertRegex(element[: element.index("</")], r'<i [^>]*aria-hidden="true"')

    def test_sidebar_and_footer_controls(self):
        html = self.client.get(reverse("home")).content.decode()
        elements = Elements(html)
        (toggle,) = elements.with_class("sl-sidebar-toggle")
        self.assertEqual(toggle["aria-label"], "Collapse sidebar")
        self.assertEqual(toggle["aria-expanded"], "true")
        social = elements.with_class("social-link")
        self.assertEqual([a.get("aria-label") for a in social], ["GitHub", "Email", "Buy Me a Coffee"])
        for label in ("Collapse sidebar", "GitHub", "Email", "Buy Me a Coffee"):
            self.assert_icon_hidden(html, f'aria-label="{label}"')
        self.assertIn("setAttribute('aria-expanded'", html[html.index("function syncSidebarToggle") :])

    def test_lift_types_info_button(self):
        square = Polygon(((7, 46), (7.2, 46), (7.2, 46.2), (7, 46.2), (7, 46)), srid=4326)
        area = SkiArea.objects.create(name="Area", osm_id=2, geom=MultiPolygon(square, srid=4326))
        html = self.client.get(reverse("ski_area_completeness_detail", args=[area.id])).content.decode()
        self.assert_icon_hidden(html, 'aria-label="About lift types"')

    def test_theme_toggle_label_and_icon_follow_the_theme(self):
        for dark, label, icon in [(False, "Dark mode", "bi-moon"), (True, "Light mode", "bi-sun")]:
            UserProfile.objects.update_or_create(
                user=self.user, defaults={"dark_mode": dark, "profile_confirmed": True}
            )
            html = self.client.get(reverse("home")).content.decode()
            elements = Elements(html).elements
            (button,) = [a for _, a in elements if a.get("id") == "darkModeToggle"]
            self.assertNotIn("aria-pressed", button)
            (node,) = [a for _, a in elements if a.get("id") == "darkModeIcon"]
            self.assertIn(icon, node["class"].split())
            self.assertRegex(html, rf'id="darkModeLabel">\s*{label}\s*</span>')


class ThemeToggleScriptTests(SimpleTestCase):
    def test_script_updates_label_and_icon_without_pressed_state(self):
        script = (Path(settings.BASE_DIR) / "core/templates/base/base.html").read_text()
        script = script[script.index("function toggleDarkMode") :]
        for expected in ("'bi-sun', data.dark_mode", "'bi-moon', !data.dark_mode", "'Light mode' : 'Dark mode'"):
            self.assertIn(expected, script)
        self.assertNotIn("aria-pressed", script)


class WelcomeEmailTests(SimpleTestCase):
    ADDRESS = "skier@example.com"

    CONTACT = "contact@slopelog.com"

    def render(self, request=None, **fields):
        user = User(email=self.ADDRESS, **fields)
        context = {"user": user, "request": request, "current_site": {"domain": "example.com"}}
        return [render_to_string(f"account/email/welcome_message.{ext}", context) for ext in ("html", "txt")]

    def test_greeting(self):
        cases = [
            ({"first_name": "Robin", "username": "rob"}, "Robin"),
            ({"username": "rob"}, "rob"),
            ({"username": self.ADDRESS}, None),
            ({"username": ""}, None),
        ]
        for fields, name in cases:
            with self.subTest(fields=fields):
                html, text = self.render(**fields)
                self.assertNotIn(self.ADDRESS, html + text)
                if name:
                    self.assertIn(f"Hi <strong>{name}</strong>!", html)
                    self.assertIn(f"Hi {name}!", text)
                else:
                    self.assertIn("Hi there!", html)
                    self.assertIn("Hi there!", text)

    def test_the_links_go_to_the_upload_and_strava_pages(self):
        cases = [
            (None, "http"),
            (RequestFactory().get("/"), "http"),
            (RequestFactory().get("/", secure=True), "https"),
        ]
        for request, scheme in cases:
            with self.subTest(scheme=scheme, request=request):
                html, text = self.render(request=request, username="rob")
                upload = f"{scheme}://example.com{reverse('activity_upload')}"
                strava = f"{scheme}://example.com{reverse('strava-connection')}"
                links = {label: href for href, label in re.findall(r'<a href="([^"]*)"[^>]*>([^<]*)</a>', html)}
                self.assertEqual(
                    links,
                    {"Import a ski day": upload, "Connect Strava": strava, self.CONTACT: f"mailto:{self.CONTACT}"},
                )
                self.assertIn(f"Import a ski day:\n{upload}\n", text)
                self.assertIn(f"Connect Strava:\n{strava}\n", text)
                self.assertEqual(re.findall(r"https?://\S+", text), [upload, strava])

    def test_both_versions_hold_the_same_facts(self):
        html, text = self.render(username="rob")
        words = " ".join(unescape(strip_tags(html)).split())
        for fact in (
            "Your account is ready. One ski day is enough to see what Slopelog does with it.",
            "Upload a recording: a GPX or FIT file from your watch or app.",
            "Or connect Strava, and new days arrive by themselves.",
            "the lifts and pistes you rode, by name",
            "what is left to ride in each area",
            "what your season pass has saved you",
            f"Something wrong or missing? Write to {self.CONTACT}.",
            "example.com",
            "You get this mail because this address was confirmed for a Slopelog account.",
        ):
            with self.subTest(fact=fact):
                self.assertIn(fact, words)
                self.assertIn(fact, text)

    def test_nothing_is_loaded_from_elsewhere(self):
        html, _ = self.render(username="rob")
        tags = {tag for tag, _ in Elements(html).elements}
        self.assertFalse(tags & {"img", "script", "link", "style", "iframe"})
        self.assertNotIn("url(", html)

    def test_the_text_version_shows_a_name_as_written(self):
        for field in ("first_name", "username"):
            with self.subTest(field=field):
                _, text = self.render(**{field: "O'Brien & <Co>"})
                self.assertIn("Hi O'Brien & <Co>!\n", text)

    def test_a_name_cannot_add_lines_to_the_text_version(self):
        _, plain = self.render(first_name="Robin")
        for field in ("first_name", "username"):
            for separator in ("\n", "\r\n", "\r", "\x0b", "\x0c", "\x85", "\u2028", "\u2029"):
                with self.subTest(field=field, separator=separator):
                    _, text = self.render(**{field: f"Robin{separator}{separator}More"})
                    self.assertEqual(text.splitlines(), plain.replace("Hi Robin!", "Hi Robin More!").splitlines())

    def test_html_in_a_name_is_escaped(self):
        html, _ = self.render(first_name="<b>Robin</b>")
        self.assertIn("Hi <strong>&lt;b&gt;Robin&lt;/b&gt;</strong>!", html)
        self.assertNotIn("<b>", html)


class ActivityDeleteTests(TestCase):
    def test_delete_returns_empty_204(self):
        user = User.objects.create_user(username="del", email="del@example.com", password="x")
        activity = make_activity(user)
        self.client.force_login(user)
        with patch("activities.tasks.recalculate_completeness_task.delay"):
            response = self.client.delete(reverse("activity_api", args=[activity.id]))
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        # The test client empties any 204 body, so the header is what shows that no JSON was built.
        self.assertNotEqual(response.get("Content-Type", "").split(";")[0], "application/json")
        self.assertFalse(Activity.objects.filter(id=activity.id).exists())


class SeasonShareImageTests(TestCase):
    def test_invalid_season_is_404_for_premium_user(self):
        user = User.objects.create_user(username="share", email="share@example.com", password="x")
        UserProfile.objects.update_or_create(user=user, defaults={"is_premium": True, "profile_confirmed": True})
        self.client.force_login(user)
        for season in ("abc", "2024-2026"):
            with self.subTest(season=season):
                response = self.client.get(reverse("generate_season_share_image", args=[season]))
                self.assertEqual(response.status_code, 404)


class CompletenessRecalculationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="areas", email="areas@example.com", password="x")
        self.areas = [SkiArea.objects.create(name=f"Area {n}", osm_id=n) for n in (1, 2, 3)]
        for area in self.areas:
            Activity.objects.filter(pk=make_activity(self.user).pk).update(ski_area=area)

    def recalculate(self, side_effect=None):
        with patch(
            "activities.utils.completeness.calculate_ski_area_completeness", return_value={}, side_effect=side_effect
        ) as calculate:
            recalculate_completeness_task(user_id=self.user.id)
        return {call.args[1] for call in calculate.call_args_list}

    def test_a_day_without_an_area_is_left_out(self):
        make_activity(self.user)
        with self.assertNoLogs("activities.tasks", "ERROR"):
            self.assertEqual(self.recalculate(), set(self.areas))

    def test_one_failing_area_does_not_stop_the_others(self):
        def fail_first(user, area, **kwargs):
            if area == self.areas[0]:
                raise ValueError("private detail")
            return {}

        with self.assertLogs("activities.tasks", "ERROR") as logs:
            self.assertEqual(self.recalculate(fail_first), set(self.areas))
        self.assertEqual(len(logs.output), 1)
        self.assertIn(
            f"ski area {self.areas[0].id} and user {self.user.id} not recalculated: ValueError", logs.output[0]
        )
        self.assertNotIn("private detail", logs.output[0])

    def test_the_soft_time_limit_stops_the_task(self):
        with self.assertRaises(SoftTimeLimitExceeded):
            self.recalculate(SoftTimeLimitExceeded())
