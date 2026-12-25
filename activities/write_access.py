"""That writing to Strava went off without the user switching it off, kept so that the app can say so.

One cache entry per user, for 30 days. The database cache may cull it, and then nothing is said. Nothing here raises:
it runs inside a sign-in and a description update. The entry holds nothing of Strava.
"""

import logging

from django.core.cache import cache

logger = logging.getLogger(__name__)

# "zz-" keys sort last, so the database cache culls them last (see core/ratelimit.py)
KEY_PREFIX = "zz-strava-write-lost"
TIMEOUT = 30 * 24 * 3600


def key(user_id):
    return f"{KEY_PREFIX}:{user_id}"


def lost(user_id):
    try:
        cache.set(key(user_id), True, TIMEOUT)
    except Exception as exc:
        logger.warning(f"Could not note the lost write access of user {user_id}: {type(exc).__name__}")


def is_lost(user_id):
    try:
        return bool(cache.get(key(user_id)))
    except Exception as exc:
        logger.warning(f"Could not read the write access of user {user_id}: {type(exc).__name__}")
        return False


def forget(user_id):
    try:
        cache.delete(key(user_id))
    except Exception as exc:
        logger.warning(f"Could not forget the lost write access of user {user_id}: {type(exc).__name__}")
