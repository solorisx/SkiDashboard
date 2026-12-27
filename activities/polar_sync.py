"""Looking for new ski days at Polar (ADR-0019).

A look lists the last 30 days and imports at most one new day; while more wait, it queues itself. No request is sent
while a lock or a transaction is held. Of an error only the type is logged.

``arcticlink`` and ``httpx`` are imported where they are used, as in ``polar_link``.
"""

import logging
import random
import zlib
from datetime import timedelta

from django.core.cache import cache
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from core.cache_lock import add_if_free

from . import polar_link
from .activity_parser import process_track
from .ingest import polar
from .ingest.files import MSG_TOO_LARGE, FileParseError
from .ingest.uploads import QUIET_AFTER
from .models import ActivitySource, PolarConnection, StoredTrack
from .sources import (
    ImportsRunning,
    ensure_source,
    find_overlapping_activity,
    ignored_external_ids,
    is_deleted_day,
    is_ignored,
    try_lock_user_imports,
)

logger = logging.getLogger(__name__)

WINDOW = timedelta(days=30)  # watches are often synced late
MAX_TRIES = 3  # for a session without a usable track
LOOK_MINUTES = 180
OPENED_MINUTES = 30
BATCH = 50
STAGGER_SECONDS = 10
# One day of all sports: eight hours with a point per second are 3 MB and 29,000 objects
MAX_ANSWER_BYTES = 12 * 1024 * 1024
MAX_ANSWER_OBJECTS = 100_000  # and lists: once parsed even an empty one takes 600 to 1,500 bytes
WAIT_SECONDS = (20, 40)  # while an import or the history is at work
# "zz-" keys are culled last (see core/ratelimit.py)
PAUSE_KEY = "zz-polar:pause"  # Polar said "too many": no request for anybody
PAUSE_SECONDS = 900
LEASE_KEY = "zz-polar:look:%s"  # one look, or step of the history, at a time per user
HISTORY = "history"  # its value for a step of the history (polar_history.py)
LEASE_SECONDS = 300  # longer than the time limit of the task
MORE_KEY = "zz-polar:more:%s"  # the user's next look is queued: the tick and the app need not
MORE_SECONDS = 600

POLAR = ActivitySource.Provider.POLAR


def enabled():
    return polar_link.configured()


def paused():
    return bool(cache.get(PAUSE_KEY))


def is_due(connection, minutes):
    looked = connection.last_looked_on
    return looked is None or looked <= timezone.now() - timedelta(minutes=minutes)


def queue(user_id, minutes=0, tried=(), countdown=0):
    """Queue a look, which does nothing if there was another within ``minutes``."""
    from .tasks import look_at_polar_task

    look_at_polar_task.apply_async((user_id,), {"minutes": minutes, "tried": list(tried)}, countdown=countdown)


def queue_due():
    """Queue the users not looked at for three hours. Called every five minutes."""
    if not enabled() or paused():
        return
    before = timezone.now() - timedelta(minutes=LOOK_MINUTES)
    due = PolarConnection.objects.filter(Q(last_looked_on=None) | Q(last_looked_on__lte=before), reconnect=False)
    due = due.order_by(F("last_looked_on").asc(nulls_first=True), "pk").values_list("user_id", flat=True)
    for number, user_id in enumerate(due[:BATCH]):
        queue(user_id, LOOK_MINUTES, countdown=number * STAGGER_SECONDS)


def look(user_id, minutes=0, tried=()):
    """Look for new days of one user and queue the next look if more wait. ``tried``: the sessions done before it."""
    if not enabled() or paused() or (minutes and cache.get(MORE_KEY % user_id)):
        return
    if not add_if_free(LEASE_KEY % user_id, True, LEASE_SECONDS):
        # Behind another look there is nothing to do. The history is at work often, but never for long
        if cache.get(LEASE_KEY % user_id) is not True:
            queue(user_id, minutes, tried, countdown=random.randint(*WAIT_SECONDS))
        return
    again = None
    try:
        done = _look(user_id, minutes, tried)
        if done:
            again = {"tried": done}
    except ImportsRunning:
        # Without ``minutes`` nothing else would come back to it soon. Else the user stays due
        if not minutes:
            again = {"tried": tried, "countdown": random.randint(*WAIT_SECONDS)}
    except Exception as exc:
        # Looked at all the same: else the user would come first in every tick
        _log(user_id, exc, logging.ERROR)
        PolarConnection.objects.filter(user_id=user_id).update(last_looked_on=timezone.now())
    finally:
        cache.delete(LEASE_KEY % user_id)
    if again:  # after the lease, which a fast worker would find taken
        cache.set(MORE_KEY % user_id, True, MORE_SECONDS)
        queue(user_id, **again)


