import hashlib
import hmac
import json
import logging
import os
import time

import requests
from allauth.socialaccount.models import SocialAccount
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.cache import cache
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from ..models import ActivitySource
from ..sources import find_strava_import, is_ignored, unconfirmed_users
from ..sport_types import is_imported_type
from ..tasks import (
    delete_strava_activity_task,
    handle_strava_deauthorization_task,
    queue_strava_check_task,
    remove_non_ski_activity_task,
    sync_strava_activity_task,
)

logger = logging.getLogger(__name__)

MIN_PATH_TOKEN_LENGTH = 32
MAX_FUTURE_EVENT_SECONDS = 300
MAX_INT_VALUE = 2**63
PUBLISH_TIMEOUT_SECONDS = 0.5
OBJECT_TYPES = {"activity", "athlete"}
ASPECT_TYPES = {"create", "update", "delete"}
# Strava expects an answer within 2 s, so a failing broker connection must give up quickly.
ENQUEUE_RETRY_POLICY = {"max_retries": 2, "interval_start": 0, "interval_step": 0.1, "interval_max": 0.2}
# Delay of a delete or type check for an id without an activity, so an import running now has committed by then
IMPORT_WAIT_SECONDS = 900

_signature_warning_logged = False


def _secrets_match(received, expected):
    """Constant-time comparison on bytes, so non-ASCII input cannot raise."""
    return hmac.compare_digest(str(received).encode("utf-8"), str(expected).encode("utf-8"))


@csrf_exempt
@require_http_methods(["GET", "POST"])
def strava_webhook(request, token):
    """Handle Strava webhook events."""
    expected_token = settings.STRAVA_WEBHOOK_PATH_TOKEN
    if len(expected_token) < MIN_PATH_TOKEN_LENGTH or not _secrets_match(token, expected_token):
        logger.warning("Strava webhook is not configured or the request path is not valid.")
        return HttpResponse("Not Found", status=404)

    if request.method == "GET":
        return _handle_webhook_verification(request)
    return _handle_webhook_payload(request)


@csrf_exempt
def strava_webhook_retired(request):
    """The original callback URL without a path segment is no longer served."""
    return HttpResponse("Not Found", status=404)


def _handle_webhook_verification(request):
    """Handle webhook verification challenge from Strava."""
    mode = request.GET.get("hub.mode")
    challenge = request.GET.get("hub.challenge")
    verify_token = request.GET.get("hub.verify_token") or ""
    expected = settings.STRAVA_VERIFY_TOKEN

    if mode == "subscribe" and expected and _secrets_match(verify_token, expected):
        return JsonResponse({"hub.challenge": challenge})
    logger.warning("Strava webhook verification failed.")
    return HttpResponse("Verification failed.", status=403)


def _signature_is_valid(request):
    """Check the optional ``X-Strava-Signature: t=<unix>,v1=<hex>`` header against the raw body."""
    secret = settings.STRAVA_WEBHOOK_SIGNING_SECRET
    if not secret:
        return False
    header = request.headers.get("X-Strava-Signature", "")
    parts = {}
    for item in header.split(","):
        key, sep, value = item.strip().partition("=")
        if sep:
            parts[key] = value
    try:
        timestamp = int(parts["t"])
        received = parts["v1"]
    except (KeyError, ValueError):
        return False
    if abs(timestamp) >= MAX_INT_VALUE:
        return False
    if abs(time.time() - timestamp) > settings.STRAVA_WEBHOOK_SIGNATURE_TOLERANCE_SECONDS:
        return False
    expected = hmac.new(secret.encode("utf-8"), f"{timestamp}.".encode() + request.body, hashlib.sha256).hexdigest()
    return _secrets_match(received, expected)


def _is_positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value < MAX_INT_VALUE


def _parse_event(body):
    """Return the validated event dict, or None when the body does not match the expected shape."""
    try:
        event = json.loads(body)
    except ValueError:
        return None
    if not isinstance(event, dict):
        return None
    if event.get("object_type") not in OBJECT_TYPES or event.get("aspect_type") not in ASPECT_TYPES:
        return None
    if not all(_is_positive_int(event.get(key)) for key in ("object_id", "owner_id", "subscription_id", "event_time")):
        return None
    if "updates" in event and not isinstance(event["updates"], dict):
        return None
    return event


