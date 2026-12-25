import logging
import threading

from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import Exists, OuterRef, Q

from .models import Activity, Badge, ActivityBadge, LiftRide

logger = logging.getLogger(__name__)

_local = threading.local()

BADGE_CONFIGS = {
    # Lift ride badges
    "LIFTS_5_DAY": {
        "name": "5 lifts in a Day",
        "description": "You rode 5 lifts in a single day!",
        "icon": "fa-solid fa-cable-car",
        "rarity": "bronze",
        "sort_key": "100_lifts_5_day",
    },
    "LIFTS_10_DAY": {
        "name": "10 lifts in a Day",
        "description": "You rode 10 lifts in a single day!",
        "icon": "fa-solid fa-medal",
        "rarity": "silver",
        "sort_key": "200_lifts_10_day",
    },
    "LIFTS_20_DAY": {
        "name": "20 lifts in a Day",
        "description": "You rode 20 lifts in a single day!",
        "icon": "fa-solid fa-trophy",
        "rarity": "gold",
        "sort_key": "300_lifts_20_day",
    },
    # Elevation badges
    "ELEVATION_10K_DAY": {
        "name": "10'000 m skied in a day",
        "description": "You skied 10'000 m of vertical in a single day!",
        "icon": "fa-solid fa-mountain",
        "rarity": "gold",
        "sort_key": "300_elevation_10k_day",
    },
    "ELEVATION_20K_DAY": {
        "name": "20'000 m skied in a day",
        "description": "You skied 20'000 m of vertical in a single day!",
        "icon": "fa-solid fa-mountain-sun",
        "rarity": "platinum",
        "sort_key": "400_elevation_20k_day",
    },
    # Exploration badges
    "FIRST_SKI_AREA": {
        "name": "First day in a Ski Area",
        "description": "You visited a new ski area for the first time!",
        "icon": "fa-solid fa-map-location-dot",
        "rarity": "silver",
        "sort_key": "200_first_ski_area",
    },
    # Completeness badges
    "COMPLETENESS_25": {
        "name": "Explorer",
        "description": "You rode 25% of lifts in a ski area!",
        "icon": "fa-solid fa-compass",
        "rarity": "bronze",
        "sort_key": "100_completeness_25",
    },
    "COMPLETENESS_50": {
        "name": "Area Scout",
        "description": "You rode 50% of lifts in a ski area!",
        "icon": "fa-solid fa-map",
        "rarity": "silver",
        "sort_key": "200_completeness_50",
    },
    "COMPLETENESS_75": {
        "name": "Mountain Master",
        "description": "You rode 75% of lifts in a ski area!",
        "icon": "fa-solid fa-mountain",
        "rarity": "gold",
        "sort_key": "300_completeness_75",
    },
    "COMPLETENESS_100": {
        "name": "Area Conqueror",
        "description": "You rode 100% of lifts in a ski area!",
        "icon": "fa-solid fa-crown",
        "rarity": "platinum",
        "sort_key": "400_completeness_100",
    },
    # Daily completeness badges
    "DAILY_COMPLETENESS_25": {
        "name": "Daily Explorer",
        "description": "You rode 25% of lifts in a ski area in one day!",
        "icon": "fa-solid fa-calendar-day",
        "rarity": "bronze",
        "sort_key": "100_daily_completeness_25",
    },
    "DAILY_COMPLETENESS_50": {
        "name": "Daily Scout",
        "description": "You rode 50% of lifts in a ski area in one day!",
        "icon": "fa-solid fa-calendar-check",
        "rarity": "silver",
        "sort_key": "200_daily_completeness_50",
    },
    "DAILY_COMPLETENESS_75": {
        "name": "Daily Master",
        "description": "You rode 75% of lifts in a ski area in one day!",
        "icon": "fa-solid fa-calendar-star",
        "rarity": "gold",
        "sort_key": "300_daily_completeness_75",
    },
    "DAILY_COMPLETENESS_100": {
        "name": "Daily Conqueror",
        "description": "You rode 100% of lifts in a ski area in one day",
        "icon": "fa-solid fa-calendar-crown",
        "sort_key": "400_daily_completeness_100",
        "rarity": "platinum",
    },
    # Lift variety badges
    "LIFT_VARIETY_5": {
        "name": "Lift Sampler",
        "description": "You used 5 different lifts in one day!",
        "icon": "fa-solid fa-list",
        "rarity": "bronze",
        "sort_key": "100_lift_variety_5",
    },
    "LIFT_VARIETY_10": {
        "name": "Lift Collector",
        "description": "You used 10 different lifts in one day!",
        "icon": "fa-solid fa-grip",
        "rarity": "silver",
        "sort_key": "200_lift_variety_10",
    },
    "LIFT_VARIETY_15": {
        "name": "Lift Enthusiast",
        "description": "You used 15 different lifts in one day!",
        "icon": "fa-solid fa-star",
        "rarity": "gold",
        "sort_key": "300_lift_variety_15",
    },
    "LIFT_VARIETY_20": {
        "name": "Lift Connoisseur",
        "description": "You used 20 different lifts in one day!",
        "icon": "fa-solid fa-gem",
        "sort_key": "300_lift_variety_20",
        "rarity": "gold",
    },
    "LIFT_VARIETY_30": {
        "name": "Lift Aficionado",
        "description": "You used 30 different lifts in one day!",
        "icon": "fa-solid fa-crown",
        "rarity": "platinum",
        "sort_key": "400_lift_variety_30",
    },
    # Season best badges
    "SEASON_BEST_LIFTS": {
        "name": "Season Best - Lifts",
        "description": "Your best lift rides day of the season!",
        "icon": "fa-solid fa-award",
        "rarity": "gold",
        "sort_key": "300_season_best_lifts",
    },
    "SEASON_BEST_DISTANCE": {
        "name": "Season Best - Distance",
        "description": "Your longest distance day of the season!",
        "icon": "fa-solid fa-route",
        "rarity": "gold",
        "sort_key": "300_season_best_distance",
    },
    # Overall best badges
    "OVERALL_BEST_LIFTS": {
        "name": "Overall Best - Lifts",
        "description": "Your all-time best lift rides day!",
        "icon": "fa-solid fa-trophy",
        "rarity": "platinum",
        "sort_key": "400_overall_best_lifts",
    },
    "OVERALL_BEST_DISTANCE": {
        "name": "Overall Best - Distance",
        "description": "Your all-time longest distance day!",
        "icon": "fa-solid fa-road",
        "rarity": "platinum",
        "sort_key": "400_overall_best_distance",
    },
}


