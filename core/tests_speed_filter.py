"""Speeds are stored in m/s; every template that prints one next to "km/h" must convert with |kmh."""

import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from activities.tests.test_activity_detail_page import make_activity, make_lap
from core.models import UserProfile
from core.templatetags.custom_filters import kmh

TEMPLATES = Path(settings.BASE_DIR) / "core" / "templates"
# The summary email's avg/max speed context vars are already km/h.
KMH_CONTEXT_TEMPLATES = {"emails/activity_summary.html"}
SPEED_EXPR = re.compile(r"\{\{\s*([\w.]*_speed)\b([^}]*)\}\}")


class KmhFilterTests(SimpleTestCase):
    def test_converts_m_per_s_to_km_per_h(self):
        self.assertEqual(kmh(10), 36.0)
        self.assertAlmostEqual(kmh(22.22), 79.992)

    def test_accepts_numeric_strings(self):
        self.assertEqual(kmh("10"), 36.0)

    def test_none_and_empty_string_give_empty_string(self):
        self.assertEqual(kmh(None), "")
        self.assertEqual(kmh(""), "")

    def test_non_number_does_not_raise(self):
        self.assertEqual(kmh("fast"), "")
        self.assertEqual(kmh([1, 2]), "")


class ActivityDetailSpeedRenderingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = User.objects.create_user("alice", "alice@example.com", "pw")
        UserProfile.objects.create(user=cls.alice, profile_confirmed=True)

    def test_max_speed_renders_in_km_per_h(self):
        activity = make_activity(self.alice, 9101)
        activity.max_speed = 22.22  # 80 km/h
        activity.avg_speed = 5.0  # 18.0 km/h
        activity.save()
        make_lap(activity, 1, activity.start_time)  # lap max_speed=10.0 -> 36 km/h

        self.client.force_login(self.alice)
        html = self.client.get(reverse("activity_detail", args=[activity.id])).content.decode()

        self.assertIn("80 <small>km/h</small>", html)
        self.assertIn("18.0 <small>km/h</small>", html)
        self.assertIn("36 km/h", html)
        self.assertNotIn("22 <small>km/h</small>", html)


class SpeedTemplatesUseKmhFilterTests(SimpleTestCase):
    def test_speed_expressions_next_to_km_h_use_kmh_filter(self):
        offenders = []
        for path in sorted(TEMPLATES.rglob("*.html")):
            relative = path.relative_to(TEMPLATES).as_posix()
            if relative in KMH_CONTEXT_TEMPLATES:
                continue
            for number, line in enumerate(path.read_text().splitlines(), start=1):
                if "km/h" not in line:
                    continue
                for match in SPEED_EXPR.finditer(line):
                    if "|kmh" not in match.group(2):
                        offenders.append(f"{relative}:{number}: {match.group(0)}")
        self.assertEqual(offenders, [], "speed printed as km/h without |kmh (values are m/s)")

    def test_scan_finds_the_activity_detail_speed_expressions(self):
        # Guards against the scan silently matching nothing.
        template = (TEMPLATES / "activities" / "activity_detail.html").read_text()
        found = [m.group(0) for line in template.splitlines() if "km/h" in line for m in SPEED_EXPR.finditer(line)]
        self.assertEqual(len(found), 3)
        self.assertTrue(all("|kmh" in expr for expr in found), found)
