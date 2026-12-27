"""Importing the older ski days of Polar users, back to ten years before they connected (ADR-0019).

One chain of steps over all users, who take turns: a step lists 90 days of one user or imports one of their days, and
queues the next step. ``kick()`` starts it, after connecting and in the five-minute tick, which restarts a lost one.

``PolarConnection.history_from`` says how far back all is imported. The window before it is in the cache: its days that
are left, and the failed tries. If it is lost, it is listed again; a day that is here is never fetched again.

The window and ``history_from`` are only written under the user's import lock and the lock of the connection's row,
and only while both are still those that were read: the user can connect again, disconnect or restore a day meanwhile.
"""

import logging
import uuid
from datetime import timedelta

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError, transaction
from django.utils import timezone

from core.cache_lock import add_if_free
from core.premium import is_premium_user

from . import polar_link, polar_sync
from .ingest import polar
from .models import PolarConnection
from .sources import ImportsRunning, lock_user_imports

logger = logging.getLogger(__name__)

YEARS = timedelta(days=3653)  # ten
WINDOW = timedelta(days=90)  # the longest list Polar gives
DAY = timedelta(days=1)
MAX_TRIES = 3
STEP_SECONDS = 5  # at most 180 of the 3,000 requests Polar allows in 15 minutes
REST_SECONDS = 3600
# "zz-" keys are culled last (see core/ratelimit.py)
CHAIN_KEY = "zz-polar:history-chain"  # token of the chain that is alive
CHAIN_SECONDS = 900  # longer than a step and its wait in the queue
LAST_KEY = "zz-polar:history-last"  # whose turn it was


def user_key(user_id):
    """``{"id", "connected_on", "history_from", "start", "days", "tries", "rest_until"}``: the window from ``start`` to
    ``history_from``. ``days``: ``(session id, date)`` of what is left, None if not listed. ``tries``: number and date
    of the last one, by session id."""
    return f"zz-polar:history:{user_id}"


def forget(user_id):
    cache.delete(user_key(user_id))


def _today():
    return timezone.now().date()


def _end(connection):
    """The day the history ends at. A membership moves it back, and the history goes on from where it is."""
    free = timedelta(days=settings.FREE_TIER_MAX_SYNC_DAYS)
    return connection.connected_on.date() - (YEARS if is_premium_user(connection.user) else free)


def running(connection):
    """Whether older days are still to come."""
    if connection.reconnect or not polar_sync.enabled():
        return False
    return connection.history_from is None or connection.history_from > _end(connection)


def _valid(window, connection):
    """``window`` if it is of this connection, as it is, else None."""
    same = window and all(window[name] == getattr(connection, name) for name in ("connected_on", "history_from"))
    return window if same else None


def _next_in_turn():
    """The connection whose turn it is, or None if nobody has work now."""
    if not polar_sync.enabled() or polar_sync.paused():
        return None
    connections = (
        PolarConnection.objects.filter(reconnect=False).select_related("user__userprofile").order_by("user_id")
    )
    connections = [connection for connection in connections if running(connection)]
    windows = cache.get_many([user_key(connection.user_id) for connection in connections])
    now = timezone.now()

    def rests(connection):
        window = _valid(windows.get(user_key(connection.user_id)), connection)
        return window and window["rest_until"] and window["rest_until"] > now

    waiting = [connection for connection in connections if not rests(connection)]
    last = cache.get(LAST_KEY) or 0
    return next((connection for connection in waiting if connection.user_id > last), waiting[0] if waiting else None)


def _queue_step(token, countdown=0):
    from .tasks import polar_history_step_task

    polar_history_step_task.apply_async((token,), countdown=countdown)


def kick():
    """Start the chain, unless one is alive or there is nothing to do."""
    if _next_in_turn() is None:
        return
    token = uuid.uuid4().hex
    if add_if_free(CHAIN_KEY, token, CHAIN_SECONDS):
        try:
            _queue_step(token)
        except Exception:
            cache.delete(CHAIN_KEY)
            raise


def step(token):
    """One list or one day of the user whose turn it is. Then the next step is queued."""
    if not add_if_free(CHAIN_KEY, token, CHAIN_SECONDS):
        if cache.get(CHAIN_KEY) != token:
            return  # another chain has taken over
        cache.set(CHAIN_KEY, token, CHAIN_SECONDS)
    try:
        connection = _next_in_turn()
        if connection is not None:
            # Before the work, so that a step that doesn't finish leaves the turn to the next user
            cache.set(LAST_KEY, connection.user_id, None)
            _work(connection)
            if cache.get(CHAIN_KEY) in (None, token):
                _queue_step(token, STEP_SECONDS)
            return
    except Exception as exc:
        # The next tick starts a new chain. The type only: messages can quote user data
        logger.error("Polar history: a step failed: %s", type(exc).__name__)
    if cache.get(CHAIN_KEY) == token:
        cache.delete(CHAIN_KEY)


def _work(connection):
    lease = polar_sync.LEASE_KEY % connection.user_id
    if not add_if_free(lease, polar_sync.HISTORY, polar_sync.LEASE_SECONDS):
        return  # a look is at work
    try:
        window = _valid(cache.get(user_key(connection.user_id)), connection)
        if window and window["days"] is not None:
            _import_day(connection, window)
        else:
            _list(connection, window)
    except ImportsRunning:
        pass  # at the user's next turn
    finally:
        cache.delete(lease)


