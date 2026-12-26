"""The prepared data download: asking for it, preparing it in a task and cleaning up (ADR-0017).

Locks are taken in the order of ``delete_account``: the user's row, then the download's. While a download is built, its
transaction holds only an advisory lock, so deleting the account doesn't wait for it.
"""

import logging
from datetime import datetime, timedelta

from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth.models import User
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from .export import ExportTooLarge, build_parts
from .models import DataDownload, DataDownloadPart
from .ratelimit import RateLimitResult, hit, refund

logger = logging.getLogger(__name__)

Status = DataDownload.Status

ACTION = "data_export"
KEEP = timedelta(hours=24)
# A task that hasn't finished by then may be lost: the user can start it again
RESTART_AFTER = timedelta(minutes=12)
# And by then it counts as failed
LOST_AFTER = timedelta(hours=1)
RETRY_SECONDS = 30

LOCK_KEYS = (0x444C4F41, 0)  # "DLOA": one download at a time over all users


def current_status(download):
    """What a download's status means now, for every reader. None: there is nothing (any more)."""
    if download is None:
        return None
    now = timezone.now()
    if download.status == Status.WAITING and now - download.requested_on >= LOST_AFTER:
        return Status.FAILED
    if download.status == Status.READY and download.expires_on <= now:
        return None
    return Status(download.status)


def request_download(user):
    """Have the user's download prepared, in place of an earlier one. Returns the ``hit`` that allows or refuses it.

    While one waits, nothing is counted: it is left alone, or started again if its task may be lost.
    """
    with transaction.atomic():
        if not _lock_user(user.pk):
            return RateLimitResult(True)  # the account has just been deleted
        download = DataDownload.objects.filter(user_id=user.pk).first()
        now = timezone.now()
        if current_status(download) == Status.WAITING:
            if now - download.requested_on >= RESTART_AFTER:
                download.requested_on = now
                download.save(update_fields=["requested_on"])
                _queue_after_commit(download, RateLimitResult(True))
            return RateLimitResult(True)
        allowance = hit(ACTION, user)
        if allowance.allowed:
            DataDownload.objects.filter(user_id=user.pk).delete()
            download = DataDownload.objects.create(user_id=user.pk, requested_on=now)
            _queue_after_commit(download, allowance)
        return allowance


def _lock_user(user_id):
    """Lock the user's row. False if there is none."""
    return bool(User.objects.select_for_update(no_key=True).filter(pk=user_id).values_list("pk", flat=True))


def _queue_after_commit(download, allowance):
    download_id, requested_on = download.pk, download.requested_on

    def queue():
        from core.tasks import prepare_data_download

        try:
            prepare_data_download.delay(download_id, requested_on.isoformat(), allowance.keys)
            return
        except Exception as exc:
            logger.error("Data download %s could not be queued: %s", download_id, type(exc).__name__)
        _give_up(download_id, requested_on, allowance.keys, Status.FAILED)

    transaction.on_commit(queue)


def _waiting(download_id, requested_on):
    """The download a task was queued for, unless it was replaced, started again, finished or deleted."""
    return DataDownload.objects.filter(pk=download_id, requested_on=requested_on, status=Status.WAITING)


def prepare(download_id, requested_on, keys):
    """Build and save a download. False: another one is being built, try again later.

    ``requested_on`` (ISO 8601) and ``keys`` (what ``hit`` counted) come from ``request_download``.
    """
    requested_on = datetime.fromisoformat(requested_on)
    files = []
    problem = None
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", LOCK_KEYS)
                free = cursor.fetchone()[0]
            # Only now: whoever had the lock before has committed
            download = _waiting(download_id, requested_on).select_related("user").first()
            if download is None:
                return True
            if current_status(download) == Status.WAITING:
                if not free:
                    return False
                build_parts(download.user, files)
                _save(download, files)
                return True
            outcome = Status.FAILED  # its turn came too late
    except (ExportTooLarge, SoftTimeLimitExceeded) as exc:
        outcome, problem = Status.TOO_LARGE, type(exc).__name__
    except Exception as exc:
        # Type only: exception texts can carry personal data
        outcome, problem = Status.FAILED, type(exc).__name__
    finally:
        for file in files:
            file.close()
    # Outside the except blocks, so that an error here doesn't log the earlier one with it
    if _give_up(download_id, requested_on, keys, outcome):
        level = logging.WARNING if outcome == Status.TOO_LARGE else logging.ERROR
        logger.log(level, "Data download %s was not prepared: %s", download_id, problem or "too late")
    return True


def _save(download, files):
    """Save the parts and make the download ready, unless it is no longer the one that was asked for."""
    if not _lock_user(download.user_id):
        return
    if not _waiting(download.pk, download.requested_on).select_for_update().exists():
        return
    for number, file in enumerate(files, 1):
        file.seek(0)
        data = file.read()
        # One by one: a bulk_create would hold all of them in memory at once, here and in the database
        DataDownloadPart.objects.create(download=download, number=number, data=data, size_bytes=len(data))
    download.status = Status.READY
    download.expires_on = timezone.now() + KEEP
    download.save(update_fields=["status", "expires_on"])


def _give_up(download_id, requested_on, keys, status):
    """Mark a download as not prepared and give back what was counted. False if it is no longer the same one."""
    with transaction.atomic():
        user_id = _waiting(download_id, requested_on).values_list("user_id", flat=True).first()
        if user_id is None or not _lock_user(user_id):
            return False
        if not _waiting(download_id, requested_on).update(status=status):
            return False
        refund(RateLimitResult(True, keys=tuple((key, timeout) for key, timeout in keys), user_id=user_id))
        return True


def clean_up():
    """Delete downloads that have expired, and those that never became ready after the same time."""
    now = timezone.now()
    over = Q(expires_on__lte=now) | (~Q(status=Status.READY) & Q(requested_on__lte=now - KEEP))
    with transaction.atomic():
        # One that is locked is just being replaced or deleted
        ids = list(DataDownload.objects.select_for_update(skip_locked=True).filter(over).values_list("pk", flat=True))
        DataDownload.objects.filter(pk__in=ids).delete()
    logger.info("Deleted %s old data downloads", len(ids))
    return len(ids)