def _handle_webhook_payload(request):
    """Validate a Strava event and queue the matching work."""
    global _signature_warning_logged

    if settings.STRAVA_WEBHOOK_SIGNING_SECRET or settings.STRAVA_WEBHOOK_REQUIRE_SIGNATURE:
        if not _signature_is_valid(request):
            logger.warning("Strava webhook event rejected: signature check failed.")
            return HttpResponse("Forbidden", status=403)
    elif not _signature_warning_logged:
        _signature_warning_logged = True
        # Whether the header came, never its value
        present = "yes" if "X-Strava-Signature" in request.headers else "no"
        logger.warning(
            "Strava webhook signature check is not configured; events are accepted unsigned. "
            f"Signature header present: {present}."
        )

    event = _parse_event(request.body)
    if event is None:
        logger.warning("Strava webhook event rejected: invalid payload.")
        return HttpResponse("Bad Request", status=400)

    expected_subscription = settings.STRAVA_WEBHOOK_SUBSCRIPTION_ID
    if expected_subscription is None or event["subscription_id"] != expected_subscription:
        logger.warning("Strava webhook event rejected: subscription mismatch.")
        return HttpResponse("Forbidden", status=403)

    age = time.time() - event["event_time"]
    if age > settings.STRAVA_WEBHOOK_MAX_EVENT_AGE_SECONDS or -age > MAX_FUTURE_EVENT_SECONDS:
        logger.warning("Strava webhook event rejected: event time outside the accepted window.")
        return HttpResponse("Forbidden", status=403)

    if event["object_type"] == "athlete" and not (
        event["aspect_type"] == "update" and event.get("updates", {}).get("authorized") == "false"
    ):
        return HttpResponse("OK")

    owner_id = event["owner_id"]
    account = SocialAccount.objects.select_related("user").filter(provider="strava", uid=str(owner_id)).first()
    if account is None:
        logger.info(f"No user found for Strava owner_id {owner_id}")
        return HttpResponse("OK")
    user = account.user

    if event["object_type"] == "athlete":
        return _handle_deauthorization(user, event)
    if unconfirmed_users().filter(user=user).exists():
        logger.info(f"Skipping Strava event for unconfirmed user {user.id}.")
        return HttpResponse("OK")
    if event["aspect_type"] == "update":
        return _handle_activity_update(user, event)
    if event["aspect_type"] == "create":
        return _handle_activity_create(user, event)
    return _handle_activity_delete(user, event)


def _dedupe_key(event):
    parts = [
        str(event[key])
        for key in ("subscription_id", "object_type", "aspect_type", "object_id", "owner_id", "event_time")
    ]
    if event["aspect_type"] == "update":
        # Different updates to the same object in the same second are different events.
        parts.append(json.dumps(event.get("updates", {}), sort_keys=True))
    raw = ":".join(parts)
    return "zz-strava-webhook:" + hashlib.sha256(raw.encode()).hexdigest()


def _enqueue_once(event, task, user, args=None, kwargs=None, countdown=None):
    """Queue ``task`` unless this event was already accepted.

    ``args`` default to ``(user.id, object_id)``. The queued tasks are idempotent or re-confirm with Strava, so
    queueing a repeat is harmless. ``countdown`` delays the task by that many seconds.
    """
    if args is None:
        args = (user.id, event["object_id"])
    key = _dedupe_key(event)
    if not cache.add(key, 1, timeout=settings.STRAVA_WEBHOOK_MAX_EVENT_AGE_SECONDS):
        # add() also returns False when the cache write itself failed, so confirm the key exists.
        if cache.get(key) is not None:
            logger.info("Strava webhook event already handled; skipping.")
            return HttpResponse("OK")
    try:
        # Short broker timeouts keep the response within Strava's 2 s limit.
        with task.app.connection_for_write(
            connect_timeout=PUBLISH_TIMEOUT_SECONDS,
            transport_options={
                "socket_timeout": PUBLISH_TIMEOUT_SECONDS,
                "socket_connect_timeout": PUBLISH_TIMEOUT_SECONDS,
            },
        ) as connection:
            task.apply_async(
                args=args,
                kwargs=kwargs or {},
                connection=connection,
                countdown=countdown,
                retry=True,
                retry_policy=ENQUEUE_RETRY_POLICY,
            )
    except Exception:
        cache.delete(key)
        logger.error("Could not queue Strava webhook work; asking Strava to retry.", exc_info=True)
        return HttpResponse("Service Unavailable", status=500)
    return HttpResponse("OK")


