import logging
from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth import get_user_model
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver

from .badges import schedule_account_deletion, schedule_badge_refresh
from .models import Activity, LiftRide, PisteRide
from .utils import completeness_cache

logger = logging.getLogger(__name__)


def _recluster_trips_for_user(user):
    """Trigger trip re-clustering for a user, silently ignoring any errors."""
    try:
        from .trips import cluster_activities_into_trips

        cluster_activities_into_trips(user)
    except SoftTimeLimitExceeded:
        raise
    except Exception:
        logger.exception("Failed to re-cluster trips for user %s", user)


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
def invalidate_activity_cache_on_delete(sender, instance, **kwargs):
    """
    Invalidate the user's completeness caches when an activity is deleted.
    """
    completeness_cache.bump(instance.user_id)
    _recluster_trips_for_user(instance.user)


@receiver(post_delete, sender=Activity)
def refresh_badges_on_delete(sender, instance, origin=None, **kwargs):
    """Badges of other activities can depend on the deleted one."""
    # user_id, not user: a deleted account cascades here
    User = get_user_model()
    if isinstance(origin, User) or getattr(origin, "model", None) is User:
        schedule_account_deletion(instance.user_id)
        return
    schedule_badge_refresh(instance.user_id, instance.start_time, instance.timezone, [instance.ski_area_id])


@receiver(post_save, sender=LiftRide)
@receiver(post_delete, sender=LiftRide)
@receiver(post_save, sender=PisteRide)
@receiver(post_delete, sender=PisteRide)
def invalidate_completeness_cache_on_ride_change(sender, instance, **kwargs):
    """
    Invalidate the user's completeness caches when a lift or piste ride is added, modified or deleted.
    """
    completeness_cache.bump(instance.lap.activity.user_id)
