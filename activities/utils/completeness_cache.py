"""Cache keys for completeness results, versioned per user.

Every completeness key contains a per-user token. ``bump`` replaces the token, which orphans all of that user's
cached results at once; orphaned entries expire after ``TIMEOUT``.
"""

from uuid import uuid4

from django.core.cache import cache, caches
from django.core.cache.backends.db import DatabaseCache
from django.db import connections, router

# Raise on any change to completeness logic, so results cached by the previous code are not served.
FORMAT = 6

TIMEOUT = 7 * 24 * 60 * 60

# Activity fields no completeness result depends on: saving only these keeps the cache.
BOOKKEEPING_FIELDS = frozenset({"processing_time", "processed_on", "modified_on"})


def _version_key(user_id):
    return f"completeness_ver_{user_id}"


def user_version(user_id):
    version_key = _version_key(user_id)
    version = cache.get(version_key)
    if version is None:
        token = uuid4().hex
        # add() keeps the token of a concurrent request that got there first
        cache.add(version_key, token, None)
        version = cache.get(version_key) or token
    return version


def bump(user_id):
    cache.set(_version_key(user_id), uuid4().hex, None)


def key(kind, user_id, *parts):
    return "_".join(str(part) for part in (kind, user_id, f"v{FORMAT}.{user_version(user_id)}", *parts))


def forget(user_id):
    """Delete the version token and the cached results of a user who is gone."""
    cache.delete(_version_key(user_id))
    backend = caches["default"]
    if not isinstance(backend, DatabaseCache):
        return
    # Every key made by key() starts with "<kind>_<user_id>_v<FORMAT>.", after Django's ":<version>:"
    pattern = f"^{backend.make_key('')}[a-z_]+_{int(user_id)}_v[0-9]+[.]"
    connection = connections[router.db_for_write(backend.cache_model_class)]
    with connection.cursor() as cursor:
        cursor.execute(f"DELETE FROM {connection.ops.quote_name(backend._table)} WHERE cache_key ~ %s", [pattern])
