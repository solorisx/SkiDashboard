"""Days move to the outline on the map that is the same place (``osm.same_areas``): from an area without a boundary,
and from an outline that is gone.

A new day goes to that outline, so the history of a place would else be split. This runs after every map import
(``osm.tasks``) and writes nothing if there is nothing to move. Days only move towards an outline on the map, so none
is taken back. Only the area of the day changes, and with it its cost and value: its runs and rides stay,
also the corrected ones. The amounts are written with the area, so that no queued task can get lost between the two.

A day stays where it is if a season pass of its user covers it there, and none covers it at the other outline.
Passes and network memberships are not changed; a membership that lacks the outline is logged.
"""

import logging
from collections import Counter
from time import monotonic

from django.contrib.auth.models import User
from django.db import OperationalError, connection, transaction
from django.db.models import Q

from cost.costing import compute_activity_cost
from cost.models import user_season_passes
from osm.models import SkiAreaNetworkMember
from osm.same_areas import gone_outline_q, outline_cutoff, polygon_of

from .badges import assign_badges, schedule_badge_refresh
from .models import Activity
from .ride_edits import LOCK_ERRORS, LOCK_TIMEOUT, _lock_activity, _lock_cache_version
from .utils.seasons import local_date

logger = logging.getLogger(__name__)

# The follow-ups of an import have an hour; the days left after this wait for the next import
BUDGET_SECONDS = 600
# As many pairs of old and new area ids as the log line names
LOGGED_PAIRS = 100

MOVED, KEPT = "moved", "kept"


def move_days():
    """After an import: move the days, then name the memberships that lack the outline."""
    _move_days()
    _log_memberships()


def _log_memberships():
    """Name the memberships of a network in whose area's place another outline counts, which the network lacks."""
    members = set(SkiAreaNetworkMember.objects.values_list("ski_area_network_id", "member_id"))
    polygons = polygon_of({area_id for _network_id, area_id in members}, on_map=True)
    missing = sorted(
        (network_id, area_id, polygons[area_id])
        for network_id, area_id in members
        if area_id in polygons and (network_id, polygons[area_id]) not in members
    )
    if not missing:
        return
    named = ", ".join(f"{network}: {area}->{polygon}" for network, area, polygon in missing[:LOGGED_PAIRS])
    if len(missing) > LOGGED_PAIRS:
        named += f" and {len(missing) - LOGGED_PAIRS} more"
    logger.info("Same places: memberships without the outline (network: area->outline): %s", named)


def _move_days():
    """Move the days of all areas that have another outline in their place, one per transaction."""
    sources = Q(ski_area__geom__isnull=True) | gone_outline_q(outline_cutoff(), "ski_area__")
    on_areas = Activity.objects.filter(sources, ski_area__isnull=False)
    # The earliest day first, so that a badge for a threshold is placed once
    days = list(on_areas.order_by("start_time", "pk").values_list("pk", "user_id", "ski_area_id"))
    polygons = polygon_of({area_id for _pk, _user_id, area_id in days}, on_map=True)
    days = [day for day in days if day[2] in polygons]
    if not days:
        return
    deadline = monotonic() + BUDGET_SECONDS
    counts = Counter()
    moved_areas = set()
    for activity_id, user_id, area_id in days:
        if monotonic() >= deadline:
            counts["skipped"] += 1
            continue
        try:
            result = _move_day(activity_id, user_id, area_id, polygons[area_id])
        except OperationalError as error:
            if getattr(error.__cause__, "sqlstate", None) not in LOCK_ERRORS:
                logger.error("A day of ski area %s not moved: %s", area_id, type(error).__name__)
            counts["skipped"] += 1
        except Exception as error:
            logger.error("A day of ski area %s not moved: %s", area_id, type(error).__name__)
            counts["skipped"] += 1
        else:
            counts[result] += 1
            if result == MOVED:
                moved_areas.add(area_id)
    # A move can't be undone by itself: the ids are what a wrong one can be traced by
    pairs = ", ".join(f"{area_id}->{polygons[area_id]}" for area_id in sorted(moved_areas)[:LOGGED_PAIRS])
    if len(moved_areas) > LOGGED_PAIRS:
        pairs += f" and {len(moved_areas) - LOGGED_PAIRS} more"
    logger.info(
        "Same places: %s days of %s areas moved, %s days kept for a pass, %s days skipped; %s",
        counts[MOVED],
        len(moved_areas),
        counts[KEPT],
        counts["skipped"],
        pairs or "-",
    )


def _move_day(activity_id, user_id, area_id, polygon_id):
    """Move one day; returns MOVED, KEPT, or None if it isn't there any more. Its version and flags stay."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
        # The locks of a correction (``ride_edits._correction``), without what marks the day as corrected
        owner = User.objects.select_for_update(no_key=True).filter(pk=user_id).first()
        activity = owner and _lock_activity(activity_id, owner)
        # Read after the lock: a forced re-parse may have given it another area
        if activity is None or activity.ski_area_id != area_id:
            return None
        activity.user = owner
        day = local_date(activity)
        passes = user_season_passes(owner)
        if any(p.covers_day(area_id, day) for p in passes) and not any(p.covers_day(polygon_id, day) for p in passes):
            return KEPT
        _lock_cache_version(user_id)
        activity.ski_area_id = polygon_id
        activity.cost, activity.value = compute_activity_cost(activity, passes)
        # The signal of this save clusters the user's trips again, whose names go by the areas
        activity.save(update_fields=["ski_area", "cost", "cost_currency", "value", "value_currency"])
        assign_badges(activity)
        schedule_badge_refresh(user_id, activity.start_time, activity.timezone, [area_id, polygon_id])
    return MOVED
