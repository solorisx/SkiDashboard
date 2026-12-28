import hashlib
import hmac
import json
import logging
import time
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from activities.models import Activity, IgnoredSource
from activities.tasks import delete_strava_activity_task, queue_strava_check_task, remove_non_ski_activity_task
from core.logging_filters import RedactSecretsFilter

User = get_user_model()

TOKEN = "T" * 43
VERIFY = "verify-value-for-tests"
SIGNING = "signing-value-for-tests"
SUB_ID = 4242
URL = f"/activities/strava/webhook/{TOKEN}/"
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
BASE = dict(
    CACHES=CACHES,
    STRAVA_WEBHOOK_PATH_TOKEN=TOKEN,
    STRAVA_VERIFY_TOKEN=VERIFY,
    STRAVA_WEBHOOK_SUBSCRIPTION_ID=SUB_ID,
    STRAVA_WEBHOOK_SIGNING_SECRET="",
    STRAVA_WEBHOOK_REQUIRE_SIGNATURE=False,
)


def event(**overrides):
    data = {
        "object_type": "activity",
        "aspect_type": "create",
        "object_id": 999,
        "owner_id": 111,
        "subscription_id": SUB_ID,
        "event_time": int(time.time()),
        "updates": {},
    }
    data.update(overrides)
    return data


def sign(body, secret=SIGNING, timestamp=None):
    timestamp = int(time.time()) if timestamp is None else timestamp
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


