from datetime import timedelta
from unittest import mock

from allauth.socialaccount.models import SocialAccount
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from activities import sync_status
from core.models import UserProfile
from core.premium import grant_premium, revoke_premium


def make_user(name, with_profile):
    user = User.objects.create_user(username=name, email=f"{name}@example.com", password="x")
    UserProfile.objects.filter(user=user).delete()
    if with_profile:
        UserProfile.objects.create(user=user)
    return User.objects.get(pk=user.pk)


def link_strava(user):
    SocialAccount.objects.create(user=user, provider="strava", uid=f"synthetic-{user.pk}")


class GrantPremiumTests(TestCase):
    def test_grant_without_profile_creates_profile(self):
        user = make_user("noprofile", with_profile=False)
        staff = make_user("staff", with_profile=True)
        before = timezone.now()
        grant_premium(user, source="manual", plan="monthly", granted_by=staff)

        self.assertEqual(UserProfile.objects.filter(user=user).count(), 1)
        profile = UserProfile.objects.get(user=user)
        self.assertTrue(profile.is_premium)
        self.assertEqual(profile.premium_plan, "monthly")
        self.assertEqual(profile.premium_payment_source, "manual")
        self.assertEqual(profile.premium_granted_by, staff)
        self.assertGreaterEqual(profile.premium_expires_at, before + timedelta(days=30))
        self.assertLessEqual(profile.premium_expires_at, timezone.now() + timedelta(days=30))

    def test_grant_with_profile_updates_it(self):
        user = make_user("hasprofile", with_profile=True)
        UserProfile.objects.filter(user=user).update(profile_confirmed=True, language="de")
        grant_premium(user, source="manual", plan="yearly")

        self.assertEqual(UserProfile.objects.filter(user=user).count(), 1)
        profile = UserProfile.objects.get(user=user)
        self.assertTrue(profile.is_premium)
        self.assertEqual(profile.premium_plan, "yearly")
        self.assertTrue(profile.profile_confirmed)
        self.assertEqual(profile.language, "de")

    def test_grant_log_identifies_user_by_pk_only(self):
        user = make_user("logcheck", with_profile=False)
        with self.assertLogs("core.premium", level="INFO") as logs:
            grant_premium(user, source="manual")
        output = "\n".join(logs.output)
        self.assertIn(f"user {user.pk}", output)
        self.assertNotIn(user.email, output)
        self.assertNotIn(user.username, output)

    def grant(self, user):
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            grant_premium(user, source="manual")
        return callbacks

    @mock.patch("activities.tasks.sync_user_activities_task.delay")
    def test_first_grant_with_strava_queues_history_after_commit(self, delay):
        user = make_user("linked", with_profile=True)
        link_strava(user)
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            grant_premium(user, source="manual")
            delay.assert_not_called()

        self.assertEqual(len(callbacks), 1)
        delay.assert_called_once_with(user.id, all=True, update=False)
        self.assertEqual(sync_status.get(user.id)["state"], sync_status.QUEUED)

    @mock.patch("activities.tasks.sync_user_activities_task.delay")
    def test_renewal_while_active_queues_nothing(self, delay):
        user = make_user("renewal", with_profile=True)
        link_strava(user)
        self.grant(user)
        delay.reset_mock()

        self.assertEqual(self.grant(User.objects.get(pk=user.pk)), [])
        delay.assert_not_called()

    @mock.patch("activities.tasks.sync_user_activities_task.delay")
    def test_grant_after_expiry_queues_again(self, delay):
        user = make_user("expired", with_profile=True)
        link_strava(user)
        self.grant(user)
        delay.reset_mock()
        UserProfile.objects.filter(user=user).update(premium_expires_at=timezone.now() - timedelta(days=1))

        self.grant(User.objects.get(pk=user.pk))
        delay.assert_called_once_with(user.id, all=True, update=False)

    @mock.patch("activities.tasks.sync_user_activities_task.delay")
    def test_grant_without_strava_queues_nothing(self, delay):
        user = make_user("unlinked", with_profile=True)

        self.assertEqual(self.grant(user), [])
        delay.assert_not_called()
        self.assertTrue(UserProfile.objects.get(user=user).is_premium)

    @mock.patch("activities.tasks.sync_user_activities_task.delay", side_effect=RuntimeError("broker-detail"))
    def test_queue_error_keeps_grant_and_marks_sync_failed(self, delay):
        user = make_user("brokerdown", with_profile=True)
        link_strava(user)
        with self.assertLogs("core.premium", level="INFO") as logs:
            self.grant(user)

        delay.assert_called_once()
        self.assertTrue(UserProfile.objects.get(user=user).is_premium)
        entry = sync_status.get(user.id)
        self.assertEqual(entry["state"], sync_status.FAILED)
        self.assertEqual(entry["reason"], sync_status.STRAVA_ERROR)
        output = "\n".join(logs.output)
        self.assertIn("RuntimeError", output)
        self.assertNotIn("broker-detail", output)
        self.assertTrue(all(record.exc_info is None for record in logs.records))


class RevokePremiumTests(TestCase):
    def test_revoke_without_profile_is_noop(self):
        user = make_user("noprofile", with_profile=False)
        with self.assertLogs("core.premium", level="INFO") as logs:
            revoke_premium(user)
        self.assertFalse(UserProfile.objects.filter(user=user).exists())
        output = "\n".join(logs.output)
        self.assertIn(f"user {user.pk}", output)
        self.assertNotIn(user.email, output)
        self.assertNotIn(user.username, output)

    def test_revoke_premium_user(self):
        user = make_user("premium", with_profile=True)
        grant_premium(user, source="manual")
        user = User.objects.get(pk=user.pk)
        revoke_premium(user)

        profile = UserProfile.objects.get(user=user)
        self.assertFalse(profile.is_premium)
        self.assertIsNone(profile.premium_expires_at)


class MembershipAdminTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username="staffer", email="staffer@example.com", password="x", is_staff=True
        )
        self.client.force_login(self.staff)
        self.target = make_user("target", with_profile=False)

    def post(self, **data):
        return self.client.post(reverse("membership_admin"), {"user_id": self.target.pk, **data})

    def test_grant_for_user_without_profile_redirects(self):
        response = self.post(action="grant", plan="yearly")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(UserProfile.objects.get(user=self.target).is_premium)

    def test_revoke_for_user_without_profile_redirects(self):
        response = self.post(action="revoke")
        self.assertEqual(response.status_code, 302)
        self.assertFalse(UserProfile.objects.filter(user=self.target).exists())
