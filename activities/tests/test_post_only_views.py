"""Destructive and expensive views accept POST only and keep CSRF + authorisation (issue #17)."""

from datetime import date, datetime
from datetime import timezone as dt_timezone
from unittest import mock

from allauth.socialaccount.models import SocialAccount
from django.contrib.auth.models import User
from django.test import Client, TestCase

from activities.models import Activity, ActivityParserProfile
from activities.tests.test_dashboard import make_activity
from core.models import UserProfile
from cost.models import SeasonPass

WHEN = datetime(2026, 2, 10, 10, tzinfo=dt_timezone.utc)


class PostOnlyViewsBase(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user("staff", "staff@example.com", "pw", is_staff=True, is_superuser=True)
        self.user = User.objects.create_user("owner", "owner@example.com", "pw")
        self.other = User.objects.create_user("other", "other@example.com", "pw")
        for u in (self.staff, self.user, self.other):
            # Premium for everybody so the ownership check (404), not the premium gate, is exercised.
            UserProfile.objects.create(user=u, profile_confirmed=True, is_premium=True, premium_expires_at=None)
        self.activity = make_activity(self.user, WHEN, 1001)
        self.staff_activity = make_activity(self.staff, WHEN, 1002)
        self.other_activity = make_activity(self.other, WHEN, 1003)
        self.season_pass = SeasonPass.objects.create(
            user=self.user, valid_from=date(2025, 11, 1), valid_until=date(2026, 4, 30), price=500
        )

        patchers = {
            "sync_task": mock.patch("activities.views.sync.sync_user_new_activities_task"),
            "parse_activity": mock.patch("activities.views.sync.parse_strava_activity"),
            "init_networks": mock.patch("core.views.init_networks"),
            "update_pistes": mock.patch("osm.views.update_piste_segments_task"),
            "requests_post": mock.patch("activities.views.webhook.requests.post"),
        }
        self.mocks = {}
        for name, patcher in patchers.items():
            self.mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)

    def assert_no_side_effects(self):
        for name, m in self.mocks.items():
            m.assert_not_called()


class GetIsRejectedTests(PostOnlyViewsBase):
    def test_get_returns_405_and_changes_nothing(self):
        urls = {
            self.staff: [
                "/activities/sync_strava/",
                "/activities/sync_strava_all/",
                "/activities/reprocess_all/",
                "/activities/reset_all",
                f"/activities/{self.staff_activity.id}/reprocess/",
                "/init_networks/",
                "/activities/strava/webhook/subscribe/",
                "/osm/admin/update_segments/",
            ],
            self.user: [f"/cost/delete_season_pass/{self.season_pass.id}/"],
        }
        activities = Activity.objects.count()
        passes = SeasonPass.objects.count()
        for user, paths in urls.items():
            self.client.force_login(user)
            for path in paths:
                with self.subTest(path=path):
                    self.assertEqual(self.client.get(path).status_code, 405)
        self.assertEqual(Activity.objects.count(), activities)
        self.assertEqual(SeasonPass.objects.count(), passes)
        self.assert_no_side_effects()


class PostWorksTests(PostOnlyViewsBase):
    def test_sync_strava_queues_task_and_redirects_home(self):
        SocialAccount.objects.create(user=self.user, provider="strava", uid="1")
        self.client.force_login(self.user)
        resp = self.client.post("/activities/sync_strava/")
        self.assertRedirects(resp, "/home/", fetch_redirect_response=False)
        self.mocks["sync_task"].delay.assert_called_once_with(self.user.id, all=False, update=False)
        self.assertIn("Strava sync started", [str(m) for m in resp.wsgi_request._messages][0])

    def test_sync_strava_without_strava_account_does_not_queue(self):
        self.client.force_login(self.user)
        resp = self.client.post("/activities/sync_strava/")
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], "/home/")
        self.mocks["sync_task"].delay.assert_not_called()
        self.assertIn("Connect your Strava account", str([str(m) for m in resp.wsgi_request._messages]))

    def test_sync_strava_queue_failure_shows_message(self):
        SocialAccount.objects.create(user=self.user, provider="strava", uid="1")
        self.mocks["sync_task"].delay.side_effect = RuntimeError("broker down")
        self.client.force_login(self.user)
        resp = self.client.post("/activities/sync_strava/")
        self.assertRedirects(resp, "/home/", fetch_redirect_response=False)
        self.assertIn("Could not start", str([str(m) for m in resp.wsgi_request._messages]))

    def test_sync_strava_all_and_reprocess_all_flags(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post("/activities/sync_strava_all/").status_code, 200)
        self.mocks["sync_task"].delay.assert_called_with(self.staff.id, all=True, update=False)
        self.assertEqual(self.client.post("/activities/reprocess_all/").status_code, 200)
        self.mocks["sync_task"].delay.assert_called_with(self.staff.id, all=True, update=True)
        self.assertEqual(self.mocks["sync_task"].delay.call_count, 2)

    def test_reset_all_deletes_only_callers_activities(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post("/activities/reset_all").status_code, 200)
        self.assertFalse(Activity.objects.filter(user=self.staff).exists())
        self.assertTrue(Activity.objects.filter(user=self.user).exists())
        self.assertTrue(Activity.objects.filter(user=self.other).exists())

    def test_delete_season_pass(self):
        self.client.force_login(self.user)
        resp = self.client.post(f"/cost/delete_season_pass/{self.season_pass.id}/")
        self.assertRedirects(resp, "/cost/home/", fetch_redirect_response=False)
        self.assertFalse(SeasonPass.objects.filter(id=self.season_pass.id).exists())

    def test_reprocess_activity(self):
        self.client.force_login(self.user)
        resp = self.client.post(f"/activities/{self.activity.id}/reprocess/")
        self.assertRedirects(resp, f"/activities/{self.activity.id}/", fetch_redirect_response=False)
        self.mocks["parse_activity"].assert_called_once()

    def test_init_networks_and_update_segments(self):
        self.client.force_login(self.staff)
        self.client.post("/init_networks/")
        self.mocks["init_networks"].assert_called_once()
        self.client.post("/osm/admin/update_segments/")
        self.mocks["update_pistes"].delay.assert_called_once_with(None)

    def test_subscribe_post_is_not_rejected(self):
        # Only the method restriction is owned here; the view body belongs to #13.
        self.client.force_login(self.staff)
        self.assertNotEqual(self.client.post("/activities/strava/webhook/subscribe/").status_code, 405)


