import logging
import os
from allauth.socialaccount.models import SocialAccount
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db import transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from core.models import UserProfile
from core.ratelimit import hit, refund, wait_text

from .. import history_import, sync_status as sync_state
from ..batch import parse_strava_activity
from ..forms import BadgeReassignmentForm, GlobalSyncForm, PerUserSyncForm, StravaSyncForm
from ..models import Activity, ActivitySource, IgnoredSource
from ..reprocess import reprocess_provider
from ..sources import ImportsRunning, restore_ignored
from ..tasks import (
    scheduled_strava_sync,
    sync_strava_activity_task,
    sync_user_activities_task as sync_user_new_activities_task,
    reassign_badges_task,
    reprocess_uploaded_activity_task,
)

logger = logging.getLogger(__name__)

MSG_IMPORT_RUNNING = "An import is running. Try again shortly."

# Where "Sync now" may send the user back to: a fixed map, never a URL from the request
SYNC_RETURN_TO = {"home": "home", "activities": "activity_list", "strava": "strava-connection"}


@staff_member_required
def sync_strava_admin(request):
    """Admin interface for syncing Strava activities."""
    activity_form = StravaSyncForm()
    peruser_form = PerUserSyncForm()
    global_form = GlobalSyncForm()
    badge_form = BadgeReassignmentForm()

    if request.method == "POST":
        # Single-activity manual sync
        if "action_single_activity" in request.POST:
            activity_form = StravaSyncForm(request.POST)
            if activity_form.is_valid():
                user = activity_form.cleaned_data["user"]
                if not SocialAccount.objects.filter(user=user, provider="strava").exists():
                    messages.error(request, f"User {user} does not have a Strava account.")
                    return redirect("sync_strava_admin")

                strava_activity_id = activity_form.cleaned_data["strava_activity_id"]
                update = activity_form.cleaned_data["update"]
                try:
                    sync_strava_activity_task.delay(user.id, strava_activity_id, update)
                    messages.success(request, f"Started sync for Strava activity {strava_activity_id} (user: {user}).")
                except Exception as e:
                    messages.error(request, f"Error syncing Strava activity: {e}")
                return redirect("sync_strava_admin")

        # Per-user sweep of new activities (background)
        elif "action_per_user" in request.POST:
            peruser_form = PerUserSyncForm(request.POST)
            if peruser_form.is_valid():
                user = peruser_form.cleaned_data["user"]
                if not SocialAccount.objects.filter(user=user, provider="strava").exists():
                    messages.error(request, f"User {user} does not have a Strava account.")
                    return redirect("sync_strava_admin")

                all_flag = peruser_form.cleaned_data["all"]
                update_flag = peruser_form.cleaned_data["update"]

                sync_user_new_activities_task.delay(user.id, all=all_flag, update=update_flag)
                msg = f"Started sync for {'ALL' if all_flag else 'NEW'} activities (user: {user})"
                if update_flag:
                    msg += ", UPDATING existing activities."
                messages.success(request, msg)
                return redirect("sync_strava_admin")

        # Global sweep for all Strava users (background)
        elif "action_global" in request.POST:
            global_form = GlobalSyncForm(request.POST)
            if global_form.is_valid():
                scheduled_strava_sync.delay(True)
                messages.info(request, "Triggered background sync for all Strava-connected users.")
                return redirect("sync_strava_admin")

        # Badge reassignment
        elif "action_reassign_badges" in request.POST:
            badge_form = BadgeReassignmentForm(request.POST)
            if badge_form.is_valid():
                user = badge_form.cleaned_data.get("user")
                try:
                    reassign_badges_task.delay(user_id=user.id if user else None)
                    if user:
                        messages.success(request, f"Queued badge reassignment for user {user}.")
                    else:
                        messages.success(request, "Queued badge reassignment for all users.")
                except Exception as e:
                    messages.error(request, f"Error reassigning badges: {e}")
                return redirect("sync_strava_admin")

    context = {
        "activity_form": activity_form,
        "peruser_form": peruser_form,
        "global_form": global_form,
        "badge_form": badge_form,
    }
    return render(request, "admin/strava-admin.html", context)


@login_required
@require_POST
def sync_strava(request):
    """Queue a sync of new Strava activities for the current user."""
    back = SYNC_RETURN_TO.get(request.POST.get("return_to"), "home")
    if not SocialAccount.objects.filter(user=request.user, provider="strava").exists():
        messages.error(request, "Connect your Strava account first.")
        return redirect(back)
    limit = hit("strava_sync", request.user)
    if not limit.allowed:
        messages.warning(
            request,
            f"You synced with Strava recently. You can sync again in {wait_text(limit)}. "
            "New activities also arrive automatically.",
        )
        return redirect(back)
    # Before the task is queued, so that a fast sync is not reported as queued again
    sync_state.start(request.user.id, sync_state.QUEUED)
    try:
        sync_user_new_activities_task.delay(request.user.id, all=False, update=False)
    except Exception as e:
        refund(limit)
        sync_state.fail(request.user.id, sync_state.STRAVA_ERROR)
        logger.error(f"Failed to queue Strava sync for user {request.user.id}: {e}", exc_info=True)
        messages.error(request, "Could not start the Strava sync. Please try again later.")
        return redirect(back)
    messages.success(request, "Strava sync started. New activities will appear in a few minutes.")
    return redirect(back)


@login_required
@require_GET
def sync_status(request):
    """The state of the current user's Strava sync, as JSON."""
    data = dict(sync_state.get(request.user.id))
    last_synced = UserProfile.objects.filter(user=request.user).values_list("last_strava_sync", flat=True).first()
    data["last_synced"] = last_synced.isoformat() if last_synced else None
    data["history"] = history_import.status(request.user.id)
    response = JsonResponse(data)
    response["Cache-Control"] = "no-store"
    return response


