# tasks.py
from celery import shared_task
from celery.exceptions import Retry, SoftTimeLimitExceeded
from django.contrib.auth import get_user_model
from .activity_parser import sync_strava_activity
from .ingest import bulk
from .ingest.uploads import import_upload, note_waiting, requeue_lost
from .models import Activity, ActivitySource, StravaSyncSettings
from .reprocess import reprocess_from_upload
from .ride_edits import LOCK_ERRORS
from .sport_types import is_imported_type
from .sources import (
    ImportsRunning,
    delete_strava_import,
    find_strava_import,
    find_strava_imports,
    ignore_again_unless_imported,
    ignored_external_ids,
    is_ignored,
    lock_user_imports,
    unconfirmed_users,
)
import functools
import logging
import random
import requests
import time
from datetime import timedelta, datetime
from django.db import DatabaseError, OperationalError, transaction
from django.db.models import F
from django.core.cache import cache
from django.utils import timezone
from allauth.socialaccount.models import SocialAccount, SocialToken
from stravalib.exc import AccessUnauthorized, Fault, ObjectNotFound

from core.account_deletion import _named_resource
from core.cache_lock import add_if_free
from core.logging_filters import describe_database_error, without_database_message
from core.models import UserProfile
from . import (
    corrected_days,
    history_import,
    polar_history,
    polar_sync,
    private_days,
    reprocess_campaign,
    ride_edits,
    strava_quota,
    sync_status,
)
from .strava_interface import load_activities, load_activity, load_activity_streams
from .utils.data_processing import load_analysis_libraries

User = get_user_model()
logger = logging.getLogger(__name__)


def iter_strava_users():
    """
    Return all users who have an active Strava SocialAccount, without unconfirmed sign-ups.
    Provider name is 'strava' (per django-allauth setup).
    """
    strava_accounts = SocialAccount.objects.filter(provider="strava")
    user_ids = strava_accounts.values_list("user_id", flat=True)
    return User.objects.filter(id__in=user_ids).exclude(id__in=unconfirmed_users())


UPLOAD_SOFT_TIME_LIMIT = 180  # seconds
UPLOAD_TIME_LIMIT = 240  # the gap leaves time to roll back and mark the upload failed
# A file day whose user's import lock is taken is queued again, however often: the lock ends with its transaction
IMPORTS_RUNNING_WAIT_SECONDS = (20, 40)
HISTORY_SOFT_TIME_LIMIT = 600  # one history step: a listing or an import, however slow Strava is
HISTORY_TIME_LIMIT = 660

# Beat fires scheduled_strava_sync every settings.STRAVA_SYNC_TICK_SECONDS; the interval itself comes from
# StravaSyncSettings and is rounded up to whole ticks. A sweep then counts as due half a tick early, so e.g. a
# 15-minute interval runs every 15 minutes rather than slipping to 20 because the previous run finished a few
# seconds after its tick, while a 7-minute interval runs every 10 minutes, never more often than configured.
SCHEDULED_SYNC_LOCK_KEY = "zz-strava-scheduled-sync-lock"
# Spread per-user syncs so a sweep doesn't burst Strava's 15-minute API rate limit
SCHEDULED_SYNC_USER_STAGGER_SECONDS = 10
# Re-scan this far back past the last sync so activities whose import failed are picked up again
SYNC_RECONCILE_OVERLAP = timedelta(days=3)


# A task that finds Strava usage high (or gets a 429) re-queues itself for the next window instead of calling Strava.
# Deferrals have their own budget (the _deferrals kwarg), so the covered tasks set max_retries=None on the decorator:
# Celery falls back to the task's own max_retries when retry() is given None, so it can't be passed there.
MAX_STRAVA_DEFERRALS = 120  # more than a day of daily-limit deferrals


def _strava_has_no_answer(exc):
    """True if Strava is down or unreachable, or no longer has what was asked for."""
    if isinstance(exc, (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError)):
        return True
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return isinstance(exc, ObjectNotFound) or (isinstance(exc, Fault) and (status or 0) >= 500)


def _names_application(response):
    """Whether any error of a response names the app. ``_named_resource`` gives the token precedence."""
    try:
        errors = response.json()["errors"]
        if isinstance(errors, dict):
            errors = [errors]
        return any(isinstance(error, dict) and error.get("resource") == "Application" for error in errors)
    except Exception:
        return False


def _listing_is_refused(exc, user_id):
    """Whether a listing failed for nothing the owner can fix: this user's link is dead, or Strava is away.

    A refused app secret is the owner's to fix, so it is not.
    """
    if isinstance(exc, ValueError):  # no link, or bad data from Strava
        return not SocialToken.objects.filter(account__user_id=user_id).exists()
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status in (400, 401) and _names_application(response):
        return False
    if status == 401:
        return True
    if status == 400:
        return _named_resource(response) == "RefreshToken"
    return not isinstance(exc, ObjectNotFound) and _strava_has_no_answer(exc)


