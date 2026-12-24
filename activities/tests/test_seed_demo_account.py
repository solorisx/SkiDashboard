import os
from datetime import date
from io import StringIO
from unittest.mock import patch

import requests
from celery.app.task import Task
from django.apps import apps
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings

from activities.management.commands.seed_demo_account import EMAIL, THEME_EMAIL
from activities.models import Activity, LiftRide, Trip
from activities.utils.completeness import calculate_ski_area_completeness
from activities.utils.seasons import local_date
from cost.models import SeasonPass
from osm.models import Piste, SkiArea

COMMAND = "activities.management.commands.seed_demo_account"


def _seed(password=None):
    out = StringIO()
    with patch.dict(os.environ):
        os.environ.pop("DEMO_PASSWORD", None)
        if password is not None:
            os.environ["DEMO_PASSWORD"] = password
        call_command("seed_demo_account", stdout=out)
    return out.getvalue()


def _snapshot():
    """Every row of every table."""
    with connection.cursor() as cursor:
        tables = sorted(connection.introspection.table_names(cursor))
        rows = {}
        for table in tables:
            cursor.execute(f"SELECT t::text FROM {connection.ops.quote_name(table)} AS t")
            rows[table] = sorted(row[0] for row in cursor.fetchall())
    return rows


class SeedDemoAccountTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cache.clear()  # lift graphs are cached
        cls.output = _seed()
        cls.user = get_user_model().objects.get(email=EMAIL)

    def setUp(self):
        cache.clear()

    def test_account(self):
        self.assertEqual(get_user_model().objects.count(), 2)
        self.assertFalse(self.user.is_staff or self.user.is_superuser)
        self.assertEqual(self.user.userprofile.timezone, "Europe/Zurich")
        self.assertTrue(self.user.emailaddress_set.get(email=EMAIL).verified)
        self.assertFalse(self.user.has_usable_password())
        theme = get_user_model().objects.get(email=THEME_EMAIL)
        self.assertEqual(self.output.splitlines()[-1], f"{self.user.pk},{theme.pk}")
        self.assertTrue(theme.userprofile.profile_confirmed)
        self.assertTrue(theme.emailaddress_set.get(email=THEME_EMAIL).verified)
        self.assertFalse(theme.has_usable_password() or Activity.objects.filter(user=theme).exists())

    def test_days_and_trips(self):
        days = sorted(local_date(a) for a in Activity.objects.filter(user=self.user))
        self.assertEqual(len(days), 8)
        self.assertEqual({day.year if day.month >= 7 else day.year - 1 for day in days}, {2024, 2025})
        self.assertEqual(Trip.objects.filter(user=self.user).count(), 6)

    def _lifts_on(self, day):
        rides = LiftRide.objects.filter(lap__activity__user=self.user).select_related("lap__activity")
        return {ride.aerialway_id for ride in rides if local_date(ride.lap.activity) == day}

    def _lifts_before(self, day):
        rides = LiftRide.objects.filter(lap__activity__user=self.user, lap__activity__start_time__date__lt=day)
        return set(rides.values_list("aerialway_id", flat=True))

    def test_kinds_of_day(self):
        new = self._lifts_on(date(2026, 1, 10)) - self._lifts_before(date(2026, 1, 10))
        self.assertEqual(len(new), 1)
        self.assertEqual(self._lifts_on(date(2026, 1, 11)) - self._lifts_before(date(2026, 1, 11)), set())
        areas = set(
            SkiArea.objects.filter(ways__aerialway__in=self._lifts_on(date(2026, 3, 7))).values_list("name", flat=True)
        )
        self.assertEqual(areas, {"Fictive Peak", "Fictive Far"})
        activities = Activity.objects.filter(user=self.user)
        outside = [a for a in activities if a.ski_area_id is None]
        self.assertEqual([local_date(a) for a in outside], [date(2026, 3, 14)])

    def test_piste_signs(self):
        signs = set(Piste.objects.values_list("ref", "piste_difficulty"))
        self.assertLessEqual({("12", "intermediate"), ("3", "easy"), ("", "novice")}, signs)
        # Some pistes have neither, as in OpenStreetMap
        self.assertTrue(Piste.objects.filter(piste_difficulty__isnull=True).exists())

    def test_completeness(self):
        for name, ridden, total in (("Fictive Far", 1, 1), ("Fictive Peak", 4, 6)):
            result = calculate_ski_area_completeness(self.user, SkiArea.objects.get(name=name), force_calc=True)
            self.assertEqual((result["total_ridden"], result["total_available"]), (ridden, total), name)

    def test_season_pass(self):
        season_pass = SeasonPass.objects.get(user=self.user)
        self.assertEqual(season_pass.skiarea.name, "Fictive Peak")
        self.assertEqual((season_pass.valid_from, season_pass.valid_until), (date(2025, 11, 1), date(2026, 4, 30)))
        self.assertEqual(season_pass.covered_activities().count(), 4)

    def test_day_costs_reflect_the_pass(self):
        covered = set(SeasonPass.objects.get(user=self.user).covered_activities().values_list("pk", flat=True))
        activities = Activity.objects.filter(user=self.user, ski_area__isnull=False)
        costs = {(a.pk in covered, a.cost.amount) for a in activities}
        self.assertEqual(costs, {(True, 0), (False, 75)})

    def test_second_run_changes_nothing(self):
        before = _snapshot()
        with self.captureOnCommitCallbacks() as callbacks:
            output = _seed()
        self.assertEqual(callbacks, [])
        self.assertEqual(output, self.output)
        self.assertEqual(_snapshot(), before)

    def test_password(self):
        before = _snapshot()
        _seed("first-Demo-pass-1")
        _seed("second-Demo-pass-2")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("second-Demo-pass-2"))
        self.assertTrue(get_user_model().objects.get(email=THEME_EMAIL).check_password("second-Demo-pass-2"))
        after = _snapshot()
        self.assertEqual([t for t in before if before[t] != after[t]], ["auth_user"])
        password = self.user.password
        self.assertNotIn("Demo-pass", _seed())
        self.user.refresh_from_db()
        self.assertEqual(self.user.password, password)


class SeedDemoAccountIsolationTest(TransactionTestCase):
    """With real commits: the callbacks of the import must run while the command still blocks side effects."""

    def test_nothing_leaves(self):
        cache.clear()
        mail.outbox = []
        # Recorded outside the command's own blocking: whatever runs after it lands here
        with patch.object(Task, "apply_async") as task, patch.object(requests.Session, "request") as http:
            _seed()
        self.assertEqual((task.call_count, http.call_count, len(mail.outbox)), (0, 0, 0))


class SeedDemoAccountRefusalTest(TestCase):
    def assert_refused(self, message):
        before = _snapshot()
        with self.assertRaisesMessage(CommandError, message):
            _seed()
        self.assertEqual(_snapshot(), before)

    @override_settings(ON_CLOUD=True)
    def test_on_cloud(self):
        self.assert_refused("cloud")

    def test_with_ski_areas(self):
        SkiArea.objects.create(osm_id=1, name="Elsewhere")
        self.assert_refused("without ski areas")

    def test_failure_writes_nothing(self):
        cache.clear()
        with patch(f"{COMMAND}.recluster_user_trips", side_effect=ValueError("secret 46.5")):
            self.assert_refused("Seeding failed: ValueError")
        self.assertFalse(apps.get_model("osm", "Aerialway").objects.exists())