def _look(user_id, minutes, tried):
    """The sessions done so far if more wait, else None. Raises ``ImportsRunning``."""
    connection = PolarConnection.objects.select_related("user").filter(user_id=user_id, reconnect=False).first()
    if connection is None or not is_due(connection, minutes):
        return None
    user = connection.user
    with transaction.atomic():  # before the requests, which would be for nothing. The lock ends with the block
        lock_imports(user)

    today = timezone.now().date()
    try:
        token = polar_link.access_token(user)
        # The end is exclusive, and tomorrow has begun in the east
        sessions = polar.listed(ask(token, today - WINDOW, today + timedelta(days=2)))
    except Exception as exc:
        polar_trouble(connection, exc)
        _save(connection, last_looked_on=timezone.now())
        return None

    known = known_ids(user)
    sessions = [session for session in sessions if session.id not in known]
    tries = {session.id: connection.tries[session.id] for session in sessions if session.id in connection.tries}
    waiting = [s for s in sessions if s.id not in tried and tries.get(s.id, 0) < MAX_TRIES]
    if waiting:
        waiting = without_known_days(connection, waiting)
    more = len(waiting) > 1
    changes = {"tries": tries} if tries != connection.tries else {}
    if waiting:
        session = waiting[0]
        tried = [*tried, session.id]
        # Counted before, for the case that the worker doesn't survive it
        changes = {"tries": tries}
        _save(connection, tries={**tries, session.id: tries.get(session.id, 0) + 1})
        try:
            import_session(connection, token, session.id, session.day)
            tries.pop(session.id, None)
        except ImportsRunning:
            _save(connection, tries=tries)
            raise
        except Exception as exc:
            if polar_trouble(connection, exc):
                # Another session may have better luck, but not after a refusal
                more = more and getattr(exc, "status_code", None) not in (403, 429)
            else:
                tries[session.id] = tries.get(session.id, 0) + 1

    if not more:
        changes["last_looked_on"] = timezone.now()
    if changes:
        _save(connection, **changes)
    return tried if more else None


def lock_imports(user):
    """Until the current transaction ends. Raises ``ImportsRunning`` if another one has the lock."""
    if not try_lock_user_imports(user.pk):
        raise ImportsRunning


def _current(connection):
    """The row of ``connection``, if the user hasn't disconnected or connected again, maybe another account."""
    return PolarConnection.objects.filter(pk=connection.pk, connected_on=connection.connected_on)


def _save(connection, **changes):
    _current(connection).update(**changes)


def known_ids(user):
    """The ids of the sessions that are here or were deleted here."""
    known = ActivitySource.objects.filter(user=user, provider=POLAR).values_list("external_id", flat=True)
    return set(known) | ignored_external_ids(user, POLAR)


def polar_trouble(connection, exc):
    """Log an error of a request or an import, pause after a 429, have the user connect again after a 403.

    Returns whether it is Polar's trouble, also an answer nobody can read. Else the session has no usable track.
    """
    from arcticlink import AccessLinkError, APIError, ResponseValidationError, TransportError

    status = getattr(exc, "status_code", None)
    if status == 429:
        cache.set(PAUSE_KEY, True, PAUSE_SECONDS)
    elif status == 403:  # the permission is missing
        _save(connection, reconnect=True)
    expected = isinstance(exc, (AccessLinkError, FileParseError, polar_link.NoAccess))
    _log(connection.user_id, exc, logging.WARNING if expected else logging.ERROR)
    return isinstance(exc, (APIError, ResponseValidationError, TransportError))