def _run_with_usage_backstop(task, deferrals, retry_kwargs, body, label, on_defer=None):
    """Run ``body()`` unless Strava usage is high; in that case (or on a 429) defer the task via ``task.retry``.

    ``on_defer(wait)`` is called when the task is re-queued.

    Usage seen during the run is flushed in ``finally``, i.e. after any rolled-back import transaction.
    """
    can_defer = not task.request.called_directly

    def defer(wait):
        if deferrals >= MAX_STRAVA_DEFERRALS:
            logger.warning(f"{label}: dropped after {deferrals} deferrals; the next scheduled sync reconciles")
            return
        logger.info(f"{label}: Strava API usage high, deferring {wait}s (deferral {deferrals + 1})")
        if on_defer:
            on_defer(wait)
        task.retry(args=(), kwargs={**retry_kwargs, "_deferrals": deferrals + 1}, countdown=wait)

    try:
        wait = strava_quota.worker_defer_seconds() if can_defer else None
        if wait is not None:
            return defer(wait)
        try:
            return body()
        except Exception as exc:
            if can_defer and strava_quota.is_rate_limited(exc):
                logger.warning(f"{label}: Strava answered 429")
                strava_quota.mark_exhausted()
                return defer(strava_quota.worker_defer_seconds() or 900)
            raise
    finally:
        strava_quota.flush_pending()


def _user_is_gone(user_id, label):
    """Whether the account was deleted since the task was queued; such a task does and queues nothing."""
    if User.objects.filter(id=user_id).exists():
        return False
    logger.info(f"{label}: user {user_id} no longer exists.")
    return True


def _scheduled_sync_due(settings_row, now):
    import math

    from django.conf import settings as django_settings

    if not settings_row.last_run_at:
        return True
    tick = django_settings.STRAVA_SYNC_TICK_SECONDS
    interval = math.ceil(settings_row.schedule_every_minutes * 60 / tick) * tick
    return (now - settings_row.last_run_at).total_seconds() >= interval - tick / 2


def run_scheduled_strava_sync(manual=False):
    """Queue a per-user Strava sync for every connected user.

    Records dispatch status only (were the per-user tasks queued?); failures inside those tasks,
    such as token or Strava API errors, are logged by the tasks themselves.
    """
    from django.core.cache import cache

    # Take the lock before reading settings: otherwise two invocations could both see the sweep as due
    # and, if the first released the lock before the second acquired it, queue every user twice
    if not add_if_free(SCHEDULED_SYNC_LOCK_KEY, True, timeout=300):
        return "Scheduled sync already running."
    try:
        now = timezone.now()
        settings_row = StravaSyncSettings.objects.first()
        if not manual:
            if not settings_row or not settings_row.enable_scheduled_sync:
                return "Scheduled sync disabled."
            if not _scheduled_sync_due(settings_row, now):
                return "Scheduled sync not due."
            if strava_quota.worker_defer_seconds() is not None:
                return "Strava API usage high; sweep skipped."

        if settings_row:
            settings_row.last_run_at = now
            settings_row.save(update_fields=["last_run_at"])
        try:
            queued = 0
            for user in iter_strava_users():
                sync_user_activities_task.apply_async(
                    args=(user.id,),
                    kwargs={"scheduled": True},
                    countdown=queued * SCHEDULED_SYNC_USER_STAGGER_SECONDS,
                )
                queued += 1
        except Exception as exc:
            logger.error(f"Scheduled Strava sync failed: {exc}", exc_info=True)
            if settings_row:
                StravaSyncSettings.objects.filter(pk=settings_row.pk).update(
                    consecutive_failures=F("consecutive_failures") + 1, last_error=f"{now:%Y-%m-%d %H:%M} {exc}"
                )
            raise
        if settings_row:
            StravaSyncSettings.objects.filter(pk=settings_row.pk).update(
                last_success_at=timezone.now(), last_users_queued=queued, consecutive_failures=0, last_error=""
            )
        logger.info(f"Scheduled Strava sync queued {queued} users")
        return f"Triggered per-user sync for {queued} users."
    finally:
        cache.delete(SCHEDULED_SYNC_LOCK_KEY)


