from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from activities.activity_parser import ActivityParser
from activities.models import Activity, ActivitySource
from activities.sources import backfill_strava_sources, ensure_source

User = get_user_model()


def make_activity(user, strava_id=None, **kwargs):
    now = timezone.now()
    return Activity.objects.create(
        user=user,
        strava_id=strava_id,
        name="x",
        timestamp=now,
        start_time=now,
        total_elapsed_time=timedelta(hours=1),
        total_timer_time=timedelta(hours=1),
        total_distance=1000.0,
        start_position=Point(8.0, 46.0),
        sport_profile_name="Ski",
        **kwargs,
    )


class ConstraintTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        self.activity = make_activity(self.user, 1)

    def create(self, **kwargs):
        defaults = dict(activity=self.activity, user=self.user, provider="strava", external_id="1")
        defaults.update(kwargs)
        with transaction.atomic():
            return ActivitySource.objects.create(**defaults)

    def test_unique_external_id_per_user_and_provider(self):
        self.create()
        other = make_activity(self.user, 2)
        with self.assertRaises(IntegrityError):
            self.create(activity=other)
        self.create(activity=other, provider="file")  # other provider is fine
        self.create(activity=other, external_id="2")

    def test_one_canonical_per_activity(self):
        self.create(canonical=True)
        with self.assertRaises(IntegrityError):
            self.create(provider="file", external_id="f", canonical=True)
        self.create(provider="file", external_id="f")  # non-canonical is fine

    def test_cascade_on_activity_delete(self):
        self.create()
        self.activity.delete()
        self.assertEqual(ActivitySource.objects.count(), 0)


class BackfillTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")

    def test_backfill_creates_canonical_rows_and_is_idempotent(self):
        processed = timezone.now()
        a1 = make_activity(self.user, 100, processed_on=processed)
        a2 = make_activity(self.user, 101)
        make_activity(self.user, None)  # no strava_id: skipped
        self.assertEqual(backfill_strava_sources(Activity, ActivitySource, batch_size=1), 2)
        self.assertEqual(backfill_strava_sources(Activity, ActivitySource), 0)
        self.assertEqual(ActivitySource.objects.count(), 2)
        s1 = a1.sources.get()
        self.assertEqual((s1.provider, s1.external_id, s1.canonical), ("strava", "100", True))
        self.assertEqual(s1.user_id, self.user.id)
        self.assertEqual(s1.imported_on, a1.created_on)
        self.assertEqual(s1.last_synced_on, processed)
        self.assertIsNone(a2.sources.get().last_synced_on)

    def test_backfill_skips_activities_with_strava_source(self):
        activity = make_activity(self.user, 5)
        ensure_source(activity, "strava", "5", canonical=True)
        self.assertEqual(backfill_strava_sources(Activity, ActivitySource), 0)

    def test_backfill_skips_activities_with_other_canonical_source(self):
        activity = make_activity(self.user, 6)
        ensure_source(activity, "file", "f", canonical=True)
        out = StringIO()
        call_command("backfill_activity_sources", "--dry-run", stdout=out)
        self.assertEqual(out.getvalue().strip(), "0")
        self.assertEqual(backfill_strava_sources(Activity, ActivitySource), 0)
        self.assertFalse(activity.sources.filter(provider="strava").exists())

    def test_backfill_adds_strava_source_beside_non_canonical_file_source(self):
        activity = make_activity(self.user, 8)
        file_source = ensure_source(activity, "file", "f")
        self.assertEqual(backfill_strava_sources(Activity, ActivitySource), 1)
        strava = activity.sources.get(provider="strava")
        self.assertEqual((strava.external_id, strava.canonical), ("8", True))
        file_source.refresh_from_db()
        self.assertEqual((file_source.external_id, file_source.canonical), ("f", False))
        self.assertEqual(activity.sources.count(), 2)

    def test_command(self):
        make_activity(self.user, 7)
        out = StringIO()
        call_command("backfill_activity_sources", "--dry-run", stdout=out)
        self.assertEqual(out.getvalue().strip(), "1")
        self.assertEqual(ActivitySource.objects.count(), 0)
        out = StringIO()
        call_command("backfill_activity_sources", stdout=out)
        self.assertEqual(out.getvalue().strip(), "1")
        self.assertEqual(ActivitySource.objects.count(), 1)
        out = StringIO()
        call_command("backfill_activity_sources", stdout=out)
        self.assertEqual(out.getvalue().strip(), "0")


class EnsureSourceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        self.activity = make_activity(self.user, 1)

    def test_creates_then_reuses(self):
        first = ensure_source(self.activity, "strava", "1", canonical=True)
        second = ensure_source(self.activity, "strava", "1", canonical=True)
        self.assertEqual(first.pk, second.pk)
        self.assertTrue(second.canonical)
        self.assertIsNotNone(second.last_synced_on)
        self.assertEqual(ActivitySource.objects.count(), 1)

    def test_canonical_never_demotes_or_duplicates(self):
        canonical = ensure_source(self.activity, "strava", "1", canonical=True)
        other = ensure_source(self.activity, "file", "f", canonical=True)
        self.assertFalse(other.canonical)
        ensure_source(self.activity, "strava", "1")  # canonical=False must not demote
        canonical.refresh_from_db()
        self.assertTrue(canonical.canonical)

    def test_non_canonical_default(self):
        self.assertFalse(ensure_source(self.activity, "file", "f").canonical)

    def test_user_follows_activity(self):
        source = ensure_source(self.activity, "strava", "1", canonical=True)
        new_owner = User.objects.create_user("b", "b@example.com")
        self.activity.user = new_owner
        self.activity.save()
        again = ensure_source(self.activity, "strava", "1", canonical=True)
        self.assertEqual(again.pk, source.pk)
        self.assertEqual(again.user_id, new_owner.id)


class DualWriteTests(TestCase):
    def test_process_strava_activity_writes_one_source_on_reimport(self):
        user = User.objects.create_user("a", "a@example.com")
        now = timezone.now()
        strava_activity = SimpleNamespace(
            name="Day",
            type="AlpineSki",
            start_date_local=now.replace(tzinfo=None),
            start_date=now,
            timezone="(GMT+01:00) Europe/Zurich",
            map=SimpleNamespace(summary_polyline=None),
            elapsed_time=3600,
            moving_time=3000,
            distance=1000.0,
            total_elevation_gain=100.0,
            average_speed=5.0,
            max_speed=10.0,
            calories=100.0,
            average_heartrate=100,
            max_heartrate=150,
            device_name="watch",
        )
        streams = {
            "latlng": SimpleNamespace(data=[(46.0, 8.0)]),
            "time": SimpleNamespace(data=[0]),
            "distance": SimpleNamespace(data=[0.0]),
        }
        parser = ActivityParser()
        with (
            patch.object(parser, "get_closest_aerialway", return_value=None),
            patch.object(parser, "get_ski_area", return_value=None),
            patch.object(parser, "split_activity"),
            patch.object(parser, "_process_lift_rides"),
        ):
            for update in (False, True):
                activity, _ = parser._process_strava_activity(strava_activity, streams, user, "4242", update)
        source = activity.sources.get()
        self.assertEqual((source.provider, source.external_id, source.canonical), ("strava", "4242", True))
        self.assertEqual(source.user_id, user.id)
        self.assertEqual(ActivitySource.objects.count(), 1)


class MigrationTests(TransactionTestCase):
    def test_backfill_migration_and_reverse(self):
        executor = MigrationExecutor(connection)
        executor.migrate([("activities", "0026_stravasyncsettings_run_status")])
        old_apps = executor.loader.project_state([("activities", "0026_stravasyncsettings_run_status")]).apps
        OldActivity = old_apps.get_model("activities", "Activity")
        OldUser = old_apps.get_model("auth", "User")
        user = OldUser.objects.create(username="m", email="m@example.com")
        now = timezone.now()
        common = dict(
            user=user,
            name="x",
            timestamp=now,
            start_time=now,
            total_elapsed_time=timedelta(hours=1),
            total_timer_time=timedelta(hours=1),
            total_distance=1.0,
            start_position=Point(8.0, 46.0),
            sport_profile_name="Ski",
        )
        with_id = OldActivity.objects.create(strava_id=900, **common)
        OldActivity.objects.create(strava_id=None, **common)

        executor = MigrationExecutor(connection)
        executor.migrate([("activities", "0028_backfill_strava_sources")])
        new_apps = executor.loader.project_state([("activities", "0028_backfill_strava_sources")]).apps
        Source = new_apps.get_model("activities", "ActivitySource")
        source = Source.objects.get()
        self.assertEqual((source.activity_id, source.external_id, source.canonical), (with_id.id, "900", True))

        executor = MigrationExecutor(connection)
        executor.migrate([("activities", "0026_stravasyncsettings_run_status")])
        self.assertNotIn("activities_activitysource", connection.introspection.table_names())

        executor = MigrationExecutor(connection)  # leave the schema at head for later tests
        executor.migrate(executor.loader.graph.leaf_nodes())
