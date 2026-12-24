"""The user's Strava link and sync.

State and starting a sync are ``activities.strava_link``'s, shared with the current pages; so is the sync limit.
"""

import logging
from datetime import datetime
from typing import Literal

from ninja import Schema, Status

from activities import strava_link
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
    last_synced: datetime | None
    sync: SyncState
    history: History | None


@router.get("/strava", response=StravaOut)
def strava(request):
    """Whether Strava is linked, and the current or last sync."""
    return strava_link.state(request)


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
