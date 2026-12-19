# tasks.py
from celery import shared_task
from django.contrib.auth import get_user_model
from .activity_parser import sync_strava_activity
from .models import Activity, StravaSyncSettings
import logging
from datetime import timedelta, datetime
from django.db.models import F
from django.utils import timezone
from allauth.socialaccount.models import SocialAccount

from core.models import UserProfile
from .strava_interface import load_activities, load_activity

User = get_user_model()
logger = logging.getLogger(__name__)


def iter_strava_users():
    """
    Return all users who have an active Strava SocialAccount.
    Provider name is 'strava' (per django-allauth setup).
    """
    strava_accounts = SocialAccount.objects.filter(provider="strava")
    user_ids = strava_accounts.values_list("user_id", flat=True)
    return User.objects.filter(id__in=user_ids)


# Beat fires scheduled_strava_sync every settings.STRAVA_SYNC_TICK_SECONDS; the interval itself comes from
# StravaSyncSettings. A sweep counts as due half a tick early, so e.g. a 15-minute interval with 5-minute ticks
# runs every 15 minutes rather than slipping to 20 because the previous run finished a few seconds late.
SCHEDULED_SYNC_LOCK_KEY = "strava-scheduled-sync-lock"
# Spread per-user syncs so a sweep doesn't burst Strava's 15-minute API rate limit
SCHEDULED_SYNC_USER_STAGGER_SECONDS = 10
# Re-scan this far back past the last sync so activities whose import failed are picked up again
SYNC_RECONCILE_OVERLAP = timedelta(days=3)


def run_scheduled_strava_sync(manual=False):
    from django.core.cache import cache

    settings_row = StravaSyncSettings.objects.first()
    if not manual:
        if not settings_row or not settings_row.enable_scheduled_sync:
            return "Scheduled sync disabled."
        from django.conf import settings as django_settings

        interval = timedelta(minutes=settings_row.schedule_every_minutes)
        grace = timedelta(seconds=django_settings.STRAVA_SYNC_TICK_SECONDS / 2)
        if settings_row.last_run_at and timezone.now() - settings_row.last_run_at < interval - grace:
            return "Scheduled sync not due."

    # Only one sweep at a time, even if beat ticks again or an admin triggers a manual run meanwhile
    if not cache.add(SCHEDULED_SYNC_LOCK_KEY, True, timeout=300):
        return "Scheduled sync already running."
    try:
        now = timezone.now()
        if settings_row:
            settings_row.last_run_at = now
            settings_row.save(update_fields=["last_run_at"])
        try:
            queued = 0
            for user in iter_strava_users():
                sync_user_activities_task.apply_async(
                    args=(user.id,), countdown=queued * SCHEDULED_SYNC_USER_STAGGER_SECONDS
                )
                queued += 1
        except Exception as exc:
            logger.error(f"Scheduled Strava sync failed: {exc}", exc_info=True)
            if settings_row:
                StravaSyncSettings.objects.filter(pk=settings_row.pk).update(
                    consecutive_failures=F("consecutive_failures") + 1, last_error=f"{now:%Y-%m-%d %H:%M} {exc}"
                )
            raise
        if settings_row:
            StravaSyncSettings.objects.filter(pk=settings_row.pk).update(
                last_success_at=timezone.now(), last_users_queued=queued, consecutive_failures=0, last_error=""
            )
        logger.info(f"Scheduled Strava sync queued {queued} users")
        return f"Triggered per-user sync for {queued} users."
    finally:
        cache.delete(SCHEDULED_SYNC_LOCK_KEY)


@shared_task(rate_limit="10/m")
def sync_strava_activity_task(user_id, activity_id, update=False):
    try:
        user = User.objects.get(id=user_id)
        sync_strava_activity(user, activity_id, update=update)
    except Exception as e:
        import logging

        logger = logging.getLogger(__name__)
        logger.error(f"Failed to sync Strava activity in task: {e}", exc_info=True, stack_info=True)
        raise


