"""Looking for new ski days at Polar (ADR-0019).

A look lists the last 30 days and imports at most one new day; while more wait, it queues itself. No request is sent
while a lock or a transaction is held. Of an error only the type is logged.

``arcticlink`` and ``httpx`` are imported where they are used, as in ``polar_link``.
"""

import logging
import random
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
MAX_ANSWER_BYTES = 30 * 1024 * 1024
IMPORTS_RUNNING_WAIT_SECONDS = (20, 40)
# "zz-" keys are culled last (see core/ratelimit.py)
PAUSE_KEY = "zz-polar:pause"  # Polar said "too many": no request for anybody
PAUSE_SECONDS = 900
LEASE_KEY = "zz-polar:look:%s"  # one look at a time per user
LEASE_SECONDS = 300  # longer than the time limit of the task
MORE_KEY = "zz-polar:more:%s"  # the user's next look is queued: the tick and the app need not
MORE_SECONDS = 600

POLAR = ActivitySource.Provider.POLAR


def enabled():
    return polar_link.configured() and bool(polar.SPORTS)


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
        return
    again = None
    try:
        done = _look(user_id, minutes, tried)
        if done:
            again = {"tried": done}
    except ImportsRunning:
        # Without ``minutes`` nothing else would come back to it soon. Else the user stays due
        if not minutes:
            again = {"tried": tried, "countdown": random.randint(*IMPORTS_RUNNING_WAIT_SECONDS)}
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
        _lock(user)

    today = timezone.now().date()
    try:
        token = polar_link.access_token(user)
        # The end is exclusive, and tomorrow has begun in the east
        sessions = polar.listed(_ask(token, today - WINDOW, today + timedelta(days=2)))
    except Exception as exc:
        polar_trouble(connection, exc)
        _save(connection, last_looked_on=timezone.now())
        return None

    known = ActivitySource.objects.filter(user=user, provider=POLAR).values_list("external_id", flat=True)
    known = set(known) | ignored_external_ids(user, POLAR)
    sessions = [session for session in sessions if session.id not in known]
    tries = {session.id: connection.tries[session.id] for session in sessions if session.id in connection.tries}
    waiting = [s for s in sessions if s.id not in tried and tries.get(s.id, 0) < MAX_TRIES]
    if waiting:
        waiting = without_known_days(user, waiting)
    more = len(waiting) > 1
    if waiting:
        session = waiting[0]
        tried = [*tried, session.id]
        try:
            import_session(connection, token, session.id, session.day)
            tries.pop(session.id, None)
        except ImportsRunning:
            raise
        except Exception as exc:
            if polar_trouble(connection, exc):
                # Another session may have better luck, but not after a refusal
                more = more and getattr(exc, "status_code", None) not in (403, 429)
            else:
                tries[session.id] = tries.get(session.id, 0) + 1

    changes = {"tries": tries} if tries != connection.tries else {}
    if not more:
        changes["last_looked_on"] = timezone.now()
    if changes:
        _save(connection, **changes)
    return tried if more else None


def _lock(user):
    if not try_lock_user_imports(user.pk):
        raise ImportsRunning


def _save(connection, **changes):
    PolarConnection.objects.filter(pk=connection.pk).update(**changes)


def polar_trouble(connection, exc):
    """Log an error of a request or an import, pause after a 429, have the user connect again after a 403.

    Returns whether it is Polar's trouble. Else the session has no usable track.
    """
    from arcticlink import AccessLinkError, APIError, TransportError

    status = getattr(exc, "status_code", None)
    if status == 429:
        cache.set(PAUSE_KEY, True, PAUSE_SECONDS)
    elif status == 403:  # the permission is missing
        _save(connection, reconnect=True)
    expected = isinstance(exc, (AccessLinkError, FileParseError, polar_link.NoAccess))
    logger.log(
        logging.WARNING if expected else logging.ERROR,
        "Polar: a look for user %s failed: %s",
        connection.user_id,
        type(exc).__name__,
    )
    return isinstance(exc, (APIError, TransportError))


def without_known_days(user, sessions):
    """Those of ``sessions`` that are new. A copy of a day that is here is attached to it. Raises ``ImportsRunning``."""
    with transaction.atomic():
        _lock(user)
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
    track = polar.read(_ask(token, day, day + timedelta(days=1), polar.FEATURES), session_id)
    user = connection.user
    with transaction.atomic():
        _lock(user)
        if not PolarConnection.objects.filter(pk=connection.pk).exists():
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


def _ask(token, start, end, features=()):
    """Polar's sessions from ``start`` to before ``end``, in one request."""
    import httpx
    from arcticlink import AccessLinkClient, RetryPolicy

    class Capped(httpx.HTTPTransport):
        def handle_request(self, request):
            response = super().handle_request(request)
            body = bytearray()
            try:
                for part in response.iter_bytes():  # unpacked
                    body += part
                    if len(body) > MAX_ANSWER_BYTES:
                        raise FileParseError(MSG_TOO_LARGE)
            finally:
                response.close()
            return httpx.Response(response.status_code, content=bytes(body))

    with httpx.Client(transport=Capped(), timeout=httpx.Timeout(20, connect=3)) as http:
        client = AccessLinkClient(token, http_client=http, retry=RetryPolicy(max_retries=0), user_agent="Slopelog")
        return client.training_sessions.list(start, end, features=features)
