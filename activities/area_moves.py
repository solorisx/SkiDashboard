"""Days on a ski area without a boundary move to the polygon of the same place (``osm.same_areas``).

A new day goes to the polygon, so the history of a place would else be split. This runs after every map import
(``osm.tasks``) and writes nothing if there is nothing to move. A day only ever moves from an area without a boundary
to one with a boundary. Only the area of the day changes: its runs and rides stay, also the corrected ones.

A day stays where it is if a season pass of its user covers it there, and none covers it at the polygon.
"""

import logging
from collections import Counter
from time import monotonic

from django.contrib.auth.models import User
from django.db import OperationalError, connection, transaction

from cost.models import user_season_passes
from cost.tasks import recompute_activity_costs
from osm.same_areas import polygon_of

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
    """Move the days of all areas without a boundary that are the same place as a polygon, one per transaction."""
    on_areas = Activity.objects.filter(ski_area__isnull=False, ski_area__geom__isnull=True)
    # The earliest day first, so that a badge for a threshold is placed once
    days = list(on_areas.order_by("start_time", "pk").values_list("pk", "user_id", "ski_area_id"))
    polygons = polygon_of({area_id for _pk, _user_id, area_id in days})
    days = [day for day in days if day[2] in polygons]
    if not days:
        return
    deadline = monotonic() + BUDGET_SECONDS
    counts = Counter()
    moved_areas, moved_users = set(), set()
    try:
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
                    moved_users.add(user_id)
    finally:
        _queue_costs(moved_users)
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


def _queue_costs(user_ids):
    for user_id in user_ids:
        try:
            recompute_activity_costs.delay(user_id)
        except Exception as error:
            logger.error("Costs not queued after moving days: %s", type(error).__name__)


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
        # The signal of this save clusters the user's trips again, whose names go by the areas
        activity.save(update_fields=["ski_area"])
        assign_badges(activity)
        schedule_badge_refresh(user_id, activity.start_time, activity.timezone, [area_id, polygon_id])
    return MOVED
