"""Requests of the import page: known days, one file with its details, progress, cancel and remove (ADR-0013).

All answer JSON with ``Cache-Control: no-store`` and fixed messages, and are 404 while ``BULK_IMPORT_ENABLED`` is off.
The logic is in ``activities/ingest/bulk.py`` and ``activities/ingest/uploads.py``.
"""

import json
import logging
from functools import wraps

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.views.decorators.http import require_GET, require_POST

from activities.ingest import bulk
from activities.ingest.uploads import MSG_STORAGE_FULL, QUEUED, BulkDetails, store_upload
from core.ratelimit import hit, refund, wait_text

logger = logging.getLogger(__name__)

MSG_BAD_REQUEST = "The request is not valid."
MSG_BAD_FILE = "Only .gpx and .fit files can be imported, also gzipped."
MSG_TOO_MANY_IDS = f"Send at most {bulk.MAX_KNOWN_IDS} ids."
MSG_FAILED = "The upload failed. Please try again."
MSG_IN_USE = "This file is being processed, try again shortly."
MSG_IS_DAY = "An activity was made from this file. Delete the activity instead."


def _import_view(view):
    """404 while the import is off, for signed-in users only, and never cached."""
    protected = login_required(view)

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not settings.BULK_IMPORT_ENABLED:
            raise Http404
        response = protected(request, *args, **kwargs)
        response["Cache-Control"] = "no-store"
        return response

    return wrapper


def _bad_request(message=MSG_BAD_REQUEST):
    return JsonResponse({"message": message}, status=400)


def _too_many(limit):
    response = JsonResponse({"message": f"Too many requests. Please try again in {wait_text(limit)}."}, status=429)
    response["Retry-After"] = str(limit.retry_after)
    return response


@_import_view
@require_POST
def upload_known(request):
    """Which of the given Strava ids are already imported, and which the user deleted."""
    limit = hit("file_import_request", request.user)
    if not limit.allowed:
        return _too_many(limit)
    # A form body is already consumed by the CSRF check, so ``request.body`` would raise
    if request.content_type != "application/json":
        return _bad_request()
    try:
        values = json.loads(request.body)["strava_ids"]
        if not isinstance(values, list):
            return _bad_request()
        if len(values) > bulk.MAX_KNOWN_IDS:
            return _bad_request(MSG_TOO_MANY_IDS)
        strava_ids = [bulk.parse_strava_id(value) for value in values]
    except (ValueError, TypeError, KeyError, RecursionError):
        return _bad_request()
    imported, deleted = bulk.known_ids(request.user, strava_ids)
    return JsonResponse({"imported": imported, "deleted": deleted})


@_import_view
@require_POST
def upload_file(request):
    """Store one file of an import with what the export says about it."""
    # Before the file is read: unpacking and hashing cost time whatever the answer is
    request_limit = hit("file_import_request", request.user)
    if not request_limit.allowed:
        return _too_many(request_limit)

    file = request.FILES.get("file")
    if file is None or not file.name.lower().endswith(bulk.FILE_EXTENSIONS):
        return _bad_request(MSG_BAD_FILE)
    try:
        strava_id = request.POST.get("strava_id", "")
        details = BulkDetails(
            strava_id=bulk.parse_strava_id(strava_id) if strava_id else None,
            title=request.POST.get("title", ""),
            sport_type=request.POST.get("sport_type", ""),
        )
    except ValueError:
        return _bad_request()

    limit = hit("file_import", request.user)
    if not limit.allowed:
        return _too_many(limit)
    try:
        result = store_upload(request.user, file.name, file.read(), bulk=details)
    except Exception as exc:
        refund(limit)
        # Type only: exception texts can carry data from the upload
        logger.error("Storing a bulk file failed for user %s: %s", request.user.id, type(exc).__name__)
        return JsonResponse({"message": MSG_FAILED}, status=500)
    if result.status != QUEUED:
        refund(limit)

    body = {"status": result.status, "message": result.message}
    if result.message == MSG_STORAGE_FULL:
        body["stop"] = True
    return JsonResponse(body)


@_import_view
@require_GET
def upload_status(request):
    """How far the user's import is."""
    return JsonResponse(bulk.progress(request.user))


@_import_view
@require_POST
def upload_cancel(request):
    """Drop the user's files that still wait for their import."""
    return JsonResponse({"cancelled": bulk.cancel_waiting(request.user)})


@_import_view
@require_POST
def upload_remove(request, upload_id):
    """Remove one waiting, failed or attached file, from a bulk or a single upload."""
    result = bulk.remove_upload(request.user, upload_id)
    if result is None:
        raise Http404
    if result == bulk.REMOVED:
        return JsonResponse({"removed": True})
    return JsonResponse({"message": MSG_IN_USE if result == bulk.BUSY else MSG_IS_DAY}, status=409)