@shared_task(bind=True, max_retries=None, rate_limit="10/m")
def sync_strava_activity_task(
    self,
    user_id,
    activity_id,
    update=False,
    track=False,
    force=False,
    _deferrals=0,
    quiet=False,
    restored=None,
    span=None,
):
    """Import one activity. ``track`` counts it in the user's sync state (only for imports queued by a listing): the
    number of that listing, or ``True`` from a message without one (see ``sync_status``).

    ``force`` lets an update replace manual corrections; only the user's own reprocess sets it.
    ``quiet`` (history imports) sends no summary email and writes nothing to Strava.
    ``restored`` (a deleted day brought back) is when it had been deleted: no summary email, and if the task ends
    without the day, it is deleted again as of then, with its start and end (``span``, if known). Not if Strava no longer has it: its file must stay importable.
    """
    load_analysis_libraries()
    gone = False

    def skipped(user):
        if is_ignored(user, ActivitySource.Provider.STRAVA, activity_id):
            logger.info(f"Skipping the import of a deleted activity for user {user_id}.")
            return True
        if not update and find_strava_import(user, activity_id) is not None:
            logger.info(f"Strava activity {activity_id} already exists in the database.")
            return True
        return False

    def held_by_another(user):
        """Whether another user's activity holds the id: it is never imported, so Strava is not asked for it."""
        if not Activity.objects.filter(strava_id=activity_id).exclude(user=user).exists():
            return False
        logger.warning(f"Strava activity {activity_id} belongs to another user: not imported.")
        return True

    def left_unchanged(user):
        """Whether the parser would return without changing anything, and so needs no Strava data."""
        # strava_id is unique across users; ids held by another user are skipped before this
        modified = Activity.objects.filter(strava_id=activity_id).values_list("manually_modified", flat=True).first()
        if modified is not None and (not update or (modified and not force)):
            return True
        attached = ActivitySource.objects.filter(
            user=user, provider=ActivitySource.Provider.STRAVA, external_id=str(activity_id)
        ).exclude(activity__strava_id=activity_id)
        return attached.exists()

    def kept_out(user, detail):
        """Whether a day is private on Strava, not here yet, and the user has private days off."""
        if (
            not private_days.is_private(detail)
            or private_days.wanted(user.id)
            or find_strava_import(user, activity_id) is not None
        ):
            return False
        logger.info(f"A private Strava activity of user {user_id} was not imported: switched off.")
        return True

    def import_activity(user):
        """Returns False if the activity can't be imported for this user."""
        was_imported = update and find_strava_import(user, activity_id) is not None
        if skipped(user):  # only saves the Strava calls
            return
        if held_by_another(user):
            return False
        if left_unchanged(user):  # only saves the Strava calls
            return
        # Strava is called before the lock, so the user's other imports and deletes don't wait for it
        detail = load_activity(user, activity_id)
        streams = None
        if detail:  # without one the parser raises
            if not is_imported_type(detail.type):
                logger.warning(f"Strava activity {activity_id} is not a ski or snowboard activity.")
                return
            if kept_out(user, detail):  # only saves the tracks
                return
            streams = load_activity_streams(user, activity_id)
        # One lock for the check and the import, so a delete in between cannot be undone
        with transaction.atomic():
            lock_user_imports(user.id)
            if skipped(user):
                return
            if held_by_another(user):
                return False
            if was_imported and find_strava_import(user, activity_id) is None:
                logger.info(f"Strava activity {activity_id} was removed during the update of user {user_id}.")
                return
            if kept_out(user, detail):
                return
            arrives = find_strava_import(user, activity_id) is None
            silent = quiet or (arrives and private_days.arrives_quietly(detail))
            silence = {"write_back": False, "notify": False} if silent else {}
            if restored:
                silence["notify"] = False
            sync_strava_activity(user, activity_id, update=update, force=force, prefetched=(detail, streams), **silence)

    def body():
        nonlocal gone
        try:
            imported = import_activity(User.objects.get(id=user_id))
        except Exception as e:
            gone = isinstance(e, ObjectNotFound)
            # A queued import ends here while Strava is away or the day is gone: the next sync finds it again. A
            # direct caller needs the exception to tell the cases apart
            if not self.request.called_directly and _strava_has_no_answer(e):
                status = getattr(getattr(e, "response", None), "status_code", None)
                logger.warning(
                    f"Strava import of activity {activity_id} of user {user_id} given up: "
                    f"{type(e).__name__}, status {status}"
                )
                if track:
                    sync_status.advance(user_id, failed=1, run=track)
                return
            if not strava_quota.is_rate_limited(e):
                # Warnings: a queued task that fails is the ERROR of the task runner
                if isinstance(e, DatabaseError):
                    logger.warning(f"Failed to sync Strava activity in task: {describe_database_error(e)}")
                else:
                    logger.warning(f"Failed to sync Strava activity in task: {e}", exc_info=True, stack_info=True)
                if track:
                    sync_status.advance(user_id, failed=1, run=track)
            if isinstance(e, DatabaseError):
                raise without_database_message(e) from None
            raise
        if track:
            # A refused import counts as failed, so the sync still reaches its total
            if imported is False:
                sync_status.advance(user_id, failed=1, run=track)
            else:
                sync_status.advance(user_id, ok=1, run=track)

    kwargs = {"user_id": user_id, "activity_id": activity_id, "update": update}
    if force:
        kwargs["force"] = True
    if quiet:
        kwargs["quiet"] = True
    if restored:
        kwargs["restored"] = restored
    if span:
        kwargs["span"] = span
    on_defer = None
    if track:
        kwargs["track"] = track
        on_defer = functools.partial(sync_status.waiting, user_id, run=track)
    label = f"Strava import of activity {activity_id}"
    if _user_is_gone(user_id, label):
        return
    deferred = False
    try:
        return _run_with_usage_backstop(self, _deferrals, kwargs, body, label, on_defer)
    except Retry:
        deferred = True
        raise
    finally:
        if restored and not deferred and not gone:
            try:
                ignore_again_unless_imported(user_id, activity_id, restored, span)
            except Exception as e:  # the task's own error wins
                logger.error(f"Failed to put back a restored day of user {user_id}: {type(e).__name__}")


@shared_task(ignore_result=True)
def queue_strava_check_task(user_id, activity_id, deleted):
    """Queue the delete or type check of an id that had no activity when its event arrived, if it has one now.

    Deliberately without a rate limit: waiting for one would hold up the worker's other tasks.
    """
    if find_strava_import(user_id, activity_id) is None:
        return
    check = delete_strava_activity_task if deleted else remove_non_ski_activity_task
    check.delay(user_id, activity_id)


@shared_task(bind=True, max_retries=None, rate_limit="10/m")
def delete_strava_activity_task(self, user_id, activity_id, _deferrals=0):
    """Delete a user's activity after confirming with Strava that it no longer exists."""
    from stravalib.exc import ObjectNotFound

    if find_strava_import(user_id, activity_id) is None:
        logger.info(f"No activity to check for Strava id {activity_id} of user {user_id}.")
        return

    def body():
        user = User.objects.get(id=user_id)
        try:
            load_activity(user, activity_id)
        except ObjectNotFound:
            deleted = delete_strava_import(user, activity_id)
            logger.info(f"Deleted activity {activity_id} of user {user_id} as per Strava webhook ({deleted} rows).")
            return
        logger.warning(f"Ignoring delete webhook for activity {activity_id}: it still exists on Strava.")

    kwargs = {"user_id": user_id, "activity_id": activity_id}
    return _run_with_usage_backstop(self, _deferrals, kwargs, body, f"Strava delete check of activity {activity_id}")


