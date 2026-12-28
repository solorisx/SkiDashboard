"""Storing uploaded files and importing them as activities (ADR-0001 §2-3)."""

from __future__ import annotations

import gzip
import hashlib
import logging
import unicodedata
import zlib
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Optional

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Max, Q, QuerySet
from django.utils import timezone

from activities.activity_parser import process_track
from activities.models import Activity, ActivitySource, IgnoredSource, UploadedFile
from activities.sources import (
    ImportsRunning,
    delete_failed_uploads,
    ensure_source,
    find_overlapping_activity,
    find_strava_import,
    is_deleted_day,
    is_ignored,
    overlapping_ignored,
    try_lock_user_imports,
)
from core.cache_lock import add_if_free

from .files import MAX_FILE_BYTES, MSG_TOO_LARGE, FileParseError, gunzip_capped, parse_activity_file
from .track import Track

logger = logging.getLogger(__name__)

PENDING_STALE_MINUTES = 120  # the way out if beat is down; long before that, ``requeue_lost`` has had its turns
REQUEUE_AFTER = timedelta(minutes=10)  # an import ends within 4, so none still runs
REQUEUE_GAP = timedelta(minutes=30)
REQUEUE_TRIES = 2
REQUEUE_BATCH = 5
KEPT_AGAIN_AFTER = timedelta(hours=1)  # before a kept file that still waits counts as lost
# The database cache culls the keys that sort first: these names sort last
REQUEUE_KEY = "zz-uploads:again"  # {upload id: (times queued again, when last)}
REQUEUE_LOCK_KEY = "zz-uploads:again-lock"
REQUEUE_LOCK_SECONDS = 300
WAITING_KEY = "zz-uploads:waiting:%s"  # set while the import of this upload waits for its turn
WAITING_SECONDS = 7200  # renewed by every try; the next one may sit in the queue for long
QUIET_AFTER = timedelta(hours=24)  # a day this old is imported without any mail
COMPRESS_LEVEL = 4  # fast, and on recordings close in size to higher levels
MAX_GZIP_BYTES = 5 * 1024 * 1024  # a gzipped file, as sent

# Fixed, user-safe messages
MSG_QUEUED = "The file was uploaded and will be processed shortly."
MSG_DUPLICATE = "This file has already been uploaded."
MSG_STALE = "Processing did not finish. Please upload again."
MSG_IMPORT_FAILED = "The file could not be processed."
MSG_TOO_SLOW = "The file took too long to process."
MSG_BAD_GZIP = "The compressed file is damaged or too large."
MSG_ALREADY_IMPORTED = "This activity has already been imported."
MSG_DELETED = "This activity was deleted and is not imported again."
MSG_BUSY = "This file is being processed. Please try again."
MSG_NO_ACCOUNT = "This account no longer exists."

QUEUED = "queued"
DUPLICATE = "duplicate"
REJECTED = "rejected"
DELETED = "deleted"
BUSY = "busy"

# SQLSTATE of a deadlock and of a lock timeout: nothing is wrong with the file, so another try can import it
LOCK_ERRORS = ("40P01", "55P03")
GZIP_MAGIC = b"\x1f\x8b"
SPORT_TYPES = ("AlpineSki", "Snowboard")
MAX_STRAVA_ID = 2**63 - 1  # the column is a bigint
STRAVA = ActivitySource.Provider.STRAVA.value


@dataclass(frozen=True)
class UploadResult:
    status: str  # QUEUED, DUPLICATE, REJECTED, DELETED or BUSY
    message: str
    upload: Optional[UploadedFile] = None
    activity: Optional[Activity] = None


@dataclass(frozen=True)
class BulkDetails:
    """What a Strava export says about one file (ADR-0013)."""

    strava_id: Optional[int] = None
    title: str = ""
    sport_type: str = ""

    def __post_init__(self) -> None:
        if self.sport_type and self.sport_type not in SPORT_TYPES:
            raise ValueError("Unsupported sport_type")
        if self.strava_id is not None and not 1 <= self.strava_id <= MAX_STRAVA_ID:
            raise ValueError("strava_id out of range")
        title = _strip_control(self.title).strip()[: UploadedFile._meta.get_field("title").max_length]
        object.__setattr__(self, "title", title.strip())


