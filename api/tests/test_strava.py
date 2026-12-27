"""GET /api/v1/strava and POST /api/v1/strava/sync. The task is mocked: nothing calls Strava."""

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import requests

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from stravalib.exc import AccessUnauthorized

from activities import strava_link, sync_status, tasks, write_access
from activities.models import Activity
from core.models import UserProfile

from .support import make_activity

URL = "/api/v1/strava"
SYNC = "/api/v1/strava/sync"
SYNCED = datetime(2026, 1, 10, 12, tzinfo=timezone.utc)
SECRETS = ("987654321", "access-token-value", "refresh-token-value", "Probefirst", "Probelast")


@override_settings(NEW_CLIENT_ENABLED=True, HISTORY_IMPORT_DAILY_ALLOWANCE=None)
class StravaApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("skier")
        self.other = User.objects.create_user("other")
        for user in (self.user, self.other):
            UserProfile.objects.create(user=user, profile_confirmed=True)
        allowed = override_settings(NEW_CLIENT_USER_IDS={self.user.pk, self.other.pk})
        allowed.enable()
        self.addCleanup(allowed.disable)
        patcher = patch("activities.strava_link.sync_user_activities_task.delay")
        self.queue = patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(self.user)

    def link(self, user=None):
        user = user or self.user
        app, _ = SocialApp.objects.get_or_create(provider="strava", name="Strava", client_id="1", secret="s")
        account = SocialAccount.objects.create(
            user=user,
            provider="strava",
            uid=SECRETS[0] if user == self.user else "1",
            extra_data={"firstname": SECRETS[3], "lastname": SECRETS[4], "id": int(SECRETS[0])},
        )
        SocialToken.objects.create(app=app, account=account, token=SECRETS[1], token_secret=SECRETS[2])

    def test_the_answer(self):
        self.link()
        UserProfile.objects.filter(user=self.user).update(last_strava_sync=SYNCED)
        sync_status.listed(self.user.id, 3, {"not_ski": 2, "deleted": 0, "already_imported": 1})
        response = self.client.get(URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "connected": True,
                "can_connect": True,
                "first_import_days": 365,
                "days": 0,
                "removing": False,
                "last_synced": "2026-01-10T12:00:00Z",
                "sync": {
                    "state": "importing",
                    "total": 3,
                    "ok": 0,
                    "failed": 0,
                    "skipped": {"not_ski": 2, "deleted": 0, "already_imported": 1},
                    "reason": None,
                    "resume_at": None,
                },
                "history": None,
                "may_write": False,
                "may_read_private": False,
                "missing": [],
                "has_password": False,
                "can_sign_in": False,
            },
        )
        for secret in SECRETS:
            self.assertNotIn(secret, response.content.decode())

    def test_only_the_own_state(self):
        self.link(self.other)
        sync_status.start(self.other.id, sync_status.LISTING)
        UserProfile.objects.filter(user=self.other).update(last_strava_sync=SYNCED)
        found = self.client.get(URL).json()
        self.assertEqual((found["connected"], found["last_synced"], found["sync"]["state"]), (False, None, "idle"))

    def test_signed_out(self):
        self.assertEqual(Client().get(URL).status_code, 401)
        self.assertEqual(Client().post(SYNC).status_code, 401)
        self.queue.assert_not_called()

    def test_csrf(self):
        self.link()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(SYNC)
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (403, "csrf_failed"))
        self.queue.assert_not_called()

    def test_not_connected(self):
        response = self.client.post(SYNC)
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "not_connected"))
        self.queue.assert_not_called()

    def test_twice_is_one_sync(self):
        self.link()
        first = self.client.post(SYNC)
        self.assertEqual((first.status_code, first.content), (204, b""))
        second = self.client.post(SYNC)
        self.assertEqual(second.status_code, 429)
        self.assertTrue(0 < int(second["Retry-After"]) <= 600)
        self.queue.assert_called_once_with(self.user.id, all=False, update=False)
        self.assertEqual(self.client.get(URL).json()["sync"]["state"], "queued")

    def test_the_current_page_shares_the_limit(self):
        self.link()
        self.client.post(reverse("sync_strava"))
        self.assertEqual(self.client.post(SYNC).status_code, 429)
        self.assertEqual(self.queue.call_count, 1)

    def reconnect(self):
        """ "Connect again" through the real login and callback views; every request to Strava is faked."""
        response = self.client.get(reverse("strava_login"), {"process": "connect", "next": "/app/import"})
        state = parse_qs(urlsplit(response["Location"]).query)["state"][0]
        replies = []
        for payload in (
            {"access_token": "renewed", "refresh_token": "renewed", "expires_in": 3600},
            {"id": int(SECRETS[0]), "firstname": SECRETS[3], "lastname": SECRETS[4]},
        ):
            reply = requests.Response()
            reply.status_code = 200
            reply.headers["content-type"] = "application/json"
            reply._content = json.dumps(payload).encode()
            replies.append(reply)
        with patch("requests.Session.request", side_effect=replies):
            response = self.client.get(reverse("strava_callback"), {"code": "x", "state": state})
        self.assertEqual((response.status_code, response["Location"]), (302, "/app/import"))

    def test_connecting_again_settles_the_failure(self):
        self.link()
        for reason in (sync_status.RECONNECT, sync_status.NOT_CONNECTED):
            with self.subTest(reason):
                sync_status.fail(self.user.id, reason)
                self.assertEqual(self.client.get(URL).json()["sync"]["reason"], reason)
                self.reconnect()
                found = self.client.get(URL).json()
                self.assertEqual(
                    (found["connected"], found["sync"]["state"], found["sync"]["reason"]), (True, "idle", None)
                )
        # As on the current page, nothing is queued for an account that was linked all along
        self.queue.assert_not_called()

    def test_a_failure_after_connecting_again_stays(self):
        self.link()
        self.reconnect()
        sync_status.fail(self.user.id, sync_status.RECONNECT)
        self.assertEqual(self.client.get(URL).json()["sync"]["state"], "failed")

    def test_connecting_again_leaves_other_failures(self):
        self.link()
        sync_status.fail(self.user.id, sync_status.STRAVA_ERROR)
        self.reconnect()
        self.assertEqual(self.client.get(URL).json()["sync"]["reason"], "strava_error")

    def test_broker_down(self):
        self.link()
        self.queue.side_effect = OSError("secret-broker-address")
        with self.assertLogs("api.strava", "ERROR") as logs:
            self.assertEqual(self.client.post(SYNC).status_code, 500)
        self.assertNotIn("secret-broker-address", "".join(logs.output))
        found = self.client.get(URL).json()["sync"]
        self.assertEqual((found["state"], found["reason"]), ("failed", "strava_error"))
        # The allowance came back
        self.queue.side_effect = None
        self.assertEqual(self.client.post(SYNC).status_code, 204)

    def change(self, body, client=None):
        return (client or self.client).patch(URL, body, content_type="application/json")

    def stored(self, user=None):
        return UserProfile.objects.get(user=user or self.user).opt_in_strava_write

    def session_has(self, **entries):
        session = self.client.session
        session.update(entries)
        session.save()

    def test_asking_to_write_only_marks_the_session(self):
        self.link()
        response = self.change({"may_write": True})
        self.assertEqual((response.status_code, response.content), (204, b""))
        self.assertIs(self.client.session["strava_reauth_write_scope"], True)
        self.assertFalse(self.stored())
        self.assertFalse(self.client.get(URL).json()["may_write"])

    def test_switching_off_drops_the_setting_and_both_marks(self):
        self.link()
        self.link(self.other)
        UserProfile.objects.update(opt_in_strava_write=True)
        self.session_has(strava_reauth_needed=True, strava_reauth_write_scope=True, strava_missing=["read", "write"])
        self.assertEqual(self.change({"may_write": False}).status_code, 204)
        self.assertEqual((self.stored(), self.stored(self.other)), (False, True))
        session = self.client.session
        self.assertNotIn("strava_reauth_needed", session)
        self.assertNotIn("strava_reauth_write_scope", session)
        self.assertEqual(self.client.get(URL).json()["missing"], ["read"])
        # Connecting again doesn't ask for writing
        response = self.client.get(reverse("strava_login"), {"process": "connect"})
        self.assertNotIn("activity:write", parse_qs(urlsplit(response["Location"]).query)["scope"][0])

    def private(self, user=None):
        return UserProfile.objects.get(user=user or self.user).strava_read_private

    def test_asking_for_private_activities_only_marks_the_session(self):
        self.assertEqual(self.change({"may_read_private": True}).status_code, 409)
        self.assertNotIn("strava_ask_private", self.client.session)
        self.link()
        self.assertEqual(self.change({"may_read_private": True}).status_code, 204)
        self.assertIs(self.client.session["strava_ask_private"], True)
        self.assertNotIn("strava_reauth_write_scope", self.client.session)
        self.assertFalse(self.private())
        self.assertFalse(self.client.get(URL).json()["may_read_private"])

    def asked_at_strava(self):
        response = self.client.get(reverse("strava_login"), {"process": "connect", "next": "/app/settings/strava"})
        scope = parse_qs(urlsplit(response["Location"]).query)["scope"][0].split(",")
        return "activity:write" in scope, "activity:read_all" in scope

    def test_a_wish_left_by_going_back_is_not_asked_with_the_next(self):
        self.link()
        self.change({"may_read_private": True})
        self.assertEqual(self.asked_at_strava(), (False, True))
        # Back in the browser, without an answer from Strava
        self.change({"may_write": True})
        self.assertEqual(self.asked_at_strava(), (True, False))
        self.change({"may_read_private": True})
        self.assertEqual(self.asked_at_strava(), (False, True))
        self.change({"may_write": True, "may_read_private": True})
        self.assertEqual(self.asked_at_strava(), (True, True))

    def test_the_current_apps_wish_to_write_outlives_another(self):
        self.link()
        self.session_has(strava_reauth_needed=True, strava_reauth_write_scope=True)
        self.change({"may_read_private": True})
        self.assertEqual(self.asked_at_strava(), (True, True))

    def test_each_setting_is_switched_off_alone(self):
        self.link()
        for sent, left in (("may_read_private", (True, False)), ("may_write", (False, True))):
            with self.subTest(sent):
                UserProfile.objects.update(opt_in_strava_write=True, strava_read_private=True)
                self.session_has(
                    strava_ask_private=True, strava_reauth_write_scope=True, strava_missing=["write", "private"]
                )
                self.assertEqual(self.change({sent: False}).status_code, 204)
                self.assertEqual((self.stored(), self.private()), left)
                self.assertEqual((self.stored(self.other), self.private(self.other)), (True, True))
                session = self.client.session
                self.assertEqual(("strava_reauth_write_scope" in session, "strava_ask_private" in session), left)
                self.assertEqual(session["strava_missing"], ["write" if left[0] else "private"])

    def test_missing_private_goes_once_it_is_on(self):
        self.link()
        self.session_has(strava_missing=["private"])
        self.assertEqual(self.client.get(URL).json()["missing"], ["private"])
        UserProfile.objects.filter(user=self.user).update(strava_read_private=True)
        found = self.client.get(URL).json()
        self.assertEqual((found["missing"], found["may_read_private"]), ([], True))

    def test_lost_write_access_is_told_in_every_session(self):
        self.link()
        write_access.lost(self.user.id)
        self.assertEqual(self.client.get(URL).json()["missing"], ["write"])
        another = Client()
        another.force_login(self.user)
        self.assertEqual(another.get(URL).json()["missing"], ["write"])
        another.force_login(self.other)
        self.assertEqual(another.get(URL).json()["missing"], [])
        # Switched off, and gone for good
        self.assertEqual(self.change({"may_write": False}).status_code, 204)
        self.assertEqual(self.client.get(URL).json()["missing"], [])

    def test_with_the_cache_down_the_state_is_answered(self):
        self.link()
        write_access.lost(self.user.id)
        with patch("activities.write_access.cache.get", side_effect=RuntimeError):
            response = self.client.get(URL)
        self.assertEqual((response.status_code, response.json()["missing"]), (200, []))

    def test_without_a_link(self):
        self.session_has(strava_missing=["read"])
        response = self.change({"may_write": True})
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "not_connected"))
        self.assertNotIn("strava_reauth_write_scope", self.client.session)
        self.assertEqual(self.client.get(URL).json()["missing"], [])
        self.assertEqual(self.change({"may_write": False}).status_code, 204)

    def test_changes_that_are_refused(self):
        self.link()
        UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=True)
        for body in (
            {},
            {"may_write": "false"},
            {"may_write": None},
            {"may_write": False, "may_read_private": None},
            {"may_write": False, "user": self.other.pk},
        ):
            with self.subTest(body=body):
                self.assertEqual(self.change(body).status_code, 422)
        self.assertEqual(self.change({"may_write": False}, Client()).status_code, 401)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        response = self.change({"may_write": False}, strict)
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (403, "csrf_failed"))
        self.assertTrue(self.stored())

    def confirm(self, verified=True):
        EmailAddress.objects.create(user=self.user, email="skier@example.test", verified=verified)

    def disconnect(self, client=None):
        with patch("activities.strava_link.disconnect_strava", return_value=True) as revoke:
            response = (client or self.client).delete(URL)
        return response, revoke

    def test_disconnect(self):
        self.link()
        self.link(self.other)
        self.confirm()
        UserProfile.objects.update(opt_in_strava_write=True, strava_read_private=True)
        sync_status.start(self.user.id, sync_status.LISTING)
        self.session_has(strava_ask_private=True)
        self.session_has(strava_reauth_needed=True, strava_reauth_write_scope=True, strava_missing=["read"])
        response, revoke = self.disconnect()
        self.assertEqual((response.status_code, response.json()), (200, {"revoked": True}))
        revoke.assert_called_once()
        self.assertEqual(SocialAccount.objects.get().user, self.other)
        self.assertEqual(SocialToken.objects.get().account.user, self.other)
        self.assertEqual((self.stored(), self.stored(self.other)), (False, True))
        self.assertEqual((self.private(), self.private(self.other)), (False, True))
        for mark in ("strava_reauth_needed", "strava_reauth_write_scope", "strava_ask_private", "strava_missing"):
            self.assertNotIn(mark, self.client.session)
        found = self.client.get(URL).json()
        self.assertEqual((found["connected"], found["sync"]["state"], found["may_write"]), (False, "idle", False))
        self.assertEqual(self.disconnect()[0].json(), {"revoked": None})

    def disconnect_with_days(self):
        with (
            patch("activities.strava_link.disconnect_strava", return_value=True),
            patch("activities.tasks.remove_source_task.delay") as queued,
        ):
            return self.client.delete(f"{URL}?days=true"), queued

    def state(self):
        found = self.client.get(URL).json()
        return found["days"], found["removing"]

    def test_disconnect_keeps_the_days_unless_asked(self):
        self.link()
        self.confirm()
        make_activity(self.user, strava_id=1)
        make_activity(self.other, strava_id=2)
        self.assertEqual(self.state(), (1, False))
        with patch("activities.tasks.remove_source_task.delay") as queued:
            self.disconnect()
        queued.assert_not_called()
        self.assertEqual((self.state(), Activity.objects.count()), ((1, False), 2))

    def test_disconnect_with_the_days(self):
        self.link()
        self.confirm()
        make_activity(self.user, strava_id=1)
        response, queued = self.disconnect_with_days()
        self.assertEqual((response.status_code, response.json()), (200, {"revoked": True}))
        queued.assert_called_once_with(self.user.pk, "strava")
        self.assertEqual((SocialAccount.objects.count(), self.state()), (0, (1, True)))

    def test_the_days_of_a_link_that_is_gone_need_no_way_in(self):
        response, queued = self.disconnect_with_days()
        self.assertEqual((response.status_code, response.json()), (200, {"revoked": None}))
        queued.assert_called_once_with(self.user.pk, "strava")

    def test_nothing_is_queued_when_the_link_stays(self):
        self.link()
        response, queued = self.disconnect_with_days()
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "no_way_in"))
        with patch("activities.strava_link.disconnect", side_effect=strava_link.Busy):
            response, busy = self.disconnect_with_days()
        self.assertEqual(response.status_code, 503)
        queued.assert_not_called()
        busy.assert_not_called()
        self.assertEqual(SocialAccount.objects.count(), 1)

    def test_connecting_again_ends_a_removal_that_waits(self):
        self.confirm()
        make_activity(self.user, strava_id=1)

        def on_the_old_page():
            with patch("activities.strava_link.disconnect_strava", return_value=True):
                self.client.post(reverse("strava-unlink"))

        def at_strava():
            account = self.user.socialaccount_set.get(provider="strava")
            client = MagicMock()
            client.get_athlete.side_effect = AccessUnauthorized()
            with (
                patch("activities.strava_interface.get_access_token", return_value=SECRETS[1]),
                patch("activities.strava_interface._client", return_value=client),
            ):
                tasks.handle_strava_deauthorization_task.run(self.user.id, int(account.uid))

        for how in (self.disconnect, on_the_old_page, at_strava):
            with self.subTest(how=how.__name__):
                self.link()
                self.disconnect_with_days()
                self.assertEqual(self.state(), (1, True))
                self.link()
                how()
                self.assertFalse(SocialAccount.objects.filter(user=self.user).exists())

                tasks.remove_source_task(self.user.pk, "strava")

                self.assertEqual((self.state(), Activity.objects.count()), ((1, False), 1))

    def test_a_removal_that_cannot_be_queued(self):
        self.link()
        self.confirm()
        make_activity(self.user, strava_id=1)
        with (
            patch("activities.strava_link.disconnect_strava", return_value=True),
            patch("activities.tasks.remove_source_task.delay", side_effect=OSError("broker")),
        ):
            response = self.client.delete(f"{URL}?days=true")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (500, "not_removed"))
        self.assertEqual((SocialAccount.objects.count(), self.state()), (0, (1, False)))

    def test_what_the_ways_in_are(self):
        self.confirm(verified=False)
        found = self.client.get(URL).json()
        self.assertEqual((found["has_password"], found["can_sign_in"]), (False, False))
        self.user.set_password("pw-not-a-secret")
        self.user.save()
        EmailAddress.objects.update(verified=True)
        self.client.force_login(self.user)
        found = self.client.get(URL).json()
        self.assertEqual((found["has_password"], found["can_sign_in"]), (True, True))

    def test_without_a_confirmed_address_nothing_changes(self):
        self.link()
        self.confirm(verified=False)
        UserProfile.objects.update(opt_in_strava_write=True)
        response, revoke = self.disconnect()
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "no_way_in"))
        revoke.assert_not_called()
        self.assertEqual((SocialAccount.objects.count(), SocialToken.objects.count(), self.stored()), (1, 1, True))

    def test_busy(self):
        self.session_has(strava_missing=["read"])
        with patch("activities.strava_link.disconnect", side_effect=strava_link.Busy):
            response = self.client.delete(URL)
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (503, "busy"))
        self.assertIn("strava_missing", self.client.session)

    def test_disconnect_refused(self):
        self.link()
        self.confirm()
        self.assertEqual(self.disconnect(Client())[0].status_code, 401)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        response, revoke = self.disconnect(strict)
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (403, "csrf_failed"))
        revoke.assert_not_called()
        self.assertEqual(SocialAccount.objects.count(), 1)

    def unlink(self, data=None, **queued):
        with (
            patch("activities.strava_link.disconnect_strava", return_value=True),
            patch("activities.tasks.remove_source_task.delay", **queued) as delay,
        ):
            return self.client.post(reverse("strava-unlink"), data, follow=True), delay

    @override_settings(NEW_CLIENT_ENABLED=False)
    def test_the_old_page_asks_with_a_ticked_box_only_with_days(self):
        self.link()
        self.confirm()
        page = reverse("strava-connection")
        self.assertNotContains(self.client.get(page), 'name="days"')
        make_activity(self.user, strava_id=1)
        response = self.client.get(page)
        self.assertContains(response, 'name="days" value="1" id="strava-days" checked')
        self.assertContains(response, "Also delete the ski day from Strava")
        self.assertContains(response, "only the last 365 days come back")
        make_activity(self.user, strava_id=2)
        self.assertContains(self.client.get(page), "Also delete the 2 ski days from Strava")

    def test_the_old_page_deletes_the_days_only_when_ticked(self):
        self.confirm()
        make_activity(self.user, strava_id=1)
        self.link()
        _, delay = self.unlink()
        delay.assert_not_called()
        self.assertEqual(self.state(), (1, False))
        self.link()
        response, delay = self.unlink({"days": "1"})
        delay.assert_called_once_with(self.user.pk, "strava")
        self.assertContains(response, "Strava has been unlinked.")
        self.assertEqual(self.state(), (1, True))
        # Unlinked once more and kept: the removal that waits is off
        self.link()
        self.unlink()
        self.assertEqual(self.state(), (1, False))

    def test_the_old_page_says_when_the_days_cannot_be_deleted(self):
        self.confirm()
        make_activity(self.user, strava_id=1)
        self.link()
        response, _ = self.unlink({"days": "1"}, side_effect=ConnectionError)
        self.assertContains(response, "Your ski days from Strava were not deleted")
        self.assertEqual((SocialAccount.objects.count(), self.state()), (0, (1, False)))

    def test_the_old_page_queues_nothing_when_the_link_stays(self):
        self.link()
        _, delay = self.unlink({"days": "1"})
        delay.assert_not_called()
        self.assertEqual(SocialAccount.objects.count(), 1)

    def test_the_old_button_keeps_the_way_in(self):
        self.link()
        with patch("activities.strava_link.disconnect_strava", return_value=True) as revoke:
            response = self.client.post(reverse("strava-unlink"), follow=True)
        self.assertContains(response, "Confirm your email address first")
        revoke.assert_not_called()
        self.assertEqual(SocialAccount.objects.count(), 1)
        self.confirm()
        with patch("activities.strava_link.disconnect", side_effect=strava_link.Busy):
            response = self.client.post(reverse("strava-unlink"), follow=True)
        self.assertContains(response, "try again in a minute")
        with patch("activities.strava_link.disconnect_strava", return_value=False):
            response = self.client.post(reverse("strava-unlink"), follow=True)
        self.assertContains(response, "under My Apps")
        self.assertFalse(SocialAccount.objects.exists())