@shared_task(bind=True, max_retries=None, rate_limit="10/m")
def remove_non_ski_activity_task(self, user_id, activity_id, _deferrals=0):
    """Delete a user's activity after confirming with Strava that it is gone or no longer ski or snowboard."""
    from stravalib.exc import ObjectNotFound

    if find_strava_import(user_id, activity_id) is None:
        logger.info(f"No activity to check for Strava id {activity_id} of user {user_id}.")
        return

    def body():
        user = User.objects.get(id=user_id)
        try:
            activity = load_activity(user, activity_id)
        except ObjectNotFound:
            activity = None
        if activity is None or not is_imported_type(activity.type):
            deleted = delete_strava_import(user, activity_id)
            logger.info(
                f"Deleted activity {activity_id} of user {user_id}: no longer ski or snowboard on Strava ({deleted} rows)."
            )
            return
        logger.info(f"Keeping activity {activity_id} of user {user_id}: still ski or snowboard on Strava.")

    kwargs = {"user_id": user_id, "activity_id": activity_id}
    return _run_with_usage_backstop(self, _deferrals, kwargs, body, f"Strava type check of activity {activity_id}")


DEAUTH_MAX_RETRIES = 5
DEAUTH_RETRY_SECONDS = 300


@shared_task(bind=True, max_retries=None, rate_limit="10/m")
def handle_strava_deauthorization_task(self, user_id, owner_id, _deferrals=0, _errors=0):
    """Drop the Strava link and tokens of a user once Strava confirms the authorization is revoked.

    Activities, trips and the profile stay. Only the account ``owner_id`` and the token row that was checked are
    removed, so a reconnect that happened while the task was waiting survives.
    """
    from stravalib.exc import AccessUnauthorized, Fault

    from .strava_interface import _client, get_access_token

    def revoked(account, token_pk, checked_token):
        with transaction.atomic():
            deleted, _ = SocialToken.objects.filter(pk=token_pk, account=account, token=checked_token).delete()
            if deleted:
                UserProfile.objects.filter(user_id=user_id).update(strava_read_private=False)
                SocialAccount.objects.filter(pk=account.pk, uid=str(owner_id)).delete()
        if deleted:
            logger.info(f"Removed the Strava link of user {user_id}: authorization revoked.")
        else:
            logger.info(f"Keeping the Strava link of user {user_id}: the token changed meanwhile.")

    def body():
        account = (
            SocialAccount.objects.select_related("user")
            .filter(provider="strava", uid=str(owner_id), user_id=user_id)
            .first()
        )
        token = SocialToken.objects.filter(account=account).first() if account else None
        if token is None:
            logger.info(f"Strava deauthorization for user {user_id}: no link to remove.")
            return
        token_pk, original_token = token.pk, token.token
        try:
            try:
                access_token = get_access_token(account.user)
            except Fault as exc:
                # Only a rejected refresh token (400/401) means the grant is gone; 5xx, 403 etc. are retried, and so is
                # an answer that names the app: that is our set-up
                response = getattr(exc, "response", None)
                if getattr(response, "status_code", None) not in (400, 401) or _names_application(response):
                    raise
                return revoked(account, token_pk, original_token)
            try:
                _client(access_token).get_athlete()
            except AccessUnauthorized:
                return revoked(account, token_pk, access_token)
            logger.info(f"Strava deauthorization for user {user_id}: token still works; nothing removed.")
        except Exception as exc:
            if strava_quota.is_rate_limited(exc):
                raise
            if _errors >= DEAUTH_MAX_RETRIES:
                logger.error(f"Strava deauthorization check for user {user_id} failed; giving up: {type(exc).__name__}")
                return
            logger.warning(f"Strava deauthorization check for user {user_id} failed; retrying: {type(exc).__name__}")
            self.retry(
                args=(),
                kwargs={"user_id": user_id, "owner_id": owner_id, "_deferrals": _deferrals, "_errors": _errors + 1},
                countdown=DEAUTH_RETRY_SECONDS,
            )

    kwargs = {"user_id": user_id, "owner_id": owner_id, "_errors": _errors}
    return _run_with_usage_backstop(self, _deferrals, kwargs, body, f"Strava deauthorization check for user {user_id}")


@shared_task
def sync_user_activities_task(user_id, all=False, update=False, scheduled=False):
    extra = {"scheduled": True} if scheduled else {}
    parse_strava_activities_task.delay(user_id, all=all, update=update, **extra)


@shared_task(bind=True, max_retries=None)
def parse_strava_activities_task(self, user_id, all=False, update=False, scheduled=False, _deferrals=0):
    flags = {"scheduled": True} if scheduled else {}
    kwargs = {"user_id": user_id, "all": all, "update": update, **flags}
    numbers = []  # the listing's number, once it has one

    def body():
        try:
            _list_and_queue_strava_activities(user_id, all, update, scheduled, numbers.append)
        except Exception as exc:
            # A queued listing ends here, as the next sweep lists again. Celery would log the error as ERROR
            if self.request.called_directly or not _listing_is_refused(exc, user_id):
                raise
            status = getattr(getattr(exc, "response", None), "status_code", None)
            logger.warning(f"Strava listing for user {user_id} given up: {type(exc).__name__}, status {status}")

    def waiting(seconds):
        sync_status.waiting(user_id, seconds, run=numbers[-1] if numbers else None)

    # A deferred sweep must not leave "waiting" behind: its retry would take that for a running sync
    on_defer = None if scheduled else waiting
    label = f"Strava listing for user {user_id}"
    if _user_is_gone(user_id, label):
        return
    return _run_with_usage_backstop(self, _deferrals, kwargs, body, label, on_defer)


