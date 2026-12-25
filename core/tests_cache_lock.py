import threading
from unittest.mock import patch

from django.core.cache import cache
from django.core.cache.backends.db import DatabaseCache
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from activities import history_import, reprocess_campaign
from activities.ingest import bulk
from core.cache_lock import add_if_free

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


@override_settings(CACHES=DATABASE_CACHE)
class AddIfFreeRaceTests(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_free_key_has_one_winner(self):
        threads = 8
        all_looked = threading.Barrier(threads, timeout=30)
        add = DatabaseCache.add
        won = []

        def add_together(self, *args, **kwargs):
            all_looked.wait()  # every thread has found the key free
            return add(self, *args, **kwargs)

        def take():
            try:
                won.append(add_if_free(KEY, True, 60))
            finally:
                connection.close()

        with patch.object(DatabaseCache, "add", add_together):
            workers = [threading.Thread(target=take) for _ in range(threads)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join()

        self.assertEqual(sorted(won), [False] * (threads - 1) + [True])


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
