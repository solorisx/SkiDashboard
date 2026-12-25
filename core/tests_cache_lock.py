import threading
from unittest.mock import patch

from django.core.cache import cache
from django.core.cache.backends.db import DatabaseCache
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from activities import history_import, reprocess_campaign
from activities.ingest import bulk, uploads
from activities.tasks import SCHEDULED_SYNC_LOCK_KEY, run_scheduled_strava_sync
from core.cache_lock import add_if_free
from osm import tasks as osm_tasks

DATABASE_CACHE = {
    "default": {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "django_cache_table"}
}
KEY = "zz-test:lease"


def inserts(queries) -> list:
    return [query["sql"] for query in queries if query["sql"].startswith("INSERT")]


@override_settings(CACHES=DATABASE_CACHE)
class AddIfFreeTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_held_key_is_one_select_and_no_insert(self):
        cache.add(KEY, "first", 60)
        with CaptureQueriesContext(connection) as queries:
            self.assertFalse(add_if_free(KEY, "second", 60))
        self.assertEqual(len(queries), 1, queries.captured_queries)
        self.assertTrue(queries[0]["sql"].startswith("SELECT"))
        self.assertEqual(cache.get(KEY), "first")

    def test_free_key_is_taken(self):
        self.assertTrue(add_if_free(KEY, "first", 60))
        self.assertEqual(cache.get(KEY), "first")

    def test_expired_key_is_taken(self):
        cache.set(KEY, "old", -1)
        self.assertTrue(add_if_free(KEY, "new", 60))
        self.assertEqual(cache.get(KEY), "new")

    def test_key_taken_after_the_first_look_is_no_insert(self):
        has_key = DatabaseCache.has_key
        looks = []

        def taken_after_the_first_look(self, *args, **kwargs):
            found = has_key(self, *args, **kwargs)
            looks.append(found)
            if len(looks) == 1:
                cache.set(KEY, "first", 60)
            return found

        with (
            patch.object(DatabaseCache, "has_key", taken_after_the_first_look),
            CaptureQueriesContext(connection) as queries,
        ):
            self.assertFalse(add_if_free(KEY, "second", 60))
        self.assertEqual(looks, [False, True])
        self.assertEqual(len(inserts(queries)), 1, queries.captured_queries)  # the one of ``set`` above
        self.assertEqual(cache.get(KEY), "first")


def in_threads(*calls) -> list:
    """Run the calls at once, each on a connection of its own, and return what they returned."""
    results = []

    def run(call):
        try:
            results.append(call())
        finally:
            connection.close()

    workers = [threading.Thread(target=run, args=(call,)) for call in calls]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    return results


@override_settings(CACHES=DATABASE_CACHE)
class AddIfFreeRaceTests(TransactionTestCase):
    threads = 8

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def race(self) -> list:
        """All threads have found the key free before the first of them goes on."""
        all_looked = threading.Barrier(self.threads, timeout=30)
        has_key = DatabaseCache.has_key
        looked = threading.local()

        def look_together(cache_self, *args, **kwargs):
            found = has_key(cache_self, *args, **kwargs)
            if not getattr(looked, "once", False):
                looked.once = True
                all_looked.wait()
            return found

        with patch.object(DatabaseCache, "has_key", look_together):
            return sorted(in_threads(*[lambda: add_if_free(KEY, True, 60)] * self.threads))

    def test_free_key_has_one_winner(self):
        self.assertEqual(self.race(), [False] * (self.threads - 1) + [True])

    def test_expired_key_has_one_winner(self):
        for round_ in range(10):
            cache.set(KEY, "old", -1)
            with self.subTest(round=round_):
                self.assertEqual(self.race(), [False] * (self.threads - 1) + [True])

    def test_nobody_gets_an_expired_key_while_another_takes_it(self):
        cache.set(KEY, "old", -1)
        add = DatabaseCache.add
        others = []

        def add_after_another_tried(cache_self, key, value, *args, **kwargs):
            if value == "first":
                others.extend(in_threads(lambda: add_if_free(KEY, "second", 60)))
            return add(cache_self, key, value, *args, **kwargs)

        with patch.object(DatabaseCache, "add", add_after_another_tried):
            self.assertTrue(add_if_free(KEY, "first", 60))
        self.assertEqual(others, [False])
        self.assertEqual(cache.get(KEY), "first")

    def test_two_keys_at_the_same_moment_are_both_taken(self):
        both_adding = threading.Barrier(2, timeout=30)
        add = DatabaseCache.add

        def add_together(cache_self, *args, **kwargs):
            both_adding.wait()
            return add(cache_self, *args, **kwargs)

        with patch.object(DatabaseCache, "add", add_together):
            won = in_threads(lambda: add_if_free(KEY, True, 60), lambda: add_if_free(f"{KEY}-other", True, 60))
        self.assertEqual(won, [True, True])

    def test_rolled_back_transaction_frees_the_key(self):
        cache.set(KEY, "old", -1)
        with transaction.atomic():
            self.assertTrue(add_if_free(KEY, "first", 60))
            transaction.set_rollback(True)
        self.assertEqual(in_threads(lambda: add_if_free(KEY, "second", 60)), [True])
        self.assertEqual(cache.get(KEY), "second")