@override_settings(**BASE)
class WebhookBase(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user("owner", "owner@example.com")
        self.owner.socialaccount_set.create(provider="strava", uid="111")
        self.other = User.objects.create_user("other", "other@example.com")
        self.other.socialaccount_set.create(provider="strava", uid="222")
        patcher_sync = mock.patch("activities.views.webhook.sync_strava_activity_task")
        patcher_delete = mock.patch("activities.views.webhook.delete_strava_activity_task")
        patcher_deauth = mock.patch("activities.views.webhook.handle_strava_deauthorization_task")
        patcher_remove = mock.patch("activities.views.webhook.remove_non_ski_activity_task")
        patcher_check = mock.patch("activities.views.webhook.queue_strava_check_task")
        self.check = patcher_check.start()
        self.addCleanup(patcher_check.stop)
        self.sync = patcher_sync.start()
        self.delete = patcher_delete.start()
        self.deauth = patcher_deauth.start()
        self.remove = patcher_remove.start()
        for patcher in (patcher_sync, patcher_delete, patcher_deauth, patcher_remove):
            self.addCleanup(patcher.stop)

    def post(self, payload, url=URL, **extra):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return self.client.post(url, body, content_type="application/json", **extra)

    def assert_no_side_effects(self):
        self.sync.apply_async.assert_not_called()
        self.delete.apply_async.assert_not_called()
        self.deauth.apply_async.assert_not_called()
        self.remove.apply_async.assert_not_called()
        self.check.apply_async.assert_not_called()

    def assert_only_delayed_check(self, deleted):
        """Nothing rate-limited is queued for an unknown id, only the later look for the activity."""
        self.check.apply_async.assert_called_once()
        self.assertEqual(self.check.apply_async.call_args.kwargs["args"], (self.owner.id, 999, deleted))
        self.assertEqual(self.check.apply_async.call_args.kwargs["countdown"], 900)
        self.delete.apply_async.assert_not_called()
        self.remove.apply_async.assert_not_called()

    def post_rejected(self, payload, status, **extra):
        with self.assertNumQueries(0):
            resp = self.post(payload, **extra)
        self.assertEqual(resp.status_code, status)
        self.assert_no_side_effects()

    def make_activity(self, user, strava_id):
        now = timezone.now()
        return Activity.objects.create(
            user=user,
            strava_id=strava_id,
            name="x",
            timestamp=now,
            start_time=now,
            total_elapsed_time=timedelta(hours=1),
            total_timer_time=timedelta(hours=1),
            total_distance=1000.0,
            start_position=Point(8.0, 46.0),
            sport_profile_name="Ski",
        )


class AcceptedEventTests(WebhookBase):
    def test_create_is_queued(self):
        self.assertEqual(self.post(event()).status_code, 200)
        self.sync.apply_async.assert_called_once()
        self.assertEqual(self.sync.apply_async.call_args.kwargs["args"], (self.owner.id, 999))

    def test_delete_for_existing_activity_is_queued(self):
        self.make_activity(self.owner, 999)
        self.assertEqual(self.post(event(aspect_type="delete")).status_code, 200)
        self.delete.apply_async.assert_called_once()
        self.assertEqual(self.delete.apply_async.call_args.kwargs["args"], (self.owner.id, 999))
        self.assertIsNone(self.delete.apply_async.call_args.kwargs["countdown"])
        self.check.apply_async.assert_not_called()

    def test_delete_is_scoped_to_validated_owner(self):
        activity = self.make_activity(self.other, 999)
        self.assertEqual(self.post(event(aspect_type="delete", owner_id=111)).status_code, 200)
        # The id is unknown for this owner: only a later look for the owner, which finds nothing
        self.assert_only_delayed_check(deleted=True)
        with mock.patch.object(delete_strava_activity_task, "delay") as delay:
            queue_strava_check_task(self.owner.id, 999, True)
        delay.assert_not_called()
        self.assertTrue(Activity.objects.filter(pk=activity.pk).exists())

    def test_create_for_existing_activity_leaves_no_key(self):
        self.make_activity(self.owner, 999)
        ev = event()
        self.assertEqual(self.post(ev).status_code, 200)
        self.assert_no_side_effects()
        from activities.views.webhook import _dedupe_key

        self.assertIsNone(cache.get(_dedupe_key(ev)))

    def test_publish_uses_short_timeouts_and_retry_policy(self):
        self.post(event())
        kwargs = self.sync.apply_async.call_args.kwargs
        self.assertEqual(kwargs["retry_policy"]["max_retries"], 2)
        self.assertTrue(kwargs["retry"])
        conn_kwargs = self.sync.app.connection_for_write.call_args.kwargs
        self.assertLessEqual(conn_kwargs["connect_timeout"], 1)
        self.assertLessEqual(conn_kwargs["transport_options"]["socket_timeout"], 1)

    def test_delete_redelivery_is_queued_once(self):
        self.make_activity(self.owner, 999)
        ev = event(aspect_type="delete")
        self.post(ev)
        self.post(ev)
        self.delete.apply_async.assert_called_once()

    def test_delete_enqueue_failure_returns_500_and_allows_retry(self):
        self.make_activity(self.owner, 999)
        ev = event(aspect_type="delete")
        self.delete.apply_async.side_effect = RuntimeError("broker down")
        with self.assertLogs("activities.views.webhook", level="ERROR"):
            self.assertEqual(self.post(ev).status_code, 500)
        self.delete.apply_async.side_effect = None
        self.assertEqual(self.post(ev).status_code, 200)
        self.assertEqual(self.delete.apply_async.call_count, 2)

    def test_failed_cache_write_does_not_drop_the_event(self):
        with mock.patch("activities.views.webhook.cache") as fake_cache:
            fake_cache.add.return_value = False
            fake_cache.get.return_value = None
            self.assertEqual(self.post(event()).status_code, 200)
        self.sync.apply_async.assert_called_once()

    def test_redelivery_is_queued_once(self):
        ev = event()
        self.assertEqual(self.post(ev).status_code, 200)
        self.assertEqual(self.post(ev).status_code, 200)
        self.sync.apply_async.assert_called_once()

    def test_enqueue_failure_returns_500_and_allows_retry(self):
        ev = event()
        self.sync.apply_async.side_effect = RuntimeError("broker down")
        with self.assertLogs("activities.views.webhook", level="ERROR"):
            self.assertEqual(self.post(ev).status_code, 500)
        self.sync.apply_async.side_effect = None
        self.assertEqual(self.post(ev).status_code, 200)
        self.assertEqual(self.sync.apply_async.call_count, 2)

    def test_irrelevant_athlete_and_update_events_have_no_side_effects(self):
        self.make_activity(self.owner, 999)
        for ev in (
            event(object_type="athlete", aspect_type="update", object_id=111, updates={"authorized": "true"}),
            event(object_type="athlete", aspect_type="update", object_id=111, updates={"authorized": False}),
            event(object_type="athlete", aspect_type="update", object_id=111, updates={}),
            event(object_type="athlete", aspect_type="create"),
            event(aspect_type="update", updates={"private": "true"}),
            event(aspect_type="update", updates={"title": "New title"}),
            event(aspect_type="update", updates={}),
            event(aspect_type="update", updates={"type": 5}),
        ):
            self.assertEqual(self.post(ev).status_code, 200)
        self.assert_no_side_effects()

    def test_unknown_owner_is_acknowledged(self):
        self.assertEqual(self.post(event(owner_id=333)).status_code, 200)
        self.assert_no_side_effects()


class DeauthorizationEventTests(WebhookBase):
    def deauth_event(self, **overrides):
        return event(
            object_type="athlete", aspect_type="update", object_id=111, updates={"authorized": "false"}, **overrides
        )

    def test_deauthorization_is_queued_for_the_owner(self):
        self.assertEqual(self.post(self.deauth_event()).status_code, 200)
        self.deauth.apply_async.assert_called_once()
        self.assertEqual(self.deauth.apply_async.call_args.kwargs["args"], (self.owner.id, 111))
        self.sync.apply_async.assert_not_called()
        self.delete.apply_async.assert_not_called()

    def test_deauthorization_for_unknown_owner_is_ignored(self):
        self.assertEqual(self.post(self.deauth_event(owner_id=333)).status_code, 200)
        self.assert_no_side_effects()

    def test_deauthorization_with_unsigned_forged_owner_only_queues_a_check(self):
        # The task re-confirms with Strava; the webhook itself changes no data.
        self.post(self.deauth_event(owner_id=222))
        self.assertEqual(self.deauth.apply_async.call_args.kwargs["args"], (self.other.id, 222))
        self.assertTrue(self.other.socialaccount_set.filter(provider="strava").exists())


class DelayedCheckTests(WebhookBase):
    def test_a_second_delete_event_is_queued_once_and_leaves_the_real_check_alone(self):
        ev = event(aspect_type="delete")
        self.post(ev)
        self.post(ev)
        self.assert_only_delayed_check(deleted=True)

        self.make_activity(self.owner, 999)
        with mock.patch.object(delete_strava_activity_task, "delay") as delay:
            queue_strava_check_task(*self.check.apply_async.call_args.kwargs["args"])
        delay.assert_called_once_with(self.owner.id, 999)

    def test_an_activity_that_exists_by_then_gets_its_type_check(self):
        self.make_activity(self.owner, 999)
        with mock.patch.object(remove_non_ski_activity_task, "delay") as delay:
            queue_strava_check_task(self.owner.id, 999, False)
        delay.assert_called_once_with(self.owner.id, 999)

    def test_the_delayed_check_has_no_rate_limit(self):
        self.assertIsNone(queue_strava_check_task.rate_limit)


class ActivityUpdateEventTests(WebhookBase):
    def test_type_change_to_non_ski_queues_removal_for_existing_activity(self):
        self.make_activity(self.owner, 999)
        self.assertEqual(self.post(event(aspect_type="update", updates={"type": "Run"})).status_code, 200)
        self.remove.apply_async.assert_called_once()
        self.assertEqual(self.remove.apply_async.call_args.kwargs["args"], (self.owner.id, 999))
        self.assertIsNone(self.remove.apply_async.call_args.kwargs["countdown"])
        self.sync.apply_async.assert_not_called()

    def test_type_change_to_non_ski_without_local_activity_only_queues_a_delayed_check(self):
        self.assertEqual(self.post(event(aspect_type="update", updates={"type": "Run"})).status_code, 200)
        self.assert_only_delayed_check(deleted=False)
        self.sync.apply_async.assert_not_called()
        with mock.patch.object(remove_non_ski_activity_task, "delay") as delay:
            queue_strava_check_task(self.owner.id, 999, False)
        delay.assert_not_called()

    def test_type_change_to_ski_imports_missing_activity(self):
        self.assertEqual(self.post(event(aspect_type="update", updates={"type": "AlpineSki"})).status_code, 200)
        self.sync.apply_async.assert_called_once()
        self.assertEqual(self.sync.apply_async.call_args.kwargs["args"], (self.owner.id, 999))
        self.remove.apply_async.assert_not_called()

    def test_type_change_to_ski_for_existing_activity_is_ignored(self):
        self.make_activity(self.owner, 999)
        self.post(event(aspect_type="update", updates={"type": "AlpineSki"}))
        self.assert_no_side_effects()

    def test_made_public_imports_what_is_not_here(self):
        self.post(event(aspect_type="update", updates={"private": "false"}))
        self.sync.apply_async.assert_called_once()
        self.assertEqual(self.sync.apply_async.call_args.kwargs["args"], (self.owner.id, 999))

    def test_made_public_is_ignored_for_one_that_is_here_or_deleted(self):
        self.make_activity(self.owner, 999)
        IgnoredSource.objects.create(user=self.owner, provider="strava", external_id="998")
        self.post(event(aspect_type="update", updates={"private": "false"}))
        self.post(event(aspect_type="update", object_id=998, updates={"private": "false"}))
        self.assert_no_side_effects()

    def test_made_private_is_ignored_for_one_that_is_not_here(self):
        self.post(event(aspect_type="update", updates={"private": "true"}))
        self.assert_no_side_effects()

    def test_type_takes_precedence_over_private(self):
        self.make_activity(self.owner, 999)
        self.post(event(aspect_type="update", updates={"type": "Run", "private": "true"}))
        self.remove.apply_async.assert_called_once()

    def test_updates_in_the_same_second_are_both_queued(self):
        self.make_activity(self.owner, 999)
        now = int(time.time())
        self.post(event(aspect_type="update", event_time=now, updates={"type": "Run"}))
        self.post(event(aspect_type="update", event_time=now, updates={"type": "Ride"}))
        self.assertEqual(self.remove.apply_async.call_count, 2)

    def test_redelivery_of_an_update_is_queued_once(self):
        self.make_activity(self.owner, 999)
        ev = event(aspect_type="update", updates={"type": "Run"})
        self.post(ev)
        self.post(ev)
        self.remove.apply_async.assert_called_once()


class RoutingTests(WebhookBase):
    def test_wrong_empty_or_short_token_is_not_found(self):
        for url in (
            "/activities/strava/webhook/" + "x" * 43 + "/",
            "/activities/strava/webhook/" + "é" * 43 + "/",
            "/activities/strava/webhook/%C3%A9" + "a" * 42 + "/",
        ):
            with self.assertNumQueries(0):
                self.assertEqual(self.post(event(), url=url).status_code, 404)
        self.assert_no_side_effects()

    def test_short_configured_token_disables_endpoint(self):
        with override_settings(STRAVA_WEBHOOK_PATH_TOKEN="short"):
            with self.assertNumQueries(0):
                self.assertEqual(self.post(event(), url="/activities/strava/webhook/short/").status_code, 404)
        with override_settings(STRAVA_WEBHOOK_PATH_TOKEN=""):
            self.assertEqual(self.post(event(), url=URL).status_code, 404)
        self.assert_no_side_effects()

    def test_old_route_is_not_found_with_csrf_enforced(self):
        from django.test import Client

        resp = Client(enforce_csrf_checks=True).post(
            "/activities/strava/webhook/", json.dumps(event()), content_type="application/json"
        )
        self.assertEqual(resp.status_code, 404)
        self.assert_no_side_effects()

    def test_old_route_does_not_reach_the_handler(self):
        resp = self.post(event(), url="/activities/strava/webhook/")
        self.assertEqual(resp.status_code, 404)
        self.assert_no_side_effects()

    def test_subscribe_route_still_resolves(self):
        from django.urls import resolve

        self.assertEqual(resolve("/activities/strava/webhook/subscribe/").func.__name__, "subscribe_strava_webhook")

    def test_other_methods_not_allowed(self):
        for method in ("put", "delete", "patch"):
            self.assertEqual(getattr(self.client, method)(URL).status_code, 405)


class VerificationChallengeTests(WebhookBase):
    def challenge(self, **params):
        return self.client.get(URL, {"hub.mode": "subscribe", "hub.challenge": "abc", **params})

    def test_correct_verify_token_echoes_challenge(self):
        resp = self.challenge(**{"hub.verify_token": VERIFY})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"hub.challenge": "abc"})

    def test_wrong_missing_or_non_ascii_token_is_rejected(self):
        self.assertEqual(self.challenge(**{"hub.verify_token": "nope"}).status_code, 403)
        self.assertEqual(self.challenge().status_code, 403)
        self.assertEqual(self.challenge(**{"hub.verify_token": "é" * 20}).status_code, 403)

    def test_unset_verify_token_always_fails(self):
        with override_settings(STRAVA_VERIFY_TOKEN=""):
            self.assertEqual(self.challenge().status_code, 403)
            self.assertEqual(self.challenge(**{"hub.verify_token": ""}).status_code, 403)

    def test_wrong_mode_is_rejected(self):
        resp = self.client.get(URL, {"hub.mode": "other", "hub.verify_token": VERIFY})
        self.assertEqual(resp.status_code, 403)

    def test_failure_does_not_log_the_token(self):
        with self.assertLogs("activities.views.webhook", level="DEBUG") as logs:
            self.challenge(**{"hub.verify_token": "received-wrong-value"})
        text = "\n".join(logs.output)
        self.assertNotIn("received-wrong-value", text)
        self.assertNotIn(VERIFY, text)


