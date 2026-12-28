"""The Strava app's settings: the environment first, then the social application's row."""

import logging
from functools import cache

from django.conf import settings
from django.db.models.signals import pre_save
from django.dispatch import receiver

logger = logging.getLogger(__name__)


@cache
def _warn_once():
    logger.warning("STRAVA_CLIENT_SECRET is not set: using the value of the social application")


def client_secret(app):
    """Use this instead of ``app.secret``, which holds the value of the row unless the app came from the adapter."""
    if settings.STRAVA_CLIENT_SECRET:
        return settings.STRAVA_CLIENT_SECRET
    if settings.ON_CLOUD:
        _warn_once()
    return app.secret


def fill_from_settings(app):
    """Set the value on ``app`` for allauth, in memory only: ``_keep_row`` leaves the row as it is."""
    value = client_secret(app)
    if app.secret != value:
        app._row_secret = app.secret
        app.secret = value


@receiver(pre_save, sender="socialaccount.SocialApp")
def _keep_row(sender, instance, **kwargs):
    """A filled app that is saved writes back what the row had, unless a new value was set on it since."""
    if hasattr(instance, "_row_secret") and instance.secret == settings.STRAVA_CLIENT_SECRET:
        instance.secret = instance._row_secret