def get_or_create_badge_by_natural_key(natural_key, **defaults):
    """Get or create a badge using its natural key, and bring its texts up to date.

    A badge that is up to date is only read: all users share the row, and a write holds it until the commit.
    """
    # Not every key is in BADGE_CONFIGS: the defaults are then all there is
    values = {**BADGE_CONFIGS.get(natural_key, {}), **defaults}
    badge, created = Badge.objects.get_or_create(natural_key=natural_key, defaults=values)
    changed = [field for field, value in values.items() if getattr(badge, field) != value]
    if changed:
        for field in changed:
            setattr(badge, field, values[field])
        badge.save(update_fields=[*changed, "modified_on"])
    return badge, created


# (percentage of the area's lifts, natural key)
COMPLETENESS_TIERS = (
    (25, "COMPLETENESS_25"),
    (50, "COMPLETENESS_50"),
    (75, "COMPLETENESS_75"),
    (100, "COMPLETENESS_100"),
)
COMPLETENESS_KEYS = [key for _, key in COMPLETENESS_TIERS]

# Completeness badges created before this migration was applied are kept when an area's lift total grows
KEEP_BADGES_MIGRATION = "0034_keep_completeness_badges"


def is_retired(natural_key):
    """Whether badges of this key are no longer awarded or shown. Their rows stay.

    By the names of the kept ones, so that an old key nobody knows counts as retired.
    """
    return natural_key != "FIRST_SKI_AREA" and not natural_key.startswith("COMPLETENESS_")


def shown():
    """The filter for the ``ActivityBadge`` rows that are shown and counted: those that are not ``is_retired``."""
    return Q(badge__natural_key="FIRST_SKI_AREA") | Q(badge__natural_key__startswith="COMPLETENESS_")


def _available_lift_ids(activity, **options):
    """Ids of the available lifts in the activity's ski area, or None if the lookup failed.

    A lift that is gone from OSM is among them if the user rode it there: else tearing it down would lower percentages.
    """
    from .utils.completeness import get_available_lifts_in_ski_area

    try:
        # A savepoint, so a failed query doesn't break a surrounding transaction
        with transaction.atomic():
            ridden = LiftRide.objects.filter(
                lap__activity__user=activity.user, lap__activity__ski_area=activity.ski_area
            )
            lifts = get_available_lifts_in_ski_area(
                activity.ski_area,
                user=activity.user,
                raise_errors=True,
                keep_gone=ridden.values("aerialway"),
                **options,
            )
            return set(lifts.values_list("id", flat=True))
    except SoftTimeLimitExceeded:
        raise
    except Exception:
        logger.warning(f"Lift lookup failed for ski area {activity.ski_area_id}, keeping its badges", exc_info=True)
        return None


