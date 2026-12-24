"""Who may use the new client. Shared by /api/v1/ and /app/."""

import os

from django.conf import settings


def parse_user_ids(value):
    """User ids from a comma-separated string. Entries that are not plain ids are dropped."""
    parts = (part.strip() for part in value.split(","))
    return frozenset(int(part) for part in parts if part.isascii() and part.isdigit() and len(part) <= 18)


def client_enabled_for(user):
    """True if the client is switched on and ``user`` is signed in and listed. An empty list means nobody."""
    return settings.NEW_CLIENT_ENABLED and user.is_authenticated and user.pk in settings.NEW_CLIENT_USER_IDS


def day_path(user, day_id):
    """The path of a ski day: in the new client if ``user`` has it, else in the current app."""
    return f"/app/days/{day_id}" if client_enabled_for(user) else f"/activities/{day_id}/"


def worker_enabled():
    """False once the client or its service worker is switched off. ``NEW_CLIENT_WORKER=off`` is the worker's switch."""
    return settings.NEW_CLIENT_ENABLED and os.getenv("NEW_CLIENT_WORKER", "").strip().lower() != "off"