def _strip_control(text: str) -> str:
    return "".join(char for char in text if not unicodedata.category(char).startswith("C"))


def _clean_name(filename: str) -> str:
    """Base name without control characters, at most the column length."""
    name = _strip_control((filename or "").replace("\\", "/").rpartition("/")[2])
    return name[: UploadedFile._meta.get_field("original_name").max_length] or "upload"


def store_upload(user: User, filename: str, data: bytes, *, bulk: Optional[BulkDetails] = None) -> UploadResult:
    """Store a file for ``user``; without ``bulk``, queue its import once the transaction commits.

    A gzipped file may have at most ``MAX_GZIP_BYTES`` and is unpacked first.
    With ``bulk``, the row waits for its turn (see ``ingest/bulk.py``).
    A ``BUSY`` answer keeps a note of the Strava id (see ``_update_busy_note``).
    """
    gzipped = data.startswith(GZIP_MAGIC)
    error = MSG_TOO_LARGE if len(data) > (MAX_GZIP_BYTES if gzipped else MAX_FILE_BYTES) else None
    if error is None and gzipped:
        data = _gunzip(data)
        if data is None:
            error = MSG_BAD_GZIP
    sha256 = compressed = None
    if error is None:
        sha256 = hashlib.sha256(data).hexdigest()
        # Looked up without a lock, so that a known file costs no compression
        if not _is_known(user, sha256, bulk):
            compressed = gzip.compress(data, COMPRESS_LEVEL)

    with transaction.atomic():
        # Serializes the duplicate checks. no_key: doesn't block inserts that reference the user
        if User.objects.select_for_update(no_key=True).filter(pk=user.pk).first() is None:
            # Deleted while this waited
            return UploadResult(REJECTED, MSG_NO_ACCOUNT)
        _fail_stale_uploads(user)

        if error:
            return UploadResult(REJECTED, error)
        result = _store_new(user, filename, data, sha256, compressed, bulk)
        if bulk is not None and bulk.strava_id is not None:
            _update_busy_note(user, filename, sha256, bulk, result.status)
        return result


def _store_new(
    user: User, filename: str, data: bytes, sha256: str, compressed: Optional[bytes], bulk: Optional[BulkDetails]
) -> UploadResult:
    """The part of ``store_upload`` for a readable file. Call under the user row lock."""
    known = _check_known(user, sha256, bulk)
    if known:
        return known
    if compressed is None:
        compressed = gzip.compress(data, COMPRESS_LEVEL)

    details = {}
    if bulk is not None:
        details = _detail_fields(bulk)
    # A kept file that failed and is sent again: the new row takes its place, and the Strava id it was kept with
    kept = kept_files(UploadedFile.Status.FAILED).filter(user=user, sha256=sha256)
    strava_id = kept.exclude(strava_id=None).values_list("strava_id", flat=True).first()
    if strava_id and details.get("strava_id") is None and not is_ignored(user, STRAVA, strava_id):
        details["strava_id"] = strava_id
    try:
        with transaction.atomic():
            upload = UploadedFile.objects.create(
                user=user,
                sha256=sha256,
                original_name=_clean_name(filename),
                data=compressed,
                size_bytes=len(data),
                compressed_bytes=len(compressed),
                **details,
            )
    except IntegrityError:
        known = _check_known(user, sha256, bulk)
        if not known:
            raise
        return known

    # Earlier failures of the same file and Strava id are obsolete: a file that fails again is listed once
    delete_failed_uploads(user=user, sha256=sha256, strava_id=upload.strava_id)
    delete_failed_uploads(pk__in=list(kept.values_list("pk", flat=True)))
    if bulk is None:
        upload_id = upload.pk
        transaction.on_commit(lambda: _queue_import(upload_id), robust=True)
    else:
        transaction.on_commit(_kick_bulk_import, robust=True)
    return UploadResult(QUEUED, MSG_QUEUED, upload=upload)