def normal_sync_after(profile):
    """How far back a sync that is not a full one lists."""
    if profile and profile.last_strava_sync:
        return profile.last_strava_sync - SYNC_RECONCILE_OVERLAP
    return datetime.now() - timedelta(days=90)


def _list_and_queue_strava_activities(user_id, all, update, scheduled=False, on_number=None):
    from django.conf import settings as django_settings

    user = User.objects.get(id=user_id)
    profile = UserProfile.objects.get(user=user)
    # With an allowance the older days are left to the history import, which starts where this listing does
    history = all and not update and history_import.enabled()
    if all and not history:
        if profile.is_premium_active():
            after = None
        else:
            max_days = getattr(django_settings, "FREE_TIER_MAX_SYNC_DAYS", 365)
            after = datetime.now() - timedelta(days=max_days)
    else:
        after = normal_sync_after(profile)

    # A scheduled sweep imports silently while another sync is showing its progress
    report = not (scheduled and sync_status.get(user.id)["state"] in sync_status.ACTIVE_STATES)
    run = None
    if report:
        run = int(time.time() * 1000)
        if on_number:
            on_number(run)
        sync_status.start(user.id, sync_status.LISTING, run=run)
    # The listing is lazy: if Strava answers 429 part-way, the retry starts again at page 1. That is accepted, as
    # the scan is bounded by `after`.
    try:
        activities = load_activities(user, after=after)
    except ValueError:  # no linked account or token
        if report:
            sync_status.fail(user.id, sync_status.NOT_CONNECTED, run=run)
        raise
    except Exception as exc:
        if report:
            _fail_sync(user.id, exc, run)
        raise
    try:
        activities = list(activities)
    except Exception as exc:  # a ValueError here is bad data from Strava, not a missing account
        if report:
            _fail_sync(user.id, exc, run)
        raise

    listed = [activity for activity in activities if is_imported_type(activity.type)]
    listed_ids = [activity.id for activity in listed]
    skipped = {"not_ski": len(activities) - len(listed_ids), "deleted": 0, "already_imported": 0}
    ignored = ignored_external_ids(user, ActivitySource.Provider.STRAVA)
    imported = find_strava_imports(user, listed_ids)
    # Left out without a word, unless they are here
    private = set() if private_days.wanted(user.id) else {a.id for a in listed if private_days.is_private(a)}

    activity_ids = []
    for activity_id in listed_ids:
        external_id = str(activity_id)
        if external_id in ignored:
            skipped["deleted"] += 1
            continue
        if external_id in imported:
            if not update:
                skipped["already_imported"] += 1
                continue  # already imported (e.g. inside the reconcile overlap window)
            if imported[external_id]:  # manually modified
                logger.info(f"Skipping update of manually modified activity {activity_id} for user {user.id}")
                skipped["already_imported"] += 1
                continue
        elif activity_id in private:
            continue
        activity_ids.append(activity_id)

    if sync_status.superseded(user.id, run):
        logger.info(f"Strava listing for user {user.id} dropped: a newer full import has started.")
        return

    # Before the drain is queued, so that no import can finish ahead of the total
    if report:
        sync_status.listed(user.id, len(activity_ids), skipped, run=run)
    if activity_ids:
        extra = {"track": run if report else False}
        try:
            drain_strava_sync_task.delay(user.id, activity_ids, update, **extra)
        except Exception as exc:
            if report:
                _fail_sync(user.id, exc, run)
            raise

    if report and all:
        sync_status.listed_in_full(user.id, run)

    UserProfile.objects.filter(user=user).update(last_strava_sync=timezone.now())

    if history:
        try:
            history_import.reset(user.id, after)
            history_import.kick()
        except Exception as exc:
            logger.error(f"History import: could not start for user {user.id}: {type(exc).__name__}")


def _fail_sync(user_id, exc, run):
    """Record why a sync stopped. A 429 is not a failure: the task is deferred."""
    if strava_quota.is_rate_limited(exc):
        return
    status_code = getattr(getattr(exc, "response", None), "status_code", None)
    rejected = isinstance(exc, AccessUnauthorized) or (isinstance(exc, Fault) and status_code in (400, 401))
    sync_status.fail(user_id, sync_status.RECONNECT if rejected else sync_status.STRAVA_ERROR, run=run)


@shared_task(bind=True, max_retries=None)
def drain_strava_sync_task(self, user_id, activity_ids, update=False, track=True, _deferrals=0, quiet=False):
    """Queue the imports of one sync a minute apart, so a long history can't burst Strava's rate limit.

    ``quiet`` (removed days that come back) sends no summary email and writes nothing to Strava.
    """
    from django.conf import settings as django_settings

    silent = {"quiet": True} if quiet else {}
    flags = {**({} if track is True else {"track": track}), **silent}

    def body():
        if sync_status.superseded(user_id, track):
            logger.info(f"Strava import queue for user {user_id} stopped: a newer full import has started.")
            return
        ids = list(activity_ids)
        # Chains of consecutive syncs can overlap (the reconcile window re-lists ids not reached yet), and the user
        # may have deleted an activity since it was listed
        while ids and (
            is_ignored(user_id, ActivitySource.Provider.STRAVA, ids[0])
            or (not update and find_strava_import(user_id, ids[0]) is not None)
        ):
            ids.pop(0)
        popped = len(activity_ids) - len(ids)
        if popped and track:
            sync_status.advance(user_id, ok=popped, run=track)
        if not ids:
            return
        try:
            sync_strava_activity_task.delay(user_id, ids[0], update, track=track, **silent)
        except Exception as e:
            logger.warning(f"Could not queue Strava import of activity {ids[0]} for user {user_id}: {e}")
            if track:
                sync_status.advance(user_id, failed=1, run=track)
        if ids[1:]:
            drain_strava_sync_task.apply_async(
                args=(user_id, ids[1:], update),
                **({"kwargs": flags} if flags else {}),
                countdown=django_settings.STRAVA_FANOUT_STAGGER_SECONDS,
            )

    kwargs = {"user_id": user_id, "activity_ids": list(activity_ids), "update": update, **flags}
    on_defer = functools.partial(sync_status.waiting, user_id, run=track) if track else None
    label = f"Strava import queue for user {user_id}"
    if _user_is_gone(user_id, label):
        return
    return _run_with_usage_backstop(self, _deferrals, kwargs, body, label, on_defer)


