"""A user's Strava link: what there is to say about it, and starting a sync.

Nothing here calls Strava, and nothing returned names the athlete or holds an id or a token.

What Strava granted is read from the address it sends the browser back to (``note_granted``); ``opt_in_strava_write``
is only switched on by that, never by asking for it.
"""

from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.models import SocialAccount
from django.conf import settings

from core.models import UserProfile
from core.ratelimit import refund

from . import history_import, sync_status
from .tasks import sync_user_activities_task

# Session keys. The marks are read by core.strava_adapter: the second adds writing to what is asked at Strava
REAUTH = "strava_reauth_needed"
ASK_WRITE = "strava_reauth_write_scope"
# What was asked of Strava, or is needed, and was not granted: a list of "read" and "write"
MISSING = "strava_missing"


def _account(user):
    return SocialAccount.objects.filter(user=user, provider="strava")


def connected(user):
    return _account(user).exists()


def _current_sync(user_id, account):
    """The sync state, without a failure for want of access that a later sign-in at Strava has settled.

    Signing in again with a linked account queues nothing and leaves the state, but saves the account (and its new
    token), so ``last_login`` tells. Decided here, so that it holds in every tab and after a reload.
    """
    sync = sync_status.get(user_id)
    access = (sync_status.RECONNECT, sync_status.NOT_CONNECTED)
    if sync["state"] != sync_status.FAILED or sync["reason"] not in access or account is None:
        return sync
    if account.last_login.timestamp() <= sync.get("updated_at", 0):
        return sync
    return {**sync, "state": sync_status.IDLE, "reason": None}


def can_connect(request):
    """Whether a Strava app is set up. Not ``provider_login_url``, which raises without one."""
    return bool(get_adapter(request).list_apps(request, provider="strava"))


def first_import_days(profile):
    """How far back the first import goes; None if older days come too (see ``activities.tasks``)."""
    if history_import.enabled() or (profile and profile.is_premium_active()):
        return None
    return settings.FREE_TIER_MAX_SYNC_DAYS


def note_granted(request, sociallogin):
    """Act on what Strava granted at a sign-in or connect. Without ``scope`` in the address, nothing was."""
    owner = sociallogin.account.user
    granted = request.GET.get("scope", "").split(",")
    writes = "activity:write" in granted
    asked = bool(request.session.get(ASK_WRITE))
    own = request.user.is_authenticated and request.user.pk == owner.pk
    profile = UserProfile.objects.filter(user=owner)
    if not writes:
        profile.update(opt_in_strava_write=False)
    elif asked and own:
        profile.update(opt_in_strava_write=True)
    # Another account's link that someone tried to connect: nothing to tell them about their own
    if not (own or request.user.is_anonymous):
        return
    missing = []
    if "scope" in request.GET and "activity:read" not in granted:
        missing.append("read")
    if asked and not writes:
        missing.append("write")
    if missing:
        request.session[MISSING] = missing
    else:
        request.session.pop(MISSING, None)


def set_write(request, wanted):
    """Ask for writing at the next connect, or switch it off now.

    Switching on only marks the session: the setting follows what Strava then grants.
    """
    if wanted:
        request.session[ASK_WRITE] = True
        return
    UserProfile.objects.filter(user=request.user).update(opt_in_strava_write=False)
    for mark in (REAUTH, ASK_WRITE):
        request.session.pop(mark, None)
    missing = [what for what in request.session.pop(MISSING, []) if what != "write"]
    if missing:
        request.session[MISSING] = missing


def state(request):
    """The link and the sync of the signed-in user."""
    user = request.user
    profile = UserProfile.objects.filter(user=user).first()
    account = _account(user).first()
    return {
        "connected": account is not None,
        "can_connect": can_connect(request),
        "first_import_days": first_import_days(profile),
        "last_synced": profile.last_strava_sync if profile else None,
        "sync": _current_sync(user.id, account),
        "history": history_import.status(user.id),
        "may_write": bool(profile and profile.opt_in_strava_write),
        "missing": request.session.get(MISSING, []) if account else [],
    }


def queue_sync(user_id, limit, delay=None):
    """Queue a sync of new activities that ``limit``, a ``strava_sync`` hit, has allowed.

    If it can't be queued, the allowance is given back, the sync reads as failed and the error is raised for the
    caller to log. ``delay`` stands in for the task's own.
    """
    # Before the task is queued, so that a fast sync is not reported as queued again
    sync_status.start(user_id, sync_status.QUEUED)
    try:
        (delay or sync_user_activities_task.delay)(user_id, all=False, update=False)
    except Exception:
        refund(limit)
        sync_status.fail(user_id, sync_status.STRAVA_ERROR)
        raise