def _log(user_id, exc, level):
    logger.log(level, "Polar: a look or a step of the history for user %s failed: %s", user_id, type(exc).__name__)


def without_known_days(connection, sessions):
    """Those of ``sessions`` that are new. A copy of a day that is here is attached to it. Raises ``ImportsRunning``."""
    user = connection.user
    with transaction.atomic():
        lock_imports(user)
        if not _current(connection).exists():
            return []
        return [
            s for s in sessions if not _is_here(user, s.id, s.start, s.end) and not is_deleted_day(user, s.start, s.end)
        ]


def _is_here(user, session_id, start, end):
    """Whether the session is known, or a copy of a day that is here, to which it is then attached. Call locked."""
    if ActivitySource.objects.filter(user=user, provider=POLAR, external_id=session_id).exists():
        return True
    if is_ignored(user, POLAR, session_id):
        return True
    activity = find_overlapping_activity(user, start, end, POLAR.value)
    if activity is None:
        return False
    ensure_source(activity, POLAR.value, session_id)
    return True


def import_session(connection, token, session_id, day, quiet=False):
    """Fetch one session, which Polar lists on ``day``, and make a day of it. ``quiet``: without any mail.

    All is checked again under the import lock: the user can do anything while Polar answers. Raises
    ``ImportsRunning``, and what ``polar_trouble`` takes.
    """
    track = polar.read(ask(token, day, day + timedelta(days=1), polar.FEATURES), session_id)
    user = connection.user
    with transaction.atomic():
        lock_imports(user)
        if not _current(connection).exists():
            return
        if _is_here(user, session_id, track.start_time, track.end_time):
            return
        if is_deleted_day(user, track.start_time, track.end_time):
            # Only the track shows it, so it counts as a try: else each look would fetch it again
            raise FileParseError
        quiet = quiet or track.end_time < timezone.now() - QUIET_AFTER
        activity = process_track(user, track, **({"notify": False, "notify_admin": False} if quiet else {}))
        StoredTrack.objects.create(
            source=activity.sources.get(provider=POLAR, external_id=session_id),
            data=polar.pack(track),
            avg_heart_rate=track.avg_heart_rate,
            max_heart_rate=track.max_heart_rate,
            device_name=track.device["creator"],
            sport_type=track.sport_type,
        )


def ask(token, start, end, features=()):
    """Polar's sessions from ``start`` to before ``end``, in one request."""
    import httpx
    from arcticlink import AccessLinkClient, RetryPolicy

    class Capped(httpx.HTTPTransport):
        def handle_request(self, request):
            response = super().handle_request(request)
            try:
                # Of an error only the status counts, whatever comes with it
                encoding = response.headers.get("Content-Encoding", "")
                body = _capped(response.stream, encoding) if response.is_success else b""
            finally:
                response.close()
            return httpx.Response(response.status_code, content=body)

    timeout, headers = httpx.Timeout(20, connect=3), {"Accept-Encoding": "gzip"}
    with httpx.Client(transport=Capped(), timeout=timeout, headers=headers) as http:
        client = AccessLinkClient(token, http_client=http, retry=RetryPolicy(max_retries=0), user_agent="Slopelog")
        return client.training_sessions.list(start, end, features=features)


def _capped(parts, encoding):
    """The unpacked body, of which never more than the limit is held. Raises ``FileParseError``."""
    encoding = encoding.strip().lower()
    if encoding not in ("", "identity", "gzip"):  # only gzip was asked for
        raise FileParseError
    unpacker = zlib.decompressobj(wbits=31) if encoding == "gzip" else None
    body = bytearray()
    for part in parts:
        try:
            body += unpacker.decompress(part, MAX_ANSWER_BYTES + 1 - len(body)) if unpacker else part
        except zlib.error as exc:
            raise FileParseError from exc
        if len(body) > MAX_ANSWER_BYTES:
            raise FileParseError(MSG_TOO_LARGE)
        if unpacker and unpacker.eof:  # zlib would keep whatever follows
            break
    if body.count(b"{") + body.count(b"[") > MAX_ANSWER_OBJECTS:
        raise FileParseError(MSG_TOO_LARGE)
    return bytes(body)
