"""Leases in the cache that are usually held when someone asks for them."""

from django.core.cache import cache


def add_if_free(key: str, value, timeout: int) -> bool:
    """``cache.add``, but look first: on a held key the database cache tries an INSERT that fails, and logs an error.

    Two that look at once both go on to ``add``, which decides between them. ``has_key``, not ``get``: ``get`` deletes
    an expired row, which may by then be another process's new one.
    """
    return not cache.has_key(key) and cache.add(key, value, timeout)
