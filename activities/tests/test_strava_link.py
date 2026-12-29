"""activities.strava_link: the state of a user's link and queueing a sync. Nothing here calls Strava."""

import json
import logging
import os
import threading
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import requests
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from allauth.socialaccount.signals import pre_social_login, social_account_added, social_account_updated
from django.contrib.auth.models import AnonymousUser, User
from django.contrib.gis.geos import Point
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.db import connection, connections
from django.template.loader import render_to_string
from django.test import TransactionTestCase, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from activities import strava_link, sync_status, write_access
from activities.models import Activity
from core import error_reports
from core.models import UserProfile
from core.tests_account_deletion import StravaStub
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


class FakedStrava:
    """The real login and callback views with a signed-up user; every request to Strava is faked."""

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

    def start(self, process="connect", came_from="/app/settings/strava"):
        """To Strava: the scopes asked for, and the state to come back with. The redirect is never followed."""
        response = self.client.get(reverse("strava_login"), {"process": process, "next": came_from})
        asked = parse_qs(urlsplit(response["Location"]).query)
        return asked["scope"][0].split(","), asked["state"][0]

    def token(self, user=None, expires_in=timedelta(hours=-1)):
        """The token held for the user's link, its access part expired as after some hours."""
        return SocialToken.objects.create(
            account=SocialAccount.objects.get(user=user or self.user),
            app=SocialApp.objects.get(),
            token="old-access",
            token_secret="old-refresh",
            expires_at=datetime.now(timezone.utc) + expires_in,
        )

    def held(self, user=None):
        return SocialToken.objects.get(account__user=user or self.user).token

    def back(self, scope, process="connect", athlete=ATHLETE, refresh=None, came_from="/app/settings/strava"):
        """Out to Strava and back, granting ``scope`` (None: the address carries none).

        ``refresh`` answers the request after the profile's: a status, or an exception. Returns how many requests
        Strava got.
        """
        state = self.start(process, came_from)[1]
        replies = []
        for payload in (
            {"access_token": "access-value", "refresh_token": "refresh-value", "expires_in": 3600},
            {"id": athlete, "firstname": "Probe", "lastname": "Person"},
        ):
            replies.append(self.reply(payload))
        if isinstance(refresh, int):
            fresh = {"access_token": "fresh-access", "refresh_token": "fresh-refresh", "expires_at": 2_000_000_000}
            replies.append(self.reply(fresh if refresh == 200 else {"message": "Bad Request"}, refresh))
        elif refresh is not None:
            replies.append(refresh)
        query = {"code": "x", "state": state, **({} if scope is None else {"scope": scope})}
        with mock.patch("requests.Session.request", side_effect=replies) as strava:
            response = self.client.get(reverse("strava_callback"), query)
        self.assertEqual(response.status_code, 302)
        self.address = response["Location"]
        self.timeouts = [call.kwargs.get("timeout") for call in strava.call_args_list]
        return strava.call_count

    def reply(self, payload, status=200):
        reply = requests.Response()
        reply.status_code = status
        reply.headers["content-type"] = "application/json"
        reply._content = json.dumps(payload).encode()
        return reply

    def missing(self):
        return self.client.session.get("strava_missing")


@override_settings(NEW_CLIENT_ENABLED=True)
class GrantedPermissionTests(FakedStrava, TestCase):
    """What Strava grants, and what follows from it."""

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
        for scope, missing in ((READ, ["write"]), ("read", ["read", "write"])):
            with self.subTest(scope=scope):
                UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=True)
                self.ask_to_write()
                self.back(scope)
                self.assertFalse(self.writes())
                self.assertEqual(self.missing(), missing)
                self.assertNotIn("activity:write", self.start()[0])

    def test_without_a_scope_the_setting_stays(self):
        self.client.force_login(self.user)
        self.link(self.user)
        for writes, missing in ((True, None), (False, ["write"])):
            with self.subTest(writes=writes):
                UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=writes)
                self.ask_to_write()
                self.back(None)
                self.assertEqual(self.writes(), writes)
                self.assertEqual(self.missing(), missing)

    def test_writing_without_reading_is_off(self):
        self.client.force_login(self.user)
        self.link(self.user)
        self.ask_to_write()
        self.back("read,activity:write")
        self.assertFalse(self.writes())
        self.assertEqual(self.missing(), ["read"])

    def signed_out_writer(self, **token):
        UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=True)
        self.link(self.user)
        self.token(**token)

    def test_a_sign_in_keeps_the_token_that_writes(self):
        self.signed_out_writer()
        for scope in (READ, "read", None):
            with self.subTest(scope=scope):
                self.client.logout()
                cache.clear()  # allauth's pause between two codes to one address
                self.assertEqual(self.back(scope, process="login", refresh=200), 3)
                # Refreshed, which shows that Strava still takes it
                self.assertEqual(self.held(), "fresh-access")
                self.assertEqual(self.timeouts[-1], (3, 5))
                self.assertTrue(self.writes())
                self.assertIsNone(self.missing())

    def test_a_token_that_is_not_expired_is_tried_too(self):
        self.signed_out_writer(expires_in=timedelta(hours=5))
        self.assertEqual(self.back(READ, process="login", refresh=200), 3)
        self.assertEqual(self.held(), "fresh-access")

    def test_a_token_that_does_not_refresh_is_replaced(self):
        self.signed_out_writer()
        for refresh in (400, 401, 500, requests.ConnectionError("gone")):
            with self.subTest(refresh=refresh):
                self.client.logout()
                cache.clear()  # allauth's pause between two codes to one address
                SocialToken.objects.update(token="old-access")
                UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=True)
                self.back(READ, process="login", refresh=refresh)
                self.assertEqual(self.held(), "access-value")
                self.assertFalse(self.writes())

    def test_without_an_old_token_the_new_one_is_stored(self):
        UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=True)
        self.link(self.user)
        self.assertEqual(self.back(READ, process="login"), 2)
        self.assertEqual(self.held(), "access-value")
        self.assertFalse(self.writes())

    def test_a_token_that_may_not_write_is_replaced(self):
        self.link(self.user)
        self.token()
        self.assertEqual(self.back(READ, process="login"), 2)
        self.assertEqual(self.held(), "access-value")

    def test_a_connect_and_a_granted_sign_in_store_the_new_token(self):
        self.signed_out_writer()
        self.assertEqual(self.back(WRITE, process="login"), 2)
        self.assertEqual(self.held(), "access-value")
        self.client.force_login(self.user)
        for process in ("connect", "login"):
            with self.subTest(process=process):
                cache.clear()  # allauth's pause between two codes to one address
                self.client.force_login(self.user)
                SocialToken.objects.update(token="old-access")
                UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=True)
                self.assertEqual(self.back(READ, process=process), 2)
                self.assertEqual(self.held(), "access-value")
                self.assertFalse(self.writes())

    def test_a_sign_up_without_reading_is_told(self):
        self.back("read", process="login", athlete=123)
        self.assertEqual(self.missing(), ["read"])

    def test_a_sign_up_with_reading_is_not(self):
        self.back(READ, process="login", athlete=123)
        self.assertIsNone(self.missing())

    def mark(self):
        return self.client.session.get("strava_reauth_write_scope")

    def test_the_wish_ends_where_another_way_starts(self):
        self.client.force_login(self.user)
        self.ask_to_write()
        response = self.client.get(reverse("strava_login"), {"process": "connect", "next": "/app/settings/strava"})
        self.assertIn("activity%3Awrite", response["Location"])
        self.assertTrue(self.mark())
        response = self.client.get(reverse("strava_login"), {"process": "connect", "next": "/app/import"})
        self.assertNotIn("activity%3Awrite", response["Location"])
        self.assertIsNone(self.mark())

    def test_the_current_apps_reconnect_keeps_its_wish(self):
        self.client.force_login(self.user)
        session = self.client.session
        session.update({"strava_reauth_needed": True, "strava_reauth_write_scope": True})
        session.save()
        response = self.client.get(reverse("strava_login"), {"process": "connect", "next": "/activities/"})
        self.assertIn("activity%3Awrite", response["Location"])
        self.assertTrue(self.mark())

    def test_other_providers_are_left_alone(self):
        UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=True)
        request = RequestFactory().get("/", {"scope": "read"})
        request.user, request.session = AnonymousUser(), {}
        login = SimpleNamespace(account=SimpleNamespace(provider="google", user=self.user), user=self.user)
        for signal in (pre_social_login, social_account_added, social_account_updated):
            signal.send(sender=User, request=request, sociallogin=login)
        self.assertEqual((self.writes(), request.session), (True, {}))

    def test_cancelled_at_strava_switches_nothing_on(self):
        self.client.force_login(self.user)
        self.link(self.user)
        self.ask_to_write()
        state = self.start()[1]
        response = self.client.get(reverse("strava_callback"), {"error": "access_denied", "state": state})
        self.assertRedirects(response, reverse("socialaccount_login_cancelled"))
        self.assertFalse(self.writes())
        self.assertIsNone(self.mark())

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
        # They hold no token yet, so this one is stored
        self.back(WRITE)
        self.assertEqual((self.writes(), self.writes(other)), (False, False))
        # The other account got this new token, which can't write: its setting follows, its holder's session doesn't
        UserProfile.objects.filter(user=other).update(opt_in_strava_write=True)
        UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=True)
        self.back("read", refresh=400)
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


