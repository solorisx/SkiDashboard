"""Rate limits (core/ratelimit.py) with several connections at once."""

import threading
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection, transaction
from django.test import TransactionTestCase

from core.ratelimit import hit, refund

NOW = 1_800_000_000.0
AT_ONCE = 8


def run_at_once(calls):
    """Run every call on a connection of its own, all started together. Returns their results in order."""
    barrier = threading.Barrier(len(calls))
    results = [None] * len(calls)
    errors = []

    def run(index, call):
        try:
            connection.ensure_connection()
            barrier.wait(timeout=30)
            results[index] = call()
        except Exception as error:
            errors.append(error)
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=item) for item in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    if errors or any(thread.is_alive() for thread in threads):
        raise AssertionError(f"Parallel calls failed: {errors}")
    return results


class ParallelTests(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch("core.ratelimit.time")
        patcher.start().time.return_value = NOW
        self.addCleanup(patcher.stop)
        self.user = User.objects.create_user("skier", "skier@example.com")

    def hit(self, *limits, user=None):
        return hit("file_upload", user or self.user, limits=list(limits))

    def counts(self, result):
        return [cache.get(key) for key, _timeout in result.keys]

    def test_exactly_the_limit_passes(self):
        results = run_at_once([lambda: self.hit((3, 600))] * AT_ONCE)

        allowed = [result for result in results if result.allowed]
        self.assertEqual(len(allowed), 3)
        self.assertEqual(self.counts(allowed[0]), [3])

    def test_no_window_is_passed_and_a_refused_request_counts_in_none(self):
        for limits in (((3, 600), (5, 86400)), ((5, 600), (3, 86400))):
            cache.clear()
            with self.subTest(limits=limits):
                results = run_at_once([lambda: self.hit(*limits)] * AT_ONCE)

                allowed = [result for result in results if result.allowed]
                self.assertEqual(len(allowed), 3)
                self.assertEqual(self.counts(allowed[0]), [3, 3])

    def test_refunds_and_hits_at_once_leave_an_exact_count(self):
        limits = ((100, 600), (100, 86400))
        earlier = [self.hit(*limits) for _ in range(AT_ONCE)]

        calls = [lambda result=result: refund(result) for result in earlier]
        calls += [lambda: self.hit(*limits)] * (AT_ONCE // 2)
        run_at_once(calls)

        self.assertEqual(self.counts(earlier[0]), [AT_ONCE // 2] * 2)

    def test_refunds_at_once_never_go_below_zero(self):
        first = self.hit((100, 600))
        second = self.hit((100, 600))

        run_at_once([lambda: refund(first)] * AT_ONCE)

        self.assertEqual(self.counts(second), [None])

    def test_two_users_do_not_wait_for_each_other(self):
        other = User.objects.create_user("other", "other@example.com")
        done = {user.pk: threading.Event() for user in (self.user, other)}

        def run(user):
            try:
                self.hit((10, 600), user=user)
                done[user.pk].set()
            finally:
                connection.close()

        threads = [threading.Thread(target=run, args=(user,)) for user in (self.user, other)]
        with transaction.atomic():
            self.hit((10, 600))  # holds the user's lock until the block ends
            for thread in threads:
                thread.start()
            self.assertTrue(done[other.pk].wait(timeout=10))
            self.assertFalse(done[self.user.pk].wait(timeout=0.5))
        for thread in threads:
            thread.join(timeout=30)
        self.assertTrue(done[self.user.pk].is_set())
