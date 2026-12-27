"""A user's connection to Polar: connecting, and an access token that lasts (ADR-0019).

Polar replaces the refresh token at each refresh, so every write of tokens takes the lock of the row. Of an error only
the type is logged: its attributes can hold what Polar sent.

``arcticlink`` and ``httpx`` are imported where they are used: they take about 12 MB in each process, also while Polar
is off.
"""

import logging
import time
from contextlib import contextmanager
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from .models import PolarConnection

logger = logging.getLogger(__name__)

# Session key: the state sent to Polar, the user's id and the time
CONNECTING = "polar_connecting"
CONNECT_SECONDS = 600
# An access token lasts an hour
REFRESH_MARGIN = timedelta(minutes=5)


class NoAccess(Exception):
    """No access token: not connected, to be connected again, or Polar gave no new one just now."""


def configured():
    return bool(settings.POLAR_CLIENT_ID and settings.POLAR_CLIENT_SECRET)


def _callback_url(request):
    """Polar compares it: the same in both steps."""
    return request.build_absolute_uri(reverse("polar_callback"))


@contextmanager
def _oauth(redirect_uri=None):
    import httpx
    from arcticlink import OAuthClient

    # The row is locked while a token is refreshed, and an account deletion waits at most 5 s for its locks
    with httpx.Client(timeout=httpx.Timeout(3, connect=2)) as client:
        yield OAuthClient(
            settings.POLAR_CLIENT_ID, settings.POLAR_CLIENT_SECRET, redirect_uri=redirect_uri, http_client=client
        )


def _fields(token):
    """What is stored of a token. ``ValueError`` if it lacks something or could not be stored or sent."""
    for value in (token.access_token, token.refresh_token):
        if not value or not value.isascii() or not value.isprintable() or " " in value:
            raise ValueError
    if token.expires_at is None:
        raise ValueError
    return {
        "access_token": token.access_token,
        "refresh_token": token.refresh_token,
        "expires_at": token.expires_at,
        "reconnect": False,
    }


def _code(exc):
    """The error code of an ``OAuthError``, None for any other error."""
    return getattr(exc, "error", None)


def _log(step, user, exc):
    # Refused credentials stop every user's imports: an ERROR, so it is mailed
    refused = _code(exc) == "invalid_client"
    logger.log(
        logging.ERROR if refused else logging.WARNING,
        "Polar: %s failed for user %s: %s%s",
        step,
        user.pk,
        type(exc).__name__,
        " (client id or secret refused)" if refused else "",
    )


def start(request):
    """The address at Polar where the signed-in user allows the access."""
    from arcticlink import Scope, build_authorization_url, generate_state

    state = generate_state()
    request.session[CONNECTING] = [state, request.user.pk, int(time.time())]
    return build_authorization_url(
        settings.POLAR_CLIENT_ID,
        [Scope.TRAINING_SESSIONS_READ],
        state=state,
        redirect_uri=_callback_url(request),
    )


def finish(request):
    """Take Polar's answer to ``start``: "connected", "cancelled" or "failed"."""
    state, user_id, started = request.session.pop(CONNECTING, ("", None, 0))
    user = request.user
    if not user.is_authenticated or user.pk != user_id or time.time() - started > CONNECT_SECONDS:
        return "failed"
    from arcticlink import AccessLinkError, parse_authorization_response

    try:
        code = parse_authorization_response(request.get_full_path(), expected_state=state)
    except AccessLinkError as exc:
        if _code(exc) == "access_denied":
            return "cancelled"
        _log("connecting", user, exc)
        return "failed"
    try:
        with _oauth(_callback_url(request)) as oauth:
            fields = _fields(oauth.exchange_code(code))
        # It can be another Polar account, so looks and history start anew. Known days aren't fetched again
        fields |= {"connected_on": timezone.now(), "last_looked_on": None, "history_from": None, "tries": {}}
        # Locks the row if there is one, and then saves these fields only
        PolarConnection.objects.update_or_create(user=user, defaults=fields)
    except Exception as exc:
        _log("connecting", user, exc)
        return "failed"
    from . import polar_history

    try:
        polar_history.kick()
    except Exception as exc:  # the next tick starts it
        _log("starting the history", user, exc)
    return "connected"


def _lasting_token(connection):
    """The access token, or None if it has to be refreshed."""
    if connection is None or connection.reconnect:
        raise NoAccess
    return connection.access_token if connection.expires_at > timezone.now() + REFRESH_MARGIN else None


def access_token(user):
    """An access token of ``user`` for Polar, refreshed if it is about to end. Raises ``NoAccess``.

    A refresh is a transaction of its own (``durable``): the rollback of a longer one would lose the new tokens.
    """
    rows = PolarConnection.objects.filter(user=user)
    if token := _lasting_token(rows.first()):
        return token
    from arcticlink import Token  # before the lock

    with transaction.atomic(durable=True):
        # Read again under the lock: another caller may have saved new tokens meanwhile
        connection = rows.select_for_update().first()
        if token := _lasting_token(connection):
            return token
        old = Token(access_token=connection.access_token, refresh_token=connection.refresh_token)
        try:
            with _oauth() as oauth:
                fields = _fields(oauth.refresh(old))
        except Exception as exc:
            _log("refresh", user, exc)
            revoked = _code(exc) == "invalid_grant"
            fields = {"reconnect": True} if revoked else {}
        if fields:
            rows.update(**fields)
    if "access_token" not in fields:
        raise NoAccess  # after the commit, which keeps ``reconnect``
    return fields["access_token"]
