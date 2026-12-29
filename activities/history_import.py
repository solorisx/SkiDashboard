"""Importing the older Strava days, at most ``HISTORY_IMPORT_DAILY_ALLOWANCE`` a UTC day over all users.

Unset, nothing here runs. Set, a normal sync brings the recent days and a chain of steps walks back through the
rest, newest first, taking users in turn: each step lists one page of one user or imports one of their activities,
and then queues the next step. So there is at most one history import at a time.

Staff can put a user first (``put_first``): as long as there is work for one of those, only they take turns, their days
are not counted, and the allowance does not stop them. The mark goes when their walk is done.

The state is in the cache: a lease naming the chain that is alive, today's count, and per user where the walk has got
to. ``kick()`` starts a chain; ``scheduled_strava_sync`` calls it on every tick, which restarts a chain that was lost.
Losing the cache costs repeated listings and up to one more day's allowance, not correctness: imported and deleted
activities are never imported again.

State is only written by the chain that holds the lease, and only while the user exists and their walk was not reset.
"""

import calendar
import itertools
import logging
import uuid
from datetime import datetime, time, timedelta, timezone as dt_timezone
from typing import Optional, Tuple

import requests
from allauth.socialaccount.models import SocialAccount, SocialToken
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import DatabaseError, transaction
from django.utils import timezone
from stravalib.exc import AccessUnauthorized, Fault, ObjectNotFound

from core.cache_lock import add_if_free
from core.models import UserProfile

from . import private_days, reprocess_campaign, strava_quota
from .models import ActivitySource
from .sources import find_strava_imports, ignored_external_ids, lock_user_imports, unconfirmed_users
from .sport_types import is_imported_type
from .strava_interface import get_access_token, load_activities

logger = logging.getLogger(__name__)
User = get_user_model()

# "zz-" keys are culled last (see core/ratelimit.py). Only the lease expires
LEASE_KEY = "zz-history:lease"  # token of the chain that is alive
GLOBAL_KEY = "zz-history:global"  # {"day", "count", "last_user"}
LEASE_SECONDS = 3600  # longer than any step plus the wait before the next one
PAGE_SIZE = 200
MAX_TRIES = 2  # an activity whose import failed or did not finish this often is skipped

# What an error of a Strava call means
LIMIT = "limit"  # 429
NO_ACCESS = "no_access"  # the link is missing or rejected
STRAVA = "strava"  # any other failure to get an answer
DATABASE = "database"
GONE = "gone"  # 404
OTHER = "other"

# Where a user's older days stand, as the staff page says it
FIRST = "first"
IN_TURN = "in turn"
PAUSED = "paused until midnight UTC"
ALL_IN = "all in"


def user_key(user_id: int) -> str:
    return f"zz-history:user:{user_id}"


def first_key(user_id: int) -> str:
    """Apart from the user's state, which is written under the import lock: a web request cannot wait for that."""
    return f"zz-history:first:{user_id}"


def _marked(user_ids) -> set:
    """Which of ``user_ids`` were put first."""
    keys = {first_key(user_id): user_id for user_id in user_ids}
    return {keys[key] for key in cache.get_many(list(keys))}


def enabled() -> bool:
    return settings.HISTORY_IMPORT_DAILY_ALLOWANCE is not None


def _today():
    return timezone.now().astimezone(dt_timezone.utc).date()


def _next_midnight() -> datetime:
    return datetime.combine(_today() + timedelta(days=1), time(), tzinfo=dt_timezone.utc)


def _global() -> dict:
    today = _today().isoformat()
    stored = cache.get(GLOBAL_KEY) or {}
    count = stored.get("count", 0) if stored.get("day") == today else 0
    return {"day": today, "count": count, "last_user": stored.get("last_user", 0)}


def used_today() -> int:
    return _global()["count"]


def _allowance_used() -> bool:
    return used_today() >= settings.HISTORY_IMPORT_DAILY_ALLOWANCE


def _linked():
    accounts = SocialAccount.objects.filter(provider="strava").exclude(user_id__in=unconfirmed_users())
    return accounts.order_by("user_id").values_list("user_id", flat=True)


def _available(state: Optional[dict]) -> bool:
    """Whether there may be work for a user with this state."""
    if state is None:
        return True
    return not state["done"] and (state["aside_until"] or 0) <= timezone.now().timestamp()