def _mapped_lift_ids(activity, lift_ids_cache):
    """Ids of the mapped lifts (the "lifts somebody rode" fallback doesn't count), or None if the lookup failed."""
    key = (activity.user_id, activity.ski_area_id)
    if key not in lift_ids_cache:
        lift_ids = _available_lift_ids(activity, include_ridden_fallback=False)
        if lift_ids is None:
            return None
        lift_ids_cache[key] = lift_ids
    return lift_ids_cache[key]


def _old_badges(queryset, mapped_ids, lift_ids_cache):
    """The badges of ``queryset`` to keep if possible: old ones whose activity still rode a mapped lift."""
    if "old_before" not in lift_ids_cache:
        lift_ids_cache["old_before"] = (
            MigrationRecorder(connection)
            .migration_qs.filter(app="activities", name=KEEP_BADGES_MIGRATION)
            .values_list("applied", flat=True)
            .first()
        )
    # Not applied yet: every badge predates it
    if lift_ids_cache["old_before"]:
        queryset = queryset.filter(created_on__lt=lift_ids_cache["old_before"])
    ride = LiftRide.objects.filter(lap__activity=OuterRef("activity_id"), aerialway__in=mapped_ids)
    return queryset.filter(Exists(ride))


def _completeness_crossings(activity, mapped_ids):
    """Map each completeness badge key to the (activity id, start time) that first reached it in this ski area."""
    if not mapped_ids:
        return {}
    rides = (
        LiftRide.objects.filter(
            lap__activity__user=activity.user,
            lap__activity__ski_area=activity.ski_area,
            aerialway__in=mapped_ids,
        )
        .order_by("lap__activity__start_time", "lap__activity_id")
        .values_list("lap__activity_id", "lap__activity__start_time", "aerialway")
    )
    ridden = set()
    crossings = {}
    for activity_id, start_time, aerialway_id in rides:
        ridden.add(aerialway_id)
        for percent, natural_key in COMPLETENESS_TIERS:
            # Within one activity the set only grows, so the first ride reaching a threshold names the activity
            if natural_key not in crossings and len(ridden) * 100 >= percent * len(mapped_ids):
                crossings[natural_key] = (activity_id, start_time)
    return crossings


def _assign_completeness_badges(activity, mapped_ids, lift_ids_cache):
    """Put each completeness badge of the activity's ski area on the activity that first crossed the threshold.

    An old badge (see ``_old_badges``) stays where it is, unless an earlier activity now crosses its threshold.
    """
    if not activity.ski_area:
        ActivityBadge.objects.filter(activity=activity, badge__natural_key__in=COMPLETENESS_KEYS).delete()
        return

    crossings = _completeness_crossings(activity, mapped_ids)
    area_badges = ActivityBadge.objects.filter(activity__user=activity.user, activity__ski_area=activity.ski_area)

    old = {}
    for held in (
        _old_badges(area_badges.filter(badge__natural_key__in=COMPLETENESS_KEYS), mapped_ids, lift_ids_cache)
        .select_related("badge", "activity")
        .order_by("activity__start_time", "activity_id")
    ):
        old.setdefault(held.badge.natural_key, held)

    for natural_key in COMPLETENESS_KEYS:
        of_threshold = area_badges.filter(badge__natural_key=natural_key)
        crossing = crossings.get(natural_key)
        held = old.get(natural_key)
        if held and not (crossing and (crossing[1], crossing[0]) < (held.activity.start_time, held.activity_id)):
            of_threshold.exclude(pk=held.pk).delete()
        elif crossing:
            activity_id, start_time = crossing
            of_threshold.exclude(activity_id=activity_id).delete()
            badge, _ = get_or_create_badge_by_natural_key(natural_key)
            ActivityBadge.objects.get_or_create(
                activity_id=activity_id, badge=badge, defaults={"achieved_on": start_time}
            )
        else:
            of_threshold.delete()


