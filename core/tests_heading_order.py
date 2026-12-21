"""Heading levels in page templates step down by at most one (axe `heading-order`)."""

import re
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase

TEMPLATES = Path(settings.BASE_DIR) / "core/templates"

PAGES = [
    "account/profile.html",
    "activities/activity_list.html",
    "activities/insights.html",
    "activities/lift_insights.html",
    "activities/piste_insights.html",
    "activities/ski_area_completeness_all.html",
    "activities/ski_area_completeness_detail.html",
    "activities/ski_area_piste_completeness_all.html",
    "activities/ski_area_piste_completeness_detail.html",
    "admin/membership.html",
    "cost/season_pass_detail.html",
    "premium/premium_info.html",
    "trips/trip_detail.html",
    "trips/trip_list.html",
]
CARD = "activities/activity_card.html"


class HeadingLevels(HTMLParser):
    def __init__(self):
        super().__init__()
        self.levels = []

    def handle_starttag(self, tag, attrs):
        if len(tag) == 2 and tag[0] == "h" and tag[1] in "123456":
            self.levels.append(int(tag[1]))


def heading_levels(html):
    parser = HeadingLevels()
    parser.feed(html)
    parser.close()
    return parser.levels


class HeadingOrderTests(SimpleTestCase):
    def assert_no_skipped_level(self, levels, name):
        previous = 1
        for level in levels:
            self.assertLessEqual(level, previous + 1, "%s: h%d follows h%d in %s" % (name, level, previous, levels))
            previous = level

    def test_page_templates(self):
        for name in PAGES:
            with self.subTest(template=name):
                levels = heading_levels((TEMPLATES / name).read_text())
                self.assert_no_skipped_level(levels, name)
                self.assertEqual(levels.count(1), 1)

    def test_activity_card_levels(self):
        activity = SimpleNamespace(id=1, name="Ski day", timezone="UTC", total_descent=0.0, total_distance_km=0.0)
        for context, level, parents in [({}, 2, []), ({"heading_level": 3}, 3, [2])]:
            with self.subTest(level=level):
                levels = heading_levels(render_to_string(CARD, {"activity": activity, **context}))
                self.assertEqual(levels, [level])
                self.assert_no_skipped_level(parents + levels, CARD)

    def test_activity_card_includes_pass_the_level(self):
        # The trip page shows the cards under its "Activities" h2; the activity list directly under its h1.
        includes = re.findall(
            r"{%\s*include\s+['\"]" + re.escape(CARD) + r"['\"].*?%}",
            (TEMPLATES / "trips/trip_detail.html").read_text(),
        )
        self.assertTrue(includes)
        for include in includes:
            self.assertRegex(include, r"\bheading_level=3\b")
        self.assertNotIn("heading_level", (TEMPLATES / "activities/activity_list.html").read_text())
