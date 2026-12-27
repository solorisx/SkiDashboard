"""The days the user deleted, and letting one be imported again (ADR-0009).

Only its id where it came from, its start and end and the date of deletion are kept of a deleted day. Restoring is ``activities.restore``'s, shared
with the current page; so is the sync limit.
"""

from datetime import datetime
from typing import Literal

from django.http import Http404
from ninja import Schema

from activities import strava_link
from activities.models import ActivitySource, IgnoredSource
from activities.restore import Limited, restore_deleted
from activities.sources import ImportsRunning

from .base import ScopedRouter
from .errors import ApiError, ErrorOut

router = ScopedRouter()
SHOWN = 50


class DeletedDay(Schema):
    id: int
    provider: Literal["strava", "file", "polar"]
    strava_url: str | None  # null unless the day is from Strava
    start: datetime | None  # of the day itself; null if unknown
    deleted_on: datetime


class DeletedDaysOut(Schema):
    connected: bool
    total: int
    items: list[DeletedDay]


class RestoreOut(Schema):
    result: Literal["importing", "unblocked"]


@router.get("/deleted-days", response=DeletedDaysOut)
def deleted_days(request):
    """The newest 50 of the deleted days, newest first; ``total`` counts all."""
    rows = request.scope.mine(IgnoredSource).order_by("-ignored_on", "-pk")
    return {
        "connected": strava_link.connected(request.user),
        "total": rows.count(),
        "items": [
            {
                "id": row.pk,
                "provider": row.provider,
                "strava_url": (
                    f"https://www.strava.com/activities/{row.external_id}"
                    if row.provider == ActivitySource.Provider.STRAVA
                    else None
                ),
                "start": row.start,
                "deleted_on": row.ignored_on,
            }
            for row in rows[:SHOWN]
        ],
    }


@router.post("/deleted-days/{deleted_id}/restore", response={200: RestoreOut, 409: ErrorOut})
def restore_deleted_day(request, deleted_id: int):
    """Let a deleted day be imported again; one from Strava is imported at once if Strava is connected. 409 ``import_running``; 429 shares its limit with syncing."""
    request.scope.get(IgnoredSource, pk=deleted_id)
    try:
        restored = restore_deleted(request.user, deleted_id)
    except ImportsRunning:
        raise ApiError(409, "import_running")
    except Limited as refused:
        raise ApiError(429, headers={"Retry-After": str(refused.limit.retry_after)})
    if restored is None:
        raise Http404
    if restored.failed:
        raise ApiError(500)
    return {"result": "importing" if restored.importing else "unblocked"}
