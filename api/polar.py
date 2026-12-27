"""The user's connection to Polar (``activities.polar_link``). 404 while Polar isn't set up."""

import logging
from datetime import date, datetime
from typing import Literal

from django.conf import settings
from django.http import Http404
from ninja import Schema, Status

from activities import polar_history, polar_link, polar_sync, source_removal
from activities.models import PolarConnection
from core.premium import is_premium_user
from core.ratelimit import hit, refund

from .base import ScopedRouter
from .errors import ApiError, ErrorOut
from .strava import remove_days

logger = logging.getLogger(__name__)
router = ScopedRouter()


class PolarOut(Schema):
    connected: bool
    connected_on: datetime | None = None
    last_looked_on: datetime | None = None
    reconnect: bool = False
    history_running: bool = False
    history_from: date | None = None
    days: int
    removing: bool
    first_import_days: int | None


class PolarAddress(Schema):
    url: str


class PolarLook(Schema):
    reason: Literal["opened", "button"]


def own_connection(request):
    if not polar_link.configured():
        raise Http404
    return request.scope.mine(PolarConnection)


@router.get("/polar", response=PolarOut)
def polar(request):
    """Whether Polar is connected. ``reconnect``: Polar has ended the access, so the user has to connect again.
    ``history_running``: older days are still to come. ``history_from``: how far back all is imported, null at first.

    ``days``: the ski days made from Polar. ``removing``: their removal is under way. ``first_import_days``: how far
    back connecting imports, null for all."""
    row = own_connection(request).first()
    removal = {
        "days": source_removal.day_count(request.user.pk, "polar"),
        "removing": source_removal.is_removing(request.user.pk, "polar"),
        "first_import_days": None if is_premium_user(request.user) else settings.FREE_TIER_MAX_SYNC_DAYS,
    }
    if row is None:
        return {"connected": False, **removal}
    shown = ("connected_on", "last_looked_on", "reconnect", "history_from")
    return {
        **removal,
        "connected": True,
        "history_running": polar_history.running(row),
        **{name: getattr(row, name) for name in shown},
    }


@router.post("/polar/connect", response=PolarAddress)
def connect_polar(request):
    """The address at Polar to send the browser to. It comes back to ``/app/settings/polar?polar=``: ``connected``,
    ``cancelled`` or ``failed``."""
    own_connection(request)
    return {"url": polar_link.start(request)}


@router.post("/polar/look", response={204: None, 409: ErrorOut})
def look_at_polar(request, body: PolarLook):
    """Queue a look for new days. ``opened`` (the app): only if the last one is 30 minutes ago, else nothing happens.
    ``button``: 429 above its limit or while Polar takes no requests. 409 ``not_connected``, also with ``reconnect``."""
    row = own_connection(request).filter(reconnect=False).first()
    if row is None:
        raise ApiError(409, "not_connected")
    if not polar_sync.enabled():
        return Status(204, None)
    limit, minutes = None, polar_sync.OPENED_MINUTES
    if body.reason == "button":
        if polar_sync.paused():
            raise ApiError(429, headers={"Retry-After": str(polar_sync.PAUSE_SECONDS)})
        limit, minutes = hit("polar_look", request.user), 0
        if not limit.allowed:
            raise ApiError(429, headers={"Retry-After": str(limit.retry_after)})
    elif polar_sync.paused() or not polar_sync.is_due(row, minutes):
        return Status(204, None)
    try:
        polar_sync.queue(request.user.pk, minutes)
    except Exception as exc:
        logger.error("Failed to queue a look at Polar for user %s: %s", request.user.pk, type(exc).__name__)
        if limit:
            refund(limit)
        raise ApiError(500)
    return Status(204, None)


@router.delete("/polar", response={204: None})
def disconnect_polar(request, days: bool = False):
    """Delete the connection and its tokens. Days stay, unless ``days``.

    ``days``: also delete the ski days made from Polar and its copies of other days, in the background. 500
    ``not_removed`` if that can't be queued: the connection is gone then.
    """
    own_connection(request).delete()
    polar_history.forget(request.user.pk)
    if days:
        remove_days(request.user, "polar")
    else:  # a removal that still waits is off
        source_removal.done_removing(request.user.pk, "polar")
    return Status(204, None)
