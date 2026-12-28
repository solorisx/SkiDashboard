"""A user's Strava link: what there is to say about it, and starting a sync.

Nothing returned names the athlete or holds an id or a token. Strava is called only at a sign-in, to see whether the
token held so far still works (``keeps_old_token``, also at a refused connect),
and to revoke at a disconnect (``disconnect``).

What Strava granted is read from the address it sends the browser back to (``note_granted``); ``opt_in_strava_write``
and ``strava_read_private`` are only switched on by that, never by asking for them.
"""

import logging
from time import monotonic

from allauth.account.models import EmailAddress
from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.models import SocialAccount, SocialToken
from django.conf import settings
from django.db import OperationalError, connection, transaction
from django.db.models import Q

from core.account_deletion import LOCK_TIMEOUT, StravaLink, disconnect_strava, is_busy
from core.models import UserProfile
from core.ratelimit import refund

from . import history_import, source_removal, sync_status, write_access
from .first_import import forget_private_import
from .strava_interface import refresh_strava_token
from .tasks import sync_user_activities_task

logger = logging.getLogger(__name__)

# Session keys. The marks are read by core.strava_adapter: the second and third add writing and private activities to
# what is asked at Strava
REAUTH = "strava_reauth_needed"
ASK_WRITE = "strava_reauth_write_scope"
ASK_PRIVATE = "strava_ask_private"
# What was asked of Strava, or is needed, and was not granted: a list of "read", "write" and "private"
MISSING = "strava_missing"
# Strava's permission for activities that only their user can see
READ_ALL = "activity:read_all"
# (connect, read) of the refresh at a sign-in or a refused connect:
# with Strava's two answers before it, gunicorn's 30 s must not run out
SIGN_IN_REFRESH_TIMEOUT = (3, 5)
# PostgreSQL's "lock_not_available"
LOCKED = "55P03"
# Where the client's own way to Strava comes back to
SETTINGS_PATH = "/app/settings/strava"


class NoWayIn(Exception):
    """Without a confirmed address, Strava may be the only way into the account."""


class Busy(Exception):
    """Somebody else holds the link's rows: nothing changed."""


def _account(user):
    return SocialAccount.objects.filter(user=user, provider="strava")


def connected(user):
    return _account(user).exists()


def can_sign_in(user):
    """Whether there is a way in without Strava: a confirmed address takes a password or a reset."""
    return EmailAddress.objects.filter(user=user, verified=True).exists()


def disconnect(user):
    """Remove every Strava link of ``user``, then revoke the access at Strava. Imported days stay, see ``source_removal``.

    True if revoked, False if Strava may not have heard of it, None if there was no link. Raises ``NoWayIn`` or
    ``Busy``, having changed nothing. Don't call it inside a transaction: the revoke comes after the commit.
    """
    started = monotonic()
    if not can_sign_in(user):
        raise NoWayIn
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
            # Tokens first, then accounts, as the deauthorisation task takes them
            tokens = SocialToken.objects.select_for_update(of=("self",)).select_related("app")
            tokens = list(tokens.filter(account__user=user, account__provider="strava").order_by("pk"))
            accounts = list(_account(user).select_for_update().order_by("pk"))
            if not accounts:
                return None
            UserProfile.objects.filter(user=user).update(opt_in_strava_write=False, strava_read_private=False)
            logger.info("Deleting Strava SocialAccount and SocialToken for user %s", user.pk)
            for account in accounts:
                account.delete()  # takes its tokens with it
    except OperationalError as exc:
        if not is_busy(exc):
            raise
        raise Busy from exc
    write_access.forget(user.pk)
    return disconnect_strava(user.pk, StravaLink(linked=True, tokens=tokens), started)


def forget_marks(request):
    """Drop what the session holds about a link that is gone."""
    for mark in (REAUTH, ASK_WRITE, ASK_PRIVATE, MISSING):
        request.session.pop(mark, None)


