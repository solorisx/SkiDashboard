"""GET /api/v1/strava and POST /api/v1/strava/sync. The task is mocked: nothing calls Strava."""

from datetime import datetime, timezone
from unittest.mock import patch

from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from activities import sync_status
from core.models import UserProfile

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
