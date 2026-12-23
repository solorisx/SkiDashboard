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

from activities.models import Activity, UploadedFile
from activities.sources import lock_user_imports
from activities.strava_quota import RecordingRateLimiter
from activities.trips import USER_TRIPS_LOCK_NAMESPACE

logger = logging.getLogger(__name__)

LOCK_TIMEOUT = "5s"
# lock_not_available, deadlock_detected
BUSY_SQLSTATES = ("55P03", "40P01")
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

    Raises ``OperationalError`` (see ``is_busy``) if another writer holds a lock for too long.
    """
    User = get_user_model()
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
        # The order matters. no_key: stops new uploads, but not inserts that reference the user
        if User.objects.select_for_update(no_key=True).filter(pk=user_id).first() is None:
            return None
        # Only the pending files: an import locks its row first. Other rows are written under the import lock
        pending = UploadedFile.objects.select_for_update().filter(user_id=user_id, status=UploadedFile.Status.PENDING)
        list(pending.order_by("pk").values_list("pk", flat=True))
        lock_user_imports(user_id)
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [USER_TRIPS_LOCK_NAMESPACE, user_id])
        list(Activity.objects.select_for_update().filter(user_id=user_id).order_by("pk").values_list("pk", flat=True))
        tokens = SocialToken.objects.select_for_update(of=("self",)).select_related("app")
        link = StravaLink(
            tokens=list(tokens.filter(account__user_id=user_id, account__provider="strava").order_by("pk")),
            linked=SocialAccount.objects.filter(user_id=user_id, provider="strava").exists(),
        )
        # Now wait for the inserts that reference the user
        User.objects.select_for_update().get(pk=user_id).delete()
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
            # 400 or 401: Strava no longer knows the token, so access was revoked before
            if isinstance(exc, Fault) and getattr(exc.response, "status_code", None) in (400, 401):
                continue
            logger.warning("Failed to deauthorize Strava for user %s: %s", user_id, type(exc).__name__)
            done = False
    return done


def _revoke(token: SocialToken) -> None:
    with _TimeoutSession() as session:
        client = Client(token.token, rate_limiter=RecordingRateLimiter(), requests_session=session)
        if token.expires_at is not None and token.expires_at <= timezone.now():
            client.refresh_access_token(
                client_id=token.app.client_id, client_secret=token.app.secret, refresh_token=token.token_secret
            )
        client.deauthorize()
