import re
from datetime import timedelta

from django.contrib.auth.models import AnonymousUser, User
from django.contrib.gis.geos import LineString, MultiPolygon, Point, Polygon
from django.template import RequestContext, Template
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from activities.models import Activity, Trip
from core.models import UserProfile
from cost.models import SeasonPass
from osm.models import SkiArea

PROBE = """{% extends 'base/base.html' %}
{% block title %}probe-title{% endblock %}
{% block extra_head %}<meta name="probe-head">{% endblock %}
{% block extra_css %}<meta name="probe-css">{% endblock %}
"""


class BaseLayoutHeadTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="layout", email="layout@example.com", password="x")

    def render(self, source):
        for user in (AnonymousUser(), self.user):
            request = RequestFactory().get("/")
            request.user = user
            with self.subTest(authenticated=user.is_authenticated):
                yield Template(source).render(RequestContext(request))

    def assertSingleHead(self, html):
        for tag in ("<head>", "</head>", "<title>", "</title>"):
            self.assertEqual(html.count(tag), 1, tag)

    def test_child_blocks_render_in_head_after_base_styles(self):
        for html in self.render(PROBE):
            self.assertSingleHead(html)
            self.assertIn("<title>probe-title</title>", html)
            head = html[html.index("<head>") : html.index("</head>")]
            base_style_end = head.index("</style>")
            for marker in ('<meta name="probe-head">', '<meta name="probe-css">'):
                self.assertEqual(html.count(marker), 1, marker)
                self.assertIn(marker, head)
                self.assertGreater(head.index(marker), base_style_end)
            self.assertLess(head.index("probe-head"), head.index("probe-css"))

    def test_default_title(self):
        for html in self.render("{% extends 'base/base.html' %}"):
            self.assertSingleHead(html)
            self.assertIn("<title>Slopelog</title>", html)

    def test_landing_title(self):
        response = self.client.get(reverse("landing"))
        self.assertContains(response, "<title>Slopelog · Which lifts and pistes did you ride?</title>", html=False)


@override_settings(PREMIUM_ENABLED=True)
class BaseLayoutLandmarkTests(TestCase):
    def setUp(self):
        user = User.objects.create_user(username="landmark", email="landmark@example.com", password="x")
        request = RequestFactory().get("/")
        request.user = user
        self.html = Template("{% extends 'base/base.html' %}").render(RequestContext(request))

    def test_top_bar_is_inside_header(self):
        self.assertEqual(self.html.count("<header"), 1)
        self.assertIn('<header class="mobile-topbar">', self.html)

    def test_sidebar_nav_is_labelled(self):
        self.assertIn('<nav class="sl-nav" aria-label="Main">', self.html)

    def test_footer_column_titles_are_h2(self):
        footer = self.html[self.html.index("<footer") : self.html.index("</footer>")]
        self.assertNotIn("<h6", footer)
        self.assertEqual(footer.count('<h2 class="h6 '), 3)

    def test_sidebar_links_use_text_safe_tokens(self):
        for token, label in [("--sl-warning-text", "Go Premium"), ("--sl-danger-text", "Logout")]:
            self.assertIn('style="color:var(%s)" data-label="%s"' % (token, label), self.html)