class SignatureTests(WebhookBase):
    def signed_post(self, header, payload=None):
        body = json.dumps(payload or event()).encode()
        header = header(body) if callable(header) else header
        extra = {} if header is None else {"HTTP_X_STRAVA_SIGNATURE": header}
        return body, extra

    def test_valid_signature_is_accepted(self):
        with override_settings(STRAVA_WEBHOOK_SIGNING_SECRET=SIGNING):
            body, extra = self.signed_post(sign)
            self.assertEqual(self.post(body, **extra).status_code, 200)
        self.sync.apply_async.assert_called_once()

    def test_valid_signature_with_reordered_and_extra_keys(self):
        with override_settings(STRAVA_WEBHOOK_SIGNING_SECRET=SIGNING):
            body, extra = self.signed_post(lambda b: ",".join(reversed((sign(b) + ",x=1").split(","))))
            self.assertEqual(self.post(body, **extra).status_code, 200)

    def test_invalid_signatures_are_rejected(self):
        other_body = json.dumps(event(object_id=1)).encode()
        cases = {
            "missing": None,
            "unparseable": "garbage",
            "bad_hex": lambda b: f"t={int(time.time())},v1=zz",
            "non_ascii": lambda b: f"t={int(time.time())},v1=é",
            "other_body": lambda b: sign(other_body),
            "wrong_secret": lambda b: sign(b, secret="another-secret"),
            "stale": lambda b: sign(b, timestamp=int(time.time()) - 400),
            "no_timestamp": lambda b: sign(b).split(",")[1],
        }
        with override_settings(STRAVA_WEBHOOK_SIGNING_SECRET=SIGNING):
            for name, header in cases.items():
                with self.subTest(name):
                    body, extra = self.signed_post(header)
                    self.post_rejected(body, 403, **extra)

    def test_required_signature_without_secret_rejects_everything(self):
        with override_settings(STRAVA_WEBHOOK_REQUIRE_SIGNATURE=True):
            self.post_rejected(event(), 403)
            body, extra = self.signed_post(sign)
            self.post_rejected(body, 403, **extra)

    def test_unsigned_event_accepted_when_nothing_configured(self):
        self.assertEqual(self.post(event()).status_code, 200)

    def test_unsigned_notice_is_logged_once(self):
        import activities.views.webhook as webhook

        webhook._signature_warning_logged = False
        with self.assertLogs("activities.views.webhook", level="WARNING") as logs:
            self.post(event(object_id=1))
            self.post(event(object_id=2))
        self.assertEqual(sum("not configured" in line for line in logs.output), 1)

    def test_unsigned_notice_says_whether_the_header_came_without_its_value(self):
        import activities.views.webhook as webhook

        value = "t=1700000000,v1=deadbeefcafe"
        for present, extra in (("yes", {"HTTP_X_STRAVA_SIGNATURE": value}), ("no", {})):
            with self.subTest(present=present):
                webhook._signature_warning_logged = False
                with self.assertLogs("activities.views.webhook", level="DEBUG") as logs:
                    self.assertEqual(self.post(event(object_id=1), **extra).status_code, 200)
                    self.assertEqual(self.post(event(object_id=2), **extra).status_code, 200)
                notices = [line for line in logs.output if "not configured" in line]
                self.assertEqual(len(notices), 1)
                self.assertIn(f"Signature header present: {present}.", notices[0])
                for part in (value, "deadbeefcafe", "1700000000"):
                    self.assertNotIn(part, "\n".join(logs.output))

    def test_future_and_huge_timestamps_are_rejected(self):
        with override_settings(STRAVA_WEBHOOK_SIGNING_SECRET=SIGNING):
            for stamp in (int(time.time()) + 3600, 10**30):
                body, extra = self.signed_post(lambda b, stamp=stamp: sign(b, timestamp=stamp))
                self.post_rejected(body, 403, **extra)

    def test_rejection_does_not_log_secrets(self):
        with override_settings(STRAVA_WEBHOOK_SIGNING_SECRET=SIGNING):
            with self.assertLogs("activities.views.webhook", level="DEBUG") as logs:
                self.post(event(), HTTP_X_STRAVA_SIGNATURE="t=1,v1=deadbeef")
        text = "\n".join(logs.output)
        for secret in (TOKEN, VERIFY, SIGNING, "deadbeef"):
            self.assertNotIn(secret, text)