def _next_user(after_user: int) -> Optional[Tuple[int, bool]]:
    """The next linked user after ``after_user`` with work, wrapping around, and whether they were put first.

    If anyone with work was put first, only those take turns; otherwise everyone, or nobody once the allowance is
    used up.
    """
    user_ids = list(_linked())
    states = cache.get_many([user_key(user_id) for user_id in user_ids])
    waiting = [user_id for user_id in user_ids if _available(states.get(user_key(user_id)))]
    marked = _marked(waiting)
    first = bool(marked)
    if first:
        waiting = [user_id for user_id in waiting if user_id in marked]
    elif _allowance_used():
        return None
    if not waiting:
        return None
    return next((user_id for user_id in waiting if user_id > after_user), waiting[0]), first


def _queue_step(token: str, countdown: int = 0) -> None:
    from .tasks import history_import_step_task

    history_import_step_task.apply_async(args=(token,), countdown=countdown)


def _release(token: str) -> None:
    if cache.get(LEASE_KEY) == token:
        cache.delete(LEASE_KEY)


def _claim(token: str) -> bool:
    """Take or extend the lease for the chain of ``token``, unless another chain holds it."""
    if add_if_free(LEASE_KEY, token, LEASE_SECONDS):
        return True
    if cache.get(LEASE_KEY) != token:
        return False
    cache.set(LEASE_KEY, token, LEASE_SECONDS)
    return True


def _lease_lost(token: str) -> bool:
    return cache.get(LEASE_KEY) not in (None, token)


def kick() -> None:
    """Start the chain of steps, unless one is alive or there is nothing to do today."""
    if not enabled() or _next_user(0) is None:
        return
    token = uuid.uuid4().hex
    if add_if_free(LEASE_KEY, token, LEASE_SECONDS):
        try:
            _queue_step(token)
        except Exception:
            cache.delete(LEASE_KEY)  # nothing was started, so the next tick may try again
            raise


def step(token: str) -> None:
    """List one page or import one activity, then queue the next step."""
    if not _claim(token):
        return
    try:
        countdown = _step(token)
        if countdown is None:
            _release(token)
        elif not _lease_lost(token):
            _queue_step(token, countdown)
    except Exception as exc:
        # Nothing is queued: the next tick starts a new chain. The type only: messages can quote user data
        logger.error("History import: step failed (%s)", type(exc).__name__)
        _release(token)
    finally:
        strava_quota.flush_pending()


def _step(token: str) -> Optional[int]:
    """Returns the seconds until the next step, or None to end the chain."""
    if not enabled():
        return None
    day = _global()
    picked = _next_user(day["last_user"])
    if picked is None:
        return None
    user_id, first = picked
    if reprocess_campaign.usage_high():
        return reprocess_campaign.USAGE_WAIT_SECONDS
    # Before the work, so that a step that does not finish leaves the turn to the next user
    cache.set(GLOBAL_KEY, {**day, "last_user": user_id}, None)

    rate_limited = _work(token, user_id, first)
    # Once the allowance is used up, only a user who was put first keeps the chain alive
    if _allowance_used() and _next_user(user_id) is None:
        return None
    return reprocess_campaign.USAGE_WAIT_SECONDS if rate_limited else settings.STRAVA_FANOUT_STAGGER_SECONDS


def _new_state(after: datetime) -> dict:
    """The walk back from ``after``. A naive time is UTC, as stravalib reads it."""
    return {
        "pass": uuid.uuid4().hex,
        "before": calendar.timegm(after.utctimetuple()),  # None once nothing older is listed
        "oldest": None,  # start of the oldest activity listed so far
        "ids": [],  # listed and not yet imported, newest first
        "tries": 0,  # of ids[0]
        "late": [],  # given up on for Strava or database trouble, to be tried once more when the walk ends
        "retrying": False,  # the walk has ended and ids are the late ones
        "lost": 0,  # late ones that failed again
        "done": False,
        "aside_until": None,
    }


def reset(user_id: int, after: datetime) -> None:
    """Walk the user's history again, from ``after`` back."""
    with transaction.atomic():
        lock_user_imports(user_id)
        if User.objects.filter(pk=user_id).exists():
            cache.set(user_key(user_id), _new_state(after), None)


def forget(user_id: int) -> None:
    cache.delete(user_key(user_id))
    cache.delete(first_key(user_id))


def put_first(user_id: int) -> bool:
    """Let the user's older days come before everyone else's. False if they are all in already."""
    cache.set(first_key(user_id), True, None)
    # Read after the mark is set, so that a walk that ends right now takes the mark with it (``_save``)
    state = cache.get(user_key(user_id))
    if state and state["done"]:
        back_in_turn(user_id)
        return False
    kick()
    return True


def back_in_turn(user_id: int) -> None:
    cache.delete(first_key(user_id))


