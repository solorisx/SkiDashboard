"""Delete an account in one transaction, then disconnect it from Strava.

Whatever else writes for the user takes some of the same locks, so ``delete_account`` takes all of them first, in the
order the other writers do. Strava is only called after the commit: a deletion that fails changes nothing there.
"""

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from time import monotonic

import requests
from allauth.socialaccount.models import SocialAccount, SocialToken
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.utils import timezone
from stravalib import Client
from stravalib.exc import Fault

from activities.models import Activity, PolarConnection, UploadedFile
from activities.sources import lock_user_imports
from activities.strava_quota import RecordingRateLimiter
from activities.trips import USER_TRIPS_LOCK_NAMESPACE
from core.strava_app import client_secret

logger = logging.getLogger(__name__)

LOCK_TIMEOUT = "5s"
# For all the waits before the rows are deleted, together
WAIT_SECONDS = 5
# Per lock while they are deleted: that may take long in itself, and nearly all of them are locked by then
DELETE_LOCK_TIMEOUT = "1s"
# lock_not_available, deadlock_detected, query_canceled
BUSY_SQLSTATES = ("55P03", "40P01", "57014")
# (connect, read) for each call to Strava
STRAVA_TIMEOUT = (3, 5)
# No call to Strava starts later than this into the request: the web worker is killed after 30 s
REVOKE_DEADLINE = timedelta(seconds=10)


@dataclass
class StravaLink:
    """What is needed to disconnect a deleted user at Strava. Kept in memory only."""

    linked: bool
    tokens: list = field(repr=False)


def is_busy(exc) -> bool:
    """True if the database gave up waiting for a lock, so the transaction was rolled back."""
    return getattr(exc.__cause__, "sqlstate", None) in BUSY_SQLSTATES


def delete_account(user_id: int):
    """Delete the user and everything they own. Returns their ``StravaLink``, or None if they were already gone.

    Raises ``OperationalError`` (see ``is_busy``) if other writers hold their locks for too long.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('statement_timeout'), current_setting('lock_timeout')")
        earlier = cursor.fetchone()
        link = _delete_locked(user_id, cursor, deadline=monotonic() + WAIT_SECONDS)
        # SET LOCAL would outlast this block inside another transaction
        cursor.execute(
            "SELECT set_config('statement_timeout', %s, true), set_config('lock_timeout', %s, true)", earlier
        )
    return link


def _delete_locked(user_id: int, cursor, deadline: float):
    def limit():
        """Give the next statement what is left until ``deadline``. 0 would mean no limit."""
        left = max(1, int((deadline - monotonic()) * 1000))
        cursor.execute(f"SET LOCAL statement_timeout = {left}")

    User = get_user_model()
    cursor.execute("SELECT current_setting('statement_timeout')")
    statement_timeout = cursor.fetchone()[0]
    cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    # The order matters. no_key: stops new uploads, but not inserts that reference the user
    limit()
    if User.objects.select_for_update(no_key=True).filter(pk=user_id).first() is None:
        return None
    # Only the pending files: an import locks its row first. Other rows are written under the import lock
    pending = UploadedFile.objects.select_for_update().filter(user_id=user_id, status=UploadedFile.Status.PENDING)
    limit()
    list(pending.order_by("pk").values_list("pk", flat=True))
    limit()
    lock_user_imports(user_id)
    limit()
    cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [USER_TRIPS_LOCK_NAMESPACE, user_id])
    limit()
    list(Activity.objects.select_for_update().filter(user_id=user_id).order_by("pk").values_list("pk", flat=True))
    tokens = SocialToken.objects.select_for_update(of=("self",)).select_related("app")
    limit()
    tokens = list(tokens.filter(account__user_id=user_id, account__provider="strava").order_by("pk"))
    limit()
    link = StravaLink(tokens=tokens, linked=SocialAccount.objects.filter(user_id=user_id, provider="strava").exists())
    limit()
    list(PolarConnection.objects.select_for_update().filter(user_id=user_id).values_list("pk", flat=True))
    # Now wait for the inserts that reference the user
    limit()
    user = User.objects.select_for_update().get(pk=user_id)
    cursor.execute("SELECT set_config('statement_timeout', %s, true)", [statement_timeout])
    cursor.execute(f"SET LOCAL lock_timeout = '{DELETE_LOCK_TIMEOUT}'")
    user.delete()
    return link


class _TimeoutSession(requests.Session):
    def request(self, *args, **kwargs):
        kwargs.setdefault("timeout", STRAVA_TIMEOUT)
        return super().request(*args, **kwargs)


def disconnect_strava(user_id: int, link: StravaLink, started: float) -> bool:
    """Revoke the deleted user's access at Strava. False if that may not have happened.

    ``started`` is the ``monotonic()`` time at which the request began. Never raises and never retries.
    """
    if not link.linked:
        return True
    if not link.tokens:
        logger.warning("Failed to deauthorize Strava for user %s: no token", user_id)
        return False
    done = True
    for token in link.tokens:
        if monotonic() - started > REVOKE_DEADLINE.total_seconds():
            logger.warning("Failed to deauthorize Strava for user %s: out of time", user_id)
            return False
        try:
            _revoke(token)
            logger.info("Deauthorized Strava token for user %s", user_id)
        except Exception as exc:
            status = getattr(exc.response, "status_code", None) if isinstance(exc, Fault) else None
            if status in (400, 401):
                done = _refused(user_id, exc, status) and done
                continue
            logger.warning("Failed to deauthorize Strava for user %s: %s", user_id, type(exc).__name__)
            done = False
    return done


def _revoke(token: SocialToken) -> None:
    """A ``Fault`` from Strava carries the ``step`` that failed: "refresh" or "revoke"."""
    step = "refresh"
    try:
        with _TimeoutSession() as session:
            client = Client(token.token, rate_limiter=RecordingRateLimiter(), requests_session=session)
            if token.expires_at is not None and token.expires_at <= timezone.now():
                client.refresh_access_token(
                    client_id=token.app.client_id,
                    client_secret=client_secret(token.app),
                    refresh_token=token.token_secret,
                )
            step = "revoke"
            client.deauthorize()
    except Fault as fault:
        fault.step = step
        raise


def _refused(user_id: int, fault: Fault, status: int) -> bool:
    """Log a 400 or 401 of Strava. True if it means that access was revoked before."""
    resource = _named_resource(fault.response)
    # Revoke: 401 is a token Strava doesn't know. Refresh: a wrong app secret is refused too, so it must name the token
    revoked = status == 401 if fault.step == "revoke" else resource == "RefreshToken"
    logger.log(
        logging.INFO if revoked else logging.WARNING,
        "Strava refused the %s for user %s with %s (%s): %s",
        fault.step,
        user_id,
        status,
        resource,
        "revoked before" if revoked else "not revoked",
    )
    return revoked


def _named_resource(response) -> str:
    """The resource that the errors of a response name, from a fixed list. Never raises, whatever the body is."""
    try:
        errors = response.json()["errors"]
        if isinstance(errors, dict):
            errors = [errors]
        named = [error.get("resource") for error in errors if isinstance(error, dict)]
        return next((name for name in ("RefreshToken", "Application") if name in named), "other")
    except Exception:
        return "other"