class PayloadValidationTests(WebhookBase):
    def test_malformed_bodies_are_bad_requests(self):
        bad = [
            b"not json",
            b"\xff\xfe\x00",
            b"[]",
            b'"text"',
            json.dumps({k: v for k, v in event().items() if k != "owner_id"}).encode(),
            event(owner_id="111"),
            event(object_id=True),
            event(object_id=0),
            event(event_time=1.5),
            event(event_time=10**30),
            event(object_id=10**30),
            event(aspect_type="remove"),
            event(object_type="gear"),
            event(updates=[]),
        ]
        for payload in bad:
            with self.subTest(payload=payload):
                self.post_rejected(payload, 400)

    def test_subscription_mismatch_is_forbidden(self):
        self.post_rejected(event(subscription_id=1), 403)

    def test_unset_subscription_id_is_forbidden(self):
        with override_settings(STRAVA_WEBHOOK_SUBSCRIPTION_ID=None):
            self.post_rejected(event(), 403)

    def test_stale_and_future_events_are_forbidden(self):
        self.post_rejected(event(event_time=int(time.time()) - 2 * 86400), 403)
        self.post_rejected(event(event_time=int(time.time()) + 3600), 403)


class LoggingFilterTests(TestCase):
    def record(self, msg, *args):
        return logging.LogRecord("django.request", logging.WARNING, __file__, 1, msg, args, None)

    @override_settings(
        STRAVA_WEBHOOK_PATH_TOKEN=TOKEN, STRAVA_VERIFY_TOKEN=VERIFY, STRAVA_WEBHOOK_SIGNING_SECRET=SIGNING
    )
    def test_secrets_are_redacted(self):
        rec = self.record("%s: %s %s %s", "Forbidden", f"/activities/strava/webhook/{TOKEN}/", VERIFY, SIGNING)
        self.assertTrue(RedactSecretsFilter().filter(rec))
        message = rec.getMessage()
        for secret in (TOKEN, VERIFY, SIGNING):
            self.assertNotIn(secret, message)
        self.assertIn("[redacted]", message)
        self.assertIsNone(rec.args)

    @override_settings(STRAVA_WEBHOOK_PATH_TOKEN="", STRAVA_VERIFY_TOKEN="", STRAVA_WEBHOOK_SIGNING_SECRET="")
    def test_empty_settings_leave_messages_alone(self):
        rec = self.record("plain %s", "text")
        RedactSecretsFilter().filter(rec)
        self.assertEqual(rec.getMessage(), "plain text")

    def test_filter_is_attached_to_console_handler(self):
        from django.conf import settings

        self.assertIn("redact_secrets", settings.LOGGING["handlers"]["console"]["filters"])


