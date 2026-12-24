"""activities.strava_link: the state of a user's link and queueing a sync. Nothing here calls Strava."""

from datetime import datetime, timedelta, timezone
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from allauth.socialaccount.models import SocialAccount, SocialApp
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from activities import strava_link, sync_status
from core.models import UserProfile
from core.ratelimit import hit

SYNCED = datetime(2026, 1, 10, 12, tzinfo=timezone.utc)


class StravaLinkTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("skier")
        self.profile = UserProfile.objects.create(user=self.user)

    def request(self, user=None):
        request = RequestFactory().get("/")
        request.user = user or self.user
        return request

    def link(self, user=None):
        user = user or self.user
        SocialAccount.objects.create(user=user, provider="strava", uid=f"athlete-{user.pk}")

    def test_without_a_link_or_an_app(self):
        found = strava_link.state(self.request())
        self.assertEqual((found["connected"], found["can_connect"], found["last_synced"]), (False, False, None))
        self.assertEqual((found["sync"]["state"], found["history"]), ("idle", None))

    def test_linked_without_an_app_still_has_a_state(self):
        self.link()
        UserProfile.objects.filter(user=self.user).update(last_strava_sync=SYNCED)
        sync_status.start(self.user.id, sync_status.LISTING)
        found = strava_link.state(self.request())
        self.assertEqual((found["connected"], found["can_connect"], found["last_synced"]), (True, False, SYNCED))
        self.assertEqual(found["sync"]["state"], "listing")

    def test_can_connect_with_an_app(self):
        SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        self.assertTrue(strava_link.can_connect(self.request()))

    @override_settings(FREE_TIER_MAX_SYNC_DAYS=365, HISTORY_IMPORT_DAILY_ALLOWANCE=None)
    def test_first_import_days(self):
        self.assertEqual(strava_link.first_import_days(self.profile), 365)
        self.assertEqual(strava_link.first_import_days(None), 365)
        with override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=50):
            self.assertIsNone(strava_link.first_import_days(self.profile))
        self.profile.is_premium = True
        self.assertIsNone(strava_link.first_import_days(self.profile))
        self.profile.premium_expires_at = SYNCED - timedelta(days=1)
        self.assertEqual(strava_link.first_import_days(self.profile), 365)

    def test_queued_before_the_task_is(self):
        seen = []
        delay = mock.Mock(side_effect=lambda *args, **kwargs: seen.append(sync_status.get(self.user.id)["state"]))
        strava_link.queue_sync(self.user.id, hit("strava_sync", self.user), delay)
        delay.assert_called_once_with(self.user.id, all=False, update=False)
        self.assertEqual(seen, ["queued"])

    def test_broker_down_gives_the_allowance_back(self):
        with mock.patch("activities.strava_link.sync_user_activities_task.delay", side_effect=OSError("down")):
            with self.assertRaises(OSError):
                strava_link.queue_sync(self.user.id, hit("strava_sync", self.user))
        found = sync_status.get(self.user.id)
        self.assertEqual((found["state"], found["reason"]), ("failed", "strava_error"))
        self.assertTrue(hit("strava_sync", self.user).allowed)

    def test_the_connect_link_comes_back_to_the_import_screen(self):
        """The link of the new client's button. The redirect is only read, never followed."""
        SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        self.client.force_login(self.user)
        response = self.client.get(reverse("strava_login"), {"process": "connect", "next": "/app/import"})
        self.assertEqual(response.status_code, 302)
        state_id = parse_qs(urlsplit(response["Location"]).query)["state"][0]
        stashed = self.client.session["socialaccount_states"][state_id][0]
        self.assertEqual((stashed["process"], stashed["next"]), ("connect", "/app/import"))