REMOVAL_WAIT_SECONDS = 60
REMOVAL_MAX_TRIES = 30  # after the first one


@shared_task(bind=True, ignore_result=True, max_retries=None)
def remove_source_task(self, user_id, provider):
    """Delete the user's days of ``provider`` (``activities.source_removal``), once no import is at work."""
    load_analysis_libraries()  # kept files are read in again
    from . import source_removal

    try:
        # Gone: the user has since disconnected again and kept the days
        if not cache.get(source_removal.REMOVING_KEY % (user_id, provider)):
            return
        source_removal.remove(user_id, provider)
    except Exception as exc:
        locked = isinstance(exc, OperationalError) and getattr(exc.__cause__, "sqlstate", None) in LOCK_ERRORS
        if locked and self.request.retries < REMOVAL_MAX_TRIES:
            raise self.retry(countdown=REMOVAL_WAIT_SECONDS)
        # The type only: messages can quote user data
        logger.error("Days of %s of user %s not removed: %s", provider, user_id, type(exc).__name__)
    source_removal.done_removing(user_id, provider)


@shared_task(ignore_result=True)  # runs every few minutes; nothing reads its result
def scheduled_strava_sync(manual=False):
    """
    Sweep all Strava-connected users for new activities.
    Honours the enable_scheduled_sync toggle.
    """
    try:
        reprocess_campaign.kick()
    except Exception as exc:
        logger.error(f"Reprocess campaign: could not start: {type(exc).__name__}")
    try:
        from . import area_backfill

        area_backfill.kick()
    except Exception as exc:
        logger.error(f"Area badge backfill: could not start: {type(exc).__name__}")
    try:
        area_backfill.kick(area_backfill.PLACES)
    except Exception as exc:
        logger.error(f"Region badge backfill: could not start: {type(exc).__name__}")
    try:
        bulk.kick()
    except Exception as exc:
        logger.error(f"Bulk import: could not start: {type(exc).__name__}")
    try:
        history_import.kick()
    except Exception as exc:
        logger.error(f"History import: could not start: {type(exc).__name__}")
    try:
        requeue_lost()
    except Exception as exc:
        logger.error(f"Uploads: could not be queued again: {type(exc).__name__}")
    try:
        polar_sync.queue_due()
    except Exception as exc:
        logger.error(f"Polar: looks could not be queued: {type(exc).__name__}")
    try:
        polar_history.kick()
    except Exception as exc:
        logger.error(f"Polar history: could not start: {type(exc).__name__}")
    return run_scheduled_strava_sync(manual)


@shared_task
def reassign_badges_task(user_id):
    from .badges import reassign_all_badges

    user = User.objects.filter(id=user_id).first() if user_id else None
    if user_id and user is None:
        # Deleted since the task was queued; None would reassign everyone
        return
    result = reassign_all_badges(user)
    logger.info(f"Reassigned badges for {f'user {user.id}' if user else 'all users'}. Result: {result}")


@shared_task(ignore_result=True)
def refresh_badges_task(user_id, changes):
    from .badges import refresh_badges

    refresh_badges(user_id, changes)


@shared_task(ignore_result=True)
def area_backfill_step_task():
    from . import area_backfill

    area_backfill.step()


@shared_task(ignore_result=True)
def place_backfill_step_task():
    from . import area_backfill

    area_backfill.step(area_backfill.PLACES)


@shared_task
def recalculate_completeness_task(user_id=None, skiarea_id=None):
    from .utils.completeness import calculate_ski_area_completeness
    from .utils.seasons import get_seasons
    from osm.models import SkiArea

    user = User.objects.get(id=user_id) if user_id else None
    skiareas = (
        Activity.objects.filter(user=user, ski_area__isnull=False).values_list("ski_area", flat=True).distinct()
        if not skiarea_id
        else [skiarea_id]
    )
    who = f"user {user.id}" if user else "all users"
    for area_id in skiareas:
        try:
            skiarea = SkiArea.objects.get(id=area_id)
            logger.info(f"Recalculating completeness for ski area {skiarea} and {who}")
            result = calculate_ski_area_completeness(user, skiarea, force_calc=True)
            for season in get_seasons(user=user):
                result = calculate_ski_area_completeness(user, skiarea, season=season, force_calc=True)
            logger.info(f"Recalculated completeness for {who}. Result: {result}")
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            logger.error(f"Completeness of ski area {area_id} and {who} not recalculated: {type(exc).__name__}")


RECOMPUTE_SEGMENTS_CHUNK = 50
RECOMPUTE_SEGMENTS_REQUEUE_SECONDS = 30
RECOMPUTE_SEGMENTS_MAX_FAILURES = 5


