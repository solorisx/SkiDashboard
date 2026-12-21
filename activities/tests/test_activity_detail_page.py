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

from activities.models import Activity, Lap
from core.models import UserProfile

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
        # The stylesheet link lives in the extra_head block (not rendered by base.html today, as before).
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
