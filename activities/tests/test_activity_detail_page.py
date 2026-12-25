"""Activity detail page: markup-level checks after moving inline CSS/JS to static files."""

import json
import re
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, Point
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from activities.models import Activity, ActivityBadge, Badge, Lap, LiftRide, PisteRide
from core.models import UserProfile
from osm.models import Aerialway, Piste, SkiArea, Way

EVIL_NAME = "</script><script>alert(1)</script>"
DATA_ID = "activity-detail-data"


def make_activity(user, strava_id, name="Ski day", tz="Europe/Zurich", geom=True):
    now = datetime(2025, 1, 15, 12, 0, tzinfo=dt_timezone.utc)
    return Activity.objects.create(
        user=user,
        name=name,
        strava_id=strava_id,
        timestamp=now,
        start_time=now,
        timezone=tz,
        total_elapsed_time=timedelta(hours=1),
        total_timer_time=timedelta(hours=1),
        total_distance=1000,
        start_position=Point(7.1, 46.5, srid=4326),
        geom=LineString((7.1, 46.5), (7.2, 46.6), srid=4326) if geom else None,
        sport_profile_name="AlpineSki",
    )


def make_lap(activity, lap_index, start_time):
    return Lap.objects.create(
        activity=activity,
        lap_index=lap_index,
        timestamp=start_time,
        start_time=start_time,
        start_position=Point(7.1, 46.5, srid=4326),
        end_position=Point(7.2, 46.6, srid=4326),
        total_elapsed_time=timedelta(minutes=5),
        total_timer_time=timedelta(minutes=5),
        total_distance=500,
        total_descent=120,
        max_speed=10.0,
    )


def page_data(html):
    match = re.search(r'<script id="%s" type="application/json">(.*?)</script>' % DATA_ID, html, re.S)
    assert match, "json_script element missing"
    return json.loads(match.group(1)), match.group(1)


class ActivityDetailPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = User.objects.create_user("alice", "alice@example.com", "pw")
        cls.bob = User.objects.create_user("bob", "bob@example.com", "pw")
        for user in (cls.alice, cls.bob):
            UserProfile.objects.create(user=user, profile_confirmed=True)
        cls.activity = make_activity(cls.alice, 8001)
        cls.lap = make_lap(cls.activity, 1, datetime(2025, 1, 15, 12, 0, tzinfo=dt_timezone.utc))
        cls.bob_activity = make_activity(cls.bob, 8002)

    def get(self, activity):
        self.client.force_login(self.alice)
        return self.client.get(reverse("activity_detail", args=[activity.id]))

    def test_owner_gets_page_with_data_element(self):
        response = self.get(self.activity)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="%s"' % DATA_ID)
        data, _ = page_data(response.content.decode())
        self.assertEqual(data["activityId"], self.activity.id)
        self.assertEqual(data["urls"]["activityApi"], reverse("activity_api", args=[self.activity.id]))
        self.assertEqual(data["urls"]["liftRideCreate"], reverse("lift_ride_api"))
        self.assertTrue(data["urls"]["liftRideDetail"].endswith("/0/"))
        self.assertTrue(data["urls"]["pisteRideDetail"].endswith("/0/"))
        self.assertEqual(data["geojson"]["type"], "LineString")
        self.assertAlmostEqual(data["centroid"]["lat"], 46.55, places=2)
        self.assertEqual(len(data["lapChartData"]), 1)

    def test_no_inline_style_or_logic_script(self):
        html = self.get(self.activity).content.decode()
        # Only the page's own block: page-level markup must not carry <style>.
        content = html[html.index('id="%s"' % DATA_ID) - 200 :]
        self.assertNotIn("<style", content)
        self.assertIn("js/pages/activity-detail.js", html)
        template = (Path(settings.BASE_DIR) / "core/templates/activities/activity_detail.html").read_text()
        self.assertIn("css/pages/activity-detail.css", template)
        self.assertNotIn("<style", template)
        body_start = html.index("<body")
        for match in re.finditer(r"<script\b([^>]*)>", html[body_start:]):
            attrs = match.group(1)
            if "src=" in attrs or "application/json" in attrs:
                continue
            # Remaining inline scripts belong to base.html, not this page.
            snippet = html[body_start + match.end() : body_start + match.end() + 400]
            self.assertNotIn("elevationChart", snippet)
            self.assertNotIn("mainMap", snippet)
            self.assertNotIn("editLiftRide", snippet)

    def test_hostile_activity_name_is_escaped(self):
        hostile = make_activity(self.alice, 8003, name=EVIL_NAME)
        html = self.get(hostile).content.decode()
        self.assertNotIn(EVIL_NAME, html)
        self.assertNotIn("<script>alert(1)", html)
        self.assertIn("&lt;/script&gt;&lt;script&gt;alert(1)&lt;/script&gt;", html)
        data, raw = page_data(html)
        self.assertNotIn("</script", raw)
        self.assertNotIn("<", raw)

    def test_other_users_activity_is_404(self):
        self.assertEqual(self.get(self.bob_activity).status_code, 404)

    def test_activity_without_laps_renders(self):
        bare = make_activity(self.alice, 8004)
        response = self.get(bare)
        self.assertEqual(response.status_code, 200)
        data, _ = page_data(response.content.decode())
        self.assertEqual(data["lapChartData"], [])
        self.assertEqual(data["lapStartTimes"], {})

    def test_activity_without_track_renders(self):
        no_track = make_activity(self.alice, 8005, geom=False)
        data, _ = page_data(self.get(no_track).content.decode())
        self.assertIsNone(data["geojson"])
        self.assertAlmostEqual(data["centroid"]["lat"], 46.5, places=2)

    def test_lap_start_times_use_activity_timezone(self):
        # 12:00 UTC on 15 Jan is 13:00 in Europe/Zurich.
        data, _ = page_data(self.get(self.activity).content.decode())
        self.assertEqual(data["lapStartTimes"], {str(self.lap.id): "13:00"})

    def test_lap_start_times_fall_back_for_missing_timezone(self):
        act = make_activity(self.alice, 8006, tz=None)
        lap = make_lap(act, 1, timezone.now().replace(hour=9, minute=30))
        data, _ = page_data(self.get(act).content.decode())
        self.assertIn(str(lap.id), data["lapStartTimes"])