@shared_task
def recompute_activity_segments_task(activity_ids, _failures=0):
    """
    Rebuild piste segment links from stored geometry for a chunk of activities (no Strava call; laps and rides
    are untouched). Remaining ids are re-queued, also when something in this chunk failed; after
    RECOMPUTE_SEGMENTS_MAX_FAILURES consecutive failed runs the remaining ids are dropped and logged.
    """
    from .activity_parser import calc_ridden_segments

    chunk = list(activity_ids[:RECOMPUTE_SEGMENTS_CHUNK])
    rest = list(activity_ids[RECOMPUTE_SEGMENTS_CHUNK:])
    done = missing = failed = 0
    processed = 0
    try:
        activities = Activity.objects.in_bulk(chunk)
        for activity_id in chunk:
            activity = activities.get(activity_id)
            if activity is None:
                missing += 1
                processed += 1
                continue
            try:
                calc_ridden_segments(activity)
                done += 1
            except Exception:
                failed += 1
                logger.exception(f"Segment recompute failed for activity {activity_id}")
            processed += 1
    finally:
        # also re-queue the unprocessed part of this chunk if something escaped the loop
        remaining = chunk[processed:] + rest
        if remaining:
            if processed < len(chunk):
                failures = _failures + 1
                if failures > RECOMPUTE_SEGMENTS_MAX_FAILURES:
                    logger.error(
                        f"Segment recompute gave up after {_failures} failed runs; dropped {len(remaining)} ids"
                    )
                else:
                    recompute_activity_segments_task.apply_async(
                        args=(remaining,),
                        kwargs={"_failures": failures},
                        countdown=RECOMPUTE_SEGMENTS_REQUEUE_SECONDS * 2 ** (failures - 1),
                    )
            else:
                recompute_activity_segments_task.apply_async(
                    args=(remaining,), countdown=RECOMPUTE_SEGMENTS_REQUEUE_SECONDS
                )
    logger.info(f"Recomputed segments: done={done} missing={missing} failed={failed} remaining={len(remaining)}")


# Waits after a 5xx, a timeout or a lost connection; together a little over an hour
DESCRIPTION_RETRY_SECONDS = (300, 900, 2700)


@shared_task(bind=True, max_retries=None)
def update_strava_description_task(self, activity_id, _deferrals=0, _errors=0):
    """Update the Strava description of one activity (queued with a stagger by the admin action).

    A 429 defers the task and an outage of Strava retries it; every run reads the activity and Strava's text again.
    """
    label = f"Strava description update of activity {activity_id}"
    kwargs = {"activity_id": activity_id}
    if _errors:
        kwargs["_errors"] = _errors

    def body():
        try:
            _update_strava_description(activity_id)
        # Only errors of the calls to Strava: not those of the broker, which retry() raises as Reject
        # ChunkedEncodingError: the connection was lost in the middle of an answer
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError, Fault) as exc:
            if strava_quota.is_rate_limited(exc):
                raise
            status = getattr(getattr(exc, "response", None), "status_code", None)
            # Strava's message is left out: it can quote the request
            what = f"{label}: {type(exc).__name__}, status {status}"
            if isinstance(exc, Fault):
                if status is not None and 400 <= status < 500:
                    logger.warning(f"{what}; giving up")
                    return
                if status is None or status < 500:
                    raise
            if _errors >= len(DESCRIPTION_RETRY_SECONDS):
                logger.warning(f"{what}; giving up after {_errors} retries")
                return
            wait = DESCRIPTION_RETRY_SECONDS[_errors]
            logger.info(f"{what}; retrying in {wait}s")
            self.retry(
                args=(),
                kwargs={"activity_id": activity_id, "_deferrals": _deferrals, "_errors": _errors + 1},
                countdown=wait,
            )

    return _run_with_usage_backstop(self, _deferrals, kwargs, body, label)


def _update_strava_description(activity_id):
    from .activity_parser import ActivityParser
    from .strava_interface import StravaWritePermissionError

    activity = Activity.objects.filter(id=activity_id).first()
    if activity is None:
        logger.info(f"Strava description update: activity {activity_id} not found")
        return
    if not SocialToken.objects.filter(account__user_id=activity.user_id, account__provider="strava").exists():
        logger.info(f"Strava description update of activity {activity_id}: no Strava link")
        return
    if not activity.strava_id:
        logger.info(f"Strava description update of activity {activity_id}: not a Strava activity")
        return
    try:
        updated = ActivityParser().update_strava_description(activity)
    except StravaWritePermissionError:
        logger.warning(f"Strava description update for activity {activity_id}: missing write permission")
        return
    if updated:
        logger.info(f"Strava description updated for activity {activity_id}")
    else:
        logger.info(f"Strava description update skipped for activity {activity_id}")


@shared_task(ignore_result=True)
def send_activity_summary_email_task(activity_id):
    """Send the summary email of a newly imported activity, if its user opted in (queued after the import commits)."""
    from .activity_parser import ActivityParser

    activity = Activity.objects.filter(id=activity_id).first()
    if activity is None:
        logger.info(f"Activity summary email: activity {activity_id} not found")
        return
    ActivityParser().send_activity_summary_email(activity)


@shared_task(bind=True, max_retries=None, soft_time_limit=UPLOAD_SOFT_TIME_LIMIT, time_limit=UPLOAD_TIME_LIMIT)
def import_uploaded_file_task(self, upload_id):
    load_analysis_libraries()
    try:
        import_upload(upload_id)
    except ImportsRunning:
        note_waiting(upload_id)
        raise self.retry(countdown=random.randint(*IMPORTS_RUNNING_WAIT_SECONDS))


