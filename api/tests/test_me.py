from datetime import date, datetime
from datetime import timezone as dt_timezone
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from activities.models import PolarConnection
from activities.sources import ensure_source
from core.models import UserProfile

from .support import make_activity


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
        a = User.objects.create_user("a@example.com", "a@example.com", first_name="Ann", last_name="Ski", is_staff=True)
        UserProfile.objects.create(user=a, dark_mode=True, timezone="Europe/Zurich", beta_tester=True, is_premium=True)
        b = User.objects.create_user("bee", "b@example.com")
        UserProfile.objects.create(user=b)
        expected_a = {
            "id": a.pk,
            "display_name": "Ann Ski",
            "theme": "dark",
            "time_zone": "Europe/Zurich",
            "flags": {"beta_tester": True, "staff": True},
            "polar": "off",
            "current_season": "2025-2026",
            "read_again": False,
            "polar_days": False,
        }
        expected_b = {
            "id": b.pk,
            "display_name": "bee",
            "theme": "light",
            "time_zone": "UTC",
            "flags": {"beta_tester": False, "staff": False},
            "polar": "off",
            "current_season": "2025-2026",
            "read_again": False,
            "polar_days": False,
        }
        with patch("django.utils.timezone.localdate", return_value=date(2026, 1, 10)):
            self.assertEqual(self.get(a).json(), expected_a)
            self.assertEqual(self.get(b).json(), expected_b)

    def test_polar(self):
        user = User.objects.create_user("p")
        other = User.objects.create_user("q")
        settings = {"POLAR_CLIENT_ID": "invented-id", "POLAR_CLIENT_SECRET": "invented"}
        now = datetime(2026, 1, 10, tzinfo=dt_timezone.utc)
        PolarConnection.objects.create(user=other, access_token="a", refresh_token="r", expires_at=now)
        for missing in settings:
            with self.subTest(missing=missing), override_settings(**{**settings, missing: ""}):
                self.assertEqual(self.get(other).json()["polar"], "off")
        with override_settings(**settings):
            self.assertEqual(self.get(user).json()["polar"], "available")
            row = PolarConnection.objects.create(user=user, access_token="a", refresh_token="r", expires_at=now)
            self.assertEqual(self.get(user).json()["polar"], "connected")
            row.reconnect = True
            row.save(update_fields=["reconnect"])
            self.assertEqual(self.get(user).json()["polar"], "available")

    def test_polar_days(self):
        user, other = User.objects.create_user("p"), User.objects.create_user("q")
        ensure_source(make_activity(other), "polar", "other", canonical=True)
        # A copy that is only attached to a day from Strava shows nothing of Polar
        day = make_activity(user)
        ensure_source(day, "strava", "1", canonical=True)
        ensure_source(day, "polar", "copy")
        self.assertIs(self.get(user).json()["polar_days"], False)
        ensure_source(make_activity(user), "polar", "mine", canonical=True)
        # Without the settings, and with them but no connection
        self.assertIs(self.get(user).json()["polar_days"], True)
        with override_settings(POLAR_CLIENT_ID="invented-id", POLAR_CLIENT_SECRET="invented"):
            self.assertIs(self.get(user).json()["polar_days"], True)

    def test_one_query_for_the_polar_days(self):
        user = User.objects.create_user("r")
        UserProfile.objects.create(user=user)
        ensure_source(make_activity(user), "polar", "mine", canonical=True)
        with CaptureQueriesContext(connection) as queries:
            self.get(user)
        asked = [q["sql"] for q in queries if "activities_activitysource" in q["sql"]]
        self.assertEqual(len(asked), 1)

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

    @override_settings(PREMIUM_ENABLED=True)
    def test_the_season_and_the_days_are_those_of_the_users_date(self):
        # 1 July, 01:00 in Auckland; 30 June, 15:00 in Zurich
        now = datetime(2026, 6, 30, 13, tzinfo=dt_timezone.utc)
        for zone, season in (("Pacific/Auckland", "2026-2027"), ("Europe/Zurich", "2025-2026")):
            with self.subTest(zone=zone):
                user = User.objects.create_user(zone)
                UserProfile.objects.create(user=user, timezone=zone)
                # 30 June 12:30 UTC is already July in Auckland; 1 May is last season in both zones
                for start in (datetime(2026, 6, 30, 12, 30, tzinfo=dt_timezone.utc), now.replace(month=5, day=1)):
                    make_activity(user, start_time=start, timestamp=start, timezone=zone)
                client = Client()
                client.force_login(user)
                with (
                    override_settings(NEW_CLIENT_USER_IDS=frozenset({user.pk})),
                    patch("django.utils.timezone.now", return_value=now),
                ):
                    me = client.get("/api/v1/me").json()
                    days = client.get("/api/v1/days").json()

                self.assertEqual(me["current_season"], season)
                self.assertEqual({day["date"][:7] for day in days["items"]}, self.months(zone))

    def months(self, zone):
        """The months of the days listed: Auckland's new season holds only the July day."""
        return {"2026-07"} if zone == "Pacific/Auckland" else {"2026-05", "2026-06"}


@override_settings(NEW_CLIENT_ENABLED=True, POLAR_CLIENT_ID="invented", POLAR_CLIENT_SECRET="invented-secret")
class PolarStateTests(TestCase):
    def setUp(self):
        self.user, other = User.objects.create_user("u"), User.objects.create_user("o")
        self.enterContext(override_settings(NEW_CLIENT_USER_IDS=frozenset({self.user.pk})))
        self.client.force_login(self.user)
        PolarConnection.objects.create(user=other, access_token="a", refresh_token="r", expires_at=timezone.now())

    def state(self):
        return self.client.get("/api/v1/me").json()["polar"]

    def test_polar(self):
        self.assertEqual(self.state(), "available")  # somebody else's connection
        row = PolarConnection.objects.create(
            user=self.user, access_token="a", refresh_token="r", expires_at=timezone.now()
        )
        self.assertEqual(self.state(), "connected")
        row.reconnect = True
        row.save(update_fields=["reconnect"])
        self.assertEqual(self.state(), "connected")
        for settings in ({"POLAR_CLIENT_ID": ""}, {"POLAR_CLIENT_SECRET": ""}):
            with self.subTest(settings), override_settings(**settings):
                self.assertEqual(self.state(), "off")