def _detail_fields(bulk: BulkDetails) -> dict:
    return {"bulk": True, "strava_id": bulk.strava_id, "title": bulk.title, "sport_type": bulk.sport_type}


def _update_busy_note(user: User, filename: str, sha256: str, bulk: BulkDetails, status: str) -> None:
    """Remember a Strava id that was answered with ``BUSY``, so that deleting the day still blocks it.

    The note is a failed row without data. Any other answer for the same file and id removes it. Call under the user
    row lock.
    """
    rows = UploadedFile.objects.filter(user=user, sha256=sha256, strava_id=bulk.strava_id)
    if status != BUSY:
        delete_failed_uploads(user=user, sha256=sha256, strava_id=bulk.strava_id, error=MSG_BUSY)
    elif not rows.exists():
        UploadedFile.objects.create(
            user=user,
            sha256=sha256,
            original_name=_clean_name(filename),
            data=b"",
            size_bytes=0,
            compressed_bytes=0,
            status=UploadedFile.Status.FAILED,
            error=MSG_BUSY,
            processed_on=timezone.now(),
            **_detail_fields(bulk),
        )


def _gunzip(data: bytes) -> Optional[bytes]:
    """The unpacked file, or None if it is corrupt, cut off or over the file limit."""
    try:
        return gunzip_capped(data)
    except zlib.error:
        return None


def _is_known(user: User, sha256: str, bulk: Optional[BulkDetails]) -> bool:
    """Whether ``_check_known`` would find something. Reads only."""
    strava_id = bulk.strava_id if bulk else None
    if strava_id is not None and (is_ignored(user, STRAVA, strava_id) or find_strava_import(user, strava_id)):
        return True
    return _find_duplicate(user, sha256) is not None


def _check_known(user: User, sha256: str, bulk: Optional[BulkDetails]) -> Optional[UploadResult]:
    """The result for a file or Strava id that needs no new row; None for a new one.

    A known file that comes with a new Strava id gets the id linked. Call under the user row lock.
    """
    if bulk is None or bulk.strava_id is None:
        return _find_duplicate(user, sha256)
    known_id = _check_strava_id(user, bulk.strava_id)
    if known_id:
        return known_id
    duplicate = _find_duplicate(user, sha256)
    if duplicate is None:
        return None
    if duplicate.activity is not None:
        return _link_to_activity(user, duplicate, bulk.strava_id)
    return _fill_pending(duplicate, bulk)


def _check_strava_id(user: User, strava_id: int) -> Optional[UploadResult]:
    if is_ignored(user, STRAVA, strava_id):
        return UploadResult(DELETED, MSG_DELETED)
    activity = find_strava_import(user, strava_id)
    if activity is not None:
        return UploadResult(DUPLICATE, MSG_ALREADY_IMPORTED, activity=activity)
    return None


def _link_to_activity(user: User, duplicate: UploadResult, strava_id: int) -> UploadResult:
    """Add the ``strava`` source to a known file's activity, unless an import is running."""
    # Never wait: an import holds this lock for minutes, and we hold the user row lock
    if not try_lock_user_imports(user.pk):
        return UploadResult(BUSY, MSG_BUSY)
    # A reprocessing locks the activity row, which the insert of a source would wait for
    activity = Activity.objects.select_for_update(no_key=True, skip_locked=True).filter(pk=duplicate.activity.pk)
    activity = activity.first()
    if activity is None:
        return UploadResult(BUSY, MSG_BUSY)
    # A delete or an import may have finished since the first check
    known_id = _check_strava_id(user, strava_id)
    if known_id:
        return known_id
    ensure_source(activity, STRAVA, str(strava_id))
    logger.info("Strava id %s linked to activity %s", strava_id, activity.pk)
    return duplicate