class ActivityDetailStaticFilesTests(TestCase):
    JS = Path(settings.BASE_DIR) / "static" / "js" / "pages" / "activity-detail.js"
    CSS = Path(settings.BASE_DIR) / "static" / "css" / "pages" / "activity-detail.css"

    def test_js_has_no_template_syntax(self):
        source = self.JS.read_text()
        self.assertNotIn("{{", source)
        self.assertNotIn("{%", source)

    def test_js_exits_without_data_element(self):
        source = self.JS.read_text()
        self.assertIn("getElementById('activity-detail-data')", source)
        self.assertRegex(source, r"if \(!dataEl\) return;")

    def test_js_exposes_only_documented_globals(self):
        source = self.JS.read_text()
        exposed = set(re.findall(r"window\.(\w+)\s*=", source))
        self.assertEqual(
            exposed,
            {
                "editActivityTitle",
                "editLiftRide",
                "saveLiftRide",
                "updateLiftRide",
                "deleteLiftRide",
                "deletePisteRide",
                "deleteActivity",
                "updateStravaDescription",
                "showSuccessToast",
                "showErrorToast",
                "showInfoToast",
            },
        )

    def test_js_does_not_hardcode_endpoints(self):
        source = self.JS.read_text()
        for fragment in ("/api/lift-ride", "/api/piste-ride", "/activities/api/", "/activities/ski-area"):
            self.assertNotIn(fragment, source)

    def test_js_does_not_put_server_strings_into_innerhtml(self):
        source = self.JS.read_text()
        for line in source.splitlines():
            if "innerHTML" in line and "=" in line:
                self.assertNotRegex(line, r"payload|data\.|title|name", msg=line)

    def test_css_has_no_style_tags(self):
        css = self.CSS.read_text()
        self.assertNotIn("<style", css)
        self.assertIn(".sticky-header", css)
        self.assertIn(".stats-card-label", css)


HOSTILE = '"><img src=x onerror=alert(1)>'
HEX = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})\b")
STYLE_ATTR = re.compile(r'style="([^"]*)"')


def make_piste(osm_id, difficulty, name=None):
    way = Way.objects.create(osm_id=osm_id)
    track = LineString((7.1, 46.5), (7.1, 46.52), srid=4326)
    return Piste.objects.create(way=way, geom=track, name=name, piste_difficulty=difficulty, piste_type="downhill")


