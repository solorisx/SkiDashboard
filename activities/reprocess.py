"""Reprocessing an activity from its canonical source (ADR-0001 §4)."""

from __future__ import annotations

import hashlib
import logging
import zlib
from typing import Optional

from django.db import transaction

from activities.activity_parser import process_track
from activities.ingest.files import MAX_FILE_BYTES, parse_activity_file
from activities.models import Activity, ActivitySource, UploadedFile

logger = logging.getLogger(__name__)


def reprocess_provider(activity: Activity) -> Optional[str]:
    """Provider to reprocess ``activity`` from, or None if there is nothing to reprocess it from."""
    source = activity.sources.filter(canonical=True).first()
    if source is not None:
        return source.provider
    return ActivitySource.Provider.STRAVA.value if activity.strava_id else None


def _gunzip(data: bytes) -> Optional[bytes]:
    """Decompress a stored file without ever holding more than the file limit. None if incomplete or too big."""
    decompressor = zlib.decompressobj(wbits=31)
    raw = decompressor.decompress(data, MAX_FILE_BYTES + 1)
    return raw if decompressor.eof else None


def reprocess_from_upload(activity_id: int, force: bool = False) -> None:
    """Rebuild an activity from the stored file of its canonical ``file`` source.

    Errors from parsing or processing propagate, so the transaction is rolled back as a whole.
    """
    with transaction.atomic():
        activity = Activity.objects.select_for_update().filter(pk=activity_id).first()
        if activity is None:
            logger.warning("Reprocess: activity %s not found", activity_id)
            return

        source = activity.sources.filter(canonical=True, provider=ActivitySource.Provider.FILE).first()
        upload = UploadedFile.objects.filter(source=source).first() if source else None
        if upload is None or not upload.data or upload.user_id != activity.user_id:
            logger.warning("Reprocess: no usable stored file for activity %s", activity_id)
            return

        raw = _gunzip(bytes(upload.data))
        if raw is None:
            logger.warning("Reprocess: stored file %s is truncated or too large", upload.pk)
            return
        if hashlib.sha256(raw).hexdigest() != source.external_id:
            logger.warning("Reprocess: stored file %s does not match its source", upload.pk)
            return

        process_track(activity.user, parse_activity_file(raw), activity=activity, force=force, notify=False)
