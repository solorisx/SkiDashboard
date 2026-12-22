"""The sync status partial, the pages that show it, and where "Sync now" returns to."""

from datetime import datetime
from datetime import timezone as dt_timezone
from unittest import mock

from allauth.socialaccount.models import SocialAccount, SocialApp
from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from activities import sync_status
from activities.tests.test_dashboard import make_activity
from core.models import UserProfile

SCRIPT = "js/components/sync-status.js"
PAGES = ("home", "activity_list", "strava-connection")
RETURN_TO = {"home": "home", "activity_list": "activities", "strava-connection": "strava"}


class SyncUiBase(TestCase):
    def setUp(self):
        cache.clear()
        # The Strava page's "Connect Strava" button needs a configured app
        SocialApp.objects.create(provider="strava", name="strava", client_id="1", secret="s")
        self.user = User.objects.create_user("skier", "s@example.com", "pw")
        self.profile = UserProfile.objects.create(user=self.user, profile_confirmed=True)
        self.client.force_login(self.user)

    def connect(self):
        SocialAccount.objects.create(user=self.user, provider="strava", uid="1")

    def page(self, name):
        response = self.client.get(reverse(name))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()


class PartialTests(SyncUiBase):
    def assert_partial(self, name):
        html = self.page(name)
        self.assertEqual(html.count("data-status-url="), 1, name)
        self.assertIn(f'data-status-url="{reverse("sync_status")}"', html)
        self.assertRegex(html, r'data-reconnect-url="/accounts/strava/login/\?[^"]*process=connect')
        self.assertIn(f'action="{reverse("sync_strava")}"', html)
        self.assertIn(f'name="return_to" value="{RETURN_TO[name]}"', html)
        self.assertEqual(html.count(f'action="{reverse("sync_strava")}"'), 1, name)
        self.assertIn(SCRIPT, html)

    def test_connected_pages_render_it(self):
        self.connect()
        for name in PAGES:
            with self.subTest(page=name):
                self.assert_partial(name)

    def test_dashboard_with_activities_renders_it(self):
        self.connect()
        make_activity(self.user, timezone.now(), 1)
        self.assert_partial("home")

    def test_shows_last_sync_in_the_users_time_zone(self):
        self.connect()
        UserProfile.objects.filter(user=self.user).update(
            timezone="Europe/Zurich", last_strava_sync=datetime(2026, 2, 10, 10, 5, tzinfo=dt_timezone.utc)
        )
        for name in PAGES:
            with self.subTest(page=name):
                self.assertIn("Last synced 10 Feb 2026, 11:05", self.page(name))

    def test_reconnect_returns_to_the_current_page(self):
        self.connect()
        for name in PAGES:
            with self.subTest(page=name):
                url = f'{reverse("strava_login")}?process=connect&amp;next={reverse(name)}'
                self.assertIn(f'data-reconnect-url="{url}"', self.page(name))

    def test_passes_the_users_time_zone_to_the_script(self):
        self.connect()
        UserProfile.objects.filter(user=self.user).update(timezone="Europe/Zurich")
        for name in PAGES:
            with self.subTest(page=name):
                self.assertIn('data-time-zone="Europe/Zurich"', self.page(name))

    def test_never_synced(self):
        self.connect()
        self.assertIn("Not synced yet", self.page("home"))

    def test_not_connected_has_no_partial_and_no_script(self):
        for name in PAGES:
            with self.subTest(page=name):
                html = self.page(name)
                self.assertNotIn("data-sync-status", html)
                self.assertNotIn(SCRIPT, html)
                self.assertNotIn(reverse("sync_strava"), html)

    def test_script_never_inserts_html(self):
        source = (settings.BASE_DIR / "static" / SCRIPT).read_text()
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
            self.assertNotIn(sink, source)


class ReturnToTests(SyncUiBase):
    TARGETS = {"home": "home", "activities": "activity_list", "strava": "strava-connection"}
    OUTSIDE = (None, "", "activity_list", "/activities/", "https://evil.example/", "//evil.example")

    def post(self, return_to):
        data = {} if return_to is None else {"return_to": return_to}
        return self.client.post(reverse("sync_strava"), data)

    def assert_targets(self):
        cases = list(self.TARGETS.items()) + [(value, "home") for value in self.OUTSIDE]
        for return_to, name in cases:
            with self.subTest(return_to=return_to):
                cache.clear()
                self.assertRedirects(self.post(return_to), reverse(name), fetch_redirect_response=False)

    def test_after_queuing(self):
        self.connect()
        with mock.patch("activities.views.sync.sync_user_new_activities_task.delay"):
            self.assert_targets()

    def test_after_a_queuing_failure(self):
        self.connect()
        with (
            mock.patch("activities.views.sync.sync_user_new_activities_task.delay", side_effect=OSError("down")),
            self.assertLogs("activities.views.sync", "ERROR"),
        ):
            self.assert_targets()

    def test_when_rate_limited(self):
        self.connect()
        with mock.patch("activities.views.sync.hit", return_value=mock.Mock(allowed=False)):
            with mock.patch("activities.views.sync.wait_text", return_value="a while"):
                self.assert_targets()

    def test_when_not_connected(self):
        self.assert_targets()


class QueuedStateTests(SyncUiBase):
    def setUp(self):
        super().setUp()
        self.connect()

    def post(self, side_effect):
        with mock.patch("activities.views.sync.sync_user_new_activities_task.delay", side_effect=side_effect):
            self.client.post(reverse("sync_strava"))

    def test_queued_is_written_before_the_task_is_queued(self):
        seen = []
        self.post(lambda *a, **k: seen.append(sync_status.get(self.user.id)["state"]))
        self.assertEqual(seen, ["queued"])

    def test_a_fast_finish_is_not_overwritten(self):
        nothing = {"not_ski": 0, "deleted": 0, "already_imported": 0}
        self.post(lambda *a, **k: sync_status.listed(self.user.id, 0, nothing))
        self.assertEqual(sync_status.get(self.user.id)["state"], "done")

    def test_a_queuing_failure_is_failed(self):
        with self.assertLogs("activities.views.sync", "ERROR"):
            self.post(OSError("down"))
        status = sync_status.get(self.user.id)
        self.assertEqual((status["state"], status["reason"]), ("failed", "strava_error"))


class UnlockedWriteTests(SyncUiBase):
    def test_start_and_listed_do_not_wait_for_the_import_lock(self):
        with mock.patch("activities.sync_status.lock_user_imports") as lock:
            sync_status.start(self.user.id, "queued")
            self.assertEqual(sync_status.get(self.user.id)["state"], "queued")
            sync_status.listed(self.user.id, 2, {"not_ski": 1, "deleted": 0, "already_imported": 0})
            self.assertEqual(sync_status.get(self.user.id)["total"], 2)
        lock.assert_not_called()

    def test_other_writes_keep_the_lock(self):
        with mock.patch("activities.sync_status.lock_user_imports") as lock:
            sync_status.advance(self.user.id, ok=1)
            sync_status.waiting(self.user.id, 60)
            sync_status.fail(self.user.id, "strava_error")
        self.assertEqual(lock.call_count, 3)

    def test_a_failing_plain_write_is_swallowed(self):
        with (
            mock.patch("activities.sync_status.cache.set", side_effect=RuntimeError("db")),
            self.assertLogs("activities.sync_status", "WARNING"),
        ):
            sync_status.start(self.user.id, "queued")
