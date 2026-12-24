"""Changes to a user's settings and what they refresh, for the old pages and the API."""

from django.db import transaction

from activities.tasks import reassign_badges_task
from activities.trips import cluster_activities_into_trips
from activities.utils import completeness_cache
from core.forms import timezone_names
from core.models import UserProfile
from cost.tasks import recompute_activity_costs
from osm.models import LiftFilterConfig

# Storing one of these would end detection while the profile is effectively still on UTC
UTC_ALIASES = frozenset({"UTC", "Etc/UTC", "Etc/UCT", "Etc/Universal", "Etc/Zulu", "UCT", "Universal", "Zulu"})
SEASON_FIELDS = frozenset({"season_start_month", "season_start_day"})


class UnknownLiftType(ValueError):
    pass


def offered_lift_types():
    """The lift types a user can leave out, the most frequent first."""
    return [lift_type for lift_type, _name in LiftFilterConfig.get_popular_lift_types()]


def refresh(user, changed):
    """Refresh what depends on the profile time zone or the season start. Call after the save of ``changed``."""
    if not ({"timezone"} | SEASON_FIELDS) & set(changed):
        return
    # UserProfile.save() already bumps the completeness cache when the season start changes
    if "timezone" in changed:
        completeness_cache.bump(user.id)
    user_id = user.id
    try:
        cluster_activities_into_trips(user)
    finally:
        # Queued also if the trips fail: the setting is stored, and saving it again would refresh nothing.
        # Local dates and seasons shift for every activity, so the badges are all reassigned
        transaction.on_commit(lambda: reassign_badges_task.delay(user_id), robust=True)
        # Robust, so an unreachable broker doesn't fail the save
        transaction.on_commit(lambda: recompute_activity_costs.delay(user_id), robust=True)


def _lift_types(stored, wanted):
    """The list to store for ``wanted``. A stored type that isn't offered any more stays."""
    offered = offered_lift_types()
    if set(wanted) - set(offered) - set(stored):
        raise UnknownLiftType
    keep = set(wanted) | (set(stored) - set(offered))
    if keep == set(stored):
        return stored
    order = offered + [lift_type for lift_type in stored if lift_type not in offered]
    return [lift_type for lift_type in order if lift_type in keep]


def apply(user, changes):
    """Store ``changes`` ({profile field: value}) and refresh what depends on them; returns the profile.

    The row is locked and only fields with another value are saved, so that changes made at the same time to
    different fields are all kept. A time zone sent by the user confirms the profile: detection leaves it alone.
    """
    changes = dict(changes)
    if "timezone" in changes:
        changes["profile_confirmed"] = True
    with transaction.atomic():
        profile, _created = UserProfile.objects.select_for_update().get_or_create(user=user)
        if "excluded_lift_types" in changes:
            changes["excluded_lift_types"] = _lift_types(
                profile.excluded_lift_types or [], changes["excluded_lift_types"]
            )
        changed = [name for name, value in changes.items() if getattr(profile, name) != value]
        for name in changed:
            setattr(profile, name, changes[name])
        if changed:
            profile.save(update_fields=[*changed, "modified_on"])
    user.userprofile = profile
    refresh(user, changed)
    # Again after the commit: what another request computed until then holds the old setting
    if ({"excluded_lift_types"} | SEASON_FIELDS) & set(changed):
        transaction.on_commit(lambda: completeness_cache.bump(user.id), robust=True)
    return profile


def is_detectable(zone):
    """Whether a browser's zone is one to store: a known one, and not a name for UTC."""
    return isinstance(zone, str) and zone not in UTC_ALIASES and zone in timezone_names()


def store_detected_time_zone(user, zone):
    """Store the browser's zone for a user who is still on UTC and hasn't saved their settings."""
    # One conditional update, so a settings save that lands first is not overwritten
    updated = UserProfile.objects.filter(user=user, timezone="UTC", profile_confirmed=False).update(timezone=zone)
    if updated:
        refresh(user, ["timezone"])
    return bool(updated)
