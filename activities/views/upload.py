"""Uploading activity files (ADR-0001 §2-3)."""

import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from activities.forms import ActivityFileUploadForm
from activities.ingest.uploads import DUPLICATE, QUEUED, store_upload
from activities.models import UploadedFile
from core.ratelimit import hit, refund, wait_text

logger = logging.getLogger(__name__)

RECENT_UPLOADS = 20
MSG_UPLOAD_ERROR = "The upload failed. Please try again."


@login_required
@require_http_methods(["GET", "POST"])
def activity_upload(request):
    """Upload an activity file and show the state of the user's recent uploads."""
    status = 200
    if request.method == "POST":
        form = ActivityFileUploadForm(request.POST, request.FILES)
        if form.is_valid():
            return _store(request, form.cleaned_data["file"])
        status = 400
    else:
        form = ActivityFileUploadForm()

    context = {
        "form": form,
        "uploads": _recent_uploads(request.user, request.GET.get("dup")),
        "bulk_import": settings.BULK_IMPORT_ENABLED,
    }
    return render(request, "activities/upload.html", context, status=status)


def _store(request, file):
    """Store a validated file, leave a message with the outcome and redirect."""
    url = reverse("activity_upload")
    # Never refunded: unpacking and hashing cost time whatever the answer is
    request_limit = hit("file_import_request", request.user)
    if not request_limit.allowed:
        return _too_many(request, url, request_limit)
    limit = hit("file_upload", request.user)
    if not limit.allowed:
        return _too_many(request, url, limit)

    try:
        result = store_upload(request.user, file.name, file.read())
    except Exception as exc:
        refund(limit)
        # Type only: exception texts can carry data from the upload
        logger.error("Storing an upload failed for user %s: %s", request.user.id, type(exc).__name__)
        messages.error(request, MSG_UPLOAD_ERROR)
        return redirect(url)

    # Only a queued file counts towards the limit
    if result.status != QUEUED:
        refund(limit)

    if result.status == QUEUED:
        messages.success(request, result.message)
    elif result.status == DUPLICATE:
        messages.info(request, result.message)
        if result.upload:
            url = f"{url}?dup={result.upload.pk}"
    else:
        messages.error(request, result.message)
    return redirect(url)


def _too_many(request, url, limit):
    messages.warning(request, f"You've uploaded several files recently. Please try again in {wait_text(limit)}.")
    return redirect(url)


def _recent_uploads(user, dup):
    """The user's latest uploads; the one named by ``dup`` comes first, if it is theirs.

    Rows without stored bytes (``compressed_bytes`` 0, unlike even an empty file) are notes that keep a Strava id, not uploads.
    """
    queryset = (
        UploadedFile.objects.filter(user=user, compressed_bytes__gt=0).defer("data").select_related("source__activity")
    )
    uploads = list(queryset.order_by("-created_on", "-pk")[:RECENT_UPLOADS])
    try:
        dup_id = int(dup)
    except (TypeError, ValueError):
        return uploads
    first = queryset.filter(pk=dup_id).first()
    if first is None:
        return uploads
    return [first] + [upload for upload in uploads if upload.pk != first.pk]
