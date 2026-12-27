"""Reprocessing an activity from its canonical source (ADR-0001 §4)."""

from __future__ import annotations

import hashlib
import logging
from typing import Optional, Tuple

from django.db import transaction

from activities.activity_parser import process_track
from activities.ingest.files import gunzip_capped, parse_activity_file
from activities.ingest.polar import unpack
from activities.ingest.track import Track
from activities.models import Activity, ActivitySource, StoredTrack, UploadedFile
from activities.sources import ImportsRunning, try_lock_user_imports

logger = logging.getLogger(__name__)

# Their days are reprocessed from what is stored here, without a request
STORED_PROVIDERS = (ActivitySource.Provider.FILE, ActivitySource.Provider.POLAR)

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


def load_stored_track(activity: Activity, canonical_only: bool = True) -> Tuple[Optional[Track], str]:
    """The activity's stored track or that of its stored file, or ``(None, reason)`` if there is no usable one.

    ``canonical_only=False`` also accepts a file that is merely attached, e.g. to a Strava day.
    Errors from decompressing or parsing propagate.
    """
    # Only a day made from such a source has one
    stored = StoredTrack.objects.select_related("source").filter(
        source__activity=activity, source__canonical=True, source__user=activity.user_id
    )
    if (track := stored.first()) is not None:
        return unpack(track), ""

    sources = activity.sources.filter(provider=ActivitySource.Provider.FILE)
    if canonical_only:
        sources = sources.filter(canonical=True)
    upload = UploadedFile.objects.filter(source__in=sources).order_by("-source__canonical", "source_id").first()
    if upload is None or not upload.data or upload.user_id != activity.user_id:
        return None, NO_STORED_FILE

    raw = gunzip_capped(bytes(upload.data))
    if raw is None:
        return None, TRUNCATED_OR_TOO_LARGE
    if hashlib.sha256(raw).hexdigest() != upload.source.external_id:
        return None, HASH_MISMATCH
    return parse_activity_file(raw), ""


def reprocess_from_upload(activity_id: int, force: bool = False, *, notify_admin: bool = True) -> None:
    """Rebuild an activity from the stored file or track of its canonical source.

    Errors from parsing or processing propagate, so the transaction is rolled back as a whole.
    Never waits for the user's import lock: raises ``ImportsRunning`` while it is taken.
    """
    with transaction.atomic():
        # One analysis per user: the badges of one day write rows that point at the user's other days.
        # The order of an import: the user's lock, then the day
        user_id = Activity.objects.filter(pk=activity_id).values_list("user_id", flat=True).first()
        if user_id is not None and not try_lock_user_imports(user_id):
            raise ImportsRunning
        activity = Activity.objects.select_for_update().filter(pk=activity_id).first()
        if activity is None:
            logger.warning("Reprocess: activity %s not found", activity_id)
            return

        track, reason = load_stored_track(activity)
        if track is None:
            logger.warning("Reprocess: no usable stored track for activity %s (%s)", activity_id, reason)
            return

        process_track(activity.user, track, activity=activity, force=force, notify=False, notify_admin=notify_admin)
