from datetime import date
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from core.models import UserProfile


@override_settings(NEW_CLIENT_ENABLED=True)
class Me(TestCase):
    def get(self, user):
        client = Client(enforce_csrf_checks=True)
        client.force_login(user)
        with override_settings(NEW_CLIENT_USER_IDS=frozenset({user.pk})):
            response = client.get("/api/v1/me")
        self.assertEqual(response.status_code, 200)
        return response

    def test_own_values_only(self):
        a = User.objects.create_user("a@example.com", "a@example.com", first_name="Ann", last_name="Ski")
        UserProfile.objects.create(user=a, dark_mode=True, timezone="Europe/Zurich", beta_tester=True, is_premium=True)
        b = User.objects.create_user("bee", "b@example.com")
        UserProfile.objects.create(user=b)
        expected_a = {
            "id": a.pk,
            "display_name": "Ann Ski",
            "theme": "dark",
            "time_zone": "Europe/Zurich",
            "flags": {"beta_tester": True},
            "current_season": "2025-2026",
            "read_again": False,
        }
        expected_b = {
            "id": b.pk,
            "display_name": "bee",
            "theme": "light",
            "time_zone": "UTC",
            "flags": {"beta_tester": False},
            "current_season": "2025-2026",
            "read_again": False,
        }
        with patch("django.utils.timezone.localdate", return_value=date(2026, 1, 10)):
            self.assertEqual(self.get(a).json(), expected_a)
            self.assertEqual(self.get(b).json(), expected_b)

    def test_current_season_follows_the_season_start(self):
        default = User.objects.create_user("f")
        november = User.objects.create_user("g")
        UserProfile.objects.create(user=november, season_start_month=11, season_start_day=1)
        with patch("django.utils.timezone.localdate", return_value=date(2026, 10, 31)):
            self.assertEqual(self.get(default).json()["current_season"], "2026-2027")
            self.assertEqual(self.get(november).json()["current_season"], "2025-2026")

    def test_email_like_username_is_not_shown(self):
        user = User.objects.create_user("c@example.com", "c@example.com")
        self.assertEqual(self.get(user).json()["display_name"], "")

    def test_without_a_profile_writes_nothing(self):
        user = User.objects.create_user("d")
        with CaptureQueriesContext(connection) as queries:
            client = Client()
            client.force_login(user)
            login_queries = len(queries)
            with override_settings(NEW_CLIENT_USER_IDS=frozenset({user.pk})):
                response = client.get("/api/v1/me")
        writes = [q["sql"] for q in queries[login_queries:] if q["sql"].startswith(("INSERT", "UPDATE", "DELETE"))]
        self.assertEqual(writes, [])
        self.assertEqual((response.json()["theme"], response.json()["time_zone"]), ("light", "UTC"))
        self.assertFalse(UserProfile.objects.filter(user=user).exists())

    def test_sets_the_csrf_cookie(self):
        response = self.get(User.objects.create_user("e"))
        self.assertIn("csrftoken", response.cookies)