ANOTHER = 123456789
ASK_PAGES = ("account_reauthenticate", "account_request_reauthentication_code")


@override_settings(NEW_CLIENT_ENABLED=True)
class AnotherAthleteTests(FakedStrava, TestCase):
    """Connecting a Strava account new to a user who has days asks first (core/confirm_first.py)."""

    def setUp(self):
        super().setUp()
        self.sign_in(self.user)

    def sign_in(self, user):
        self.client.force_login(user, backend="allauth.account.auth_backends.AuthenticationBackend")

    def day(self):
        start = datetime(2026, 1, 10, 9, tzinfo=timezone.utc)
        Activity.objects.create(
            user=self.user,
            name="Invented",
            timestamp=start,
            start_time=start,
            start_position=Point(7.0, 46.0),
            total_elapsed_time=timedelta(hours=1),
            total_timer_time=timedelta(hours=1),
            total_distance=1000,
            sport_profile_name="AlpineSki",
        )

    def confirm(self):
        response = self.client.post(reverse("account_reauthenticate"), {"password": "pw-not-a-secret"})
        self.assertEqual(response.status_code, 302)

    def press_connect(self, came_from="/app/settings/strava", **more):
        query = {"process": "connect", **({"next": came_from} if came_from else {}), **more}
        return self.client.get(reverse("strava_login"), query)

    def from_strava(self, state, athlete=ANOTHER, scope=READ):
        """The way back from Strava for ``state``."""
        token = {"access_token": "access-value", "refresh_token": "refresh-value", "expires_in": 3600}
        replies = [self.reply(token), self.reply({"id": athlete, "firstname": "Probe", "lastname": "Person"})]
        with mock.patch("requests.Session.request", side_effect=replies):
            return self.client.get(reverse("strava_callback"), {"code": "x", "state": state, "scope": scope})

    def set_out(self, came_from="/app/settings/strava"):
        away = self.press_connect(came_from)
        self.assertEqual(urlsplit(away["Location"]).netloc, "www.strava.com")
        return parse_qs(urlsplit(away["Location"]).query)["state"][0]

    def assert_asked(self, response, back="/app/settings/strava"):
        self.assertEqual(response.status_code, 302)
        target = urlsplit(response["Location"])
        self.assertIn(target.path, [reverse(name) for name in ASK_PAGES])
        self.assertEqual((target.netloc, parse_qs(target.query)), ("", {"next": [back]}))

    def assert_nothing_stored(self, athletes=()):
        self.assertEqual(list(SocialAccount.objects.values_list("uid", flat=True)), [str(a) for a in athletes])
        self.assertFalse(SocialToken.objects.exists())
        self.queue.assert_not_called()

    def test_without_a_link_asked_before_strava_and_linked_after_the_answer(self):
        self.day()
        self.assert_asked(self.press_connect())
        self.assert_nothing_stored()
        self.confirm()
        self.assert_nothing_stored()
        self.from_strava(self.set_out(), athlete=ATHLETE)
        self.assertEqual(SocialAccount.objects.get().uid, str(ATHLETE))
        self.assertEqual(self.held(), "access-value")
        self.queue.assert_called_once()

    @override_settings(NEW_CLIENT_USER_IDS=frozenset({"all"}))
    def test_with_a_link_another_athlete_is_refused(self):
        self.link(self.user)
        self.token()
        UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=True)
        for days in (False, True):
            with self.subTest(days=days):
                if days:
                    self.day()
                for came_from in PAGES_WITH_A_BUTTON:
                    response = self.from_strava(self.set_out(came_from), scope=WRITE)
                    # Refused at once: no password or code is asked for
                    self.assertEqual((response.status_code, response["Location"]), (302, SECOND_ACCOUNT))
        self.assertEqual(list(SocialAccount.objects.values_list("uid", flat=True)), [str(ATHLETE)])
        self.assertEqual(self.held(), "old-access")
        self.assertTrue(self.writes())
        self.queue.assert_not_called()

    @override_settings(NEW_CLIENT_USER_IDS=frozenset({"all"}))
    def test_refused_in_the_current_app_with_a_message(self):
        self.link(self.user)
        for came_from in (reverse("strava-connection"), "/home/", "/app/import?x=1", None):
            with self.subTest(came_from=came_from):
                response = self.from_strava(self.set_out(came_from))
                self.assertEqual(response["Location"], reverse("strava-connection"))
                self.assertContains(self.client.get(response["Location"]), escape(SECOND_SENTENCE))
        with override_settings(NEW_CLIENT_ENABLED=False):
            response = self.from_strava(self.set_out("/app/import"))
        self.assertEqual(response["Location"], reverse("strava-connection"))
        self.assert_nothing_stored([ATHLETE])

    def test_after_disconnecting_the_other_athlete_can_be_connected(self):
        self.link(self.user)
        self.day()
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True)
        with mock.patch("activities.strava_link.disconnect_strava", return_value=True):
            strava_link.disconnect(self.user)
        self.assert_asked(self.press_connect())
        self.confirm()
        self.from_strava(self.set_out())
        self.assertEqual(SocialAccount.objects.get().uid, str(ANOTHER))

    def test_the_wish_to_write_is_gone_after_the_refusal(self):
        self.link(self.user)
        self.ask_to_write()
        self.from_strava(self.set_out(), scope=WRITE)
        self.assertIsNone(self.mark())
        self.assertFalse(self.writes())

    @override_settings(NEW_CLIENT_USER_IDS=frozenset({"all"}))
    def test_another_users_athlete_is_told_as_before(self):
        self.link(self.user)
        self.link(self.make_user("other"), athlete=ANOTHER)
        response = self.from_strava(self.set_out("/app/import"))
        self.assertEqual(response["Location"], OTHER_ACCOUNT)

    @override_settings(NEW_CLIENT_USER_IDS=frozenset({"all"}))
    def test_with_two_links_already(self):
        """From before this refusal. Either athlete connects again, a third doesn't; disconnecting removes both."""
        self.link(self.user)
        self.link(self.user, athlete=ANOTHER)
        for athlete in (ATHLETE, ANOTHER):
            with self.subTest(athlete=athlete):
                response = self.from_strava(self.set_out("/app/import"), athlete=athlete)
                self.assertEqual(response["Location"], "/app/import")
        response = self.from_strava(self.set_out("/app/import"), athlete=555)
        self.assertEqual(response["Location"], SECOND_ACCOUNT)
        self.assertEqual(SocialAccount.objects.count(), 2)
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True)
        with mock.patch("activities.strava_link.disconnect_strava", return_value=True):
            strava_link.disconnect(self.user)
        self.assertFalse(SocialAccount.objects.exists())

    def test_asked_after_strava_when_the_way_there_was_free(self):
        """No days at the start, or the answer too old by the time Strava sends back."""
        state = self.set_out()
        self.day()
        self.assert_asked(self.from_strava(state))
        self.assert_nothing_stored()

    def test_without_days_no_question(self):
        self.from_strava(self.set_out())
        self.assertEqual(SocialAccount.objects.get().uid, str(ANOTHER))
        self.queue.assert_called_once()

    def test_another_users_days_do_not_count(self):
        self.day()
        self.sign_in(self.make_user("other"))
        self.set_out()

    def test_the_athlete_already_linked_is_not_asked_about(self):
        self.day()
        self.link(self.user)
        self.ask_to_write()
        self.from_strava(self.set_out(), athlete=ATHLETE, scope=WRITE)
        self.assertTrue(self.writes())
        self.assertEqual(self.held(), "access-value")

    def test_an_athlete_linked_to_someone_else(self):
        self.day()
        other = self.make_user("other")
        self.link(other)
        self.link(self.user, athlete=ANOTHER)
        response = self.from_strava(self.set_out(), athlete=ATHLETE)
        self.assertNotIn(urlsplit(response["Location"]).path, [reverse(name) for name in ASK_PAGES])
        self.assertEqual(SocialAccount.objects.get(uid=str(ATHLETE)).user, other)
        self.assertEqual(SocialAccount.objects.filter(user=self.user).count(), 1)

    def test_the_own_athlete_after_unlinking_is_new(self):
        self.day()
        self.link(self.user)
        SocialAccount.objects.all().delete()
        self.assert_asked(self.press_connect())
        User.objects.filter(pk=self.user.pk).update(password="!unusable")
        self.sign_in(User.objects.get(pk=self.user.pk))
        self.assertContains(self.press_connect(), "Confirm your email address first", status_code=403)
        self.assert_nothing_stored()

    def test_nothing_to_ask_for_is_refused_after_strava_too(self):
        User.objects.filter(pk=self.user.pk).update(password="!unusable")
        self.sign_in(User.objects.get(pk=self.user.pk))
        state = self.set_out()
        self.day()
        self.assertContains(self.from_strava(state), "Confirm your email address first", status_code=403)
        self.assert_nothing_stored()

    def test_back_to_the_page_it_began_on(self):
        self.day()
        old = reverse("strava-connection")
        for came_from, back in (
            ("/app/settings/strava", "/app/settings/strava"),
            ("/app/import", "/app/import"),
            (old, old),
            ("/app/days", old),
            ("/app/import?x=1", old),
            ("https://elsewhere.invalid/app/import", old),
            (None, old),
        ):
            with self.subTest(came_from=came_from):
                response = self.press_connect(came_from)
                self.assert_asked(response, back)
                self.assertContains(self.client.get(response["Location"]), "then connect again")

    def test_back_to_the_page_it_began_on_after_strava(self):
        for came_from in ("/app/settings/strava", "/app/import", "/home/"):
            with self.subTest(came_from=came_from):
                Activity.objects.all().delete()
                state = self.set_out(came_from)
                self.day()
                back = came_from if came_from.startswith("/app/") else reverse("strava-connection")
                self.assert_asked(self.from_strava(state), back)

    def test_the_other_pages_of_the_question_say_it_too(self):
        response = self.client.get(reverse("account_reauthenticate") + "?next=/accounts/email/")
        self.assertNotContains(response, "connect again")
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True, primary=True)
        url = reverse("account_request_reauthentication_code")
        self.assertContains(self.client.get(url + "?next=/app/import"), "then connect again")
        sent = self.client.post(url, {"recipient": self.user.email, "next": "/app/import"})
        self.assertContains(self.client.get(sent["Location"]), "then connect again")

    def test_signing_in_and_signing_up_are_not_asked_about(self):
        self.day()
        self.link(self.user)
        for signed_in in (True, False):
            with self.subTest(signed_in=signed_in):
                if not signed_in:
                    self.client.logout()
                    cache.clear()  # allauth's pause between two codes to one address
                response = self.back_from_login(athlete=ATHLETE)
                self.assertNotIn(urlsplit(response["Location"]).path, [reverse(name) for name in ASK_PAGES])
        self.client.logout()
        response = self.back_from_login(athlete=ANOTHER)
        # Strava gives no address: on to the form that asks for one
        self.assertEqual(urlsplit(response["Location"]).path, reverse("socialaccount_signup"))

    def back_from_login(self, athlete):
        away = self.client.get(reverse("strava_login"), {"process": "login"})
        return self.from_strava(parse_qs(urlsplit(away["Location"]).query)["state"][0], athlete=athlete)

    def test_a_wish_to_write_is_gone_after_the_question(self):
        """core.strava_adapter drops it before the question is asked: connect without writing, then switch it on."""
        self.ask_to_write()
        state = self.set_out()
        self.day()
        self.assert_asked(self.from_strava(state, scope=WRITE))
        self.assertIsNone(self.mark())
        self.confirm()
        self.from_strava(self.set_out(), scope=WRITE)
        self.assertFalse(self.writes())

    def test_a_wish_to_write_outlives_the_question_before_strava(self):
        self.day()
        self.ask_to_write()
        self.assert_asked(self.press_connect())
        self.assertTrue(self.mark())

    def mark(self):
        return self.client.session.get("strava_reauth_write_scope")

    def logged(self, act):
        """What ``act`` returns, and every message logged meanwhile."""
        records = []
        handler = logging.Handler(logging.DEBUG)
        handler.emit = lambda record: records.append(record.getMessage())
        loggers = [logging.getLogger(name) for name in ("", "activities", "core", "allauth", "django")]
        levels = [logger.level for logger in loggers]
        for logger in loggers:
            logger.addHandler(handler)
            logger.setLevel(logging.DEBUG)
        try:
            response = act()
        finally:
            for logger, level in zip(loggers, levels):
                logger.removeHandler(handler)
                logger.setLevel(level)
        self.assertTrue(records)
        return response, "\n".join(records)

    def assert_nothing_of_the_athlete(self, response, records):
        for secret in (str(ANOTHER), "access-value", "refresh-value"):
            self.assertNotIn(secret, records + response["Location"])

    def test_no_athlete_code_or_token_in_a_log_or_an_address(self):
        def set_out_then_back():
            state = self.set_out()
            self.day()
            return self.from_strava(state)

        response, records = self.logged(set_out_then_back)
        self.assert_asked(response)
        self.assert_nothing_of_the_athlete(response, records)

    @override_settings(NEW_CLIENT_USER_IDS=frozenset({"all"}))
    def test_nor_at_the_refusal_of_a_second_link(self):
        self.link(self.user)
        for came_from in ("/app/import", "/home/"):
            with self.subTest(came_from=came_from):
                response, records = self.logged(lambda: self.from_strava(self.set_out(came_from)))
                self.assert_nothing_of_the_athlete(response, records)


