"""Who may use the new client. Shared by /api/v1/ and /app/."""

import os

from django.conf import settings

# The entry of the list that means everyone
ALL = "all"


def parse_user_ids(value):
    """User ids from a comma-separated string, and ``ALL`` if "all" is among them. Other entries are dropped."""
    parts = [part.strip() for part in value.split(",")]
    ids = {int(part) for part in parts if part.isascii() and part.isdigit() and len(part) <= 18}
    return frozenset(ids | {ALL for part in parts if part.lower() == ALL})


def client_for_everyone():
    """True once the client is for all: then it also takes over what belongs to the whole site."""
    return settings.NEW_CLIENT_ENABLED and ALL in settings.NEW_CLIENT_USER_IDS


def client_enabled_for(user):
    """True if the client is switched on and ``user`` is signed in and listed. An empty list means nobody."""
    ids = settings.NEW_CLIENT_USER_IDS
    return settings.NEW_CLIENT_ENABLED and user.is_authenticated and (ALL in ids or user.pk in ids)


def day_path(user, day_id):
    """The path of a ski day: in the new client if ``user`` has it, else in the current app."""
    return f"/app/days/{day_id}" if client_enabled_for(user) else f"/activities/{day_id}/"


def worker_enabled():
    """False once the client or its service worker is switched off. ``NEW_CLIENT_WORKER=off`` is the worker's switch."""
    return settings.NEW_CLIENT_ENABLED and os.getenv("NEW_CLIENT_WORKER", "").strip().lower() != "off"
