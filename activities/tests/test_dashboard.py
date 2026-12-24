import re
from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.test import TestCase
from django.utils import timezone

from activities.models import Activity
from activities.utils.seasons import get_season_dates
from core.models import UserProfile
from osm.models import SkiArea


def make_activity(user, when, strava_id):
    return Activity.objects.create(
        user=user,
        name="Ski day",
        strava_id=strava_id,
        timestamp=when,
        start_time=when,
        total_elapsed_time=timedelta(hours=5),
        total_timer_time=timedelta(hours=4),
        total_distance=30000,
        total_descent=4000,
        start_position=Point(7.1, 46.5, srid=4326),
        sport_profile_name="AlpineSki",
    )


class DashboardOffSeasonTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.create(user=self.user, profile_confirmed=True)
        self.client.force_login(self.user)

    @mock.patch("activities.utils.seasons.timezone.localdate", return_value=date(2026, 10, 23))
    def test_shows_latest_season_when_current_season_has_no_activities(self, _today):
        # October 2026: the 2026-2027 season has started but is still empty
        make_activity(self.user, datetime(2026, 2, 10, 10, tzinfo=dt_timezone.utc), 1)
        make_activity(self.user, datetime(2026, 2, 11, 10, tzinfo=dt_timezone.utc), 2)

        resp = self.client.get("/home/")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["season"], "2025-2026")
        self.assertEqual(resp.context["total_stats"]["total_num_activities"], 2)
        self.assertTrue(resp.context["showing_latest_season"])
        self.assertNotContains(resp, "No activities yet")

    def test_user_without_activities_sees_empty_state(self):
        resp = self.client.get("/home/")
        self.assertContains(resp, "No activities yet")


class SeasonDatesTests(TestCase):
    def dates_on(self, today, user=None, current=True):
        with mock.patch("activities.utils.seasons.timezone.localdate", return_value=today):
            return get_season_dates(current=current, user=user)

    def test_season_end_includes_the_whole_last_day(self):
        _, end = self.dates_on(date(2026, 3, 1))
        self.assertGreaterEqual(end, datetime(2026, 6, 30, 23, 59, 59))
        self.assertLess(end, datetime(2026, 7, 1))

    def test_custom_season_start_day_is_respected(self):
        user = User.objects.create_user("custom")
        UserProfile.objects.create(user=user, season_start_month=11, season_start_day=15)

        start, end = self.dates_on(date(2026, 11, 10), user=user)

        # 10 Nov is before the 15 Nov start, so it still belongs to the season that began in 2025
        self.assertEqual(start, datetime(2025, 11, 15))
        self.assertEqual(end.date(), date(2026, 11, 14))

    def test_previous_season(self):
        start, end = self.dates_on(date(2026, 10, 23), current=False)
        self.assertEqual(start, datetime(2025, 7, 1))
        self.assertEqual(end.date(), date(2026, 6, 30))


class DashboardSkiAreaTests(TestCase):
    def test_activities_without_ski_area_do_not_break_dashboard(self):
        user = User.objects.create_user("noarea", "noarea@example.com", "pw")
        UserProfile.objects.create(user=user, profile_confirmed=True)
        self.client.force_login(user)
        make_activity(user, timezone.now(), 10)  # no ski_area

        resp = self.client.get("/home/")

        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.context["skiarea"])


class DashboardRedesignTests(TestCase):
    def setUp(self):
        # Late in a season, so last season's days are before the same day of this one
        today = mock.patch("django.utils.timezone.now", return_value=datetime(2026, 5, 15, 12, tzinfo=dt_timezone.utc))
        today.start()
        self.addCleanup(today.stop)
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.create(user=self.user, profile_confirmed=True)
        self.client.force_login(self.user)

    def add_days(self, name="Verbier", current=2, previous=1):
        area = SkiArea.objects.create(name=name, osm_id=1)
        now = timezone.now()
        start, _ = get_season_dates(current=False, user=self.user)
        last_season = timezone.make_aware(start + timedelta(days=200))
        for i, when in enumerate([now] * current + [last_season] * previous):
            activity = make_activity(self.user, when, 100 + i)
            activity.ski_area = area
            activity.save()

    def page(self):
        resp = self.client.get("/home/")
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode()

    def main(self):
        return self.page().split("<main>", 1)[1].split("</main>", 1)[0]

    def test_no_inline_styles_or_colours(self):
        self.add_days()
        template = (Path(settings.BASE_DIR) / "core/templates/home.html").read_text()
        for html in (template, self.main()):
            self.assertNotIn("<style", html)
            self.assertNotIn("style=", html)
            self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", html))
        self.assertNotIn("classList.contains('dark')", template)

    def test_page_css_and_chart_theme_use_tokens_only(self):
        for path in ("static/css/pages/dashboard.css", "static/js/chart-theme.js"):
            source = (Path(settings.BASE_DIR) / path).read_text()
            self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", source), path)

    def test_charts_use_the_shared_theme_and_follow_theme_changes(self):
        self.add_days()
        html = self.page()
        self.assertIn("js/chart-theme", html)
        self.assertEqual(html.count("SlopelogCharts.register(chart"), 2)
        self.assertIn("new CustomEvent('sl:themechange')", html)
        theme = (Path(settings.BASE_DIR) / "static/js/chart-theme.js").read_text()
        self.assertIn("addEventListener('sl:themechange'", theme)

    def test_charts_have_labels_and_text_alternatives(self):
        self.add_days()
        main = self.main()
        canvases = re.findall(r"<canvas[^>]*>", main)
        self.assertEqual(len(canvases), 2)
        for canvas in canvases:
            self.assertIn('role="img"', canvas)
            self.assertIn("aria-label=", canvas)
        self.assertIn('id="weeklyDescentTable"', main)
        self.assertIn("Total descent", main)
        self.assertIn('<th scope="row">Verbier</th><td>8\u202f000 m</td>', main)

    def test_headings(self):
        self.add_days()
        html = self.page()
        self.assertEqual(len(re.findall(r"<h1\b", html)), 1)
        for title in ("Season totals", "Weekly Descent", "Descent by Area", "Favourite Resort", "Quick Actions"):
            self.assertRegex(html, rf"<h2[^>]*>(\s*<i[^>]*></i>)?\s*{title}")
        self.assertIn('id="aboutModal"', html)

    def test_deltas_are_not_colour_only(self):
        self.add_days(current=2, previous=1)
        main = self.main()
        self.assertIn("up vs last season by 15 May:", main)
        self.assertIn('<i class="bi bi-arrow-up" aria-hidden="true"></i>', main)

    def test_lower_and_equal_deltas(self):
        self.add_days(current=1, previous=2)
        main = self.main()
        self.assertIn("down vs last season by 15 May:", main)
        self.assertIn('<i class="bi bi-arrow-down" aria-hidden="true"></i>', main)
        # one ski area in both seasons
        self.assertIn("no change vs last season by 15 May:", main)

    def test_user_strings_are_escaped(self):
        name = "</script><img src=x onerror=alert(1)>"
        self.add_days(name=name)
        html = self.page()
        self.assertNotIn("<img src=x", html)
        self.assertIn("&lt;/script&gt;&lt;img src=x onerror=alert(1)&gt;", html)
        self.assertIn("\\u003C/script\\u003E\\u003Cimg src=x", html)

    def test_empty_state(self):
        html = self.page()
        self.assertIn("No activities yet", html)
        self.assertIn('id="aboutModal"', html)
        self.assertNotIn("<canvas", html)
        self.assertEqual(len(re.findall(r"<h1\b", html)), 1)
