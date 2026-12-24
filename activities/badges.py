import logging
import threading
from collections import defaultdict
from datetime import datetime, timedelta

from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import Exists, OuterRef, Q

from osm import history
from osm.models import Aerialway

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
        "description": "Your best lift rides day this season!",
        "icon": "fa-solid fa-award",
        "rarity": "gold",
        "sort_key": "300_season_best_lifts",
    },
    "SEASON_BEST_DISTANCE": {
        "name": "Season Best - Distance",
        "description": "Your longest distance day this season!",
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


def get_streak_badge_config(days, ski_area_specific=False):
    """Generate badge configuration for streak badges"""
    # Determine rarity and icon based on streak length
    if days <= 3:
        rarity = "bronze"
        icon = "fa-solid fa-calendar-check"
        sort_key = "100_streak_3d"
    elif days <= 7:
        rarity = "silver"
        icon = "fa-solid fa-fire" if not ski_area_specific else "fa-solid fa-map-pin"
        sort_key = "200_streak_7d"
    elif days <= 14:
        rarity = "gold"
        icon = "fa-solid fa-fire" if not ski_area_specific else "fa-solid fa-map-pin"
        sort_key = "300_streak_14d"
    elif days <= 30:
        rarity = "platinum"
        icon = "fa-solid fa-crown"
        sort_key = "400_streak_30d"
    else:
        rarity = "legendary"
        icon = "fa-solid fa-gem"
        sort_key = "500_streak_30d_plus"

    if ski_area_specific:
        natural_key = f"STREAK_SKI_AREA_{days}D"
        name = f"{days} days in a row in a Ski Area"
        description = f"You visited the same ski area {days} days in a row!"
    else:
        natural_key = f"STREAK_GENERAL_{days}D"
        name = f"{days} days in a row"
        description = f"You skied {days} days in a row!"

    return natural_key, {"name": name, "description": description, "icon": icon, "rarity": rarity, "sort_key": sort_key}


def get_or_create_badge_by_natural_key(natural_key, **defaults):
    """Get or create a badge using its natural key"""
    if natural_key in BADGE_CONFIGS:
        config = BADGE_CONFIGS[natural_key]
        badge, _ = Badge.objects.update_or_create(natural_key=natural_key, defaults={**config, **defaults})
        return badge, _
    else:
        # For dynamic badges like streaks
        badge, _ = Badge.objects.update_or_create(natural_key=natural_key, defaults=defaults)
        return badge, _


# (minimum value, natural key), highest first where only the highest tier is awarded
LIFT_RIDE_TIERS = ((5, "LIFTS_5_DAY"), (10, "LIFTS_10_DAY"), (20, "LIFTS_20_DAY"))
ELEVATION_TIERS = ((10000, "ELEVATION_10K_DAY"), (20000, "ELEVATION_20K_DAY"))
DAILY_COMPLETENESS_TIERS = (
    (100, "DAILY_COMPLETENESS_100"),
    (75, "DAILY_COMPLETENESS_75"),
    (50, "DAILY_COMPLETENESS_50"),
    (25, "DAILY_COMPLETENESS_25"),
)
LIFT_VARIETY_TIERS = tuple((count, f"LIFT_VARIETY_{count}") for count in (30, 20, 15, 10, 5))
COMPLETENESS_TIERS = (
    (25, "COMPLETENESS_25"),
    (50, "COMPLETENESS_50"),
    (75, "COMPLETENESS_75"),
    (100, "COMPLETENESS_100"),
)

# Badges that describe one activity alone: removed from it when it no longer qualifies
DAY_BADGE_KEYS = [
    key
    for tiers in (LIFT_RIDE_TIERS, ELEVATION_TIERS, DAILY_COMPLETENESS_TIERS, LIFT_VARIETY_TIERS)
    for _, key in tiers
]
DAILY_COMPLETENESS_KEYS = [key for _, key in DAILY_COMPLETENESS_TIERS]
LIFT_VARIETY_KEYS = [key for _, key in LIFT_VARIETY_TIERS]
COMPLETENESS_KEYS = [key for _, key in COMPLETENESS_TIERS]

# Completeness badges created before this migration was applied are kept when an area's lift total grows
KEEP_BADGES_MIGRATION = "0034_keep_completeness_badges"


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


def _ridden_lift_ids(activity, lift_ids_cache):
    """Ids of the available lifts including the "lifts somebody rode" fallback, or None if the lookup failed."""
    key = (activity.user_id, activity.ski_area_id, "ridden")
    if key not in lift_ids_cache:
        lift_ids = _available_lift_ids(activity)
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


def _held_over_own_total(activity, mapped_ids, held):
    """Those of the activity's daily badges ``held`` that it still earns without the lifts gone from OSM that it didn't
    ride. Its total would else grow when a gone lift is ridden on another day, and take the badge away.
    """
    limit = history.cutoff()
    if limit is None or not held:
        return set()
    used = set(LiftRide.objects.filter(lap__activity=activity).values_list("aerialway", flat=True)) & mapped_ids
    if not used:
        return set()
    unridden = Aerialway.objects.filter(pk__in=mapped_ids - used, verified_on__lt=limit).values_list("pk", flat=True)
    total = len(mapped_ids) - len(unridden)
    return {key for percent, key in DAILY_COMPLETENESS_TIERS if key in held and len(used) * 100 >= percent * total}


def _keep_daily_badge(activity, day_badges, mapped_ids, lift_ids_cache):
    """Keep the activity's old daily completeness badge in ``day_badges`` unless it now earns a higher tier.

    Also one of any age that it earns over its own total (see ``_held_over_own_total``).
    """
    badges_of_activity = ActivityBadge.objects.filter(activity=activity, badge__natural_key__in=DAILY_COMPLETENESS_KEYS)
    old = set(_old_badges(badges_of_activity, mapped_ids, lift_ids_cache).values_list("badge__natural_key", flat=True))
    held = set(badges_of_activity.values_list("badge__natural_key", flat=True))
    old |= _held_over_own_total(activity, mapped_ids, held)
    # DAILY_COMPLETENESS_KEYS runs from the highest tier down
    for natural_key in DAILY_COMPLETENESS_KEYS:
        if natural_key in old:
            for lower in DAILY_COMPLETENESS_KEYS[DAILY_COMPLETENESS_KEYS.index(natural_key) :]:
                day_badges.pop(lower, None)
            day_badges[natural_key] = {}
        if natural_key in day_badges:
            return


def _user_days(user, dates_by_id=None):
    """The user's local ski days as {None: all of them, ski area id: those in that area}.

    ``dates_by_id``, if given, is filled with each activity's local date.
    """
    from .utils.seasons import local_date

    activities = (
        Activity.objects.filter(user=user)
        .select_related("user__userprofile")
        .only("start_time", "timezone", "ski_area", "user", "user__userprofile__timezone")
    )
    days = defaultdict(set)
    for activity in activities:
        date = local_date(activity)
        if dates_by_id is not None:
            dates_by_id[activity.pk] = date
        days[None].add(date)
        if activity.ski_area_id:
            days[activity.ski_area_id].add(date)
    return days


def _streak_length(day, days):
    """Number of consecutive days in ``days`` ending on ``day``."""
    length = 1
    while day - timedelta(days=length) in days:
        length += 1
    return length


def _streak_badges(activity, days=None):
    """Streak badges of the activity as {natural_key: config}, counted in local days (see ``_user_days``)."""
    from .utils.seasons import local_date

    if days is None:
        days = _user_days(activity.user)
    day = local_date(activity)

    badges = {}
    if activity.ski_area_id:
        length = _streak_length(day, days.get(activity.ski_area_id, set()))
        if length > 1:
            natural_key, config = get_streak_badge_config(length, ski_area_specific=True)
            badges[natural_key] = config
    length = _streak_length(day, days.get(None, set()))
    if length > 1:
        natural_key, config = get_streak_badge_config(length, ski_area_specific=False)
        badges[natural_key] = config
    return badges


def _day_badges(activity, mapped_ids, lift_ids_cache, days):
    """Badges the activity earns on its own.

    Returns ``(badges, unknown_keys)``: ``badges`` is {natural_key: config} (empty config: see BADGE_CONFIGS),
    ``unknown_keys`` are those that can't be judged because the lift lookup failed.
    """
    badges = {}
    unknown_keys = set()
    for minimum, natural_key in LIFT_RIDE_TIERS:
        if (activity.num_lift_rides or 0) >= minimum:
            badges[natural_key] = {}
    for minimum, natural_key in ELEVATION_TIERS:
        if (activity.total_descent or 0) >= minimum:
            badges[natural_key] = {}

    if activity.ski_area:
        # Lift variety also counts in areas without mapped lifts, using the ridden ones
        variety_ids = mapped_ids if mapped_ids or mapped_ids is None else _ridden_lift_ids(activity, lift_ids_cache)
        if mapped_ids is None:
            unknown_keys.update(DAILY_COMPLETENESS_KEYS)
        if variety_ids is None:
            unknown_keys.update(LIFT_VARIETY_KEYS)
        else:
            used = set(LiftRide.objects.filter(lap__activity=activity).values_list("aerialway", flat=True))
            if mapped_ids:
                for percent, natural_key in DAILY_COMPLETENESS_TIERS:
                    if len(used & mapped_ids) * 100 >= percent * len(mapped_ids):
                        badges[natural_key] = {}
                        break
            for minimum, natural_key in LIFT_VARIETY_TIERS:
                if len(used & variety_ids) >= minimum:
                    badges[natural_key] = {}
                    break

    badges.update(_streak_badges(activity, days))
    return badges, unknown_keys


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


def assign_badges(activity: Activity, lift_ids_cache=None, days=None):
    """Bring the badges of an activity up to date. Rerunnable.

    Args:
        activity: The activity.
        lift_ids_cache: Optional dict shared between calls to look up each ski area's lifts only once.
        days: Optional ``_user_days`` of the activity's user, shared between calls.
    """
    if lift_ids_cache is None:
        lift_ids_cache = {}
    mapped_ids = _mapped_lift_ids(activity, lift_ids_cache) if activity.ski_area else set()

    day_badges, unknown_keys = _day_badges(activity, mapped_ids, lift_ids_cache, days)
    if activity.ski_area and mapped_ids:
        _keep_daily_badge(activity, day_badges, mapped_ids, lift_ids_cache)
    judged_keys = [key for key in DAY_BADGE_KEYS if key not in unknown_keys]
    ActivityBadge.objects.filter(
        Q(badge__natural_key__in=judged_keys) | Q(badge__natural_key__startswith="STREAK_"), activity=activity
    ).exclude(badge__natural_key__in=day_badges).delete()
    for natural_key, config in day_badges.items():
        badge, _ = get_or_create_badge_by_natural_key(natural_key, **config)
        ActivityBadge.objects.get_or_create(
            activity=activity, badge=badge, defaults={"achieved_on": activity.start_time}
        )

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

    # Season best and overall best badges
    from .utils.seasons import get_season_for_activity

    season_start_year, _ = get_season_for_activity(activity)

    # Get season boundaries for filtering (timezone-aware, including the season's last day)
    from .utils.seasons import get_season_bounds

    season_start_date, season_end_date = get_season_bounds(season_start_year, activity.user)

    # Season best - lift rides
    if activity.num_lift_rides:
        season_activities = Activity.objects.filter(
            user=activity.user,
            start_time__gte=season_start_date,
            start_time__lte=season_end_date,
            num_lift_rides__isnull=False,
        ).order_by("-num_lift_rides", "start_time", "id")

        if season_activities.exists() and season_activities.first().id == activity.id:
            badge, _ = get_or_create_badge_by_natural_key("SEASON_BEST_LIFTS")
            ActivityBadge.objects.get_or_create(
                activity=activity, badge=badge, defaults={"achieved_on": activity.start_time}
            )

            # Remove badge from other activities in the same season
            ActivityBadge.objects.filter(
                badge=badge,
                activity__user=activity.user,
                activity__start_time__gte=season_start_date,
                activity__start_time__lte=season_end_date,
            ).exclude(activity=activity).delete()

    # Season best - distance
    if activity.total_distance:
        season_activities = Activity.objects.filter(
            user=activity.user,
            start_time__gte=season_start_date,
            start_time__lte=season_end_date,
            total_distance__isnull=False,
        ).order_by("-total_distance", "start_time", "id")

        if season_activities.exists() and season_activities.first().id == activity.id:
            badge, _ = get_or_create_badge_by_natural_key("SEASON_BEST_DISTANCE")
            ActivityBadge.objects.get_or_create(
                activity=activity, badge=badge, defaults={"achieved_on": activity.start_time}
            )

            # Remove badge from other activities in the same season
            ActivityBadge.objects.filter(
                badge=badge,
                activity__user=activity.user,
                activity__start_time__gte=season_start_date,
                activity__start_time__lte=season_end_date,
            ).exclude(activity=activity).delete()

    # Overall best - lift rides
    if activity.num_lift_rides:
        all_activities = Activity.objects.filter(user=activity.user, num_lift_rides__isnull=False).order_by(
            "-num_lift_rides", "start_time", "id"
        )

        if all_activities.exists() and all_activities.first().id == activity.id:
            badge, _ = get_or_create_badge_by_natural_key("OVERALL_BEST_LIFTS")
            ActivityBadge.objects.get_or_create(
                activity=activity, badge=badge, defaults={"achieved_on": activity.start_time}
            )

            # Remove badge from all other activities
            ActivityBadge.objects.filter(badge=badge, activity__user=activity.user).exclude(activity=activity).delete()

    # Overall best - distance
    if activity.total_distance:
        all_activities = Activity.objects.filter(user=activity.user, total_distance__isnull=False).order_by(
            "-total_distance", "start_time", "id"
        )

        if all_activities.exists() and all_activities.first().id == activity.id:
            badge, _ = get_or_create_badge_by_natural_key("OVERALL_BEST_DISTANCE")
            ActivityBadge.objects.get_or_create(
                activity=activity, badge=badge, defaults={"achieved_on": activity.start_time}
            )

            # Remove badge from all other activities
            ActivityBadge.objects.filter(badge=badge, activity__user=activity.user).exclude(activity=activity).delete()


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

        days = _user_days(user_obj)
        for activity in activities:
            assign_badges(activity, lift_ids_cache, days)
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
    from .utils.seasons import get_season_bounds, get_season_for_activity, local_date

    if not changes:
        return
    user = get_user_model().objects.select_related("userprofile").filter(pk=user_id).first()
    if user is None:
        return

    dates_by_id = {}
    days = _user_days(user, dates_by_id)
    activities = Activity.objects.filter(user=user)
    changed_days, area_ids, season_years = set(), set(), set()
    for start_time, timezone_name, changed_area_ids in changes:
        changed = Activity(user=user, start_time=datetime.fromisoformat(start_time), timezone=timezone_name)
        changed_days.add(local_date(changed))
        season_years.add(get_season_for_activity(changed)[0])
        area_ids.update(changed_area_ids)

    # Streaks: the unbroken run of days after each changed day
    later_days = set()
    for day in changed_days:
        day += timedelta(days=1)
        while day in days.get(None, set()) and day not in later_days:
            later_days.add(day)
            day += timedelta(days=1)
    target_ids = {pk for pk, date in dates_by_id.items() if date in later_days}

    # Completeness and first visit: assigning the area's earliest activity places both again
    for area_id in area_ids:
        target_ids.update(
            activities.filter(ski_area_id=area_id).order_by("start_time", "id").values_list("pk", flat=True)[:1]
        )

    # Season and overall bests
    scopes = [activities]
    for year in season_years:
        start, end = get_season_bounds(year, user)
        scopes.append(activities.filter(start_time__gte=start, start_time__lte=end))
    for scope in scopes:
        for field in ("num_lift_rides", "total_distance"):
            top = scope.filter(**{f"{field}__isnull": False}).order_by(f"-{field}", "start_time", "id")
            target_ids.update(top.values_list("pk", flat=True)[:1])

    lift_ids_cache = {}
    for activity in activities.filter(pk__in=target_ids).select_related("ski_area").order_by("start_time"):
        activity.user = user
        assign_badges(activity, lift_ids_cache, days)