class ActivityDetailRedesignTests(TestCase):
    TEMPLATE = Path(settings.BASE_DIR) / "core" / "templates" / "activities" / "activity_detail.html"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("carol", "carol@example.com", "pw")
        UserProfile.objects.create(user=cls.user, profile_confirmed=True)
        cls.area = SkiArea.objects.create(osm_id=9001, name="Test Area")
        cls.activity = make_activity(cls.user, 9101, name="Ski day")
        Activity.objects.filter(pk=cls.activity.pk).update(ski_area=cls.area, total_descent=840)
        start = datetime(2025, 1, 15, 12, 0, tzinfo=dt_timezone.utc)
        cls.lap = make_lap(cls.activity, 1, start)
        cls.lift = Aerialway.objects.create(aerialway="chair_lift", name=HOSTILE)
        LiftRide.objects.create(lap=cls.lap, aerialway=cls.lift, uphill=True, timestamp=start)
        difficulties = ["novice", "easy", "intermediate", "advanced", "expert", "freeride", None]
        for index, difficulty in enumerate(difficulties):
            name = HOSTILE if difficulty is None else None
            PisteRide.objects.create(lap=cls.lap, piste=make_piste(9200 + index, difficulty, name), timestamp=start)
        badge = Badge.objects.create(natural_key="COMPLETENESS_75", name="Test Badge", description="d", rarity="gold")
        ActivityBadge.objects.create(activity=cls.activity, badge=badge, achieved_on=start)

    def render(self, activity=None):
        self.client.force_login(self.user)
        response = self.client.get(reverse("activity_detail", args=[(activity or self.activity).id]))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def own_markup(self):
        """The page's own markup, without the layout around it."""
        html = self.render()
        return html[html.index('<div class="ad-page">') : html.index('<script id="%s"' % DATA_ID)]

    def test_no_hex_colour_styles_or_fixed_theme_utilities(self):
        markup = self.own_markup()
        template = self.TEMPLATE.read_text()
        for source in (markup, template):
            for value in STYLE_ATTR.findall(source):
                self.assertNotRegex(value, r"color|background|border|#|rgb|hsl|height: *400px")
            for utility in ("text-dark", "bg-white", "bg-light"):
                self.assertNotIn(utility, source)
        self.assertIsNone(re.search(r"(?<!&)%s" % HEX.pattern, template.replace('"#addLiftRideModal"', "")))

    def test_static_files_use_tokens_only(self):
        css = ActivityDetailStaticFilesTests.CSS.read_text()
        js = ActivityDetailStaticFilesTests.JS.read_text()
        for source in (css, js):
            self.assertIsNone(HEX.search(source))
            self.assertNotIn("rgb", source)
        self.assertNotIn("classList.contains('dark')", js)
        self.assertIn("var(--sl-", css)
        self.assertIn("SlopelogCharts.register(", js)

    def test_hover_rules_are_gated_and_motion_is_reduced(self):
        css = ActivityDetailStaticFilesTests.CSS.read_text()
        outside = re.sub(r"@media \(hover: hover\) \{.*?\n\}", "", css, flags=re.S)
        self.assertNotIn(":hover", outside)
        self.assertIn("prefers-reduced-motion: reduce", css)

    def test_one_h1_and_section_headings(self):
        html = self.render()
        self.assertEqual(len(re.findall(r"<h1\b", html)), 1)
        headings = re.findall(r"<h2[^>]*>(?:<i[^>]*></i>)?([^<]+)</h2>", html)
        for heading in ("Activity track", "Elevation profile by lap", "Laps", "Lift rides", "Piste rides"):
            self.assertIn(heading, headings)
        self.assertIn("Badges earned", headings)

    def test_key_facts_come_first(self):
        markup = self.own_markup()
        key = markup[markup.index('class="ad-key-stats"') : markup.index('class="ad-more-stats"')]
        self.assertEqual(re.findall(r"<dt[^>]*>([^<]+)</dt>", key), ["Total descent", "Distance", "Lift rides", "Runs"])
        self.assertLess(markup.index("activityTitle"), markup.index("ad-key-stats"))
        self.assertLess(markup.index("Test Area"), markup.index("ad-key-stats"))

    def test_difficulty_has_text_labels_and_token_colours(self):
        markup = self.own_markup()
        css = ActivityDetailStaticFilesTests.CSS.read_text()
        labels = re.findall(r'class="ad-diff-mark" aria-hidden="true"></span>([^<]+?)\s*</span>', markup)
        self.assertEqual(
            sorted(labels), ["Advanced", "Easy", "Expert", "Freeride", "Intermediate", "Novice", "Unknown"]
        )
        for level in ("novice", "easy", "intermediate", "advanced", "expert", "freeride"):
            self.assertIn("var(--sl-diff-%s)" % level, css)

    def test_chart_has_role_label_and_summary(self):
        markup = self.own_markup()
        canvas = re.search(r'<canvas id="elevationChart" role="img"\s+aria-label="([^"]+)"', markup)
        self.assertIsNotNone(canvas)
        self.assertIn("1 lap, max descent 120 metres", canvas.group(1))
        self.assertIn("1 lap. Max descent 120 m (lap 1).", markup)

    def test_icon_only_buttons_are_labelled_and_modals_fullscreen_on_phones(self):
        markup = self.own_markup()
        icon_only = re.findall(r"<(?:button|a)\b([^>]*)>\s*<i [^>]*></i>\s*</(?:button|a)>", markup)
        self.assertGreater(len(icon_only), 5)
        for attrs in icon_only:
            self.assertIn("aria-label=", attrs)
        self.assertEqual(markup.count("modal-fullscreen-sm-down"), 2)
        self.assertEqual(markup.count('id="moreActionsBtn"'), 1)

    def test_completeness_link_is_kept(self):
        url = reverse("ski_area_piste_completeness_detail", args=[self.area.id])
        self.assertIn('href="%s"' % url, self.own_markup())

    def test_user_strings_are_escaped(self):
        html = self.render()
        self.assertNotIn(HOSTILE, html)
        self.assertIn("&quot;&gt;&lt;img src=x onerror=alert(1)&gt;", html)

    def test_staff_map_link_is_staff_only(self):
        url = reverse("activity_map_view", args=[self.activity.id])
        self.assertNotIn(url, self.render())
        self.user.is_staff = True
        self.user.save()
        self.assertIn(url, self.render())

    def test_renders_without_laps_rides_ski_area_or_heart_rate(self):
        bare = make_activity(self.user, 9102)
        html = self.render(bare)
        for text in ("No laps recorded", "No lift rides recorded", "No piste rides recorded"):
            self.assertIn(text, html)
        self.assertNotIn('id="elevationChart"', html)
        self.assertNotIn("header-badge", html)
        self.assertNotIn("completeness-%s" % bare.id, html)
        self.assertNotIn("heart rate</dt>", html)

    def test_delete_keeps_focus_and_restores_empty_row(self):
        source = ActivityDetailStaticFilesTests.JS.read_text()
        template = (Path(settings.BASE_DIR) / "core/templates/activities/activity_detail.html").read_text()
        for row_id, text in [
            ("noLiftRidesRow", "No lift rides recorded"),
            ("noPisteRidesRow", "No piste rides recorded"),
        ]:
            self.assertIn("removeRideRow(row, '%s', '%s')" % (row_id, text), source)
            self.assertIn('<li class="ad-empty" id="%s">%s</li>' % (row_id, text), template)
        for heading in ("liftRidesHeading", "pisteRidesHeading"):
            self.assertIn('<h2 id="%s" tabindex="-1">' % heading, template)
        # Focus moves to the neighbour row's Delete button, not to Edit (the first button on lift rows).
        self.assertIn("""neighbour.querySelector('button[onclick^="delete"]')""", source)
        piste_row = (Path(settings.BASE_DIR) / "core/templates/activities/_piste_ride_row.html").read_text()
        for handler, markup in (("deleteLiftRide", template), ("deletePisteRide", piste_row)):
            self.assertIn('onclick="%s(' % handler, markup)

    def test_back_button_class_and_static_actions_menu(self):
        template = (Path(settings.BASE_DIR) / "core/templates/activities/activity_detail.html").read_text()
        self.assertNotIn("btn-back-mobile", template + ActivityDetailStaticFilesTests.CSS.read_text())
        self.assertIn("btn-back-desktop", template)
        self.assertIn('data-bs-display="static"', template)