OTHER_ACCOUNT = "/app/import?strava=other"
CANCELLED_CONNECT = "/app/import?strava=cancelled"
SECOND_ACCOUNT = "/app/import?strava=second"
SECOND_SENTENCE = (
    "You're signed in at Strava with another account than the one connected here. "
    "Sign in there with that one, or disconnect Strava here first."
)
PAGES_WITH_A_BUTTON = ("/app/import", "/app/settings/strava")


@override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({"all"}))
class ConnectFailedTests(FakedStrava, TestCase):
    """Connecting that fails is told on the client's import card, through a fixed address."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def someone_elses(self):
        other = self.make_user("other")
        self.link(other)
        self.token(other)
        return other

    def keep_old_app(self):
        self.client.cookies["slopelog-old-app"] = "1"

    def cancel(self, came_from="/app/import", process="connect", error="access_denied", state=None):
        away = self.start(process, came_from)[1]
        return self.client.get(reverse("strava_callback"), {"error": error, "state": away if state is None else state})

    def test_an_account_of_someone_else(self):
        other = self.someone_elses()
        for came_from in PAGES_WITH_A_BUTTON:
            with self.subTest(came_from=came_from):
                self.assertEqual(self.back(READ, came_from=came_from, refresh=200), 3)
                self.assertEqual(self.address, OTHER_ACCOUNT)
                # The link and the access it had stay where they were
                self.assertEqual(list(SocialAccount.objects.values_list("user", flat=True)), [other.pk])
                self.assertEqual(self.held(other), "fresh-access")

    def test_an_account_of_someone_else_from_elsewhere(self):
        self.someone_elses()
        for came_from in ("/activities/", "/app/days", "/app/import?x=1"):
            with self.subTest(came_from=came_from):
                self.assertEqual(self.back(READ, came_from=came_from, refresh=200), 3)
                self.assertEqual(self.address, came_from)

    def test_the_own_account_again(self):
        self.link(self.user)
        for came_from in PAGES_WITH_A_BUTTON:
            with self.subTest(came_from=came_from):
                self.back(READ, came_from=came_from)
                self.assertEqual(self.address, came_from)

    def test_signing_in_as_someone_else_is_not_told(self):
        other = self.someone_elses()
        # Confirmed, so that the sign-in goes on where it was headed
        EmailAddress.objects.create(user=other, email=other.email, verified=True, primary=True)
        self.back(READ, process="login", came_from="/app/import")
        self.assertEqual(self.address, "/app/import")

    def test_cancelled_from_the_import_screen(self):
        response = self.cancel()
        self.assertEqual((response.status_code, response["Location"]), (302, CANCELLED_CONNECT))

    def test_cancelled_from_elsewhere(self):
        for came_from, process in (
            ("/app/settings/strava", "connect"),
            (reverse("strava-connection"), "connect"),
            ("/app/import?x=1", "connect"),
            ("https://elsewhere.invalid/app/import", "connect"),
            ("/app/import", "login"),
        ):
            with self.subTest(came_from=came_from, process=process):
                self.assertRedirects(self.cancel(came_from, process), reverse("socialaccount_login_cancelled"))

    def test_without_the_new_client(self):
        self.someone_elses()
        for settings_, cookie in (
            ({"NEW_CLIENT_ENABLED": False}, False),
            ({"NEW_CLIENT_USER_IDS": frozenset()}, False),
            ({}, True),
        ):
            with self.subTest(settings=settings_, cookie=cookie), override_settings(**settings_):
                if cookie:
                    self.keep_old_app()
                for came_from in PAGES_WITH_A_BUTTON:
                    self.assertEqual(self.back(READ, came_from=came_from, refresh=200), 3)
                    self.assertEqual(self.address, came_from)
                self.assertRedirects(self.cancel(), reverse("socialaccount_login_cancelled"))

    def test_other_errors_and_states(self):
        for more in ({"error": "server_error"}, {"state": "unknown-state"}, {"state": ""}):
            with self.subTest(**more):
                self.assertContains(self.cancel(**more), "Sign-in failed", status_code=401)
        self.start(came_from="/app/import")
        response = self.client.get(reverse("strava_callback"), {"error": "access_denied"})
        self.assertContains(response, "Sign-in failed", status_code=401)

    def test_a_cancel_still_ends_the_wish_to_write(self):
        state = self.start(came_from="/app/import")[1]
        self.ask_to_write()
        response = self.client.get(reverse("strava_callback"), {"error": "access_denied", "state": state})
        self.assertEqual(response["Location"], CANCELLED_CONNECT)
        self.assertIsNone(self.client.session.get("strava_reauth_write_scope"))

    def test_nothing_of_the_other_account_in_the_address_or_a_log(self):
        other = self.someone_elses()
        records = []
        handler = logging.Handler(logging.DEBUG)
        handler.emit = lambda record: records.append(record.getMessage())
        loggers = [logging.getLogger(name) for name in ("", "activities", "core", "allauth", "django")]
        levels = [logger.level for logger in loggers]
        for logger in loggers:
            logger.addHandler(handler)
            logger.setLevel(logging.DEBUG)
        try:
            self.assertEqual(self.back(READ, came_from="/app/import", refresh=200), 3)
        finally:
            for logger, level in zip(loggers, levels):
                logger.removeHandler(handler)
                logger.setLevel(level)
        self.assertEqual(self.address, OTHER_ACCOUNT)
        self.assertTrue(records)
        said = [str(message) for message in get_messages(self.client.get("/accounts/email/").wsgi_request)]
        tokens = ("access-value", "refresh-value", "old-access", "old-refresh", "fresh-access", "fresh-refresh")
        for secret in (str(ATHLETE), other.email, *tokens):
            self.assertNotIn(secret, "\n".join(records + said))


@override_settings(NEW_CLIENT_ENABLED=True)
class SignInFromAnywhereTests(FakedStrava, TestCase):
    """A sign-in keeps the access of the account it leads to, whatever page it began on and whoever was signed in."""

    def setUp(self):
        super().setUp()
        self.link(self.user)
        self.token()
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True, primary=True)
        self.other = self.make_user("other", writes=True)
        self.link(self.other, athlete=ANOTHER)
        self.token(self.other)

    def ways(self, *processes):
        """Signed out and signed in as somebody else; a signed-out ``login`` is covered above."""
        return [(viewer, process) for process in processes for viewer in (None, self.other)]

    def come(self, viewer, process, scope, refresh=None, writes=True):
        cache.clear()
        self.client.logout()
        if viewer:
            self.client.force_login(viewer)
        SocialToken.objects.filter(account__user=self.user).delete()
        self.token()
        UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=writes)
        write_access.forget(self.user.pk)
        return self.back(scope, process=process, refresh=refresh)

    def signed_in(self):
        found = self.client.session.get("_auth_user_id")
        return int(found) if found else None

    def assert_other_untouched(self):
        token = SocialToken.objects.get(account__user=self.other)
        self.assertEqual((token.token, token.token_secret), ("old-access", "old-refresh"))
        self.assertEqual(SocialAccount.objects.get(user=self.other).uid, str(ANOTHER))
        self.assertTrue(self.writes(self.other))

    def test_the_old_access_stays_unless_both_were_granted(self):
        for viewer, process in self.ways("login", "signup"):
            for scope in (READ, "read", "read,activity:write", None):
                with self.subTest(viewer=viewer, process=process, scope=scope):
                    self.assertEqual(self.come(viewer, process, scope, refresh=200), 3)
                    self.assertEqual(self.held(), "fresh-access")
                    self.assertTrue(self.writes())
                    self.assertEqual(self.signed_in(), self.user.pk)
                    self.assert_other_untouched()

    def test_reading_and_writing_granted_stores_the_new_token(self):
        for viewer, process in self.ways("login", "signup"):
            with self.subTest(viewer=viewer, process=process):
                self.assertEqual(self.come(viewer, process, WRITE), 2)
                self.assertEqual(self.held(), "access-value")
                self.assertTrue(self.writes())
                self.assertEqual(self.signed_in(), self.user.pk)
                self.assert_other_untouched()

    def test_a_redirect_leaves_the_account_as_it_was(self):
        for viewer, process in self.ways("redirect"):
            for scope in (READ, "read", WRITE, None):
                for writes in (True, False):
                    with self.subTest(viewer=viewer, scope=scope, writes=writes):
                        self.assertEqual(self.come(viewer, process, scope, refresh=200, writes=writes), 3)
                        self.assertEqual(self.held(), "fresh-access")
                        self.assertEqual(self.writes(), writes)
                        self.assertEqual(self.signed_in(), viewer.pk if viewer else None)
                        self.assert_other_untouched()

    def test_with_writing_off_a_sign_in_stores_the_new_token(self):
        for viewer, process in self.ways("login", "signup"):
            for scope in (READ, "read", WRITE, None):
                with self.subTest(viewer=viewer, process=process, scope=scope):
                    self.assertEqual(self.come(viewer, process, scope, writes=False), 2)
                    self.assertEqual(self.held(), "access-value")
                    self.assertFalse(self.writes())
                    self.assert_other_untouched()

    def test_an_old_token_that_does_not_refresh_is_replaced_and_told(self):
        for viewer, process in self.ways("login", "signup", "redirect"):
            for refresh in (400, 401, 500, requests.ConnectionError("gone")):
                with self.subTest(viewer=viewer, process=process, refresh=refresh):
                    self.assertEqual(self.come(viewer, process, READ, refresh=refresh), 3)
                    self.assertEqual(self.held(), "access-value")
                    self.assertFalse(self.writes())
                    self.assertTrue(write_access.is_lost(self.user.pk))
                    self.assert_other_untouched()

    def test_without_a_scope_a_failed_refresh_leaves_the_setting(self):
        for viewer, process in self.ways("login", "signup", "redirect"):
            with self.subTest(viewer=viewer, process=process):
                self.assertEqual(self.come(viewer, process, None, refresh=400), 3)
                self.assertEqual(self.held(), "access-value")
                self.assertTrue(self.writes())
                self.assertFalse(write_access.is_lost(self.user.pk))

    def test_without_an_old_token(self):
        SocialToken.objects.filter(account__user=self.user).delete()
        for viewer, process in self.ways("login", "signup", "redirect"):
            with self.subTest(viewer=viewer, process=process):
                SocialToken.objects.filter(account__user=self.user).delete()
                UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=True)
                cache.clear()
                self.client.logout()
                if viewer:
                    self.client.force_login(viewer)
                self.assertEqual(self.back(READ, process=process), 2)
                self.assertEqual(self.held(), "access-value")
                self.assertFalse(self.writes())
                self.assert_other_untouched()

    def test_the_owner_signed_in_is_not_refreshed(self):
        for process in ("connect", "login", "signup", "redirect"):
            for scope in (READ, WRITE):
                with self.subTest(process=process, scope=scope):
                    self.assertEqual(self.come(self.user, process, scope), 2)
                    self.assertEqual(self.held(), "access-value")
                    self.assertEqual(self.writes(), scope == WRITE)
                    self.assert_other_untouched()

    def test_signing_up_with_an_athlete_linked_to_nobody_is_not_refreshed(self):
        for process in ("login", "signup"):
            with self.subTest(process=process):
                cache.clear()
                self.client.logout()
                athlete = 100 + len(process)
                self.assertEqual(self.back(READ, process=process, athlete=athlete), 2)
                # Strava gives no address: the form for one comes first
                self.assertEqual(self.address, reverse("socialaccount_signup"))
                self.client.post(self.address, {"email": f"new-{process}@example.test"})
                account = SocialAccount.objects.get(uid=str(athlete))
                self.assertNotIn(account.user_id, (self.user.pk, self.other.pk))
                self.assertEqual(self.held(account.user), "access-value")

    def test_no_athlete_email_or_token_in_a_log_or_an_address(self):
        records = []
        handler = logging.Handler(logging.DEBUG)
        handler.emit = lambda record: records.append(logging.Formatter().format(record))
        loggers = [logging.getLogger(name) for name in ("", "activities", "core", "allauth", "django")]
        levels = [logger.level for logger in loggers]
        addresses = []
        for logger in loggers:
            logger.addHandler(handler)
            logger.setLevel(logging.DEBUG)
        try:
            for viewer, process in self.ways("login", "signup", "redirect"):
                for refresh in (200, 400):
                    self.come(viewer, process, READ, refresh=refresh)
                    addresses.append(self.address)
        finally:
            for logger, level in zip(loggers, levels):
                logger.removeHandler(handler)
                logger.setLevel(level)
        self.assertTrue(records)
        tokens = ("access-value", "refresh-value", "old-access", "old-refresh", "fresh-access", "fresh-refresh")
        for secret in (str(ATHLETE), self.user.email, *tokens):
            self.assertNotIn(secret, "\n".join(records + addresses))


class TokenBeingRefreshedTests(TransactionTestCase):
    """Committed rows, so that a second connection can hold the lock as a worker's refresh does."""

    def test_a_sign_in_does_not_wait_and_keeps_the_old_token(self):
        user = User.objects.create_user("skier")
        UserProfile.objects.create(user=user, opt_in_strava_write=True)
        account = SocialAccount.objects.create(user=user, provider="strava", uid=str(ATHLETE))
        app = SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        token = SocialToken.objects.create(
            account=account, app=app, token="old-access", token_secret="old-refresh", expires_at=SYNCED
        )
        second = User.objects.create_user("second")
        request = RequestFactory().get("/", {"scope": READ})
        worker = connections.create_connection("default")
        self.addCleanup(worker.close)
        worker.set_autocommit(False)
        self.addCleanup(worker.rollback)
        with worker.cursor() as cursor:
            cursor.execute("SELECT id FROM socialaccount_socialtoken WHERE id = %s FOR UPDATE", [token.pk])
        # A sign-in that waits is cancelled here, and then takes the new token
        with connection.cursor() as cursor:
            cursor.execute("SET statement_timeout = '5s'")
        self.addCleanup(lambda: connection.cursor().execute("SET statement_timeout = 0"))

        with mock.patch("requests.Session.request") as strava:
            for viewer, process in (
                (AnonymousUser(), "login"),
                (AnonymousUser(), "signup"),
                (AnonymousUser(), "redirect"),
                (second, "login"),
                (second, "signup"),
                (second, "redirect"),
                # Somebody else's refused connect doesn't wait either
                (second, "connect"),
            ):
                with self.subTest(signed_in=viewer.is_authenticated, process=process):
                    request.user = viewer
                    login = SimpleNamespace(account=account, state={"process": process})
                    self.assertTrue(strava_link.keeps_old_token(request, login))
        strava.assert_not_called()