@shared_task(rate_limit="10/m")
def delete_strava_activity_task(user_id, activity_id):
    """Delete a user's activity after confirming with Strava that it no longer exists."""
    from stravalib.exc import ObjectNotFound

    user = User.objects.get(id=user_id)
    try:
        load_activity(user, activity_id)
    except ObjectNotFound:
        deleted, _ = Activity.objects.filter(user=user, strava_id=activity_id).delete()
        logger.info(f"Deleted activity {activity_id} of user {user.username} as per Strava webhook ({deleted} rows).")
        return
    logger.warning(f"Ignoring delete webhook for activity {activity_id}: it still exists on Strava.")


@shared_task
def sync_user_activities_task(user_id, all=False, update=False):
    parse_strava_activities_task.delay(user_id, all=all, update=update)


@shared_task
def parse_strava_activities_task(user_id, all=False, update=False):
    from django.conf import settings as django_settings

    user = User.objects.get(id=user_id)
    profile = UserProfile.objects.get(user=user)
    if all:
        if profile.is_premium_active():
            after = None
        else:
            max_days = getattr(django_settings, "FREE_TIER_MAX_SYNC_DAYS", 365)
            after = datetime.now() - timedelta(days=max_days)
    else:
        if profile.last_strava_sync:
            after = profile.last_strava_sync - SYNC_RECONCILE_OVERLAP
        else:
            after = datetime.now() - timedelta(days=90)

    activities = load_activities(user, after=after)

    for activity in activities:
        if activity.type == "AlpineSki":
            try:
                activity_id = activity.id
                exists = Activity.objects.filter(user=user, strava_id=activity_id).exists()
                if exists and not update:
                    continue  # already imported (e.g. inside the reconcile overlap window)
                if update and exists:
                    activity_obj = Activity.objects.get(user=user, strava_id=activity_id)
                    if activity_obj.manually_modified:
                        if all:
                            logger.info(f"Skipping update of manually modified activity {activity_id} for user {user}")
                            continue
                        else:
                            logger.info(
                                f"Updating manually modified activity {activity_id} for user {user} due to per activity sync"
                            )
                sync_strava_activity_task.delay(user.id, activity_id, update)
            except Exception as e:
                logger.error(
                    f"Failed to queue task for Strava activity {activity_id}: {e}", exc_info=True, stack_info=True
                )
                continue

    UserProfile.objects.filter(user=user).update(last_strava_sync=timezone.now())


@shared_task(ignore_result=True)  # runs every few minutes; nothing reads its result
def scheduled_strava_sync(manual=False):
    """
    Sweep all Strava-connected users for new activities.
    Honours the enable_scheduled_sync toggle.
    """
    return run_scheduled_strava_sync(manual)


@shared_task
def reassign_badges_task(user_id):
    from .badges import reassign_all_badges

    user = User.objects.get(id=user_id) if user_id else None
    result = reassign_all_badges(user)
    logger.info(f"Reassigned badges for {'user ' + str(user) if user else 'all users'}. Result: {result}")


@shared_task
def recalculate_completeness_task(user_id=None, skiarea_id=None):
    from .utils.completeness import calculate_ski_area_completeness
    from .utils.seasons import get_seasons
    from osm.models import SkiArea

    user = User.objects.get(id=user_id) if user_id else None
    skiareas = (
        Activity.objects.filter(user=user).values_list("ski_area", flat=True).distinct()
        if not skiarea_id
        else [skiarea_id]
    )
    for skiarea in skiareas:
        skiarea = SkiArea.objects.get(id=skiarea)
        logger.info(f"Recalculating completeness for ski area {skiarea} and user {user}")
        result = calculate_ski_area_completeness(user, skiarea, force_calc=True)
        for season in get_seasons(user=user):
            result = calculate_ski_area_completeness(user, skiarea, season=season, force_calc=True)
        logger.info(f"Recalculated completeness for {'user ' + str(user) if user else 'all users'}. Result: {result}")