@shared_task(ignore_result=True, soft_time_limit=UPLOAD_SOFT_TIME_LIMIT, time_limit=UPLOAD_TIME_LIMIT)
def import_bulk_file_task(token, after_user=0):
    load_analysis_libraries()
    bulk.step(token, after_user)


@shared_task(ignore_result=True, soft_time_limit=UPLOAD_SOFT_TIME_LIMIT, time_limit=UPLOAD_TIME_LIMIT)
def look_at_polar_task(user_id, minutes=0, tried=()):
    load_analysis_libraries()
    polar_sync.look(user_id, minutes, tried)


@shared_task(ignore_result=True, soft_time_limit=UPLOAD_SOFT_TIME_LIMIT, time_limit=UPLOAD_TIME_LIMIT)
def polar_history_step_task(token):
    load_analysis_libraries()
    polar_history.step(token)


@shared_task(
    bind=True,
    ignore_result=True,
    max_retries=None,
    soft_time_limit=UPLOAD_SOFT_TIME_LIMIT,
    time_limit=UPLOAD_TIME_LIMIT,
)
def reprocess_uploaded_activity_task(self, activity_id, force=False, *, notify_admin=True):
    load_analysis_libraries()
    try:
        reprocess_from_upload(activity_id, force, notify_admin=notify_admin)
    except ImportsRunning:
        raise self.retry(countdown=random.randint(*IMPORTS_RUNNING_WAIT_SECONDS))
    except SoftTimeLimitExceeded:
        logger.warning("Reprocess of activity %s took too long", activity_id)
    except Exception:
        # Caught outside the transaction, which has rolled back by now. No retry.
        logger.error("Reprocess of activity %s failed", activity_id)


@shared_task(
    bind=True,
    ignore_result=True,
    max_retries=5,
    default_retry_delay=60,
    soft_time_limit=UPLOAD_SOFT_TIME_LIMIT,
    time_limit=UPLOAD_TIME_LIMIT,
)
def reprocess_corrected_day_task(self, activity_id):
    """The campaign's turn for a manually corrected day. Waits while someone else writes the day."""
    before = reprocess_campaign.marker()
    if before is None:
        return
    try:
        corrected_days.reprocess(activity_id, before)
    except ride_edits.Busy:
        if self.request.retries >= self.max_retries:
            logger.warning("Reprocess of corrected activity %s: given up, the day was busy", activity_id)
            return
        raise self.retry()
    except SoftTimeLimitExceeded:
        logger.warning("Reprocess of corrected activity %s took too long", activity_id)
    except Exception as exc:
        logger.error("Reprocess of corrected activity %s failed: %s", activity_id, type(exc).__name__)


@shared_task(ignore_result=True, soft_time_limit=HISTORY_SOFT_TIME_LIMIT, time_limit=HISTORY_TIME_LIMIT)
def history_import_step_task(token):
    load_analysis_libraries()
    history_import.step(token)


@shared_task(ignore_result=True)
def reprocess_campaign_step_task():
    reprocess_campaign.step()


@shared_task(bind=True, ignore_result=True, max_retries=None, rate_limit="10/m")
def reprocess_strava_activity_task(self, activity_id, _deferrals=0):
    """Reprocess one activity from Strava for the campaign, unless that is no longer needed.

    Waits at a lower Strava usage than the other tasks. A failure is logged and not retried.
    """
    load_analysis_libraries()
    label = f"Reprocess of activity {activity_id}"
    if not self.request.called_directly and reprocess_campaign.usage_high():
        if _deferrals >= MAX_STRAVA_DEFERRALS:
            logger.warning(f"{label}: dropped after {_deferrals} deferrals")
            return
        self.retry(
            args=(),
            kwargs={"activity_id": activity_id, "_deferrals": _deferrals + 1},
            countdown=reprocess_campaign.USAGE_WAIT_SECONDS,
        )

    def body():
        try:
            _reprocess_from_strava(activity_id)
        except Exception as exc:
            if strava_quota.is_rate_limited(exc):
                raise
            logger.error(f"{label} failed")

    return _run_with_usage_backstop(self, _deferrals, {"activity_id": activity_id}, body, label)


def _needs_campaign_reprocess(activity):
    """Whether the campaign still has to redo ``activity`` (which may be None) from Strava."""
    before = reprocess_campaign.marker()
    return not (
        activity is None
        or not activity.strava_id
        or activity.manually_modified
        or before is None
        or (activity.processed_on and activity.processed_on >= before)
    )


def _reprocess_from_strava(activity_id):
    from .activity_parser import ActivityParser

    not_needed = f"Reprocess of activity {activity_id}: not needed any more"
    activity = Activity.objects.select_related("user").filter(pk=activity_id).first()
    if not _needs_campaign_reprocess(activity):
        logger.info(not_needed)
        return
    user, strava_id = activity.user, activity.strava_id
    # As in an import, Strava is called before the lock and outside its transaction
    detail = load_activity(user, strava_id)
    streams = None
    if detail and is_imported_type(detail.type):  # without a detail the parser raises
        streams = load_activity_streams(user, strava_id)
    with transaction.atomic():
        # The same order as an import: first the user's lock, then the row
        lock_user_imports(user.id)
        activity = Activity.objects.select_for_update().filter(pk=activity_id).first()
        if not _needs_campaign_reprocess(activity) or activity.strava_id != strava_id:
            logger.info(not_needed)
            return
        parser = ActivityParser()
        parser.sync_strava_activity(
            user, strava_id, update=True, force=False, write_back=False, prefetched=(detail, streams)
        )
        parser.log_performance_summary(notify_admin=False)
