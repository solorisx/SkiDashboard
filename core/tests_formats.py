"""Alpine date, time and number formats (core/templatetags/sl_format.py)."""

import re
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.template import Context, Template
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from djmoney.money import Money

from activities.tests.helpers import make_activity
from core.models import UserProfile
from core.templatetags.custom_filters import format_money
from core.templatetags.sl_format import num
from cost.models import SeasonPass
from osm.models import SkiArea

NNBSP = "\u202f"
TEMPLATES = Path(settings.BASE_DIR) / "core" / "templates"
MORNING = datetime(2026, 12, 21, 9, 30, tzinfo=dt_timezone.utc)


def render(source, **context):
    return Template("{% load tz sl_format %}" + source).render(Context(context))


@override_settings(TIME_ZONE="UTC")
class DateFilterTests(SimpleTestCase):
    def setUp(self):
        timezone.deactivate()

    def test_formats(self):
        for name, expected in [
            ("sl_date", "21 Dec 2026"),
            ("sl_datetime", "21 Dec 2026, 09:30"),
            ("sl_short_date", "21.12.2026"),
            ("sl_time", "09:30"),
            ("sl_day_month", "21 Dec"),
        ]:
            with self.subTest(name):
                self.assertEqual(render("{{ when|%s }}" % name, when=MORNING), expected)

    def test_follows_the_active_time_zone(self):
        late = datetime(2026, 1, 9, 23, 30, tzinfo=dt_timezone.utc)
        for source, expected in [
            ("{{ when|sl_date }}", "10 Jan 2026"),
            ("{{ when|sl_datetime }}", "10 Jan 2026, 08:30"),
            ("{{ when|sl_short_date }}", "10.01.2026"),
            ("{{ when|sl_time }}", "08:30"),
            ("{{ when|sl_day_month }}", "10 Jan"),
        ]:
            with self.subTest(source):
                self.assertEqual(
                    render('{% timezone "Asia/Tokyo" %}' + source + "{% endtimezone %}", when=late), expected
                )

    def test_plain_dates_and_missing_values(self):
        self.assertEqual(render("{{ when|sl_date }}", when=MORNING.date()), "21 Dec 2026")
        self.assertEqual(render("{{ when|sl_date }}", when=None), "")


class NumberFilterTests(SimpleTestCase):
    def test_groups_thousands(self):
        self.assertEqual(num(45230), f"45{NNBSP}230")
        self.assertEqual(num(-1234.56, 1), f"-1{NNBSP}234.6")
        self.assertEqual(num(999), "999")
        self.assertEqual(num(Decimal("1234567.5"), 2), f"1{NNBSP}234{NNBSP}567.50")

    def test_rounds_like_floatformat(self):
        self.assertEqual(num(2.5), "3")
        self.assertEqual(num(-0.2), "0")

    def test_keeps_an_explicit_plus_sign(self):
        self.assertEqual(num("+8451.0"), f"+8{NNBSP}451")
        self.assertEqual(num("+12.5", 1), "+12.5")

    def test_not_a_number_is_empty(self):
        for value in (None, "", "abc", float("nan"), float("inf"), object()):
            with self.subTest(value=value):
                self.assertEqual(num(value), "")

    def test_in_a_template(self):
        self.assertEqual(render("{{ value|num:1 }}", value=1000), f"1{NNBSP}000.0")

    def test_money_uses_the_same_separator(self):
        self.assertEqual(format_money(Money("1234.5", "CHF")), f"CHF 1{NNBSP}234.50")
        self.assertEqual(format_money({"amount": 1500.0, "currency": "CHF"}), f"CHF 1{NNBSP}500.00")
        self.assertEqual(format_money(None), "")


class NoLegacyFormatTests(SimpleTestCase):
    def test_templates_use_the_shared_filters(self):
        legacy = re.compile(r"DATE_FORMAT|DATETIME_FORMAT|[\"']M d, Y[\"']|[\"']M j, Y|[\"']F j, Y[\"']")
        offenders = []
        for path in TEMPLATES.rglob("*.html"):
            relative = path.relative_to(TEMPLATES).as_posix()
            if relative.startswith("admin/") or relative == "emails/activity_summary.html":
                continue
            for number, line in enumerate(path.read_text().splitlines(), 1):
                if legacy.search(line):
                    offenders.append(f"{relative}:{number}")
        self.assertEqual(offenders, [])


class GroupedPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.create(user=self.user, profile_confirmed=True)
        self.client.force_login(self.user)
        now = timezone.now() - timedelta(hours=1)
        self.activity = make_activity(self.user, now, 1)
        self.activity.total_descent = 45230
        self.activity.ski_area = SkiArea.objects.create(osm_id=1, name="Home Area")
        self.activity.save()
        today = timezone.localdate()
        SeasonPass.objects.create(
            user=self.user,
            skiarea=self.activity.ski_area,
            valid_from=today - timedelta(days=30),
            valid_until=today + timedelta(days=30),
            price=Money(1200, "CHF"),
        )

    def test_dashboard(self):
        response = self.client.get("/home/")
        self.assertContains(response, f'id="kpiDescent">45{NNBSP}230<')
        self.assertContains(response, f"<td>45{NNBSP}230 m</td>")  # hidden descent-by-area table
        self.assertContains(response, "SlopelogFormat.number(current.get(week) || 0)")
        self.assertContains(response, f"CHF 1{NNBSP}200.00<small>/day</small>")

    def test_season_pass_list(self):
        UserProfile.objects.filter(user=self.user).update(is_premium=True)  # season passes are a premium page
        response = self.client.get(reverse("cost_home"))
        # Price and cost per day
        self.assertContains(response, f'<span class="metric-value">CHF 1{NNBSP}200.00</span>', count=2)

    def test_legal_pages_date(self):
        today = timezone.localdate()
        for name in ("privacy_policy", "terms_of_service"):
            with self.subTest(name):
                self.assertContains(self.client.get(reverse(name)), f"Last Updated: {today.day} {today:%B %Y}")

    def test_activity_detail(self):
        response = self.client.get(reverse("activity_detail", args=[self.activity.id]))
        self.assertContains(response, f'<dd class="stats-card-value">45{NNBSP}230 <small>m</small></dd>')

    def test_insights(self):
        response = self.client.get(reverse("activity_insights"))
        self.assertContains(response, f'<div class="fs-5 fw-bold">45{NNBSP}230m</div>')
        # Values read by scripts stay ungrouped
        self.assertNotRegex(response.content.decode(), f'data-[a-z-]+="[^"]*{NNBSP}')


class FirstProfileVisitTests(TestCase):
    def test_first_visit_has_cancel_and_the_usual_submit_label(self):
        user = User.objects.create_user("new", "new@example.com", "pw")
        UserProfile.objects.create(user=user, profile_confirmed=False)
        self.client.force_login(user)

        response = self.client.get(reverse("profile_management"))

        self.assertContains(response, "Welcome to SlopeLog!")
        self.assertContains(response, f'<a href="{reverse("home")}" class="btn btn-secondary">')
        self.assertContains(response, "Save Settings")
        self.assertNotContains(response, "Confirm &amp; Continue")
        self.assertNotContains(response, "Confirm & Continue")