def overview(user_ids) -> dict:
    """Where the older days of each of ``user_ids`` stand. Reads the cache twice, however many they are."""
    states = cache.get_many([user_key(user_id) for user_id in user_ids])
    marked = _marked(user_ids)
    used = _allowance_used()
    rows = {}
    for user_id in user_ids:
        state = states.get(user_key(user_id))
        first = user_id in marked
        if state and state["done"]:
            where = ALL_IN
        elif not _available(state) or (used and not first):
            where = PAUSED
        else:
            where = FIRST if first else IN_TURN
        rows[user_id] = {
            "state": where,
            "first": first,
            "listed": state is not None,  # False: nothing is known about them yet
            "left": len(state["ids"]) + len(state["late"]) if state else 0,
            "at_least": state is not None and state["before"] is not None,  # more may still be listed
        }
    return rows


def _load(user) -> dict:
    """The user's state, started where a normal sync starts if there is none."""
    from .tasks import normal_sync_after

    with transaction.atomic():
        lock_user_imports(user.pk)
        state = cache.get(user_key(user.pk))
        if state is None:
            profile = UserProfile.objects.filter(user=user).first()
            # Never synced: from now, as a first sync that comes later would leave a gap behind the walk
            synced = profile and profile.last_strava_sync
            state = _new_state(normal_sync_after(profile) if synced else timezone.now())
            cache.set(user_key(user.pk), state, None)
    return state


def _save(token: str, user_id: int, state: dict, **changes) -> bool:
    """Apply ``changes`` to the stored state, unless the chain was replaced, the walk reset or the user deleted."""
    if _lease_lost(token):
        return False
    with transaction.atomic():
        lock_user_imports(user_id)
        stored = cache.get(user_key(user_id))
        if not stored or stored["pass"] != state["pass"] or not User.objects.filter(pk=user_id).exists():
            return False
        stored.update(changes)
        walked = not stored["ids"] and stored["before"] is None
        if walked and stored["late"]:
            stored.update(ids=stored["late"], late=[], tries=0, retrying=True)
            walked = False
        stored["done"] = walked
        cache.set(user_key(user_id), stored, None)
        if walked:
            back_in_turn(user_id)
    # Nothing is written for a user who is done, so this is said once
    if walked and stored["lost"]:
        logger.error("History import: %s activities of user %s could not be imported", stored["lost"], user_id)
    state.update(stored)
    return True


def _count(day: str, change: int) -> None:
    """Add to the count of ``day``; a count of an earlier day is gone already."""
    today = _global()
    if today["day"] == day:
        cache.set(GLOBAL_KEY, {**today, "count": max(0, today["count"] + change)}, None)


def _set_aside(token: str, user_id: int, state: dict, **changes) -> None:
    """Leave the user alone until midnight UTC."""
    _save(token, user_id, state, aside_until=_next_midnight().timestamp(), **changes)


def _kind(exc: Exception) -> str:
    if strava_quota.is_rate_limited(exc):
        return LIMIT
    if isinstance(exc, ObjectNotFound):
        return GONE
    if isinstance(exc, DatabaseError):
        return DATABASE
    status_code = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(exc, AccessUnauthorized) or (isinstance(exc, Fault) and status_code == 401):
        return NO_ACCESS
    if isinstance(exc, (Fault, requests.RequestException)):
        return STRAVA
    return OTHER


def _work(token: str, user_id: int, first: bool) -> bool:
    """One unit of work for the user. Returns True if Strava answered 429."""
    user = User.objects.filter(pk=user_id).first()
    if user is None:
        return False
    state = _load(user)

    held = find_strava_imports(user, state["ids"])
    ignored = ignored_external_ids(user, ActivitySource.Provider.STRAVA)
    ids = [i for i in state["ids"] if str(i) not in held and str(i) not in ignored]
    if ids != state["ids"]:
        changes = {"ids": ids}
        if ids[:1] != state["ids"][:1]:
            changes["tries"] = 0
        if not _save(token, user_id, state, **changes):
            return False

    # For a user put first, everything is listed before the imports start, so that what is left is known
    if ids and not (first and state["before"] is not None):
        return _import(token, user, state, first)
    if state["before"] is not None:
        return _list(token, user, state)
    _save(token, user_id, state)  # marks the walk done, or brings in the late ones
    return False


