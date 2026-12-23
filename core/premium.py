import logging
import re
from datetime import timedelta
from functools import wraps

from allauth.socialaccount.models import SocialAccount
from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect
from django.utils import timezone

from core.models import UserProfile

logger = logging.getLogger(__name__)

_PLAN_DURATIONS = {
    "monthly": 30,
    "yearly": 365,
}
# Public alias for callers outside this module.
PLAN_DURATIONS = _PLAN_DURATIONS


def _queue_history_import(user_id):
    """Queue an import of the user's whole Strava history. Never raises: the grant is already saved."""
    # Imported here to avoid an import cycle with core.models
    from activities import sync_status
    from activities.tasks import sync_user_activities_task

    try:
        sync_status.start(user_id, sync_status.QUEUED)
        sync_user_activities_task.delay(user_id, all=True, update=False)
    except Exception as exc:
        logger.error(f"Could not queue the history import of user {user_id}: {type(exc).__name__}")
        sync_status.fail(user_id, sync_status.STRAVA_ERROR)


def grant_premium(user, source, plan="yearly", granted_by=None):
    """Grant premium to a user. Duration depends on plan: monthly=30 days, yearly=365 days."""
    if plan not in _PLAN_DURATIONS:
        plan = "yearly"
    profile, _ = UserProfile.objects.get_or_create(user=user)
    was_active = profile.is_premium_active()
    profile.is_premium = True
    profile.premium_plan = plan
    profile.premium_expires_at = timezone.now() + timedelta(days=_PLAN_DURATIONS[plan])
    profile.premium_granted_at = timezone.now()
    profile.premium_payment_source = source
    profile.premium_granted_by = granted_by
    profile.premium_expiry_30d_notified = False
    profile.premium_expiry_7d_notified = False
    profile.save(
        update_fields=[
            "is_premium",
            "premium_plan",
            "premium_expires_at",
            "premium_granted_at",
            "premium_payment_source",
            "premium_granted_by",
            "premium_expiry_30d_notified",
            "premium_expiry_7d_notified",
        ]
    )
    logger.info(f"Granted {plan} premium to user {user.pk} via {source}, expires {profile.premium_expires_at}")
    if not was_active and SocialAccount.objects.filter(user=user, provider="strava").exists():
        transaction.on_commit(lambda: _queue_history_import(user.pk))


def revoke_premium(user):
    """Revoke premium membership immediately."""
    try:
        profile = user.userprofile
    except UserProfile.DoesNotExist:
        logger.info(f"Revoke premium skipped for user {user.pk}: no profile")
        return
    profile.is_premium = False
    profile.premium_expires_at = None
    profile.save(update_fields=["is_premium", "premium_expires_at"])
    logger.info(f"Revoked premium for user {user.pk}")


def get_current_season_label(user):
    """Return current season label e.g. '2025-2026'."""
    from activities.utils.seasons import get_season_dates

    start, _ = get_season_dates(current=True, user=user)
    return f"{start.year}-{start.year + 1}"


def filter_seasons_for_user(seasons, user):
    """Return only seasons the user may view. Free users see current season only."""
    if is_premium_user(user):
        return seasons
    current = get_current_season_label(user)
    return [s for s in seasons if s == current]


def premium_required(view_func):
    """Decorator: redirect non-premium users to the premium info page."""

    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        if request.user.is_authenticated and not is_premium_user(request.user):
            messages.warning(request, "This feature requires a Premium membership.")
            return redirect("premium_info")
        return view_func(request, *args, **kwargs)

    return wrapped


_SEASON_RE = re.compile(r"([1-9][0-9]{3})-([1-9][0-9]{3})")


def is_premium_user(user):
    """True if the user may use premium features.

    With PREMIUM_ENABLED off that is every signed-in user. Otherwise it takes an active membership,
    and fails closed when there is no profile.
    """
    if not settings.PREMIUM_ENABLED:
        return bool(user.is_authenticated)
    try:
        return bool(user.userprofile.is_premium_active())
    except Exception:
        return False


def is_valid_season_label(season):
    """True for 'YYYY-YYYY' where the second year is the first plus one."""
    match = _SEASON_RE.fullmatch(season or "")
    return bool(match) and int(match.group(2)) == int(match.group(1)) + 1


def premium_season_required(view_func):
    """Decorator: validate the season, restrict free users to the current season.

    A malformed season gives a 404 for everyone. Free users without a season get the current season;
    free users asking for another season are redirected to the premium info page.
    """

    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        season = kwargs.get("season")
        if season and not is_valid_season_label(season):
            raise Http404("Invalid season")
        if request.user.is_authenticated and not is_premium_user(request.user):
            current = get_current_season_label(request.user)
            if not season:
                kwargs["season"] = current
            elif season != current:
                messages.warning(request, "Upgrade to Premium to view past seasons.")
                return redirect("premium_info")
        return view_func(request, *args, **kwargs)

    return wrapped