def _write(connection, window, new, wait=True):
    """Put ``new`` in the place of ``window``, or move ``history_from`` if no day of it is left. Whether it was done:
    not if the connection or the stored window is no longer the one that was read.

    Without ``wait`` it raises ``ImportsRunning`` while the import lock is taken.
    """
    key = user_key(connection.user_id)
    with transaction.atomic():
        if wait:
            lock_user_imports(connection.user_id)
        else:
            polar_sync.lock_imports(connection.user)
        rows = PolarConnection.objects.filter(
            pk=connection.pk, connected_on=connection.connected_on, history_from=connection.history_from
        )
        # Locked, so that disconnecting waits and then deletes the window too
        if rows.select_for_update().values_list("pk").first() is None:
            return False
        stored = _valid(cache.get(key), connection)
        if (stored and stored["id"]) != (window and window["id"]):
            return False
        if new["days"] == []:
            rows.update(history_from=new["start"])
            cache.delete(key)
        else:
            cache.set(key, new, None)
        return True


def _new_window(connection, start, days, rest_until=None):
    return {
        "id": uuid.uuid4().hex,
        "connected_on": connection.connected_on,
        "history_from": connection.history_from,
        "start": start,
        "days": days,
        "tries": {},
        "rest_until": rest_until,
    }


def _rested():
    return timezone.now() + timedelta(seconds=REST_SECONDS)


def _list(connection, window):
    """List the 90 days before ``history_from``, which is among them again: the times of a list are local."""
    user = connection.user
    before = connection.history_from or _today()
    start = max(before + DAY - WINDOW, _end(connection))
    # Before the request, for the case that the worker doesn't survive it
    resting = _new_window(connection, start, None, _rested())
    if not _write(connection, window, resting, wait=False):
        return
    try:
        sessions = polar.listed(polar_sync.ask(polar_link.access_token(user), start, before + DAY))
        # One lock for both: a day restored in between would be missing
        with transaction.atomic():
            polar_sync.lock_imports(user)
            known = polar_sync.known_ids(user)
            sessions = [s for s in sessions if s.id not in known and connection.tries.get(s.id, 0) < MAX_TRIES]
            sessions = polar_sync.without_known_days(connection, sessions)
            days = [(session.id, session.day) for session in sessions]
            _write(connection, resting, _new_window(connection, start, days))
    except Exception as exc:
        busy = isinstance(exc, ImportsRunning)
        if not busy:
            polar_sync.polar_trouble(connection, exc)
        if busy or _refused(exc):
            _write(connection, resting, {**resting, "rest_until": None})


def _refused(exc):
    """A 429, which pauses all requests, or a 403, after which the user has to connect again."""
    return getattr(exc, "status_code", None) in (403, 429)


def _import_day(connection, window):
    """Import the first of the days that are left. With trouble it goes to the end, and is given up after three tries.

    Of the tries that say nothing about the day itself only one a day counts: an outage of some hours costs no day.
    """
    known = polar_sync.known_ids(connection.user)
    tries, today = window["tries"], _today()
    days = [d for d in window["days"] if d[0] not in known and tries.get(d[0], (0, None))[0] < MAX_TRIES]
    window = {**window, "days": days, "rest_until": None}
    if not days:
        _write(connection, window, window, wait=False)
        return
    (session_id, day), *others = days
    try:
        token = polar_link.access_token(connection.user)
    except Exception as exc:
        polar_sync.polar_trouble(connection, exc)
        _write(connection, window, {**window, "rest_until": _rested()})
        return

    number, last = tries.get(session_id, (0, None))
    # Counted before, for the case that the worker doesn't survive it
    counted = {**window, "days": [*others, (session_id, day)], "tries": {**tries, session_id: (number + 1, today)}}
    if not _write(connection, window, counted, wait=False):
        return
    after = {**window, "days": others}
    try:
        polar_sync.import_session(connection, token, session_id, day, quiet=True)
    except ImportsRunning:
        after = window
    except Exception as exc:
        polars = polar_sync.polar_trouble(connection, exc)
        if _refused(exc):
            after = window
        elif polars or isinstance(exc, (DatabaseError, SoftTimeLimitExceeded)):
            after = {**counted, "rest_until": _rested()}
            if last == today:
                after["tries"] = tries
        else:
            return
    _write(connection, window, after)


def restored(user, ignored):
    """Go back over the day of ``ignored``, a row that was just removed, if no look lists it any more. Call under the
    user's import lock."""
    if ignored.start and ignored.end:
        # Two days early: the next look may be tomorrow's, and Polar's dates are local
        if ignored.end >= timezone.now() - polar_sync.WINDOW + 2 * DAY:
            return
        until = ignored.end.date() + DAY
        rows = PolarConnection.objects.filter(user=user, history_from__lt=until)
    elif ignored.provider == polar_sync.POLAR:
        until, rows = None, PolarConnection.objects.filter(user=user)
    else:
        return
    rows.update(history_from=until)
    forget(user.pk)