@override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({"all"}))
class RefusedConnectTests(FakedStrava, TestCase):
    """Somebody connects an athlete that is linked to another account: that account stays as it was."""

    def setUp(self):
        super().setUp()
        self.holder = self.make_user("holder", writes=True)
        self.link(self.holder)
        self.client.force_login(self.user)

    def assert_left_alone(self, writes=True):
        self.assertEqual(self.writes(self.holder), writes)
        self.assertEqual(self.held(self.holder), "fresh-access")
        self.assertEqual(SocialToken.objects.get().token_secret, "fresh-refresh")
        self.assertEqual(list(SocialAccount.objects.values_list("user", flat=True)), [self.holder.pk])
        self.assertFalse(write_access.is_lost(self.holder.pk))

    def test_whatever_strava_grants(self):
        self.token(self.holder)
        for scope in (READ, "read", WRITE, None):
            with self.subTest(scope=scope):
                SocialToken.objects.update(token="old-access", token_secret="old-refresh")
                self.ask_to_write()
                self.assertEqual(self.back(scope, refresh=200), 3)
                self.assert_left_alone()
                self.assertFalse(self.writes())
                self.assertIsNone(self.missing())
                self.assertEqual(self.timeouts[-1], (3, 5))

    def test_writing_stays_off(self):
        UserProfile.objects.filter(user=self.holder).update(opt_in_strava_write=False)
        self.token(self.holder)
        self.ask_to_write()
        self.assertEqual(self.back(WRITE, refresh=200), 3)
        self.assert_left_alone(writes=False)

    def test_signed_out(self):
        """The session ended with the button still on the page."""
        self.token(self.holder)
        self.client.logout()
        self.assertEqual(self.back(READ, came_from="/app/import", refresh=200), 3)
        self.assert_left_alone()

    def test_an_old_token_that_does_not_refresh(self):
        self.token(self.holder)
        for refresh in (400, 401, 500, requests.ConnectionError("gone")):
            with self.subTest(refresh=refresh):
                cache.clear()
                self.client.force_login(self.user)
                SocialToken.objects.update(token="old-access")
                UserProfile.objects.filter(user=self.holder).update(opt_in_strava_write=True)
                self.back(READ, refresh=refresh)
                self.assertEqual(self.held(self.holder), "access-value")
                self.assertFalse(self.writes(self.holder))
                self.assertTrue(write_access.is_lost(self.holder.pk))

    def refused_connect_with_a_failing_refresh(self, refresh):
        """Every record of the Strava calls, formatted as a handler would: with what it has of traceback and stack."""
        with self.assertLogs("activities", "INFO") as logs:
            self.back(READ, refresh=refresh)
        return "\n".join(logging.Formatter().format(record) for record in logs.records)

    def test_no_answer_of_strava_in_a_log_when_the_refresh_fails(self):
        self.token(self.holder)
        written = self.refused_connect_with_a_failing_refresh(400)
        self.assertIn(f"Failed to refresh Strava token for user {self.holder.pk}: Fault", written)
        for answer in ("Bad Request", "Client Error"):
            self.assertNotIn(answer, written)

    @override_settings(ERROR_REPORT_EMAIL="reports@example.test")
    def test_a_refused_app_is_still_reported_by_mail(self):
        self.token(self.holder)
        refused = self.reply({"message": "Refused", "errors": [{"resource": "Application"}]}, 401)
        error_reports.reset()
        self.addCleanup(error_reports.reset)
        with mock.patch.object(error_reports, "_publish") as publish:
            # Not assertLogs: it would take the handler that mails out of the way
            self.back(READ, refresh=refused)
        publish.assert_called_once()
        report = publish.call_args.args[0]
        self.assertTrue(report["exception"].startswith("stravalib.exc."), report["exception"])
        self.assertIn("refresh_strava_token", [frame["function"] for frame in report["frames"]])

    def test_without_an_old_token(self):
        self.assertEqual(self.back(READ), 2)
        self.assertEqual(self.held(self.holder), "access-value")
        self.assertFalse(self.writes(self.holder))

    def test_the_own_athlete_again_is_not_refreshed(self):
        self.token(self.holder)
        self.client.force_login(self.holder)
        self.assertEqual(self.back(READ), 2)
        self.assertEqual(self.held(self.holder), "access-value")


