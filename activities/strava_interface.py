import requests
from django.db import transaction
from stravalib import Client
from stravalib.exc import Fault

from .strava_quota import RecordingRateLimiter
from core.strava_app import client_secret
from allauth.socialaccount.models import SocialAccount, SocialToken
from datetime import datetime, timedelta
from pytz import UTC

import logging

# Get an instance of a logger
logger = logging.getLogger(__name__)

STREAM_TYPES = [
    "time",
    "latlng",
    "distance",
    "altitude",
    "velocity_smooth",
    "heartrate",
    "cadence",
    "watts",
    "temp",
    "moving",
    "grade_smooth",
]
LAPS_PER_PAGE = 200
# Strava returns the existing token while it has more than an hour left, so a wider margin would refresh in vain
TOKEN_REFRESH_MARGIN = timedelta(minutes=30)
# The token row is locked while it is refreshed, and stravalib sets no timeout of its own
TOKEN_REFRESH_TIMEOUT = (3, 10)  # seconds to connect (per address) and to wait for data
# (connect, read) per call of a description update. gunicorn kills the button's request after 30 s.
DESCRIPTION_TASK_TIMEOUT = (3, 30)
DESCRIPTION_BUTTON_TIMEOUT = (3, 5)


class _TokenRefreshSession(requests.Session):
    """A session whose requests give up if Strava does not connect or answer in time."""

    def request(self, *args, **kwargs):
        kwargs.setdefault("timeout", TOKEN_REFRESH_TIMEOUT)
        return super().request(*args, **kwargs)


class _TimeoutSession(requests.Session):
    """A session whose requests give up after ``timeout``."""

    def __init__(self, timeout):
        super().__init__()
        self.timeout = timeout

    def request(self, *args, **kwargs):
        kwargs.setdefault("timeout", self.timeout)
        return super().request(*args, **kwargs)


def _client(access_token=None, requests_session=None):
    """Build a stravalib client that records API usage and never sleeps on Strava's rate limits."""
    return Client(access_token, rate_limiter=RecordingRateLimiter(), requests_session=requests_session)


def _token_fields(response):
    """The access token, refresh token and expiry of a refresh response.

    Raises a ``Fault`` that quotes nothing of the response if one of them is unusable: saving it would fail with a
    database error that quotes the token row.
    """
    access_token, refresh_token, expires_at = (
        response.get(key) for key in ("access_token", "refresh_token", "expires_at")
    )
    if all(isinstance(value, str) and value for value in (access_token, refresh_token)) and type(expires_at) is int:
        try:
            return access_token, refresh_token, datetime.fromtimestamp(expires_at, tz=UTC)
        except (OverflowError, ValueError, OSError):
            pass  # raised below, so that its message is not chained
    raise Fault("Strava's token response is not usable")


def _refuses_application(error):
    """True if Strava's answer says that it refuses our app. Never raises, whatever the error and the body are."""
    try:
        # The status too: a rate limit answer (429) names the application as well
        if not isinstance(error, Fault) or error.response.status_code not in (400, 401, 403):
            return False
        errors = error.response.json()["errors"]
        if isinstance(errors, dict):
            errors = [errors]
        return any(entry.get("resource") == "Application" for entry in errors if isinstance(entry, dict))
    except Exception:
        return False


def refresh_strava_token(user, token, app, timeout=None):
    """
    Refreshes the Strava access token using the refresh token.

    ``timeout`` is for a caller that has less time than ``TOKEN_REFRESH_TIMEOUT`` allows.
    """
    client = _client(requests_session=_TimeoutSession(timeout) if timeout else _TokenRefreshSession())
    try:
        refresh_response = client.refresh_access_token(
            client_id=app.client_id, client_secret=client_secret(app), refresh_token=token.token_secret
        )
        access_token, refresh_token, expires_at = _token_fields(refresh_response)
    except Exception as e:
        # A refused app stops every user's imports: an ERROR, so it is mailed
        logger.log(
            logging.ERROR if _refuses_application(e) else logging.WARNING,
            f"Failed to refresh Strava token for user {user.id}: {type(e).__name__}",
            # No exc_info: its traceback ends with Strava's answer
            stack_info=True,
        )
        raise

    # Update token details
    token.token = access_token
    token.token_secret = refresh_token
    token.expires_at = expires_at
    token.save()

    logger.info("Refreshed Strava token for user %s", user.id)
    return token.token


