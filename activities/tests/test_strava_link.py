"""activities.strava_link: the state of a user's link and queueing a sync. Nothing here calls Strava."""

import json
import logging
from datetime import datetime, timedelta, timezone
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import requests
from allauth.socialaccount.models import SocialAccount, SocialApp
from django.contrib.auth.models import AnonymousUser, User
from django.core.cache import cache
from django.template.loader import render_to_string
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
        request.session = {}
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


READ = "read,activity:read"
WRITE = "read,activity:read,activity:write"
ATHLETE = 987654321


@override_settings(NEW_CLIENT_ENABLED=True)
class GrantedPermissionTests(TestCase):
    """The real login and callback views; every request to Strava is faked."""

    def setUp(self):
        cache.clear()
        SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        self.user = self.make_user("skier")
        self.queue = self.patch("activities.signals.queue_first_import")
        # Signing in can send a mail, which needs no broker here
        self.patch("core.tasks.send_email_async.delay")

    def patch(self, target):
        patcher = mock.patch(target)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def make_user(self, name, writes=False):
        user = User.objects.create_user(name, f"{name}@example.test", "pw-not-a-secret")
        UserProfile.objects.create(user=user, profile_confirmed=True, opt_in_strava_write=writes)
        return user

    def link(self, user, athlete=ATHLETE):
        SocialAccount.objects.create(user=user, provider="strava", uid=str(athlete))

    def writes(self, user=None):
        return UserProfile.objects.get(user=user or self.user).opt_in_strava_write

    def ask_to_write(self):
        session = self.client.session
        session["strava_reauth_write_scope"] = True
        session.save()

    def start(self, process="connect"):
        """To Strava: the scopes asked for, and the state to come back with. The redirect is never followed."""
        response = self.client.get(reverse("strava_login"), {"process": process, "next": "/app/settings/strava"})
        asked = parse_qs(urlsplit(response["Location"]).query)
        return asked["scope"][0].split(","), asked["state"][0]

    def back(self, scope, process="connect", athlete=ATHLETE):
        """Out to Strava and back, granting ``scope`` (None: the address carries none)."""
        state = self.start(process)[1]
        replies = []
        for payload in (
            {"access_token": "access-value", "refresh_token": "refresh-value", "expires_in": 3600},
            {"id": athlete, "firstname": "Probe", "lastname": "Person"},
        ):
            reply = requests.Response()
            reply.status_code = 200
            reply.headers["content-type"] = "application/json"
            reply._content = json.dumps(payload).encode()
            replies.append(reply)
        query = {"code": "x", "state": state, **({} if scope is None else {"scope": scope})}
        with mock.patch("requests.Session.request", side_effect=replies):
            response = self.client.get(reverse("strava_callback"), query)
        self.assertEqual(response.status_code, 302)

    def missing(self):
        return self.client.session.get("strava_missing")

    def test_asked_and_granted_switches_on(self):
        self.client.force_login(self.user)
        self.link(self.user)
        self.ask_to_write()
        self.assertIn("activity:write", self.start()[0])
        self.back(WRITE)
        self.assertTrue(self.writes())
        self.assertIsNone(self.missing())

    def test_not_granted_is_off_and_not_asked_again(self):
        self.client.force_login(self.user)
        self.link(self.user)
        for scope, missing in ((READ, ["write"]), (None, ["write"]), ("read", ["read", "write"])):
            with self.subTest(scope=scope):
                UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=True)
                self.ask_to_write()
                self.back(scope)
                self.assertFalse(self.writes())
                self.assertEqual(self.missing(), missing)
                self.assertNotIn("activity:write", self.start()[0])

    def test_cancelled_at_strava_switches_nothing_on(self):
        self.client.force_login(self.user)
        self.link(self.user)
        self.ask_to_write()
        state = self.start()[1]
        response = self.client.get(reverse("strava_callback"), {"error": "access_denied", "state": state})
        self.assertRedirects(response, reverse("socialaccount_login_cancelled"))
        self.assertFalse(self.writes())

    def test_granted_without_having_asked_changes_nothing(self):
        self.client.force_login(self.user)
        self.link(self.user)
        self.back(WRITE)
        self.assertFalse(self.writes())
        UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=True)
        self.back(WRITE)
        self.assertTrue(self.writes())

    def test_reading_not_granted_until_it_is(self):
        self.client.force_login(self.user)
        self.link(self.user)
        self.back("read")
        self.assertEqual(self.missing(), ["read"])
        self.back(READ)
        self.assertIsNone(self.missing())

    def test_a_new_link(self):
        self.client.force_login(self.user)
        UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=True)
        # The setting from before the link: what is asked for here is granted or not
        self.back("read")
        self.assertFalse(self.writes())
        self.assertEqual(self.missing(), ["read"])
        self.queue.assert_called_once()

    def test_a_new_link_switches_nothing_on(self):
        # The adapter drops the mark before a new link is reported
        self.client.force_login(self.user)
        self.ask_to_write()
        self.back(WRITE)
        self.assertFalse(self.writes())

    def test_signing_in_with_strava(self):
        UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=True)
        self.link(self.user)
        self.back("read", process="login")
        self.assertFalse(self.writes())
        self.assertEqual(self.missing(), ["read"])

    def test_an_account_linked_to_someone_else(self):
        other = self.make_user("other", writes=False)
        self.link(other)
        self.client.force_login(self.user)
        self.ask_to_write()
        self.back(WRITE)
        self.assertEqual((self.writes(), self.writes(other)), (False, False))
        # The other account got this new token, which can't write: its setting follows, its holder's session doesn't
        UserProfile.objects.filter(user=other).update(opt_in_strava_write=True)
        UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=True)
        self.back("read")
        self.assertEqual((self.writes(), self.writes(other)), (True, False))
        self.assertIsNone(self.missing())

    def test_nothing_of_the_answer_is_logged(self):
        self.client.force_login(self.user)
        self.link(self.user)
        self.ask_to_write()
        records = []
        handler = logging.Handler(logging.DEBUG)
        handler.emit = lambda record: records.append(record.getMessage())
        loggers = [logging.getLogger(name) for name in ("", "activities", "core", "allauth", "django")]
        levels = [logger.level for logger in loggers]
        for logger in loggers:
            logger.addHandler(handler)
            logger.setLevel(logging.DEBUG)
        try:
            self.back("read,activity:read_marker")
        finally:
            for logger, level in zip(loggers, levels):
                logger.removeHandler(handler)
                logger.setLevel(level)
        self.assertTrue(records)  # the adapter's own lines, so the handler was heard
        for secret in ("activity:read_marker", "access-value", "refresh-value", str(ATHLETE)):
            self.assertNotIn(secret, "\n".join(records))


@override_settings(NEW_CLIENT_ENABLED=True)
class WayBackFromStravaTests(TestCase):
    """The pages for a cancelled and a failed sign-in."""

    PAGES = ("socialaccount/login_cancelled.html", "socialaccount/authentication_error.html")

    def pages(self, user):
        request = RequestFactory().get("/")
        request.user = user
        return [render_to_string(page, request=request) for page in self.PAGES]

    def test_where_the_button_leads(self):
        listed = User.objects.create_user("listed")
        unlisted = User.objects.create_user("unlisted")
        with override_settings(NEW_CLIENT_USER_IDS={listed.pk}):
            for page in self.pages(listed):
                self.assertIn('href="/app/settings/strava"', page)
                self.assertNotIn(reverse("strava-connection"), page)
            for page in self.pages(unlisted):
                self.assertNotIn("/app/", page)
                self.assertIn(reverse("strava-connection"), page)
            for page in self.pages(AnonymousUser()):
                self.assertNotIn("/app/", page)
                self.assertIn("Back to sign in", page)
