"""The Strava app's settings: the environment first, then the social application's row."""

import logging
from functools import cache

from django.conf import settings

logger = logging.getLogger(__name__)


@cache
def _warn_once():
    logger.warning("STRAVA_CLIENT_SECRET is not set: using the value of the social application")


def client_secret(app):
    """Use this instead of ``app.secret``, which is the value of the row."""
    if settings.STRAVA_CLIENT_SECRET:
        return settings.STRAVA_CLIENT_SECRET
    if settings.ON_CLOUD:
        _warn_once()
    return app.secret