class SingleHeadingPageTests(TestCase):
    """Every signed-in page carries exactly one h1, and it isn't hidden from assistive technology."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="onehead", email="onehead@example.com", password="x")
        UserProfile.objects.create(user=cls.user, profile_confirmed=True, is_premium=True)
        cls.staff = User.objects.create_user(
            username="onestaff", email="onestaff@example.com", password="x", is_staff=True
        )
        UserProfile.objects.create(user=cls.staff, profile_confirmed=True)
        now = timezone.now()
        square = Polygon(((7.0, 46.4), (7.3, 46.4), (7.3, 46.7), (7.0, 46.7), (7.0, 46.4)), srid=4326)
        cls.area = SkiArea.objects.create(osm_id=190001, name="Heading Area", geom=MultiPolygon(square, srid=4326))
        cls.activity = Activity.objects.create(
            user=cls.user,
            name="Heading day",
            timestamp=now,
            start_time=now,
            total_elapsed_time=timedelta(hours=1),
            total_timer_time=timedelta(hours=1),
            total_distance=1000,
            start_position=Point(7.1, 46.5, srid=4326),
            sport_profile_name="AlpineSki",
            ski_area=cls.area,
        )
        cls.trip = Trip.objects.create(user=cls.user, name="Trip", start_date=now.date(), end_date=now.date())
        cls.season_pass = SeasonPass.objects.create(
            user=cls.user, skiarea=cls.area, valid_from=now.date(), valid_until=now.date(), price=100
        )

    def assertOneHeading(self, user, url):
        self.client.force_login(user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, url)
        html = response.content.decode()
        self.assertEqual(len(re.findall(r"<h1\b", html)), 1, url)
        self.assertNotIn("bd-title", html)

    def test_signed_in_pages_have_one_h1(self):
        area = [self.area.id]
        urls = [
            reverse("home"),
            reverse("profile_management"),
            reverse("activity_list"),
            reverse("activity_detail", args=[self.activity.id]),
            reverse("activity_upload"),
            reverse("activity_insights"),
            reverse("lift_insights"),
            reverse("piste_insights"),
            reverse("ski_area_completeness_all"),
            reverse("ski_area_completeness_detail", args=area),
            reverse("ski_area_piste_completeness_all"),
            reverse("ski_area_piste_completeness_detail", args=area),
            reverse("trip_list"),
            reverse("trip_detail", args=[self.trip.id]),
            reverse("cost_home"),
            reverse("season_pass_detail", args=[self.season_pass.id]),
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertOneHeading(self.user, url)

    def test_membership_admin_has_one_h1(self):
        self.assertOneHeading(self.staff, reverse("membership_admin"))

    def test_base_renders_no_heading_by_default(self):
        request = RequestFactory().get("/")
        request.user = self.user
        html = Template("{% extends 'base/base.html' %}").render(RequestContext(request))
        self.assertNotIn("<h1", html)


class PageHeadingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="heading", email="heading@example.com", password="x")
        self.request = RequestFactory().get("/")
        self.request.user = self.user

    def render(self, name, context=None):
        return render_to_string(name, context or {}, request=self.request)

    def assertSingleHeading(self, html, text):
        headings = re.findall(r"<h1\b([^>]*)>(.*?)</h1>", html, re.S)
        self.assertEqual(len(headings), 1)
        attrs, content = headings[0]
        self.assertIn(text, content)
        self.assertNotIn("bd-title", attrs)

    def test_lift_rides_heading_nav_and_empty_state(self):
        for name, context in [
            ("liftrides/statistics.html", {"selected_year": 2026}),
            ("liftrides/statistics_season.html", {"selected_season": "2026-2027"}),
        ]:
            with self.subTest(name=name):
                html = self.render(name, context)
                self.assertSingleHeading(html, "Lift Ride Statistics")
                self.assertIn('<h2 class="empty-state-title h3">', html)
                self.assertIn('<nav class="mb-4" aria-label="Period and sorting">', html)

    def test_activity_map_heading_and_lap_filter_label(self):
        start = Point(9.2, 46.8, srid=4326)
        activity = Activity.objects.create(
            user=self.user,
            name="Map probe",
            geom=LineString((9.2, 46.8), (9.21, 46.81), srid=4326),
            timestamp=timezone.now(),
            start_time=timezone.now(),
            total_elapsed_time=timedelta(hours=1),
            total_timer_time=timedelta(hours=1),
            total_distance=1000,
            start_position=start,
            sport_profile_name="AlpineSki",
        )
        html = self.render("activities/activity_map.html", {"activity": activity})
        self.assertSingleHeading(html, "Activity Map")
        self.assertIn('<select id="lapFilter" aria-label="Filter by lap"', html)

    def test_network_upload_heading_levels(self):
        html = self.render("admin/skiarea_network_upload.html")
        main = html[html.index("<main") : html.index("</main>")]
        self.assertNotIn("<h3", main)
        self.assertEqual(main.count('<h2 class="h3">'), 2)
