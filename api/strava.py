"""The user's Strava link and sync.

State and starting a sync are ``activities.strava_link``'s, shared with the current pages; so is the sync limit.
"""

import logging
from datetime import datetime
from typing import Literal

from ninja import Schema, Status
from pydantic import ConfigDict, StrictBool, model_validator
from pydantic_core import PydanticCustomError

from activities import source_removal, strava_link
from core.ratelimit import hit

from .base import ScopedRouter
from .errors import ApiError, ErrorOut

router = ScopedRouter()
logger = logging.getLogger(__name__)


class Skipped(Schema):
    not_ski: int
    deleted: int
    already_imported: int


class SyncState(Schema):
    state: Literal["idle", "queued", "listing", "importing", "waiting", "done", "failed"]
    total: int
    ok: int
    failed: int
    skipped: Skipped
    reason: Literal["not_connected", "reconnect", "strava_error"] | None
    resume_at: datetime | None


class History(Schema):
    state: Literal["running", "waiting"]
    resume_at: datetime | None = None


class StravaOut(Schema):
    connected: bool
    can_connect: bool
    first_import_days: int | None
    days: int
    removing: bool
    last_synced: datetime | None
    sync: SyncState
    history: History | None
    may_write: bool
    may_read_private: bool
    missing: list[Literal["read", "write", "private"]]
    has_password: bool
    can_sign_in: bool


class Disconnected(Schema):
    revoked: bool | None


class StravaIn(Schema):
    """Only what is sent is changed, at least one; null is not a value."""

    model_config = ConfigDict(extra="forbid")

    may_write: StrictBool = None
    may_read_private: StrictBool = None

    @model_validator(mode="after")
    def something_sent(self):
        if not self.model_fields_set:
            raise PydanticCustomError("nothing_sent", "Send at least one field")
        return self


@router.get("/strava", response=StravaOut)
def strava(request):
    """Whether Strava is linked, and the current or last sync.

    ``days``: the ski days made from Strava. ``removing``: their removal is under way.
    """
    return strava_link.state(request)


@router.patch("/strava", response={204: None, 409: ErrorOut})
def change_strava(request, body: StravaIn):
    """Switch writing to Strava or private activities off, or ask for them: the client then sends the user to Strava,
    whose answer decides.

    409 ``not_connected`` if asked for without a link.
    """
    if (body.may_write or body.may_read_private) and not strava_link.connected(request.user):
        raise ApiError(409, "not_connected")
    if body.may_write or body.may_read_private:
        # Strava is asked for what this request names. An earlier wish can be left from a way there that was broken off
        strava_link.end_write_wish(request)
    if body.may_write is not None:
        strava_link.set_write(request, body.may_write)
    if body.may_read_private is not None:
        strava_link.set_private(request, body.may_read_private)
    return Status(204, None)


def remove_days(user, provider):
    """Queue the removal of the days of ``provider``, which is disconnected by now; 500 ``not_removed`` if it can't."""
    try:
        source_removal.queue(user.pk, provider)
    except Exception as exc:
        logger.error("Failed to queue a removal of days for user %s: %s", user.pk, type(exc).__name__)
        raise ApiError(500, "not_removed")


@router.delete("/strava", response={200: Disconnected, 409: ErrorOut, 503: ErrorOut})
def disconnect_strava(request, days: bool = False):
    """Remove the Strava link and revoke its access. Days stay, unless ``days``.

    ``revoked``: false if Strava may not have heard of it, null if nothing was linked. 409 ``no_way_in`` without a
    confirmed address, 503 ``busy`` if the link is in use; both change nothing.

    ``days``: also delete the ski days made from Strava and its copies of other days, in the background. Without a
    link only that is done. 500 ``not_removed`` if that can't be queued: the link is gone then.
    """
    revoked = None
    if not days or strava_link.connected(request.user):
        try:
            revoked = strava_link.disconnect(request.user)
        except strava_link.NoWayIn:
            raise ApiError(409, "no_way_in")
        except strava_link.Busy:
            raise ApiError(503, "busy")
    strava_link.forget_marks(request)
    if days:
        remove_days(request.user, "strava")
    else:  # a removal that still waits is off
        source_removal.done_removing(request.user.pk, "strava")
    return {"revoked": revoked}


@router.post("/strava/sync", response={204: None, 409: ErrorOut})
def sync_strava_now(request):
    """Queue a sync of new activities. 409 ``not_connected``; 429 shares its limit with the current pages."""
    if not strava_link.connected(request.user):
        raise ApiError(409, "not_connected")
    limit = hit("strava_sync", request.user)
    if not limit.allowed:
        raise ApiError(429, headers={"Retry-After": str(limit.retry_after)})
    try:
        strava_link.queue_sync(request.user.id, limit)
    except Exception as exc:
        logger.error("Failed to queue a Strava sync for user %s: %s", request.user.pk, type(exc).__name__)
        raise ApiError(500)
    return Status(204, None)