def _current_sync(user_id, account):
    """The sync state, without a failure for want of access that a later sign-in at Strava has settled.

    Signing in again with a linked account queues nothing and leaves the state, but saves the account (and its new
    token), so ``last_login`` tells. Decided here, so that it holds in every tab and after a reload.
    """
    sync = sync_status.get(user_id)
    if account is None:
        # What a sync was at when the link went is over
        return {**sync, "state": sync_status.IDLE, "reason": None, "resume_at": None}
    access = (sync_status.RECONNECT, sync_status.NOT_CONNECTED)
    if sync["state"] != sync_status.FAILED or sync["reason"] not in access:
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


def _may_read(granted):
    """Strava's permission for private activities covers all others too."""
    return "activity:read" in granted or READ_ALL in granted


def note_granted(request, sociallogin):
    """Act on what Strava granted at a sign-in or connect.

    Without ``scope`` in the address nothing counts as granted, but the settings stay as they are: a write that Strava
    refuses switches writing off.

    ``private_switched_on`` is set on ``sociallogin`` if private days went on just now, for the import that follows.
    """
    if keeps_old_token(request, sociallogin):
        # Not stored: the token held so far stays, and with it what it may do
        sociallogin.token = None
        return
    owner = sociallogin.account.user
    granted = request.GET.get("scope", "").split(",")
    writes = "activity:write" in granted
    asked = bool(request.session.get(ASK_WRITE))
    asked_private = bool(request.session.get(ASK_PRIVATE))
    own = request.user.is_authenticated and request.user.pk == owner.pk
    profile = UserProfile.objects.filter(user=owner)
    lost_private = False
    if "scope" in request.GET:
        # Writing is no use without reading: a ride is read before it is written to
        if not (writes and _may_read(granted)):
            # Said only where it was on
            if profile.filter(opt_in_strava_write=True).update(opt_in_strava_write=False):
                write_access.lost(owner.pk)
        elif own:
            if asked:
                profile.update(opt_in_strava_write=True)
            # Granted again, whether or not this session asked: nothing is lost any more
            write_access.forget(owner.pk)
        if READ_ALL not in granted:
            lost_private = bool(profile.filter(strava_read_private=True).update(strava_read_private=False))
            if lost_private:
                forget_private_import(owner.pk, sociallogin.account.pk)
        elif own and asked_private:
            switched_on = profile.filter(strava_read_private=False).update(strava_read_private=True)
            sociallogin.private_switched_on = bool(switched_on)
    # Another account's link that someone tried to connect: nothing to tell them about their own
    if not (own or request.user.is_anonymous):
        return
    missing = []
    if "scope" in request.GET and not _may_read(granted):
        missing.append("read")
    if asked and not writes and not profile.filter(opt_in_strava_write=True).exists():
        missing.append("write")
    if lost_private or (asked_private and not profile.filter(strava_read_private=True).exists()):
        missing.append("private")
    _set_missing(request, missing)


def note_unread_signup(request, sociallogin):
    """A sign-up through Strava sends neither "added" nor "updated": note here that reading was not granted."""
    if sociallogin.is_existing or not request.user.is_anonymous or "scope" not in request.GET:
        return
    if not _may_read(request.GET["scope"].split(",")):
        _set_missing(request, ["read"])


def _set_missing(request, missing):
    if missing:
        request.session[MISSING] = missing
    else:
        request.session.pop(MISSING, None)


