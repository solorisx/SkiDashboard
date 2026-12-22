"""Storing uploaded files and importing them as activities (ADR-0001 §2-3)."""

from __future__ import annotations

import gzip
import hashlib
import logging
import unicodedata
from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from activities.activity_parser import process_track
from activities.models import Activity, ActivitySource, UploadedFile
from activities.sources import ensure_source, find_overlapping_activity, lock_user_imports

from .files import MAX_FILE_BYTES, MSG_TOO_LARGE, FileParseError, gunzip_capped, parse_activity_file
from .track import Track

logger = logging.getLogger(__name__)

USER_STORAGE_CAP_BYTES = 200 * 1024 * 1024  # compressed, non-failed uploads
PENDING_STALE_MINUTES = 30

# Fixed, user-safe messages
MSG_QUEUED = "The file was uploaded and will be processed shortly."
MSG_DUPLICATE = "This file has already been uploaded."
MSG_STORAGE_FULL = "Your upload storage is full."
MSG_STALE = "Processing did not finish. Please upload again."
MSG_IMPORT_FAILED = "The file could not be processed."
MSG_TOO_SLOW = "The file took too long to process."

QUEUED = "queued"
DUPLICATE = "duplicate"
REJECTED = "rejected"


@dataclass(frozen=True)
class UploadResult:
    status: str  # QUEUED, DUPLICATE or REJECTED
    message: str
    upload: Optional[UploadedFile] = None
    activity: Optional[Activity] = None


def _clean_name(filename: str) -> str:
    """Base name without control characters, at most the column length."""
    name = (filename or "").replace("\\", "/").rpartition("/")[2]
    name = "".join(char for char in name if not unicodedata.category(char).startswith("C"))
    return name[: UploadedFile._meta.get_field("original_name").max_length] or "upload"


def store_upload(user: User, filename: str, data: bytes) -> UploadResult:
    """Store a file for ``user`` and queue its import once the transaction commits."""
    too_large = len(data) > MAX_FILE_BYTES
    if not too_large:
        sha256 = hashlib.sha256(data).hexdigest()
        compressed = gzip.compress(data)

    with transaction.atomic():
        # Serializes the cap and dedup checks. no_key: doesn't block inserts that reference the user
        User.objects.select_for_update(no_key=True).get(pk=user.pk)
        _fail_stale_uploads(user)

        if too_large:
            return UploadResult(REJECTED, MSG_TOO_LARGE)
        duplicate = _find_duplicate(user, sha256)
        if duplicate:
            return duplicate

        used = (
            UploadedFile.objects.filter(user=user)
            .exclude(status=UploadedFile.Status.FAILED)
            .aggregate(total=Sum("compressed_bytes"))["total"]
            or 0
        )
        if used + len(compressed) > USER_STORAGE_CAP_BYTES:
            return UploadResult(REJECTED, MSG_STORAGE_FULL)

        try:
            with transaction.atomic():
                upload = UploadedFile.objects.create(
                    user=user,
                    sha256=sha256,
                    original_name=_clean_name(filename),
                    data=compressed,
                    size_bytes=len(data),
                    compressed_bytes=len(compressed),
                )
        except IntegrityError:
            duplicate = _find_duplicate(user, sha256)
            if not duplicate:
                raise
            return duplicate

        upload_id = upload.pk
        transaction.on_commit(lambda: _queue_import(upload_id), robust=True)
        return UploadResult(QUEUED, MSG_QUEUED, upload=upload)


def _queue_import(upload_id: int) -> None:
    from activities.tasks import import_uploaded_file_task

    import_uploaded_file_task.delay(upload_id)


def _fail_stale_uploads(user: User) -> None:
    """Give up on the user's old pending rows. Rows an import is working on are locked and skipped."""
    now = timezone.now()
    stale = list(
        UploadedFile.objects.select_for_update(skip_locked=True)
        .filter(
            user=user,
            status=UploadedFile.Status.PENDING,
            created_on__lt=now - timedelta(minutes=PENDING_STALE_MINUTES),
        )
        .values_list("pk", flat=True)
    )
    UploadedFile.objects.filter(pk__in=stale).update(
        status=UploadedFile.Status.FAILED, error=MSG_STALE, data=b"", processed_on=now
    )


def _find_duplicate(user: User, sha256: str) -> Optional[UploadResult]:
    upload = (
        UploadedFile.objects.filter(user=user, sha256=sha256)
        .exclude(status=UploadedFile.Status.FAILED)
        .select_related("source__activity")
        .defer("data")
        .first()
    )
    source = upload.source if upload else None
    if source is None:
        source = (
            ActivitySource.objects.filter(user=user, provider=ActivitySource.Provider.FILE, external_id=sha256)
            .select_related("activity")
            .first()
        )
    if upload is None and source is None:
        return None
    return UploadResult(DUPLICATE, MSG_DUPLICATE, upload=upload, activity=source.activity if source else None)


def import_upload(upload_id: int) -> None:
    """Turn a pending upload into an activity, or attach it to the activity it duplicates.

    The file is parsed before the row is locked. The lock is then held to the end, and only a
    still pending row is written, so a second run of the same task changes nothing.
    """
    pending = UploadedFile.objects.filter(pk=upload_id, status=UploadedFile.Status.PENDING)
    upload = pending.first()
    if upload is None:
        return

    track = error = None
    try:
        raw = gunzip_capped(bytes(upload.data))
        if raw is None:
            logger.error("Import of upload %s failed", upload_id)
            error = MSG_IMPORT_FAILED
        else:
            track = parse_activity_file(raw)
    except FileParseError as exc:
        error = str(exc)
    except SoftTimeLimitExceeded:
        logger.warning("Import of upload %s took too long", upload_id)
        error = MSG_TOO_SLOW
    except Exception:
        logger.error("Import of upload %s failed", upload_id)
        error = MSG_IMPORT_FAILED

    with transaction.atomic():
        upload = pending.select_for_update().first()
        if upload is None:
            return
        if error is not None:
            _mark_failed(upload, error)
            return
        try:
            # Savepoint: after a database error the row can still be marked failed
            with transaction.atomic():
                _import(upload, track)
        except SoftTimeLimitExceeded:
            logger.warning("Import of upload %s took too long", upload_id)
            _mark_failed(upload, MSG_TOO_SLOW)
        except Exception:
            logger.error("Import of upload %s failed", upload_id)
            _mark_failed(upload, MSG_IMPORT_FAILED)


def _import(upload: UploadedFile, track: Track) -> None:
    lock_user_imports(upload.user_id)

    activity = find_overlapping_activity(
        upload.user, track.start_time, track.end_time, ActivitySource.Provider.FILE.value
    )
    if activity is not None:
        source = ensure_source(activity, ActivitySource.Provider.FILE.value, upload.sha256, canonical=False)
        upload.status = UploadedFile.Status.ATTACHED
        logger.info("Upload %s attached to activity %s", upload.pk, activity.pk)
    else:
        activity = process_track(upload.user, track)
        source = activity.sources.get(provider=ActivitySource.Provider.FILE, external_id=upload.sha256)
        upload.status = UploadedFile.Status.DONE

    upload.source = source
    upload.processed_on = timezone.now()
    upload.save(update_fields=["status", "source", "processed_on"])


def _mark_failed(upload: UploadedFile, message: str) -> None:
    upload.status = UploadedFile.Status.FAILED
    upload.error = message[: UploadedFile._meta.get_field("error").max_length]
    upload.data = b""
    upload.source = None
    upload.processed_on = timezone.now()
    upload.save(update_fields=["status", "error", "data", "source", "processed_on"])
