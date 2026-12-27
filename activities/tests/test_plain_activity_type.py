"""Migration 0035 turns the stored text ``root='X'`` into ``X``."""

import io
from contextlib import redirect_stdout
from datetime import timedelta
from importlib import import_module

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

from activities.models import Activity

from .test_activity_sources import make_activity

User = get_user_model()
migration = import_module("activities.migrations.0035_plain_activity_type")

BEFORE = ("activities", "0034_keep_completeness_badges")
AFTER = ("activities", "0035_plain_activity_type")
CORRECTED = {"root='AlpineSki'": "AlpineSki", "root='Snowboard'": "Snowboard"}
KEPT = (None, "", "AlpineSki", "Snowboard", "Ski Touring", "root=''", "root='Snowboard' x", "xroot='Snowboard'")


def leaf_nodes():
    return MigrationExecutor(connection).loader.graph.leaf_nodes()


def run_update():
    """The number of rows the migration says it changed."""
    output = io.StringIO()
    with redirect_stdout(output):
        migration.store_plain_types(None, None)
    return int(output.getvalue().split()[0])


class PlainActivityTypeMigrationTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        self.modified_on = timezone.now() - timedelta(days=30)

    def create(self, *types):
        ids = [make_activity(self.user, type=value).pk for value in types]
        Activity.objects.filter(pk__in=ids).update(modified_on=self.modified_on)
        return ids

    def stored(self, ids):
        rows = dict(Activity.objects.filter(pk__in=ids).values_list("pk", "type"))
        return [rows[pk] for pk in ids]

    def test_applying_the_migration_corrects_old_rows_only(self):
        MigrationExecutor(connection).migrate([BEFORE])
        # To the newest, not to AFTER: later tests need the tables of today
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(leaf_nodes()))
        ids = self.create(*CORRECTED, *KEPT)

        with redirect_stdout(io.StringIO()):
            MigrationExecutor(connection).migrate([AFTER])

        self.assertEqual(self.stored(ids), [*CORRECTED.values(), *KEPT])
        self.assertEqual(set(Activity.objects.values_list("modified_on", flat=True)), {self.modified_on})

        MigrationExecutor(connection).migrate([BEFORE])
        self.assertEqual(self.stored(ids), [*CORRECTED.values(), *KEPT])

    def test_several_batches_and_a_second_run(self):
        self.assertFalse(migration.Migration.atomic)
        [first] = self.create("root='Snowboard'")
        values = Activity.objects.filter(pk=first).values().get()
        del values["id"]
        Activity.objects.bulk_create(Activity(**values) for _ in range(2 * migration.BATCH_SIZE))

        self.assertEqual(run_update(), 2 * migration.BATCH_SIZE + 1)
        self.assertEqual(set(Activity.objects.values_list("type", flat=True)), {"Snowboard"})
        self.assertEqual(run_update(), 0)

    def test_a_locked_row_is_skipped_and_corrected_by_the_next_run(self):
        locked, free = self.create("root='Snowboard'", "root='AlpineSki'")
        other = connection.copy()
        self.addCleanup(other.close)
        other.set_autocommit(False)
        with other.cursor() as cursor:
            cursor.execute("SELECT id FROM activities_activity WHERE id = %s FOR UPDATE", [locked])
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout = '2s'")  # waiting for the row would fail
        self.addCleanup(connection.close)

        self.assertEqual(run_update(), 1)
        self.assertEqual(self.stored([locked, free]), ["root='Snowboard'", "AlpineSki"])

        other.rollback()
        self.assertEqual(run_update(), 1)
        self.assertEqual(self.stored([locked]), ["Snowboard"])