@override_settings(**BASE)
class SubscribeViewTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user("staff", "staff@example.com", is_staff=True)
        self.client.force_login(self.staff)
        env = mock.patch.dict("os.environ", {"STRAVA_CLIENT_ID": "1", "STRAVA_CLIENT_SECRET": "unused"})
        env.start()
        self.addCleanup(env.stop)
        self.enterContext(override_settings(STRAVA_CLIENT_SECRET="invented"))

    def subscribe(self, callback, non_object=False):
        with override_settings(STRAVA_WEBHOOK_CALLBACK_URL=callback):
            with mock.patch("activities.views.webhook.requests.post") as post:
                post.return_value.status_code = 201
                post.return_value.json.return_value = {"id": 77} if not non_object else [1]
                resp = self.client.post("/activities/strava/webhook/subscribe/", follow=True)
        return resp, post

    def test_callback_without_token_is_refused(self):
        resp, post = self.subscribe("https://example.com/activities/strava/webhook/")
        post.assert_not_called()
        self.assertIn("path token", " ".join(str(m) for m in resp.context["messages"]))

    def test_valid_configuration_reports_subscription_id(self):
        resp, post = self.subscribe(f"https://example.com/activities/strava/webhook/{TOKEN}/")
        post.assert_called_once()
        self.assertIn("timeout", post.call_args.kwargs)
        self.assertEqual(post.call_args.kwargs["data"]["client_secret"], "invented")
        self.assertIn("77", " ".join(str(m) for m in resp.context["messages"]))

    def test_non_object_response_body_is_handled(self):
        resp, post = self.subscribe(f"https://example.com/activities/strava/webhook/{TOKEN}/", non_object=True)
        self.assertEqual(resp.status_code, 200)
