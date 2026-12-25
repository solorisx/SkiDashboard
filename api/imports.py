"""Uploading activity files and following their import.

Storing and removing are ``activities.ingest``'s, the same calls as the current upload page.
"""

import logging
from datetime import date, datetime, timedelta
from typing import Literal, Optional

from django.conf import settings
from django.db.models import Case, Count, F, IntegerField, Q, Value, When
from django.http import Http404
from django.utils import timezone
from ninja import Field, File, Form, Schema, Status
from ninja.files import UploadedFile as SentFile

from activities.ingest import bulk as bulk_import
from activities.ingest import files, fit, uploads
from activities.models import UploadedFile
from activities.utils.seasons import local_date
from core.ratelimit import hit, refund

from .base import ScopedRouter
from .errors import ApiError, ErrorOut

router = ScopedRouter()
logger = logging.getLogger(__name__)

Reason = Literal[
    "wrong_format", "no_track", "no_elevation", "too_large", "storage_full", "known", "deleted", "busy", "failed"
]
# The stored or returned message never leaves the server, only its code. A message without an entry is "failed"
MESSAGES = {
    "wrong_format": (
        files.MSG_FORBIDDEN_DECLARATION,
        files.MSG_MALFORMED,
        files.MSG_NOT_GPX,
        files.MSG_TOO_DEEP,
        fit.MSG_BAD_FIT,
        uploads.MSG_BAD_GZIP,
    ),
    "no_track": (
        files.MSG_BAD_COORDINATES,
        files.MSG_BAD_ELEVATION,
        files.MSG_NO_TIME,
        files.MSG_BAD_TIME,
        files.MSG_NO_POINTS,
        files.MSG_TOO_FEW_POINTS,
    ),
    "no_elevation": (files.MSG_NO_ELEVATION,),
    "too_large": (files.MSG_TOO_LARGE, files.MSG_TOO_MANY_POINTS, files.MSG_TOO_LONG, fit.MSG_TOO_MANY_MESSAGES),
    "storage_full": (uploads.MSG_STORAGE_FULL,),
    "known": (uploads.MSG_DUPLICATE, uploads.MSG_ALREADY_IMPORTED),
    "deleted": (uploads.MSG_DELETED,),
    "busy": (uploads.MSG_BUSY,),
    "failed": (uploads.MSG_STALE, uploads.MSG_IMPORT_FAILED, uploads.MSG_TOO_SLOW, uploads.MSG_NO_ACCOUNT),
}
REASONS = {message: code for code, messages in MESSAGES.items() for message in messages}

WINDOW = timedelta(hours=48)
MAX_ROWS = 50
Stored = UploadedFile.Status


class SentOut(Schema):
    result: Literal["queued", "duplicate", "rejected", "deleted", "busy"]
    reason: Reason | None
    id: int | None
    day_id: int | None


class KnownIn(Schema):
    strava_activities: list[str] = Field(..., max_length=bulk_import.MAX_KNOWN_IDS)


class KnownOut(Schema):
    imported: list[str]
    deleted: list[str]


class CancelOut(Schema):
    cancelled: int


class ImportDay(Schema):
    id: int
    date: date
    area: str | None


class ImportRow(Schema):
    id: int
    name: str
    state: Literal["pending", "done", "attached", "failed"]
    reason: Reason | None
    sent_at: datetime
    day: ImportDay | None


class ImportsOut(Schema):
    bulk: bool
    pending: int
    done: int
    attached: int
    failed: int
    newest_day_id: int | None
    files: list[ImportRow]


def _limit(action, user):
    found = hit(action, user)
    if not found.allowed:
        raise ApiError(429, headers={"Retry-After": str(found.retry_after)})
    return found


def _bulk_only():
    """404 while the bulk import is off."""
    if not settings.BULK_IMPORT_ENABLED:
        raise Http404


def _details(strava_activity, title, sport_type):
    try:
        strava_id = bulk_import.parse_strava_id(strava_activity) if strava_activity else None
        return uploads.BulkDetails(strava_id=strava_id, title=title or "", sport_type=sport_type or "")
    except ValueError:
        raise ApiError(422, "validation_error")