@override_settings(CACHES=DATABASE_CACHE, BULK_IMPORT_ENABLED=True, DEBUG=False)
class HeldLeaseTests(TestCase):
    """The chains meet their own lease on every tick while they run."""

    def setUp(self):
        cache.clear()

    def assert_no_insert(self, key, call):
        cache.add(key, "held", 60)
        with CaptureQueriesContext(connection) as queries:
            result = call()
        self.assertEqual(inserts(queries), [])
        self.assertEqual(cache.get(key), "held")
        return result

    def test_reprocess_campaign_kick(self):
        with (
            patch.object(reprocess_campaign, "marker", return_value=timezone.now()),
            patch.object(reprocess_campaign, "_switched_on", return_value=True),
            patch.object(reprocess_campaign, "_queue_step") as queue,
        ):
            key = reprocess_campaign.cache_key(reprocess_campaign.LEASE)
            self.assert_no_insert(key, reprocess_campaign.kick)
        queue.assert_not_called()

    def test_bulk_import_kick(self):
        with patch.object(bulk, "_pending") as pending, patch.object(bulk, "_queue_step") as queue:
            pending.return_value.exists.return_value = True
            self.assert_no_insert(bulk.LEASE_KEY, bulk.kick)
        queue.assert_not_called()

    def test_history_import_kick(self):
        with (
            patch.object(history_import, "enabled", return_value=True),
            patch.object(history_import, "_allowance_used", return_value=False),
            patch.object(history_import, "_next_user", return_value=1),
            patch.object(history_import, "_queue_step") as queue,
        ):
            self.assert_no_insert(history_import.LEASE_KEY, history_import.kick)
        queue.assert_not_called()

    def test_history_import_step_claims(self):
        self.assertFalse(self.assert_no_insert(history_import.LEASE_KEY, lambda: history_import._claim("other")))

    def test_history_import_step_extends_its_own_lease(self):
        self.assertTrue(self.assert_no_insert(history_import.LEASE_KEY, lambda: history_import._claim("held")))

    def test_scheduled_sync(self):
        result = self.assert_no_insert(SCHEDULED_SYNC_LOCK_KEY, run_scheduled_strava_sync)
        self.assertEqual(result, "Scheduled sync already running.")

    def test_lost_uploads(self):
        with patch.object(uploads, "_requeue_lost") as requeue:
            self.assert_no_insert(uploads.REQUEUE_LOCK_KEY, uploads.requeue_lost)
        requeue.assert_not_called()

    def test_map_import(self):
        with patch.object(osm_tasks, "_import_osm_file") as import_file, self.assertLogs("osm.tasks", "WARNING"):
            self.assert_no_insert(
                osm_tasks.OSM_IMPORT_LOCK_KEY, lambda: osm_tasks.parse_osm_file_task("file.osm", [True] * 4)
            )
        import_file.assert_not_called()