@login_required
@require_POST
def restore_deleted_activity(request, pk):
    """Let one of the user's deleted activities be imported again.

    With a Strava link the import is queued. Without one the block is only removed: the user imports the file again.
    """
    get_object_or_404(IgnoredSource, pk=pk, user=request.user)
    if not SocialAccount.objects.filter(user=request.user, provider="strava").exists():
        try:
            ignored = restore_ignored(request.user, pk)
        except ImportsRunning:
            messages.warning(request, MSG_IMPORT_RUNNING)
            return redirect("strava-connection")
        if ignored is None:
            raise Http404("No such deleted activity")
        messages.success(request, "Import the archive or the file again to bring the day back.")
        return redirect("strava-connection")
    limit = hit("strava_sync", request.user)
    if not limit.allowed:
        messages.warning(
            request,
            f"You synced with Strava recently. You can try again in {wait_text(limit)}.",
        )
        return redirect("strava-connection")

    def queue_import(ignored):
        try:
            sync_strava_activity_task.delay(request.user.id, int(ignored.external_id))
        except Exception as e:
            # Put the row back so the user can try again
            IgnoredSource.objects.bulk_create([ignored], ignore_conflicts=True)
            refund(limit)
            logger.error(f"Failed to queue a restore for user {request.user.id}: {type(e).__name__}")
            messages.error(request, "Could not restore the activity. Please try again later.")
            return
        messages.success(
            request,
            "Restoring the activity. It will appear in a few minutes. "
            "If it is no longer on Strava, import the archive or the file again.",
        )

    try:
        with transaction.atomic():
            ignored = restore_ignored(request.user, pk)
            if ignored is None:
                refund(limit)
                raise Http404("No such deleted activity")
            transaction.on_commit(lambda: queue_import(ignored))
    except ImportsRunning:
        refund(limit)
        messages.warning(request, MSG_IMPORT_RUNNING)
    return redirect("strava-connection")


@staff_member_required
@require_POST
def sync_reprocess_all(request):
    """Reprocess all Strava activities for the current user."""
    try:
        sync_user_new_activities_task.delay(request.user.id, all=True, update=True)
        return HttpResponse("Strava activities sync and reprocessing started")
    except Exception as e:
        return HttpResponse(f"Error syncing Strava activities: {e}")


@staff_member_required
@require_POST
def reset_all(request):
    """Delete all activities for the current user."""
    Activity.objects.filter(user=request.user).delete()
    return HttpResponse("All activities deleted.")


@staff_member_required
@require_POST
def sync_strava_all(request):
    """Sync all Strava activities for the current user."""
    try:
        sync_user_new_activities_task.delay(request.user.id, all=True, update=False)
        return HttpResponse("Strava activities synced.")
    except Exception as e:
        return HttpResponse(f"Error syncing Strava activities: {e}")


def _release_dedup_key(user, key):
    try:
        cache.delete(key)
    except Exception:
        logger.warning("Could not release reprocess de-duplication key for user %s", user.id)


@login_required
@require_POST
def reprocess_activity(request, activity_id, background=True):
    """Reprocess an activity to update its laps and lift rides."""
    activity = get_object_or_404(Activity, id=activity_id, user=request.user)

    provider = reprocess_provider(activity)
    from_file = provider == ActivitySource.Provider.FILE
    if not (from_file or (provider == ActivitySource.Provider.STRAVA and activity.strava_id)):
        messages.error(request, f"Activity '{activity.name}' cannot be reprocessed.")
        return redirect("activity_detail", activity_id=activity_id)

    # Per-activity de-duplication, shared across processes through the cache (uses up no allowance)
    dedup_key = f"zz-reprocess:{request.user.id}:{activity.id}"
    timeout = int(os.getenv("REPROCESSING_TIMEOUT", 300))  # Default to 5 minutes
    acquired = False  # whether THIS request holds the de-duplication key
    try:
        acquired = cache.add(dedup_key, 1, timeout=timeout)
        already_queued = not acquired
    except Exception:
        logger.warning("Reprocess de-duplication unavailable for user %s; allowing", request.user.id)
        already_queued = False
    if already_queued:
        messages.info(request, f"Activity '{activity.name}' is already queued for reprocessing.")
        return redirect("activity_detail", activity_id=activity_id)

    limit = hit("strava_reprocess", request.user)
    if not limit.allowed:
        if acquired:
            _release_dedup_key(request.user, dedup_key)
        messages.warning(
            request, f"You've reprocessed several activities recently. Please try again in {wait_text(limit)}."
        )
        return redirect("activity_detail", activity_id=activity_id)

    try:
        # Queue the reprocessing task
        if from_file:
            reprocess_uploaded_activity_task.delay(activity.id, force=True)
        else:
            # The user asked for it, so manual corrections are replaced (the page says so first)
            parse_strava_activity(
                user=request.user,
                activity_id=activity.strava_id,
                update=True,
                background=background,
                force=True,
            )

        messages.success(
            request, f"Activity '{activity.name}' has been queued for reprocessing. This may take a few minutes."
        )
        logger.info("Queued activity %s for reprocessing by user %s", activity_id, request.user.id)

    except Exception as e:
        # Allow an immediate retry if queuing failed
        refund(limit)
        if acquired:
            _release_dedup_key(request.user, dedup_key)
        messages.error(request, f"Failed to queue activity '{activity.name}' for reprocessing: {e}")
        logger.error(f"Failed to queue activity {activity_id} for reprocessing: {e}", exc_info=True, stack_info=True)

    return redirect("activity_detail", activity_id=activity_id)