@router.post("/imports/files", response=SentOut)
def send_file(
    request,
    file: SentFile = File(...),
    bulk: bool = Form(False),
    strava_activity: Optional[str] = Form(None),
    title: Optional[str] = Form(None),
    sport_type: Optional[str] = Form(None),
):
    """Store one file and queue its import. A request is limited to 2.5 MiB: send a large file gzipped.

    ``bulk``: the file waits for its turn, with what the export says about it. Only while the bulk import is on.
    """
    if bulk:
        _bulk_only()
    elif (strava_activity, title, sport_type) != (None, None, None):
        raise ApiError(422, "validation_error")
    _limit("file_import_request", request.user)
    if not file.name.lower().endswith(bulk_import.FILE_EXTENSIONS):
        raise ApiError(422, "wrong_type")
    details = _details(strava_activity, title, sport_type) if bulk else None
    allowance = _limit("file_import" if bulk else "file_upload", request.user)
    try:
        result = uploads.store_upload(request.user, file.name, file.read(), bulk=details)
    except Exception as exc:
        refund(allowance)
        # Type only: exception texts can carry data from the upload
        logger.error("Storing an upload failed for user %s: %s", request.user.pk, type(exc).__name__)
        raise ApiError(500)
    # Only a queued file counts towards the limit
    if result.status != uploads.QUEUED:
        refund(allowance)
    return {
        "result": result.status,
        "reason": None if result.status == uploads.QUEUED else REASONS.get(result.message, "failed"),
        "id": result.upload.pk if result.upload else None,
        "day_id": result.activity.pk if result.activity else None,
    }


# Both before the path with an id, which would take their names for one
@router.post("/imports/known", response=KnownOut)
def known_activities(request, payload: KnownIn):
    """Which of these Strava activities are already imported, and which the user deleted."""
    _bulk_only()
    _limit("file_import_request", request.user)
    try:
        strava_ids = [bulk_import.parse_strava_id(value) for value in payload.strava_activities]
    except ValueError:
        raise ApiError(422, "validation_error")
    imported, deleted = bulk_import.known_ids(request.user, strava_ids)
    return {"imported": imported, "deleted": deleted}


@router.post("/imports/cancel", response=CancelOut)
def cancel_imports(request):
    """Drop the bulk files that still wait for their import. Days stay."""
    _bulk_only()
    return {"cancelled": bulk_import.cancel_waiting(request.user)}


@router.get("/imports", response=ImportsOut)
def imports(request):
    """The files that wait, and those that finished in the last 48 hours."""
    now = timezone.now()
    # A single file that is still pending this late lost its worker; sending it again fails the old row
    # Not one that waits for its turn
    late = Q(status=Stored.PENDING, bulk=False, created_on__lt=now - timedelta(minutes=uploads.PENDING_STALE_MINUTES))
    waiting = uploads.waiting_ids(request.scope.mine(UploadedFile).filter(late).values_list("pk", flat=True))
    lost = late & ~Q(pk__in=waiting)
    # compressed_bytes 0: a note that keeps a Strava id, not a file (see views/upload.py)
    recent = (
        request.scope.mine(UploadedFile)
        .filter(Q(status=Stored.PENDING) | Q(processed_on__gte=now - WINDOW), compressed_bytes__gt=0)
        .annotate(state=Case(When(lost, then=Value(Stored.FAILED.value)), default=F("status")))
    )
    counts = dict(recent.values_list("state").annotate(Count("pk")).order_by())
    order = Case(
        When(state__in=(Stored.FAILED, Stored.ATTACHED), then=Value(0)),
        When(state=Stored.DONE, then=Value(1)),
        default=Value(2),
        output_field=IntegerField(),
    )
    # Named fields only: neither the file nor the track of its day is read
    rows = (
        recent.select_related("source__activity__ski_area", "source__activity__user__userprofile")
        .only(
            "original_name",
            "status",
            "error",
            "created_on",
            "source__activity__start_time",
            "source__activity__timezone",
            "source__activity__ski_area__name",
            "source__activity__user__userprofile__timezone",
        )
        .order_by(order, "-processed_on", "pk")[:MAX_ROWS]
    )
    newest = (
        recent.filter(source__isnull=False)
        .order_by("-source__activity__start_time", "-source__activity_id")
        .values_list("source__activity_id", flat=True)
        .first()
    )

    def row(upload):
        activity = upload.source.activity if upload.source else None
        return {
            "id": upload.pk,
            "name": upload.original_name,
            "state": upload.state,
            "reason": REASONS.get(upload.error, "failed") if upload.state == Stored.FAILED else None,
            "sent_at": upload.created_on,
            "day": activity
            and {
                "id": activity.pk,
                "date": local_date(activity),
                "area": activity.ski_area.name if activity.ski_area else None,
            },
        }

    return {
        "bulk": settings.BULK_IMPORT_ENABLED,
        **{state.value: counts.get(state.value, 0) for state in Stored},
        "newest_day_id": newest,
        "files": [row(upload) for upload in rows],
    }


@router.delete("/imports/{upload_id}", response={204: None, 409: ErrorOut})
def remove_file(request, upload_id: int):
    """Remove an uploaded file, never a day. 409 ``busy`` while it is imported, ``is_day`` if a day was made from it."""
    result = bulk_import.remove_upload(request.user, upload_id)
    if result is None:
        raise Http404
    if result != bulk_import.REMOVED:
        raise ApiError(409, result)
    return Status(204, None)
