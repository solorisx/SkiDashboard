import logging
import threading

from allauth.account.signals import user_signed_up
from allauth.socialaccount.models import SocialAccount
from allauth.socialaccount.signals import pre_social_login, social_account_added, social_account_updated
from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.models.signals import post_delete, post_save, pre_delete
from django.dispatch import receiver

from .badges import ridden_lines, schedule_account_deletion, schedule_badge_refresh
from .first_import import queue_first_import, queue_private_import
from .strava_link import note_granted, note_unread_signup
from .models import Activity, LiftRide, PisteRide, PolarConnection
from .utils import completeness_cache

logger = logging.getLogger(__name__)


_local = threading.local()


def _recluster_trips_for_user(user):
    """Re-cluster a user's trips, once per transaction and after it commits."""
    pending = getattr(_local, "trip_users", None)
    registered = pending is not None and any(entry[1] is _flush_trip_reclusters for entry in connection.run_on_commit)
    if not registered:
        # Anything still buffered belongs to a rolled back transaction
        _local.trip_users = pending = set()
    pending.add(user.pk)
    if not registered:
        # Runs at once outside a transaction, so only after the user is buffered
        transaction.on_commit(_flush_trip_reclusters, robust=True)


def _flush_trip_reclusters():
    """Re-cluster the buffered users, logging errors so one user's failure doesn't stop the others."""
    from . import trips

    pending, _local.trip_users = getattr(_local, "trip_users", None), None
    for user_id in pending or ():
        try:
            trips.recluster_user_trips(user_id)
        except SoftTimeLimitExceeded:
            raise
        except Exception:
            logger.exception("Failed to re-cluster trips for user %s", user_id)


def _deleting_account(origin):
    """
    Whether a ``post_delete`` comes from deleting users. ``origin`` is what ``delete()`` was called on,
    also for cascaded rows; ``post_save`` has none.
    """
    User = get_user_model()
    return isinstance(origin, User) or getattr(origin, "model", None) is User


@receiver(post_save, sender=Activity)
def invalidate_activity_cache_on_save(sender, instance, **kwargs):
    """
    Invalidate the user's completeness caches when an activity is saved.
    This ensures cached data is refreshed when activities are reprocessed or manually modified.
    """
    update_fields = kwargs.get("update_fields")
    # An import's closing save must not orphan the results it has just computed
    if update_fields is None or not update_fields <= completeness_cache.BOOKKEEPING_FIELDS:
        completeness_cache.bump(instance.user_id)
    # Re-cluster trips whenever an activity is saved (skip if only trip FK changed
    # to avoid an infinite loop)
    if update_fields is None or "trip" not in update_fields:
        _recluster_trips_for_user(instance.user)


@receiver(post_delete, sender=Activity)
def invalidate_activity_cache_on_delete(sender, instance, origin=None, **kwargs):
    """
    Invalidate the user's completeness caches when an activity is deleted.
    """
    # A deleted account leaves no results to refresh and no trips to cluster
    if _deleting_account(origin):
        return
    completeness_cache.bump(instance.user_id)
    _recluster_trips_for_user(instance.user)


@receiver(pre_delete, sender=Activity)
def note_rides_before_delete(sender, instance, origin=None, **kwargs):
    """The rides of the day, for ``refresh_badges_on_delete``: after the delete they are gone."""
    # ``_rides_gone``: the caller deleted the rides already and has set ``_ridden_before`` from before that
    if not _deleting_account(origin) and not getattr(instance, "_rides_gone", False):
        instance._ridden_before = ridden_lines(instance.pk)


@receiver(post_delete, sender=Activity)
def refresh_badges_on_delete(sender, instance, origin=None, **kwargs):
    """Badges of other activities can depend on the deleted one."""
    # user_id, not user: a deleted account cascades here
    if _deleting_account(origin):
        schedule_account_deletion(instance.user_id)
        return
    # A deferred line can't be read any more
    line = None if "geom" in instance.get_deferred_fields() else instance.geom
    areas = [instance.ski_area_id]
    schedule_badge_refresh(
        instance.user_id,
        instance.start_time,
        instance.timezone,
        areas,
        line,
        removing=True,
        ridden=getattr(instance, "_ridden_before", None),
    )


@receiver(post_save, sender=LiftRide)
@receiver(post_delete, sender=LiftRide)
@receiver(post_save, sender=PisteRide)
@receiver(post_delete, sender=PisteRide)
def invalidate_completeness_cache_on_ride_change(sender, instance, origin=None, **kwargs):
    """
    Invalidate the user's completeness caches when a lift or piste ride is added, modified or deleted.
    """
    # Finding the owner costs queries for every ride of a deleted account
    if _deleting_account(origin):
        return
    completeness_cache.bump(instance.lap.activity.user_id)


@receiver(post_save, sender=SocialAccount)
@receiver(post_save, sender=PolarConnection)
def keep_days_on_connect(sender, instance, created, **kwargs):
    """A removal of the days that still waits is off once the source is connected again, however that happened."""
    provider = "polar" if sender is PolarConnection else instance.provider
    if created and provider in ("strava", "polar"):
        from . import source_removal  # it imports the tasks, which import this module's senders

        source_removal.done_removing(instance.user_id, provider)


@receiver(social_account_added)
def import_history_on_strava_connect(sender, request, sociallogin, **kwargs):
    if sociallogin.account.provider == "strava":
        queue_first_import(sociallogin.user, sociallogin.account.pk)


# "updated" for an account that was linked already, "added" for a new link
@receiver(social_account_added)
@receiver(social_account_updated)
def note_strava_permissions(sender, request, sociallogin, **kwargs):
    if sociallogin.account.provider == "strava":
        note_granted(request, sociallogin)


# Not at "updated", where the setting goes on: allauth stores the new token only after that signal
@receiver(pre_social_login)
def import_private_days_once_switched_on(sender, request, sociallogin, **kwargs):
    if sociallogin.account.provider == "strava" and getattr(sociallogin, "private_switched_on", False):
        queue_private_import(sociallogin.user, sociallogin.account.pk)


@receiver(pre_social_login)
def note_strava_signup_without_reading(sender, request, sociallogin, **kwargs):
    if sociallogin.account.provider == "strava":
        note_unread_signup(request, sociallogin)


@receiver(user_signed_up)
def import_history_on_strava_signup(sender, request, user, sociallogin=None, **kwargs):
    # Email signups send no sociallogin
    if sociallogin is not None and sociallogin.account.provider == "strava":
        queue_first_import(user, sociallogin.account.pk)