@override_settings(NEW_CLIENT_ENABLED=True)
class LostWriteAccessTests(FakedStrava, TestCase):
    """Writing that went off without the user's doing is told, in every session."""

    def setUp(self):
        super().setUp()
        self.link(self.user)

    def writer(self):
        UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=True)

    def told(self):
        """What the state says in a session that knows nothing of any answer of Strava."""
        request = RequestFactory().get("/")
        request.user = self.user
        request.session = {}
        return strava_link.state(request)["missing"]

    def cached(self):
        return cache.get(write_access.key(self.user.pk))

    def replaced_at_sign_in(self):
        self.writer()
        self.token()
        self.back(READ, process="login", refresh=400)

    def test_a_sign_in_that_cannot_keep_the_token(self):
        self.replaced_at_sign_in()
        self.assertFalse(self.writes())
        self.assertEqual(self.told(), ["write"])
        # The session that signed in was told nothing of Strava's answer
        self.assertIsNone(self.missing())

    def test_a_sign_in_that_keeps_the_token_says_nothing(self):
        self.writer()
        self.token()
        self.back(READ, process="login", refresh=200)
        self.assertEqual(self.told(), [])

    def test_never_switched_on_says_nothing(self):
        self.token()
        for scope in (READ, "read"):
            with self.subTest(scope=scope):
                self.client.logout()
                cache.clear()  # allauth's pause between two codes to one address
                self.back(scope, process="login")
                self.assertEqual(self.told(), [])

    def test_never_twice(self):
        write_access.lost(self.user.pk)
        request = RequestFactory().get("/")
        request.user = self.user
        request.session = {"strava_missing": ["write"]}
        self.assertEqual(strava_link.state(request)["missing"], ["write"])
        request.session = {"strava_missing": ["read"]}
        self.assertEqual(strava_link.state(request)["missing"], ["read", "write"])
        self.assertEqual(request.session["strava_missing"], ["read"])

    def test_declined_in_one_session_and_granted_in_another(self):
        self.writer()
        request = RequestFactory().get("/")
        request.user = self.user
        request.session = {"strava_missing": ["read", "write"]}
        self.assertEqual(strava_link.state(request)["missing"], ["read"])

    def test_granted_without_having_asked_ends_it(self):
        write_access.lost(self.user.pk)
        self.writer()
        self.client.force_login(self.user)
        self.back(WRITE)
        self.assertIsNone(self.cached())

    def test_only_while_connected_and_off(self):
        write_access.lost(self.user.pk)
        self.writer()
        self.assertEqual(self.told(), [])
        UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=False)
        self.assertEqual(self.told(), ["write"])
        SocialAccount.objects.all().delete()
        self.assertEqual(self.told(), [])

    def test_granted_again(self):
        write_access.lost(self.user.pk)
        self.client.force_login(self.user)
        self.ask_to_write()
        self.back(WRITE)
        self.assertIsNone(self.cached())

    def test_not_granted_again_stays_said(self):
        write_access.lost(self.user.pk)
        self.client.force_login(self.user)
        self.ask_to_write()
        self.back(None)
        self.back(READ)
        self.assertEqual(self.told(), ["write"])

    def test_a_switch_either_way_ends_it(self):
        for wanted in (True, False):
            with self.subTest(wanted=wanted):
                write_access.lost(self.user.pk)
                request = RequestFactory().get("/")
                request.user = self.user
                request.session = {}
                strava_link.set_write(request, wanted)
                self.assertIsNone(self.cached())

    def test_disconnecting_ends_it(self):
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True)
        write_access.lost(self.user.pk)
        with mock.patch("activities.strava_link.disconnect_strava", return_value=True):
            strava_link.disconnect(self.user)
        self.assertIsNone(self.cached())

    def test_nothing_of_strava_is_kept_or_logged(self):
        with self.assertLogs(level="INFO") as logs:
            self.replaced_at_sign_in()
        self.assertIs(self.cached(), True)
        self.assertEqual(write_access.key(self.user.pk), f"zz-strava-write-lost:{self.user.pk}")
        for secret in (str(ATHLETE), "access-value", "refresh-value", "old-access", "old-refresh"):
            self.assertNotIn(secret, "\n".join(logs.output))

    def test_with_the_cache_down_all_goes_on(self):
        broken = mock.Mock()
        for method in (broken.get, broken.set, broken.delete):
            method.side_effect = RuntimeError("secret-of-the-cache")
        with mock.patch("activities.write_access.cache", broken), self.assertLogs("activities.write_access") as logs:
            self.replaced_at_sign_in()
            self.assertFalse(self.writes())
            self.assertEqual(self.told(), [])
            self.client.force_login(self.user)
            self.ask_to_write()
            self.back(WRITE)
            self.assertTrue(self.writes())
        self.assertEqual((broken.set.call_count, broken.delete.call_count), (1, 1))
        self.assertNotIn("secret-of-the-cache", "\n".join(logs.output))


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