def _fill_pending(duplicate: UploadResult, bulk: BulkDetails) -> UploadResult:
    """Fill the empty details of a known file that still waits for its import."""
    upload = (
        UploadedFile.objects.select_for_update(skip_locked=True)
        .filter(pk=duplicate.upload.pk, status=UploadedFile.Status.PENDING)
        .defer("data")
        .first()
    )
    if upload is None:
        # Being imported, or finished just now
        return UploadResult(BUSY, MSG_BUSY)
    if upload.strava_id not in (None, bulk.strava_id):
        # The row holds one id only. Once it is imported, a retry links this one to the activity
        return UploadResult(BUSY, MSG_BUSY)
    if upload.strava_id is None:
        upload.strava_id = bulk.strava_id
        upload.title = upload.title or bulk.title
        upload.sport_type = upload.sport_type or bulk.sport_type
        upload.save(update_fields=["strava_id", "title", "sport_type"])
    return duplicate


def _queue_import(upload_id: int) -> None:
    from activities.tasks import import_uploaded_file_task

    import_uploaded_file_task.delay(upload_id)


def _kick_bulk_import() -> None:
    from .bulk import kick

    kick()


def _fail_stale_uploads(user: User) -> None:
    """Give up on the user's old pending rows. Rows an import is working on are locked and skipped.

    Bulk rows and rows whose import waits for its turn are never stale.
    """
    cutoff = timezone.now() - timedelta(minutes=PENDING_STALE_MINUTES)
    old = UploadedFile.objects.filter(user=user, bulk=False, status=UploadedFile.Status.PENDING, created_on__lt=cutoff)
    _give_up(old.exclude(pk__in=waiting_ids(old.values_list("pk", flat=True))))


def note_waiting(upload_id: int) -> None:
    """Remember that the import of this upload is queued again, so that it isn't taken for lost."""
    cache.set(WAITING_KEY % upload_id, True, WAITING_SECONDS)


def waiting_ids(upload_ids) -> set[int]:
    """Those of ``upload_ids`` whose import waits for its turn."""
    keys = {WAITING_KEY % pk: pk for pk in upload_ids}
    return {keys[key] for key in cache.get_many(keys)}


def _give_up(rows) -> None:
    """Fail the pending ones of ``rows`` and empty them, except kept files (``processed_on`` set). In a transaction.

    Rows an import is working on are locked and skipped.
    """
    pending = rows.filter(status=UploadedFile.Status.PENDING).select_for_update(skip_locked=True)
    found = UploadedFile.objects.filter(pk__in=list(pending.values_list("pk", flat=True)))
    failed = {"status": UploadedFile.Status.FAILED, "error": MSG_STALE}
    found.filter(processed_on=None).update(data=b"", processed_on=timezone.now(), **failed)
    found.filter(status=UploadedFile.Status.PENDING).update(processed_on=timezone.now(), **failed)


def requeue_lost() -> None:
    """Queue single files again whose import task got lost, and give up on those for which that didn't help.

    Bulk files need nothing: their chain is restarted by ``bulk.kick``. That includes kept files, which are looked
    after here while the bulk import is off.
    """
    if not add_if_free(REQUEUE_LOCK_KEY, True, REQUEUE_LOCK_SECONDS):
        return
    try:
        _requeue_lost()
    finally:
        cache.delete(REQUEUE_LOCK_KEY)


def kept_files(*statuses) -> QuerySet:
    """The files of removed days (``activities.source_removal``) that are not a day again: the only rows with
    ``processed_on`` that are pending, and the only failed ones that hold data. A failed one is not tried again.
    """
    rows = UploadedFile.objects.filter(bulk=True, source=None, processed_on__isnull=False, status__in=statuses)
    return rows.exclude(data=b"")