def get_access_token(user):
    """
    Retrieves the latest valid Strava access token for a given user.
    Refreshes the token if it's expired.

    A refresh locks the token row, so that only one caller refreshes it. Don't call this inside a longer
    transaction: its rollback would lose the new token.
    """
    try:
        account = SocialAccount.objects.select_related("user").get(user=user, provider="strava")
        token = SocialToken.objects.get(account=account)
        if not _expires_soon(token):
            return token.token

        with transaction.atomic():
            # Read again under the lock: another caller or a login may have saved a new token meanwhile.
            # of=("self",): the app is nullable, and Postgres can't lock that side of the join
            token = SocialToken.objects.select_for_update(of=("self",)).select_related("app").get(account=account)
            if not _expires_soon(token):
                return token.token
            return refresh_strava_token(user, token, token.app)
    except SocialAccount.DoesNotExist:
        raise ValueError(f"User {user.id} does not have a Strava account")
    except SocialToken.DoesNotExist:
        raise ValueError(f"No Strava token found for user {user.id}")


def _expires_soon(token):
    return token.expires_at < UTC.localize(datetime.now()) + TOKEN_REFRESH_MARGIN


def deauthorize_strava(user):
    """
    Deauthorizes the Strava token for a given user.
    """
    access_token = get_access_token(user)
    client = _client(access_token)
    response = client.deauthorize()
    logger.info("Deauthorized Strava token for user %s", user.id)
    return response


def fetch_raw_activity(user, activity_id):
    """The JSON of the three requests a Strava import reads, as ``{"detail", "streams", "laps"}``. GET only."""
    client = _client(get_access_token(user))
    detail = client.protocol.get("/activities/{id}", id=activity_id, include_all_efforts=False)
    streams = client.protocol.get(
        "/activities/{id}/streams", id=activity_id, keys=",".join(STREAM_TYPES), key_by_type=True
    )
    laps, page = [], 1
    while True:
        batch = client.protocol.get("/activities/{id}/laps", id=activity_id, page=page, per_page=LAPS_PER_PAGE)
        laps.extend(batch)
        if len(batch) < LAPS_PER_PAGE:
            return {"detail": detail, "streams": streams, "laps": laps}
        page += 1


def load_activities(User, before=None, after=None):
    access_token = get_access_token(User)
    client = _client(access_token)
    activities = client.get_activities(before=before, after=after)
    return activities


def load_activity(User, activity_id, timeout=None):
    access_token = get_access_token(User)
    client = _client(access_token, requests_session=_TimeoutSession(timeout) if timeout else None)
    activity = client.get_activity(activity_id)
    return activity


def load_activity_streams(User, activity_id):
    access_token = get_access_token(User)
    client = _client(access_token)
    streams = client.get_activity_streams(activity_id, types=STREAM_TYPES)
    return streams


def load_activity_laps(User, activity_id):
    access_token = get_access_token(User)
    client = _client(access_token)
    laps = client.get_activity_laps(activity_id)
    return laps


class StravaWritePermissionError(Exception):
    """Raised when the Strava token is missing activity:write_permission."""

    pass


def update_activity_description(user, activity_id, description, timeout=DESCRIPTION_TASK_TIMEOUT):
    """
    Updates the description of a Strava activity.
    Requires 'activity:write' scope.
    Raises StravaWritePermissionError if the token lacks write permission; other errors are let through.
    """
    access_token = get_access_token(user)
    client = _client(access_token, requests_session=_TimeoutSession(timeout))
    try:
        client.update_activity(activity_id, description=description)
    except Exception as e:
        error_str = str(e)
        if "activity:write_permission" in error_str and "missing" in error_str:
            raise StravaWritePermissionError(error_str) from None
        raise
    logger.info(f"Updated Strava activity {activity_id} description for user {user.id}")
    return True