def assign_badges(activity: Activity, lift_ids_cache=None):
    """Bring the badges of an activity up to date. Rerunnable. Retired rows (``is_retired``) are never touched.

    Args:
        activity: The activity.
        lift_ids_cache: Optional dict shared between calls to look up each ski area's lifts only once.
    """
    if lift_ids_cache is None:
        lift_ids_cache = {}
    mapped_ids = _mapped_lift_ids(activity, lift_ids_cache) if activity.ski_area else set()

    # first day in a ski area - award for first visit to each unique ski area
    first_visit = (
        activity.ski_area
        and not Activity.objects.filter(
            user=activity.user, ski_area=activity.ski_area, start_time__lt=activity.start_time
        ).exists()
    )
    if first_visit:
        badge, _ = get_or_create_badge_by_natural_key("FIRST_SKI_AREA")
        ActivityBadge.objects.get_or_create(
            activity=activity, badge=badge, defaults={"achieved_on": activity.start_time}
        )

        # Clean up: remove this badge from any later activities in the same ski area
        # (handles case where earlier activity gets synced after later ones)
        later_activities_same_area = Activity.objects.filter(
            user=activity.user, ski_area=activity.ski_area, start_time__gt=activity.start_time
        )
        ActivityBadge.objects.filter(badge=badge, activity__in=later_activities_same_area).delete()
    else:
        # It may have been the first before its area or date changed
        ActivityBadge.objects.filter(activity=activity, badge__natural_key="FIRST_SKI_AREA").delete()

    if mapped_ids is not None:
        _assign_completeness_badges(activity, mapped_ids, lift_ids_cache)


def reassign_all_badges(user=None):
    """
    Reassign all badges for all activities. Uses assign_badges which is rerunnable.

    Args:
        user: If specified, only reassign badges for this user. If None, reassign for all users.

    Returns:
        dict: Statistics about the reassignment process
    """
    from django.contrib.auth import get_user_model

    User = get_user_model()

    if user:
        users = [user]
    else:
        # Get all users who have activities
        users = User.objects.filter(activity__isnull=False).distinct()

    total_activities = 0
    badges_before = ActivityBadge.objects.count()

    logger.info(f"Starting badge reassignment for {len(users)} users")
    lift_ids_cache = {}

    for user_obj in users:
        # Get all activities for this user, ordered by start_time to ensure proper badge assignment
        activities = Activity.objects.filter(user=user_obj).order_by("start_time")

        logger.info(f"Processing {activities.count()} activities for user {user_obj.id}")

        for activity in activities:
            assign_badges(activity, lift_ids_cache)
            total_activities += 1

    badges_after = ActivityBadge.objects.count()

    result = {
        "users_processed": len(users),
        "activities_processed": total_activities,
        "badges_before": badges_before,
        "badges_after": badges_after,
        "badges_added": badges_after - badges_before,
    }

    logger.info(f"Badge reassignment complete: {result}")
    return result


def _buffer_user_changes(user_id, change=None):
    """Collect a user's changes and queue them once, when the transaction commits."""
    pending = getattr(_local, "changes", None)
    registered = pending is not None and any(entry[1] is _flush_changes for entry in connection.run_on_commit)
    if not registered:
        # Anything still buffered belongs to a rolled back transaction
        _local.changes = pending = {}
    changes = pending.setdefault(user_id, [])
    if change:
        changes.append(change)
    if not registered:
        # Runs at once outside a transaction, so only after the change is buffered
        transaction.on_commit(_flush_changes, robust=True)


def schedule_badge_refresh(user_id, start_time, timezone, area_ids):
    """Refresh the badges of other activities after one was added, changed or deleted."""
    change = [start_time.isoformat(), timezone, [area_id for area_id in area_ids if area_id]]
    _buffer_user_changes(user_id, change)


def schedule_account_deletion(user_id):
    """Mark a user whose activities go with the account: no changes to collect."""
    _buffer_user_changes(user_id)


def _flush_changes():
    from .tasks import refresh_badges_task

    pending, _local.changes = getattr(_local, "changes", None), None
    for user_id, changes in (pending or {}).items():
        refresh_badges_task.delay(user_id, changes)


def refresh_badges(user_id, changes):
    """Reassign the badges of the activities affected by ``changes`` (see ``schedule_badge_refresh``)."""
    if not changes:
        return
    user = get_user_model().objects.select_related("userprofile").filter(pk=user_id).first()
    if user is None:
        return

    activities = Activity.objects.filter(user=user)
    area_ids = {area_id for _, _, changed_area_ids in changes for area_id in changed_area_ids}
    # Completeness and first visit: assigning the area's earliest activity places both again
    target_ids = set()
    for area_id in area_ids:
        target_ids.update(
            activities.filter(ski_area_id=area_id).order_by("start_time", "id").values_list("pk", flat=True)[:1]
        )

    lift_ids_cache = {}
    for activity in activities.filter(pk__in=target_ids).select_related("ski_area").order_by("start_time"):
        activity.user = user
        assign_badges(activity, lift_ids_cache)