def _enqueue_check(event, task, user):
    """Queue the delete or type check ``task`` for the event's activity.

    Without an activity, an import may be running: look again later, and only then queue the check.
    """
    if find_strava_import(user, event["object_id"]) is not None:
        return _enqueue_once(event, task, user)
    args = (user.id, event["object_id"], task is delete_strava_activity_task)
    return _enqueue_once(event, queue_strava_check_task, user, args=args, countdown=IMPORT_WAIT_SECONDS)


def _handle_activity_create(user, event):
    """Handle creation of new activity."""
    if find_strava_import(user, event["object_id"]) is not None:
        logger.info(f"Activity {event['object_id']} for user {user.id} already exists; skipping.")
        return HttpResponse("OK")
    if is_ignored(user, ActivitySource.Provider.STRAVA, event["object_id"]):
        logger.info(f"Skipping create event for a deleted activity of user {user.id}.")
        return HttpResponse("OK")
    response = _enqueue_once(event, sync_strava_activity_task, user)
    logger.info(f"Handled create event for user {user.id}")
    return response


def _handle_activity_delete(user, event):
    """Handle deletion of activity.

    The task only acts on the owner's activity and confirms with Strava that it is really gone.
    """
    response = _enqueue_check(event, delete_strava_activity_task, user)
    logger.info(f"Handled delete event for user {user.id}")
    return response


def _handle_deauthorization(user, event):
    """Queue a check of the athlete's Strava authorization; the task only unlinks if Strava confirms the revocation."""
    response = _enqueue_once(event, handle_strava_deauthorization_task, user, args=(user.id, event["owner_id"]))
    logger.info(f"Handled deauthorization event for user {user.id}")
    return response


def _handle_activity_update(user, event):
    """Act on activity type changes, and on an activity made public that is not here: it can have been left out as
    private. Other updates (title, made private) have nothing to refresh and are ignored.
    """
    updates = event.get("updates", {})
    new_type = updates.get("type")
    has_type = isinstance(new_type, str)
    if not has_type and updates.get("private") != "false":
        return HttpResponse("OK")
    if has_type and not is_imported_type(new_type):
        response = _enqueue_check(event, remove_non_ski_activity_task, user)
    elif find_strava_import(user, event["object_id"]) is None and not is_ignored(
        user, ActivitySource.Provider.STRAVA, event["object_id"]
    ):
        response = _enqueue_once(event, sync_strava_activity_task, user)
    else:
        return HttpResponse("OK")
    logger.info(f"Handled update event for user {user.id}")
    return response


@staff_member_required
def subscribe_strava_webhook(request):
    """Subscribe to Strava webhooks."""
    logger.info("Subscribing to Strava webhooks...")

    client_id = os.getenv("STRAVA_CLIENT_ID")
    client_secret = settings.STRAVA_CLIENT_SECRET
    verify_token = settings.STRAVA_VERIFY_TOKEN
    callback_url = settings.STRAVA_WEBHOOK_CALLBACK_URL
    path_token = settings.STRAVA_WEBHOOK_PATH_TOKEN

    if not all([client_id, client_secret, verify_token, callback_url]):
        messages.error(request, "Missing Strava webhook configuration in environment variables.")
        return redirect("admin:index")

    if len(path_token) < MIN_PATH_TOKEN_LENGTH or not callback_url.endswith(
        f"/activities/strava/webhook/{path_token}/"
    ):
        messages.error(request, "The callback URL must end with the configured webhook path token.")
        return redirect("admin:index")

    response = requests.post(
        "https://www.strava.com/api/v3/push_subscriptions",
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "callback_url": callback_url,
            "verify_token": verify_token,
        },
        timeout=10,
    )

    logger.info(f"Strava webhook subscription response: {response.status_code}")

    if response.status_code == 201:
        try:
            body = response.json()
            subscription_id = body.get("id") if isinstance(body, dict) else None
        except ValueError:
            subscription_id = None
        messages.success(
            request,
            f"Successfully subscribed to Strava webhooks (subscription id {subscription_id}). "
            "Set STRAVA_WEBHOOK_SUBSCRIPTION_ID to this id and redeploy.",
        )
    else:
        messages.error(request, f"Failed to subscribe to Strava webhooks (HTTP {response.status_code}).")

    return redirect("admin:index")
