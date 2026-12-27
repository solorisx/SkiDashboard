"""The credit for Polar in the footer of the current pages (ADR-0019, "Naming Polar")."""

from django.contrib.auth.models import AnonymousUser, User
from django.db import connection
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities.sources import ensure_source
from api.tests.support import make_activity

LINE = "With data from Polar."


class PolarCredit(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("p@example.com", "p@example.com")
        self.day = make_activity(self.user)
        self.client.force_login(self.user)

    def lines(self, name="activity_list"):
        response = self.client.get(reverse(name))
        self.assertEqual(response.status_code, 200)
        return response.content.decode().count(LINE)

    def test_once_with_a_polar_day_also_without_the_settings_and_a_connection(self):
        ensure_source(self.day, "polar", "invented", canonical=True)
        for name in ("home", "activity_list", "lift_ride_list_all"):
            with self.subTest(page=name):
                self.assertEqual(self.lines(name), 1)

    def test_an_attached_copy_and_another_users_day_give_none(self):
        ensure_source(self.day, "strava", "1", canonical=True)
        ensure_source(self.day, "polar", "copy")
        other = User.objects.create_user("q@example.com", "q@example.com")
        ensure_source(make_activity(other), "polar", "other", canonical=True)
        self.assertEqual(self.lines(), 0)

    def test_signed_out_is_neither_shown_nor_asked(self):
        ensure_source(self.day, "polar", "invented", canonical=True)
        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        with CaptureQueriesContext(connection) as queries:
            footer = render_to_string("base/footer.html", request=request)
        self.assertNotIn(LINE, footer)
        self.assertEqual([q for q in queries if "activities_activitysource" in q["sql"]], [])

    def test_asked_once_and_only_where_the_footer_is(self):
        ensure_source(self.day, "polar", "invented", canonical=True)
        with CaptureQueriesContext(connection) as queries:
            self.lines()
        self.assertEqual(len([q for q in queries if "activities_activitysource" in q["sql"]]), 1)