def keeps_old_token(request, sociallogin):
    """Whether the new token is to be dropped in favour of the one held for the account.

    allauth would store the new one whoever is signed in. Never here for the account's own user. Otherwise the old one
    is tried:

    - at a ``connect`` or ``redirect``, whatever was granted: neither is a sign-in to the account, so it should stay
      as it was.
    - at a sign-in, from whatever page: if its owner has writing on and Strava did not grant both reading and writing,
      or has private days on and Strava did not grant those, as the new token could then do less than the old one.

    It stays if Strava still refreshes it, or somebody else is refreshing it right now. Anything else, also no answer,
    takes the new one. A refresh shows that the access lives, not that it may write: the setting can be on before
    Strava grants writing, and then the next write that is refused switches it off and says so.
    """
    owner = sociallogin.account.user
    # ``pk`` is None when signed out
    if request.user.pk == owner.pk:
        return False
    if sociallogin.state.get("process") not in ("connect", "redirect"):
        granted = request.GET.get("scope", "").split(",")
        less = Q()
        if not (_may_read(granted) and "activity:write" in granted):
            less |= Q(opt_in_strava_write=True)
        if READ_ALL not in granted:
            less |= Q(strava_read_private=True)
        # An empty condition would match every profile
        if not less or not UserProfile.objects.filter(less, user=owner).exists():
            return False
    try:
        with transaction.atomic():
            # Locked as in get_access_token, so that only one caller refreshes; a sign-in doesn't wait for another
            tokens = SocialToken.objects.select_for_update(of=("self",), nowait=True).select_related("app")
            token = tokens.get(account=sociallogin.account)
            refresh_strava_token(owner, token, token.app, timeout=SIGN_IN_REFRESH_TIMEOUT)
    except Exception as exc:
        cause = exc.__cause__
        if isinstance(exc, OperationalError) and LOCKED in (
            getattr(cause, "sqlstate", None),
            getattr(cause, "pgcode", None),
        ):
            # A worker is at it, so the old access is in use
            return True
        # The type only: Strava's text can quote the request
        logger.info("Old Strava token of user %s not kept: %s", owner.pk, type(exc).__name__)
        return False
    return True


def end_write_wish(request):
    """Forget what was asked for in the client: its way to Strava was cancelled, or another one starts,
    also with another wish.

    Writing stays where the current app's own reconnect asked for it (``REAUTH``); private days are never asked there.
    """
    request.session.pop(ASK_PRIVATE, None)
    if not request.session.get(REAUTH):
        request.session.pop(ASK_WRITE, None)


def set_write(request, wanted):
    """Ask for writing at the next connect, or switch it off now.

    Switching on only marks the session: the setting follows what Strava then grants.
    """
    # Either way they have seen to it themselves
    write_access.forget(request.user.pk)
    if wanted:
        request.session[ASK_WRITE] = True
        return
    UserProfile.objects.filter(user=request.user).update(opt_in_strava_write=False)
    for mark in (REAUTH, ASK_WRITE):
        request.session.pop(mark, None)
    _no_longer_missing(request, "write")


def set_private(request, wanted):
    """Ask for private activities at the next connect, or switch them off now.

    As for writing: switching on only marks the session. Off, Strava's permission stays until the next connect, and
    ``private_days`` keeps such days out.
    """
    if wanted:
        request.session[ASK_PRIVATE] = True
        return
    UserProfile.objects.filter(user=request.user).update(strava_read_private=False)
    request.session.pop(ASK_PRIVATE, None)
    for account in _account(request.user):
        forget_private_import(request.user.pk, account.pk)
    _no_longer_missing(request, "private")


def _no_longer_missing(request, permission):
    _set_missing(request, [what for what in request.session.get(MISSING, []) if what != permission])


def state(request):
    """The link and the sync of the signed-in user."""
    user = request.user
    profile = UserProfile.objects.filter(user=user).first()
    account = _account(user).first()
    may_write = bool(profile and profile.opt_in_strava_write)
    may_read_private = bool(profile and profile.strava_read_private)
    missing = request.session.get(MISSING, []) if account else []
    if may_write:
        # Declined in this session and granted in another: writing works
        missing = [what for what in missing if what != "write"]
    # Lost without their doing: in every session, not only where Strava's answer came in
    elif account and "write" not in missing and write_access.is_lost(user.id):
        missing = [*missing, "write"]
    if may_read_private:
        missing = [what for what in missing if what != "private"]
    return {
        "connected": account is not None,
        "can_connect": can_connect(request),
        "first_import_days": first_import_days(profile),
        "days": source_removal.day_count(user.id, "strava"),
        "removing": source_removal.is_removing(user.id, "strava"),
        "last_synced": profile.last_strava_sync if profile else None,
        "sync": _current_sync(user.id, account),
        "history": history_import.status(user.id),
        "may_write": may_write,
        "may_read_private": may_read_private,
        "missing": missing,
        "has_password": user.has_usable_password(),
        "can_sign_in": can_sign_in(user),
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
