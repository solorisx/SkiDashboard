import logging
import threading
from datetime import datetime

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.models import Q

from osm import area_map

from .models import Activity, ActivityBadge, Badge, LiftRide, PisteRide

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
        "rarity": "bronze",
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


# (percentage of the area's lifts, natural key). Replaced by the lift badges of ``area_badges``, which take them over
COMPLETENESS_TIERS = (
    (25, "COMPLETENESS_25"),
    (50, "COMPLETENESS_50"),
    (75, "COMPLETENESS_75"),
    (100, "COMPLETENESS_100"),
)


# Of the badges of ``area_badges``: of areas, pass networks, regions and countries
SHOWN_PREFIXES = ("AREA:", "NETWORK:", "REGION:", "COUNTRY:")


def is_retired(natural_key):
    """Whether badges of this key are no longer awarded or shown. Their rows stay.

    By the names of the kept ones, so that an old key nobody knows counts as retired.
    """
    return natural_key != "FIRST_SKI_AREA" and not natural_key.startswith(SHOWN_PREFIXES)


def shown():
    """The filter for the ``ActivityBadge`` rows that are shown and counted: those that are not ``is_retired``."""
    found = Q(badge__natural_key="FIRST_SKI_AREA")
    for prefix in SHOWN_PREFIXES:
        found |= Q(badge__natural_key__startswith=prefix)
    return found


def assign_badges(activity: Activity):
    """Place the first visit of the activity's ski area. Rerunnable. Retired rows (``is_retired``) are never touched.

    The badges for lifts and pistes are not judged here but after the commit (``area_badges``, ``refresh_badges``).
    """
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


def reassign_all_badges(user=None):
    """
    Reassign all badges for all activities and areas. Rerunnable.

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

    from . import area_badges

    total_activities = 0
    badges_before = ActivityBadge.objects.count()

    logger.info(f"Starting badge reassignment for {len(users)} users")

    for user_obj in users:
        # Get all activities for this user, ordered by start_time to ensure proper badge assignment
        activities = Activity.objects.filter(user=user_obj).order_by("start_time")

        logger.info(f"Processing {activities.count()} activities for user {user_obj.id}")

        for activity in activities:
            assign_badges(activity)
            total_activities += 1
        area_badges.refresh(user_obj, dict.fromkeys(area_badges.visited(user_obj), True), corrected=False)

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


def _area_code(area_id, removing):
    """An area to judge, in the list of area ids of a change: negative, so that no day is found by it.

    A task's arguments keep their shape this way: a worker with older code reads them as before, during a rollout.
    """
    return -(2 * area_id + bool(removing))


def ridden_lines(activity_id):
    """[ids of the lifts, ids of the piste ways, ``activity_id``] of the day's rides. To be read before a change takes
    rides away: a badge of counted pistes goes only if it would be reached with them (``area_badges``).
    """
    lines = [
        list(model.objects.filter(lap__activity_id=activity_id).values_list(line, flat=True).distinct())
        for model, line in ((LiftRide, "aerialway_id"), (PisteRide, "piste_id"))
    ]
    return [*lines, activity_id]


def schedule_badge_refresh(user_id, start_time, timezone, area_ids, line=None, removing=False, ridden=None):
    """Refresh the badges of other activities after one was added, changed or deleted.

    ``line`` is the activity's: the areas it meets are judged too. ``removing`` allows an area badge to be taken away,
    after a correction, a deletion or a re-read; never for a new day.

    ``ridden`` is ``ridden_lines`` from before the change. It goes where the time zone is, which no worker reads.
    """
    own = [area_id for area_id in area_ids if area_id]
    covered = area_map.covered().filter(geom__intersects=line).values_list("pk", flat=True) if line else []
    codes = [_area_code(area_id, removing) for area_id in sorted({*own, *covered})]
    _buffer_user_changes(user_id, [start_time.isoformat(), timezone if ridden is None else ridden, own + codes])


def schedule_account_deletion(user_id):
    """Mark a user whose activities go with the account: no changes to collect."""
    _buffer_user_changes(user_id)


def _flush_changes():
    from .tasks import refresh_badges_task

    pending, _local.changes = getattr(_local, "changes", None), None
    for user_id, changes in (pending or {}).items():
        refresh_badges_task.delay(user_id, changes)


def refresh_badges(user_id, changes):
    """Reassign the badges affected by ``changes`` (see ``schedule_badge_refresh``)."""
    from . import area_badges

    if not changes:
        return
    user = get_user_model().objects.select_related("userprofile").filter(pk=user_id).first()
    if user is None:
        return

    activities = Activity.objects.filter(user=user)
    first_visits = set()  # area ids
    areas = {}  # area id: whether removing is allowed
    starts = []
    had = {}  # activity id: (start of the day, lift ids, way ids), the rides that a changed day had
    for start_time, ridden, area_ids in changes:
        starts.append(datetime.fromisoformat(start_time))
        if isinstance(ridden, list):  # else a time zone or nothing: no rides known
            lifts, ways, activity = ridden
            # Of several changes of a day the first has what it had before them all
            start, lifts, ways = had.get(activity, (starts[-1], lifts, ways))
            had[activity] = (min(start, starts[-1]), lifts, ways)
        for area_id in area_ids:
            removing = False  # a change queued by older code names its days' areas only
            if area_id < 0:
                area_id, removing = divmod(-area_id, 2)
            else:
                first_visits.add(area_id)
            areas[area_id] = areas.get(area_id, False) or bool(removing)

    # Assigning the area's earliest activity places the first visit again
    target_ids = set()
    for area_id in first_visits:
        target_ids.update(
            activities.filter(ski_area_id=area_id).order_by("start_time", "id").values_list("pk", flat=True)[:1]
        )
    for activity in activities.filter(pk__in=target_ids).select_related("ski_area").order_by("start_time"):
        activity.user = user
        assign_badges(activity)
    before = [(*rides, activity) for activity, rides in had.items()]
    area_badges.refresh(user, areas, since=min(starts), before=before)