def _list(token: str, user, state: dict) -> bool:
    """List the next page of older activities."""
    try:
        before = datetime.fromtimestamp(state["before"], tz=dt_timezone.utc)
        page = list(itertools.islice(load_activities(user, before=before), PAGE_SIZE))
        changes = {"before": None}
        if page:
            oldest = int(min(activity.start_date for activity in page).timestamp())
            newest_first = sorted(page, key=lambda activity: activity.start_date, reverse=True)
            # Without those listed already (the pages overlap), and without the late ones, which wait for the end of
            # the walk
            known = set(state["ids"]) | set(state["late"])
            # Private days that are here are not imported again either
            private_too = private_days.wanted(user.pk)
            changes["ids"] = state["ids"] + [
                activity.id
                for activity in newest_first
                if is_imported_type(activity.type)
                and activity.id not in known
                and (private_too or not private_days.is_private(activity))
            ]
            changes["oldest"] = oldest
            # The next page ends a second after the oldest, so that one that started in the same second is not missed
            if state["oldest"] is None or oldest < state["oldest"]:
                changes["before"] = oldest + 1
    except SoftTimeLimitExceeded:
        logger.warning("History import: the listing for user %s took too long", user.pk)
        _set_aside(token, user.pk, state)
        return False
    except Exception as exc:
        kind = _kind(exc)
        logger.warning("History import: listing for user %s failed (%s)", user.pk, type(exc).__name__)
        if kind == LIMIT:
            strava_quota.mark_exhausted()
            return True
        _set_aside(token, user.pk, state)
        return False
    _save(token, user.pk, state, **changes)
    return False


def _given_up(state: dict, kind: str) -> dict:
    """The changes that take ids[0] off the list without having imported it."""
    activity_id = state["ids"][0]
    changes = {"ids": state["ids"][1:], "tries": 0}
    if kind == GONE:
        return changes
    if state["retrying"]:
        changes["lost"] = state["lost"] + 1
    elif kind in (STRAVA, DATABASE):
        changes["late"] = state["late"] + [activity_id]
    return changes


def _import(token: str, user, state: dict, first: bool) -> bool:
    """Import the newest of the listed activities. The day of a user put first is not counted."""
    from .tasks import sync_strava_activity_task

    activity_id, tries = state["ids"][0], state["tries"]
    max_tries = 1 if state["retrying"] else MAX_TRIES
    if tries >= max_tries:
        # A killed worker: as likely Strava or the database as anything, so it is kept for later
        logger.warning("History import: activity %s of user %s did not finish", activity_id, user.pk)
        _save(token, user.pk, state, **_given_up(state, STRAVA))
        return False

    try:
        get_access_token(user)
    except Exception as exc:
        logger.warning("History import: no access token for user %s (%s)", user.pk, type(exc).__name__)
        if _kind(exc) == LIMIT:
            strava_quota.mark_exhausted()
            return True
        _set_aside(token, user.pk, state)
        return False

    # Both are stored before the import, so that they outlive a killed worker
    if not _save(token, user.pk, state, tries=tries + 1):
        return False
    day = _global()["day"]
    counted = 0 if first else 1
    _count(day, counted)

    try:
        sync_strava_activity_task(user.pk, activity_id, quiet=True)
    except SoftTimeLimitExceeded:
        if tries + 1 >= max_tries:
            _save(token, user.pk, state, **_given_up(state, STRAVA))
        return False
    except Exception as exc:
        kind = _kind(exc)
        # A link removed during the import
        if isinstance(exc, ValueError) and not SocialToken.objects.filter(account__user_id=user.pk).exists():
            kind = NO_ACCESS
        # Nothing else reports a direct call, and an unexpected error drops the day for good
        level = logging.ERROR if kind == OTHER else logging.WARNING
        logger.log(
            level, "History import: activity %s of user %s: %s (%s)", activity_id, user.pk, kind, type(exc).__name__
        )
        if kind in (LIMIT, NO_ACCESS):
            # Not a try of this activity
            if kind == LIMIT:
                strava_quota.mark_exhausted()
                _save(token, user.pk, state, tries=tries)
            else:
                _set_aside(token, user.pk, state, tries=tries)
            if not _lease_lost(token):
                _count(day, -counted)
            return kind == LIMIT
        final = kind in (GONE, OTHER) or tries + 1 >= max_tries
        changes = _given_up(state, kind) if final else {}
        if kind == STRAVA:
            _set_aside(token, user.pk, state, **changes)
        else:
            _save(token, user.pk, state, **changes)
        return False
    _save(token, user.pk, state, ids=state["ids"][1:], tries=0)
    return False


def status(user_id: int) -> Optional[dict]:
    """What the sync status says about the user's history import; None if there is nothing to say."""
    if not enabled() or not _linked().filter(user_id=user_id).exists():
        return None
    try:
        if not _available(cache.get(user_key(user_id))):
            return None
        if _allowance_used() and not _marked([user_id]):
            return {"state": "waiting", "resume_at": _next_midnight().isoformat()}
    except Exception as exc:
        logger.warning("Could not read the history import of user %s: %s", user_id, type(exc).__name__)
        return None
    return {"state": "running"}
