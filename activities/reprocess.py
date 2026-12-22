"""Reprocessing an activity from its canonical source (ADR-0001 §4)."""

from __future__ import annotations

import hashlib
import logging
import zlib
from typing import Optional, Tuple

from django.db import transaction

from activities.activity_parser import process_track
from activities.ingest.files import MAX_FILE_BYTES, parse_activity_file
from activities.ingest.track import Track
from activities.models import Activity, ActivitySource, UploadedFile

logger = logging.getLogger(__name__)

# Why there is no track to reprocess from
NO_STORED_FILE = "no_stored_file"
TRUNCATED_OR_TOO_LARGE = "truncated_or_too_large"
HASH_MISMATCH = "hash_mismatch"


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


def load_stored_track(activity: Activity, canonical_only: bool = True) -> Tuple[Optional[Track], str]:
    """The track of the activity's stored file, or ``(None, reason)`` if there is no usable one.

    ``canonical_only=False`` also accepts a file that is merely attached, e.g. to a Strava day.
    Errors from decompressing or parsing propagate.
    """
    sources = activity.sources.filter(provider=ActivitySource.Provider.FILE)
    if canonical_only:
        sources = sources.filter(canonical=True)
    upload = UploadedFile.objects.filter(source__in=sources).order_by("-source__canonical", "source_id").first()
    if upload is None or not upload.data or upload.user_id != activity.user_id:
        return None, NO_STORED_FILE

    raw = _gunzip(bytes(upload.data))
    if raw is None:
        return None, TRUNCATED_OR_TOO_LARGE
    if hashlib.sha256(raw).hexdigest() != upload.source.external_id:
        return None, HASH_MISMATCH
    return parse_activity_file(raw), ""


def reprocess_from_upload(activity_id: int, force: bool = False) -> None:
    """Rebuild an activity from the stored file of its canonical ``file`` source.

    Errors from parsing or processing propagate, so the transaction is rolled back as a whole.
    """
    with transaction.atomic():
        activity = Activity.objects.select_for_update().filter(pk=activity_id).first()
        if activity is None:
            logger.warning("Reprocess: activity %s not found", activity_id)
            return

        track, reason = load_stored_track(activity)
        if track is None:
            logger.warning("Reprocess: no usable stored file for activity %s (%s)", activity_id, reason)
            return

        process_track(activity.user, track, activity=activity, force=force, notify=False)
