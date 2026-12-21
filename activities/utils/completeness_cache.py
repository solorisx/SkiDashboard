"""Cache keys for completeness results, versioned per user.

Every completeness key contains a per-user token. ``bump`` replaces the token, which orphans all of that user's
cached results at once; orphaned entries expire after ``TIMEOUT``.
"""

from uuid import uuid4

from django.core.cache import cache

# Raise on any change to completeness logic, so results cached by the previous code are not served.
FORMAT = 2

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
