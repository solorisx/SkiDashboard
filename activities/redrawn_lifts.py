"""Rides on a lift that was redrawn on the map move to the new one.

"New" goes by the lift's id, on every page, in the badges and in the summary mail, so a lift that is drawn anew would
count as never ridden. This runs after every map import (``osm.tasks``) and writes nothing if no lift was redrawn.
Manually corrected days are included: the lift a person has ridden stays the same one (ADR-0011).
"""

import logging
from time import monotonic

from django.contrib.auth.models import User
from django.db import OperationalError, connection, transaction

from osm import history

from .badges import assign_badges, schedule_badge_refresh
from .models import LiftRide
from .ride_edits import LOCK_ERRORS, LOCK_TIMEOUT, _lock_activity, _lock_cache_version

logger = logging.getLogger(__name__)

WORLD = (-180, -90, 180, 90)
# The follow-ups of an import have an hour; the days left after this wait for the next import
BUDGET_SECONDS = 600
# As many pairs of old and new lift ids as the log line names
LOGGED_PAIRS = 100


def move_to(rides, moves):
    """Give the rides on a redrawn lift the new one; ``moves`` is that of ``history.replacements``."""
    for ride in rides:
        if ride.aerialway_id in moves:
            ride.aerialway_id = moves[ride.aerialway_id]
            ride.save(update_fields=["aerialway"])


def move_rides():
    """Move all rides on lifts that are gone and have been redrawn, one day per transaction."""
    gone = LiftRide.objects.filter(history.gone_q("aerialway__"))
    ids = set(gone.values_list("aerialway_id", flat=True).distinct())
    if not ids:
        return
    moves = history.replacements(ids, WORLD)
    if not moves:
        return
    # The earliest day first, so that a badge for a threshold is placed once
    days = list(
        LiftRide.objects.filter(aerialway_id__in=moves)
        .order_by("lap__activity__start_time", "lap__activity_id")
        .values_list("lap__activity_id", "lap__activity__user_id", "lap__activity__start_time")
        .distinct()
    )
    deadline = monotonic() + BUDGET_SECONDS
    rides = moved_days = skipped = 0
    for activity_id, user_id, _start in days:
        if monotonic() >= deadline:
            skipped += 1
            continue
        try:
            moved = _move_day(activity_id, user_id, moves)
        except OperationalError as error:
            if getattr(error.__cause__, "sqlstate", None) not in LOCK_ERRORS:
                logger.error("Rides of activity %s not moved: %s", activity_id, type(error).__name__)
            skipped += 1
        except Exception as error:
            logger.error("Rides of activity %s not moved: %s", activity_id, type(error).__name__)
            skipped += 1
        else:
            rides += moved
            moved_days += bool(moved)
    # A move can't be undone by itself: the ids are what a wrong one can be traced by
    pairs = ", ".join(f"{old}->{new}" for old, new in sorted(moves.items())[:LOGGED_PAIRS])
    if len(moves) > LOGGED_PAIRS:
        pairs += f" and {len(moves) - LOGGED_PAIRS} more"
    logger.info(
        "Redrawn lifts: %s lifts, %s rides on %s days moved, %s days skipped; %s",
        len(moves),
        rides,
        moved_days,
        skipped,
        pairs,
    )


def _move_day(activity_id, user_id, moves):
    """Move the rides of one day; returns how many. Its version, its flag and the correction log stay."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
        # The locks of a correction (``ride_edits._correction``), without what marks the day as corrected
        owner = User.objects.select_for_update(no_key=True).filter(pk=user_id).first()
        activity = owner and _lock_activity(activity_id, owner)
        if activity is None:
            return 0
        _lock_cache_version(user_id)
        # Read after the lock: a re-parse or a correction may have replaced them
        rides = list(
            LiftRide.objects.filter(lap__activity=activity, aerialway_id__in=moves).select_related("lap__activity")
        )
        if not rides:
            return 0
        move_to(rides, moves)
        activity.user = owner
        assign_badges(activity)
        # With the line: the lift can lie in an area that the day crosses but isn't assigned to
        schedule_badge_refresh(user_id, activity.start_time, activity.timezone, [activity.ski_area_id], activity.geom)
    return len(rides)
