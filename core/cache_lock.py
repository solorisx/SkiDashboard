"""Leases in the cache that are usually held when someone asks for them."""

from django.core.cache import cache
from django.db import connection, transaction

LOCK_NAMESPACE = 0x534C4541  # "SLEA"


def add_if_free(key: str, value, timeout: int) -> bool:
    """``cache.add`` with one winner, also when the key's row in the database cache has expired.

    Django updates an expired row without checking again, so everyone who asks at the same moment would get it: only
    who gets an advisory lock goes on. The lock is tried, not waited for, and ends with the transaction.

    The first look keeps a held key to one SELECT: ``cache.add`` alone tries an INSERT that fails, and logs an error.
    ``has_key``, not ``get``: ``get`` deletes an expired row, which may by then be another process's new one.
    """
    if cache.has_key(key):
        return False
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", [LOCK_NAMESPACE, key])
            if not cursor.fetchone()[0]:
                return False
        # Whoever had the lock before has committed: look again
        return not cache.has_key(key) and cache.add(key, value, timeout)