class DisconnectTests(TransactionTestCase):
    """Committed rows: the revoke must come after the commit. Strava is a server on this computer."""

    def setUp(self):
        cache.clear()
        self.app = SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        self.user = self.make_user("skier", ["first", "second"])
        self.other = self.make_user("other", ["theirs"])
        environment = mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"})
        environment.start()
        self.addCleanup(environment.stop)

    def make_user(self, name, tokens):
        user = User.objects.create_user(name, f"{name}@example.test")
        UserProfile.objects.create(user=user, opt_in_strava_write=True)
        EmailAddress.objects.create(user=user, email=user.email, verified=True)
        for value in tokens:
            account = SocialAccount.objects.create(user=user, provider="strava", uid=f"athlete-{value}")
            SocialToken.objects.create(
                account=account,
                app=self.app,
                token=f"{value}-access",
                token_secret=f"{value}-refresh",
                expires_at=datetime.now(timezone.utc) + timedelta(hours=3),
            )
        return user

    def strava(self, status=200, on_request=lambda: None):
        """A stand-in on a local port. ``seen`` lists what was asked of it."""
        server = ThreadingHTTPServer(("127.0.0.1", 0), StravaStub)
        server.seen, server.statuses, server.on_request = [], {"/oauth/deauthorize": status}, on_request
        server.bodies = {}
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def resolve_url(protocol, url):
            path = url.split("/api/v3/")[-1].split("strava.com/")[-1].lstrip("/")
            return f"http://127.0.0.1:{server.server_port}/{path}"

        patcher = mock.patch("stravalib.protocol.ApiV3.resolve_url", new=resolve_url)
        patcher.start()
        self.addCleanup(patcher.stop)
        return server

    def links(self, user):
        return (
            SocialAccount.objects.filter(user=user).count(),
            SocialToken.objects.filter(account__user=user).count(),
            UserProfile.objects.get(user=user).opt_in_strava_write,
        )

    def test_every_link_goes_and_is_revoked_after_the_commit(self):
        seen = []
        server = self.strava(on_request=lambda: seen.append(self.links(self.user)) or connection.close())
        self.assertIs(strava_link.disconnect(self.user), True)
        self.assertEqual([auth.split()[-1] for _, auth in server.seen], ["first-access", "second-access"], server.seen)
        self.assertEqual(seen, [(0, 0, False)] * 2)
        self.assertEqual(self.links(self.other), (1, 1, True))
        self.assertIsNone(strava_link.disconnect(self.user))
        self.assertEqual(len(server.seen), 2)

    def test_what_strava_answers(self):
        for status, revoked in ((500, False), (401, True)):
            with self.subTest(status=status):
                user = self.make_user(f"user{status}", [f"t{status}"])
                self.strava(status)
                self.assertIs(strava_link.disconnect(user), revoked)
                self.assertEqual(self.links(user), (0, 0, False))

    def test_two_at_once_revoke_once(self):
        server = self.strava()
        SocialAccount.objects.filter(uid="athlete-second").delete()
        together = threading.Barrier(2, timeout=10)
        results = []

        def run():
            together.wait()
            try:
                results.append(strava_link.disconnect(self.user))
            finally:
                connection.close()

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertCountEqual(results, [True, None])
        self.assertEqual(len(server.seen), 1)

    def test_a_locked_row_changes_nothing(self):
        server = self.strava()
        worker = connections.create_connection("default")
        self.addCleanup(worker.close)
        worker.set_autocommit(False)
        self.addCleanup(worker.rollback)
        with worker.cursor() as cursor:
            cursor.execute("SELECT id FROM socialaccount_socialtoken WHERE token = %s FOR UPDATE", ["second-access"])
        with mock.patch("activities.strava_link.LOCK_TIMEOUT", "200ms"), self.assertRaises(strava_link.Busy):
            strava_link.disconnect(self.user)
        self.assertEqual(self.links(self.user), (2, 2, True))
        self.assertEqual(server.seen, [])

    def test_without_a_confirmed_address(self):
        server = self.strava()
        EmailAddress.objects.filter(user=self.user).update(verified=False)
        with self.assertRaises(strava_link.NoWayIn):
            strava_link.disconnect(self.user)
        self.assertEqual(self.links(self.user), (2, 2, True))
        self.assertEqual(server.seen, [])
