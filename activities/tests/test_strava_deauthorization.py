from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from celery.exceptions import Retry
from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point
from django.test import TestCase
from django.utils import timezone
from stravalib.exc import AccessUnauthorized, Fault, ObjectNotFound
from stravalib.model import DetailedActivity

from activities.models import Activity
from core.models import UserProfile
from activities.tasks import (
    DEAUTH_MAX_RETRIES,
    handle_strava_deauthorization_task,
    iter_strava_users,
    remove_non_ski_activity_task,
)

User = get_user_model()
OWNER_ID = 111


def make_activity(user, strava_id):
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


class DeauthorizationTaskTests(TestCase):
    def setUp(self):
        self.app = SocialApp.objects.create(provider="strava", name="strava", client_id="1", secret="s")
        self.user = User.objects.create_user("skier", "skier@example.com")
        self.account = SocialAccount.objects.create(user=self.user, provider="strava", uid=str(OWNER_ID))
        self.token = SocialToken.objects.create(
            app=self.app, account=self.account, token="access-1", token_secret="refresh-1"
        )
        self.activity = make_activity(self.user, 5)
        self.client_mock = mock.Mock()
        patches = [
            mock.patch("activities.strava_interface.get_access_token", return_value="access-1"),
            mock.patch("activities.strava_interface._client", return_value=self.client_mock),
        ]
        self.get_token = patches[0].start()
        patches[1].start()
        for patcher in patches:
            self.addCleanup(patcher.stop)

    def run_task(self, **kwargs):
        return handle_strava_deauthorization_task.run(self.user.id, OWNER_ID, **kwargs)

    def assert_link_kept(self):
        self.assertTrue(SocialAccount.objects.filter(pk=self.account.pk).exists())
        self.assertTrue(SocialToken.objects.filter(pk=self.token.pk).exists())

    def assert_activities_kept(self):
        self.assertEqual(Activity.objects.filter(user=self.user).count(), 1)

    def test_unauthorized_removes_link_and_token_but_keeps_activities(self):
        self.client_mock.get_athlete.side_effect = AccessUnauthorized("401")
        other = User.objects.create_user("other", "other@example.com")
        for user in (self.user, other):
            UserProfile.objects.create(user=user, strava_read_private=True)
        self.run_task()
        self.assertFalse(SocialAccount.objects.filter(pk=self.account.pk).exists())
        self.assertFalse(SocialToken.objects.filter(pk=self.token.pk).exists())
        self.assertEqual(
            list(UserProfile.objects.filter(strava_read_private=True).values_list("user", flat=True)), [other.pk]
        )
        self.assertNotIn(self.user, iter_strava_users())
        self.assert_activities_kept()
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def test_refresh_fault_counts_as_revoked(self):
        for status in (400, 401):
            with self.subTest(status=status):
                self.get_token.side_effect = Fault("rejected", response=SimpleNamespace(status_code=status))
                self.run_task()
                self.assertFalse(SocialAccount.objects.filter(pk=self.account.pk).exists())
                self.assert_activities_kept()
                self.account = SocialAccount.objects.create(user=self.user, provider="strava", uid=str(OWNER_ID))
                self.token = SocialToken.objects.create(
                    app=self.app, account=self.account, token="access-1", token_secret="refresh-1"
                )

    def test_refresh_answer_decides_between_the_link_and_our_app(self):
        def fault(status, resource):
            errors = [{"resource": resource, "field": "x", "code": "invalid"}]
            return Fault("refused", response=SimpleNamespace(status_code=status, json=lambda: {"errors": errors}))

        for status in (400, 401):
            with self.subTest(status=status):
                self.get_token.side_effect = fault(status, "Application")
                with mock.patch.object(handle_strava_deauthorization_task, "retry", side_effect=Retry()) as retry:
                    with self.assertRaises(Retry):
                        self.run_task()
                self.assertEqual(retry.call_args.kwargs["kwargs"]["_errors"], 1)
                self.assert_link_kept()
        self.get_token.side_effect = fault(400, "RefreshToken")
        self.run_task()
        self.assertFalse(SocialAccount.objects.filter(pk=self.account.pk).exists())

    def test_refresh_server_error_or_forbidden_keeps_the_link_and_retries(self):
        for status in (500, 403, None):
            with self.subTest(status=status):
                response = SimpleNamespace(status_code=status) if status else None
                self.get_token.side_effect = Fault("failed", response=response)
                with mock.patch.object(handle_strava_deauthorization_task, "retry", side_effect=Retry()) as retry:
                    with self.assertRaises(Retry):
                        self.run_task()
                retry.assert_called_once()
                self.assert_link_kept()

    def test_working_token_removes_nothing(self):
        self.client_mock.get_athlete.return_value = SimpleNamespace(id=OWNER_ID)
        self.run_task()
        self.assert_link_kept()
        self.assert_activities_kept()

    def test_missing_account_or_token_is_a_no_op(self):
        handle_strava_deauthorization_task.run(self.user.id, 999)
        self.assert_link_kept()
        self.token.delete()
        self.run_task()
        self.assertTrue(SocialAccount.objects.filter(pk=self.account.pk).exists())
        self.get_token.assert_not_called()

    def test_account_of_another_user_is_not_touched(self):
        other = User.objects.create_user("other", "other@example.com")
        handle_strava_deauthorization_task.run(other.id, OWNER_ID)
        self.assert_link_kept()

    def test_reconnect_during_the_check_keeps_the_new_link(self):
        def reconnect_then_reject(*args, **kwargs):
            SocialToken.objects.filter(pk=self.token.pk).update(token="access-2")
            raise AccessUnauthorized("401")

        self.client_mock.get_athlete.side_effect = reconnect_then_reject
        UserProfile.objects.create(user=self.user, strava_read_private=True)
        self.run_task()
        self.assert_link_kept()
        self.assertTrue(UserProfile.objects.get(user=self.user).strava_read_private)
        self.assertEqual(SocialToken.objects.get(pk=self.token.pk).token, "access-2")

    def test_other_errors_retry_and_remove_nothing(self):
        self.client_mock.get_athlete.side_effect = Fault("500 Server Error")
        with mock.patch.object(handle_strava_deauthorization_task, "retry", side_effect=Retry()) as retry:
            with self.assertRaises(Retry):
                self.run_task()
        self.assertEqual(retry.call_args.kwargs["countdown"], 300)
        self.assertEqual(retry.call_args.kwargs["kwargs"]["_errors"], 1)
        self.assert_link_kept()

    def test_network_error_during_refresh_retries(self):
        self.get_token.side_effect = ConnectionError("down")
        with mock.patch.object(handle_strava_deauthorization_task, "retry", side_effect=Retry()) as retry:
            with self.assertRaises(Retry):
                self.run_task()
        retry.assert_called_once()
        self.assert_link_kept()

    def test_gives_up_after_the_retry_limit(self):
        self.client_mock.get_athlete.side_effect = Fault("500 Server Error")
        with mock.patch.object(handle_strava_deauthorization_task, "retry", side_effect=Retry()) as retry:
            self.run_task(_errors=DEAUTH_MAX_RETRIES)
        retry.assert_not_called()
        self.assert_link_kept()

    def test_rate_limited_check_is_deferred_not_counted_as_an_error(self):
        fault = Fault("429", response=SimpleNamespace(status_code=429))
        self.client_mock.get_athlete.side_effect = fault
        with mock.patch.object(handle_strava_deauthorization_task, "retry", side_effect=Retry()) as retry:
            with mock.patch("activities.tasks.strava_quota.mark_exhausted"):
                handle_strava_deauthorization_task.push_request(called_directly=False, retries=0)
                try:
                    with self.assertRaises(Retry):
                        self.run_task()
                finally:
                    handle_strava_deauthorization_task.pop_request()
        self.assertEqual(retry.call_args.kwargs["kwargs"]["_deferrals"], 1)
        self.assertEqual(retry.call_args.kwargs["kwargs"]["_errors"], 0)
        self.assert_link_kept()

    def test_rate_limited_refresh_is_not_treated_as_revoked(self):
        self.get_token.side_effect = Fault("429", response=SimpleNamespace(status_code=429))
        with self.assertRaises(Fault):
            self.run_task()
        self.assert_link_kept()


class RemoveNonSkiActivityTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("skier", "skier@example.com")
        self.activity = make_activity(self.user, 5)

    def run_task(self, strava_type=None, error=None):
        if error:
            patch = mock.patch("activities.tasks.load_activity", side_effect=error)
        else:
            strava_activity = DetailedActivity.model_validate({"id": 5, "type": strava_type})
            patch = mock.patch("activities.tasks.load_activity", return_value=strava_activity)
        with patch:
            remove_non_ski_activity_task.run(self.user.id, 5)

    def test_activity_gone_from_strava_is_deleted_locally(self):
        self.run_task(error=ObjectNotFound("404"))
        self.assertFalse(Activity.objects.filter(pk=self.activity.pk).exists())

    def test_non_ski_type_deletes_the_local_activity(self):
        self.run_task("Run")
        self.assertFalse(Activity.objects.filter(pk=self.activity.pk).exists())

    def test_still_alpine_ski_keeps_the_activity(self):
        self.run_task("AlpineSki")
        self.assertTrue(Activity.objects.filter(pk=self.activity.pk).exists())

    def test_only_the_owners_activity_is_deleted(self):
        other = User.objects.create_user("other", "other@example.com")
        theirs = make_activity(other, 6)
        self.run_task("Run")
        self.assertTrue(Activity.objects.filter(pk=theirs.pk).exists())