def _requeue_lost() -> None:
    now = timezone.now()
    lost = list(
        UploadedFile.objects.filter(bulk=False, status=UploadedFile.Status.PENDING, created_on__lt=now - REQUEUE_AFTER)
        .order_by("created_on", "pk")
        .values_list("pk", "user_id", "created_on")
    )
    if not settings.BULK_IMPORT_ENABLED:
        # No ``created_on``: what was deleted since is told apart by the import (``_deleted_since``)
        kept = kept_files(UploadedFile.Status.PENDING).filter(processed_on__lt=now - KEPT_AGAIN_AFTER)
        lost += [(pk, user_id, None) for pk, user_id in kept.order_by("pk").values_list("pk", "user_id")]
    stored = cache.get(REQUEUE_KEY) or {}
    again = {pk: stored[pk] for pk, _, _ in lost if pk in stored}
    if len(again) != len(stored):
        cache.set(REQUEUE_KEY, again, None)
    if not lost:
        return
    # When each of these users last deleted something: the lost file may be that very day. Not for a day from a file,
    # which can be sent again
    deleted = dict(
        IgnoredSource.objects.filter(user_id__in={user_id for _, user_id, _ in lost})
        .exclude(provider=ActivitySource.Provider.FILE)
        .values("user_id")
        .annotate(last=Max("ignored_on"))
        .values_list("user_id", "last")
        .order_by()
    )

    # Not lost: left as they are, and nothing is counted
    waiting = waiting_ids(pk for pk, _, _ in lost)
    queued = 0
    for pk, user_id, created_on in lost:
        if pk in waiting:
            continue
        # Each row by itself: one that fails here must not stop the others
        try:
            tries, last = again.get(pk, (0, None))
            forbidden = created_on is not None and user_id in deleted and deleted[user_id] > created_on
            if not forbidden and last is not None and now - last < REQUEUE_GAP:
                continue
            if forbidden or tries >= REQUEUE_TRIES:
                with transaction.atomic():
                    _give_up(UploadedFile.objects.filter(pk=pk))
                logger.warning("Upload %s given up after being queued again %s times", pk, tries)
                continue
            if queued == REQUEUE_BATCH:
                continue
            try:
                _queue_import(pk)
            except Exception as exc:
                # The broker is away: nothing is counted, the next tick tries again
                logger.warning("Upload %s could not be queued again: %s", pk, type(exc).__name__)
                break
            again[pk] = (tries + 1, now)
            cache.set(REQUEUE_KEY, again, None)
            queued += 1
        except Exception as exc:
            logger.error("Upload %s could not be looked after: %s", pk, type(exc).__name__)
    if queued:
        logger.info("Uploads queued again: %s", queued)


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

    Raises ``ImportsRunning``, with the row left pending, while the user's import lock is taken.

    After a deadlock or lock timeout the row stays pending, and ``requeue_lost`` queues it again. For a bulk
    file the error is raised instead: ``bulk.step`` counts the try.
    """
    pending = UploadedFile.objects.filter(pk=upload_id, status=UploadedFile.Status.PENDING)
    upload = pending.first()
    if upload is None:
        return
    # Tried before the parsing, so that a waiting file isn't parsed at every try. The lock ends with the block
    with transaction.atomic():
        if not try_lock_user_imports(upload.user_id):
            raise ImportsRunning

    track = error = None
    unreadable = False  # the file itself is at fault
    try:
        raw = gunzip_capped(bytes(upload.data))
        if raw is None:
            logger.error("Import of upload %s failed", upload_id)
            error = MSG_IMPORT_FAILED
        else:
            track = parse_activity_file(raw)
    except FileParseError as exc:
        error, unreadable = str(exc), True
    except SoftTimeLimitExceeded:
        logger.warning("Import of upload %s took too long", upload_id)
        error = MSG_TOO_SLOW
    except Exception:
        logger.error("Import of upload %s failed", upload_id)
        error = MSG_IMPORT_FAILED

    for_bulk = upload.bulk
    try:
        _write_import(pending, upload_id, track, error, unreadable)
    # Outside the transaction, which has rolled back: the error can come as late as the commit
    except OperationalError as exc:
        if for_bulk or not _is_lock_error(exc):
            raise
        logger.warning("Import of upload %s met another write: it stays pending", upload_id)


def _is_lock_error(exc: Exception) -> bool:
    return getattr(exc.__cause__, "sqlstate", None) in LOCK_ERRORS


def _write_import(pending, upload_id: int, track: Optional[Track], error: Optional[str], unreadable: bool) -> None:
    """The writing part of ``import_upload``: one transaction, under the row lock."""
    with transaction.atomic():
        upload = pending.select_for_update().first()
        if upload is None:
            return
        if error is not None:
            _mark_failed(upload, error, drop=unreadable)
            return
        try:
            # Savepoint: after a database error the row can still be marked failed
            with transaction.atomic():
                _import(upload, track)
        except SoftTimeLimitExceeded:
            logger.warning("Import of upload %s took too long", upload_id)
            _mark_failed(upload, MSG_TOO_SLOW)
        except ImportsRunning:
            raise  # not the file's fault: the transaction rolls back and it stays pending
        except Exception as exc:
            if _is_lock_error(exc):
                raise
            logger.error("Import of upload %s failed", upload_id)
            _mark_failed(upload, MSG_IMPORT_FAILED)


def _import(upload: UploadedFile, track: Track) -> None:
    if not try_lock_user_imports(upload.user_id):
        raise ImportsRunning

    # Checked again: the id may have been imported or deleted since the file was stored
    activity = None
    if upload.strava_id is not None:
        if is_ignored(upload.user, STRAVA, upload.strava_id):
            _mark_failed(upload, MSG_DELETED, drop=True)
            return
        activity = find_strava_import(upload.user, upload.strava_id)

    if activity is None:
        activity = find_overlapping_activity(
            upload.user, track.start_time, track.end_time, ActivitySource.Provider.FILE.value
        )
    # A kept file waits without its day. One that the user deleted meanwhile stays deleted, unless it is here again
    if activity is None and upload.processed_on is not None and _deleted_since(upload, track):
        _mark_failed(upload, MSG_DELETED, drop=True)
        return

    if activity is not None:
        source = ensure_source(activity, ActivitySource.Provider.FILE.value, upload.sha256, canonical=False)
        upload.status = UploadedFile.Status.ATTACHED
        logger.info("Upload %s attached to activity %s", upload.pk, activity.pk)
    else:
        track = replace(track, name=upload.title or track.name, sport_type=upload.sport_type or track.sport_type)
        old = upload.created_on < timezone.now() - QUIET_AFTER
        quiet = {"notify": False, "notify_admin": False} if upload.bulk or old else {}
        activity = process_track(upload.user, track, **quiet)
        source = activity.sources.get(provider=ActivitySource.Provider.FILE, external_id=upload.sha256)
        upload.status = UploadedFile.Status.DONE

    # (user, provider, id) is unique, so only add an id that no activity holds yet
    if upload.strava_id is not None:
        external_id = str(upload.strava_id)
        if not ActivitySource.objects.filter(user=upload.user, provider=STRAVA, external_id=external_id).exists():
            ensure_source(activity, STRAVA, external_id)

    # The day is here again. Rows of other providers stay: they block their own id
    IgnoredSource.objects.filter(
        Q(external_id=upload.sha256) | Q(pk__in=overlapping_ignored(upload.user, track.start_time, track.end_time)),
        user=upload.user,
        provider=ActivitySource.Provider.FILE,
    ).delete()

    upload.source = source
    upload.processed_on = timezone.now()
    upload.save(update_fields=["status", "source", "processed_on"])


def _deleted_since(upload: UploadedFile, track: Track) -> bool:
    """Whether the user deleted this day after ``processed_on``, which for a waiting kept file is when it was kept."""
    same_file = IgnoredSource.objects.filter(
        user=upload.user,
        provider=ActivitySource.Provider.FILE,
        external_id=upload.sha256,
        ignored_on__gt=upload.processed_on,
    )
    return same_file.exists() or is_deleted_day(upload.user, track.start_time, track.end_time, upload.processed_on)


def _mark_failed(upload: UploadedFile, message: str, drop: bool = False) -> None:
    """Fail the row and empty it. A kept file (``processed_on`` set already) keeps its data, as it can be the only
    copy, unless ``drop``: it can't be read or its day was deleted.
    """
    if drop or upload.processed_on is None:
        upload.data = b""
    upload.status = UploadedFile.Status.FAILED
    upload.error = message[: UploadedFile._meta.get_field("error").max_length]
    upload.source = None
    upload.processed_on = timezone.now()
    upload.save(update_fields=["status", "error", "data", "source", "processed_on"])