class CsrfTests(PostOnlyViewsBase):
    def test_post_without_csrf_token_is_forbidden(self):
        SocialAccount.objects.create(user=self.user, provider="strava", uid="1")
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.staff)
        self.assertEqual(client.post("/activities/reset_all").status_code, 403)
        self.assertEqual(Activity.objects.filter(user=self.staff).count(), 1)
        client.force_login(self.user)
        self.assertEqual(client.post(f"/cost/delete_season_pass/{self.season_pass.id}/").status_code, 403)
        self.assertTrue(SeasonPass.objects.filter(id=self.season_pass.id).exists())
        self.assertEqual(client.post("/activities/sync_strava/").status_code, 403)
        self.assert_no_side_effects()


class AuthorisationTests(PostOnlyViewsBase):
    def test_non_staff_cannot_post_to_staff_views(self):
        self.client.force_login(self.user)
        for path in [
            "/activities/sync_strava_all/",
            "/activities/reprocess_all/",
            "/activities/reset_all",
            "/init_networks/",
            "/activities/strava/webhook/subscribe/",
            "/osm/admin/update_segments/",
        ]:
            with self.subTest(path=path):
                resp = self.client.post(path)
                self.assertEqual(resp.status_code, 302)
                self.assertIn("/admin/login/", resp["Location"])
        self.assertEqual(Activity.objects.count(), 3)
        self.assert_no_side_effects()

    def test_other_users_objects_return_404(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(f"/activities/{self.activity.id}/reprocess/").status_code, 404)
        self.assertEqual(self.client.post(f"/cost/delete_season_pass/{self.season_pass.id}/").status_code, 404)
        self.assertTrue(SeasonPass.objects.filter(id=self.season_pass.id).exists())
        self.mocks["parse_activity"].assert_not_called()

    def test_anonymous_post_redirects_to_login(self):
        for path in ["/activities/sync_strava/", f"/activities/{self.activity.id}/reprocess/"]:
            resp = self.client.post(path)
            self.assertEqual(resp.status_code, 302)
            self.assertIn("login", resp["Location"])
        self.assert_no_side_effects()


class TemplateTests(PostOnlyViewsBase):
    def test_home_sync_now_is_post_form(self):
        user = User.objects.create_user("fresh", "fresh@example.com", "pw")
        UserProfile.objects.create(user=user, profile_confirmed=True)
        SocialAccount.objects.create(user=user, provider="strava", uid="2")
        self.client.force_login(user)
        html = self.client.get("/home/").content.decode()
        self.assertIn('action="/activities/sync_strava/"', html)
        self.assertIn('method="post"', html)
        self.assertIn("csrfmiddlewaretoken", html)
        self.assertNotIn('href="/activities/sync_strava/"', html)

    def test_profiling_detail_reprocess_is_post_form(self):
        ActivityParserProfile.objects.create(
            activity=self.staff_activity,
            version=self.staff_activity.version,
            operation="op",
            call_count=1,
            total_time=1.0,
            avg_time=1.0,
            max_time=1.0,
            min_time=1.0,
        )
        self.client.force_login(self.staff)
        html = self.client.get(f"/activities/admin/profiling/{self.staff_activity.id}/").content.decode()
        reprocess = f"/activities/{self.staff_activity.id}/reprocess/"
        self.assertIn(f'action="{reprocess}"', html)
        self.assertIn("csrfmiddlewaretoken", html)
        self.assertNotIn(f'href="{reprocess}"', html)

    def test_strava_admin_has_subscribe_post_form(self):
        self.client.force_login(self.staff)
        html = self.client.get("/activities/admin/").content.decode()
        self.assertIn('action="/activities/strava/webhook/subscribe/"', html)
        self.assertNotIn('href="/activities/strava/webhook/subscribe/"', html)
