"""Days that only their user can see on Strava come only while that is switched on (ADR-0016). Strava is faked."""

from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialToken
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from stravalib.model import DetailedActivity, SummaryActivity

from activities import first_import, history_import, private_days, strava_link, sync_status
from activities.models import Activity, IgnoredSource
from activities.tasks import _list_and_queue_strava_activities, sync_strava_activity_task
from activities.tests.test_history_import import HistoryBase
from activities.tests.test_strava_attach import CACHES, StravaApiMixin, make_activity, strava_payload
from activities.tests.test_strava_link import READ, WRITE, FakedStrava
from core.models import UserProfile

User = get_user_model()
ALL = "read,activity:read,activity:read_all"
QUEUE = "activities.first_import.sync_user_activities_task.delay"


def switch(user, on):
    UserProfile.objects.filter(user=user).update(strava_read_private=on)


@override_settings(NEW_CLIENT_ENABLED=True, HISTORY_IMPORT_DAILY_ALLOWANCE=None)
class SwitchTests(FakedStrava, TestCase):
    """Asking Strava, its answer, and what follows, through the real views."""

    def setUp(self):
        super().setUp()
        self.link(self.user)
        self.client.force_login(self.user)
        self.tokens = []  # the token held when each full import was queued
        self.delay = self.patch(QUEUE)
        self.delay.side_effect = lambda *args, **kwargs: self.tokens.append(self.held())

    def on(self, user=None):
        return UserProfile.objects.get(user=user or self.user).strava_read_private

    def ask(self, **also):
        session = self.client.session
        session.update({"strava_ask_private": True, **also})
        session.save()

    def come_back(self, scope, **more):
        with self.captureOnCommitCallbacks(execute=True):
            return self.back(scope, **more)

    def sign_in(self, scope, refresh=None):
        self.client.logout()
        return self.come_back(scope, process="login", refresh=refresh)

    def asked(self):
        return "activity:read_all" in self.start()[0]

    def test_asked_at_strava_only_after_switching_on(self):
        self.assertFalse(self.on())
        self.assertFalse(self.asked())
        self.ask()
        self.assertTrue(self.asked())
        self.assertFalse(self.on())

    def test_granted_switches_on_and_imports_with_the_new_token(self):
        self.token()
        self.ask()
        # At once, as outside a test's transaction, so that queueing too early shows
        with mock.patch("activities.first_import.transaction.on_commit", side_effect=lambda queue: queue()):
            self.come_back(ALL)
        self.assertTrue(self.on())
        self.assertIsNone(self.missing())
        self.delay.assert_called_once_with(self.user.pk, all=True, update=False)
        self.assertEqual(self.tokens, ["access-value"])
        self.assertNotIn("strava_ask_private", self.client.session)
        # While it is on, connecting again asks for it too and imports nothing again
        cache.clear()
        self.assertTrue(self.asked())
        self.come_back(ALL)
        self.assertTrue(self.on())
        self.delay.assert_called_once()

    def test_a_new_link_switches_nothing_on(self):
        """It can only be asked for with a link; the wish of an earlier one ends here, as for writing."""
        SocialAccount.objects.all().delete()
        self.queue.side_effect = first_import.queue_first_import
        self.ask()
        self.come_back(ALL)
        self.assertFalse(self.on())
        self.delay.assert_called_once()

    def test_not_granted_stays_off_and_says_so(self):
        for scope in (READ, "read", None):
            with self.subTest(scope=scope):
                self.ask()
                self.come_back(scope)
                self.assertFalse(self.on())
                self.assertIn("private", self.missing())
        self.delay.assert_not_called()

    def test_cancelled_stays_off(self):
        self.ask(strava_reauth_needed=True)
        state = self.start()[1]
        self.client.get(reverse("strava_callback"), {"error": "access_denied", "state": state})
        self.assertFalse(self.on())
        self.assertNotIn("strava_ask_private", self.client.session)
        self.assertFalse(self.asked())

    def test_another_way_to_strava_forgets_the_wish(self):
        self.ask(strava_reauth_needed=True)
        self.start(came_from="/app/import")
        self.assertFalse(self.asked())

    def test_granted_without_having_asked_changes_nothing(self):
        self.come_back(ALL)
        self.assertFalse(self.on())
        self.assertIsNone(self.missing())
        self.delay.assert_not_called()

    def test_writing_follows_its_own_box(self):
        for scope, writes, private in (
            (WRITE, True, False),
            (ALL, False, True),
            # Private activities cover the others
            ("read,activity:read_all,activity:write", True, True),
        ):
            with self.subTest(scope=scope):
                UserProfile.objects.update(opt_in_strava_write=False, strava_read_private=False)
                self.ask(strava_reauth_write_scope=True)
                self.come_back(scope)
                self.assertEqual((self.writes(), self.on()), (writes, private))
                missing = [what for what, granted in (("write", writes), ("private", private)) if not granted]
                self.assertEqual(self.missing(), missing or None)

    def test_a_new_token_that_may_do_less_switches_off_and_says_so(self):
        switch(self.user, True)
        self.come_back(READ)
        self.assertFalse(self.on())
        self.assertEqual(self.missing(), ["private"])

    def test_without_a_scope_it_stays_on(self):
        switch(self.user, True)
        self.come_back(None)
        self.assertTrue(self.on())
        self.assertIsNone(self.missing())

    def test_a_sign_in_keeps_the_token_while_it_works(self):
        self.token()
        for writes, scope in ((False, READ), (True, READ), (True, WRITE), (False, None)):
            with self.subTest(writes=writes, scope=scope):
                cache.clear()  # allauth's pause between two codes to one address
                UserProfile.objects.update(opt_in_strava_write=writes, strava_read_private=True)
                self.assertEqual(self.sign_in(scope, refresh=200), 3)
                self.assertEqual(self.held(), "fresh-access")
                self.assertEqual((self.writes(), self.on()), (writes, True))

    def test_a_sign_in_that_cannot_keep_the_token_switches_off_and_says_so(self):
        self.token()
        switch(self.user, True)
        self.sign_in(READ, refresh=400)
        self.assertEqual(self.held(), "access-value")
        self.assertFalse(self.on())
        self.assertEqual(self.missing(), ["private"])

    def test_a_sign_in_that_grants_everything_stores_the_new_token(self):
        self.token()
        switch(self.user, True)
        self.assertEqual(self.sign_in(ALL), 2)
        self.assertEqual(self.held(), "access-value")
        self.assertTrue(self.on())
        self.delay.assert_not_called()

    def test_the_link_of_someone_else_changes_nothing_here(self):
        SocialAccount.objects.all().delete()
        other = self.make_user("other")
        self.link(other)
        for mine in (False, True):
            with self.subTest(mine=mine):
                switch(self.user, mine)
                switch(other, False)
                self.ask()
                # They hold no token at first, so this one is stored
                self.come_back(ALL, refresh=200)
                self.assertEqual((self.on(), self.on(other)), (mine, False))
                self.assertIsNone(self.missing())
        self.delay.assert_not_called()

    def test_off_and_on_again_imports_again(self):
        for _ in range(2):
            self.ask()
            self.come_back(ALL)
            request = SimpleNamespace(user=self.user, session={"strava_missing": ["read", "private"]})
            strava_link.set_private(request, False)
            self.assertFalse(self.on())
            self.assertEqual(request.session, {"strava_missing": ["read"]})
        self.assertEqual(self.delay.call_count, 2)

    def test_five_full_imports_a_day(self):
        for _ in range(5):
            first_import.queue_private_import(self.user, 1)
            first_import.forget_private_import(self.user.pk, 1)
        with self.assertLogs("activities.first_import", "WARNING"):
            first_import.queue_private_import(self.user, 1)
        self.assertEqual(first_import.hit("first_import", self.user, limits=first_import.IMPORT_LIMITS).allowed, False)

    def test_disconnecting_switches_off(self):
        self.token()
        switch(self.user, True)
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True, primary=True)
        with mock.patch("activities.strava_link.disconnect_strava", return_value=True):
            strava_link.disconnect(self.user)
        self.assertFalse(self.on())
        self.assertFalse(SocialToken.objects.exists())


@override_settings(CACHES=CACHES)
class ImportTests(StravaApiMixin, TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("a", "a@example.com")
        UserProfile.objects.get_or_create(user=self.user)
        self.patch_strava()
        self.strava(private=True)

    def strava(self, private, age=timedelta(days=1)):
        self.load.return_value = strava_payload(timezone.now() - age)
        self.load.return_value.private = private

    def here(self):
        return Activity.objects.filter(strava_id=42).exists()

    def test_the_flag_is_read_from_stravas_own_models(self):
        for model in (SummaryActivity, DetailedActivity):
            for value, private in ((True, True), (False, False), (None, False)):
                self.assertIs(private_days.is_private(model(private=value)), private)

    def test_switched_off_none_comes_whatever_the_token_could(self):
        for update in (False, True):
            for quiet in (False, True):
                with self.subTest(update=update, quiet=quiet):
                    sync_strava_activity_task(self.user.id, 42, update, quiet=quiet)
                    self.assertFalse(self.here())
        self.streams.assert_not_called()

    def test_one_left_out_counts_as_done_and_is_logged_without_its_id(self):
        # Long, so that it isn't part of the user's own number, which the line does name
        strava_id = self.load.return_value.id = 98765432101
        sync_status.listed(self.user.id, 1, {})
        with self.assertLogs("activities", "INFO") as logs:
            sync_strava_activity_task(self.user.id, strava_id, track=True)
        self.assertEqual(sync_status.get(self.user.id)["ok"], 1)
        self.assertTrue(any("was not imported: switched off" in line for line in logs.output))
        self.assertNotIn(str(strava_id), "".join(line for line in logs.output if "switched off" in line))

    def test_switched_on_they_come(self):
        switch(self.user, True)
        sync_strava_activity_task(self.user.id, 42)
        self.assertTrue(self.here())

    def test_switched_off_while_strava_is_asked(self):
        switch(self.user, True)
        streams = self.streams.return_value

        def meanwhile(*args):
            switch(self.user, False)
            return streams

        self.streams.side_effect = meanwhile
        sync_strava_activity_task(self.user.id, 42)
        self.assertFalse(self.here())

    def test_one_that_is_here_can_be_processed_again(self):
        activity = make_activity(self.user, strava_id=42)
        version = activity.version
        sync_strava_activity_task(self.user.id, 42, True)
        activity.refresh_from_db()
        self.assertGreater(activity.version, version)

    def test_made_public_it_comes(self):
        sync_strava_activity_task(self.user.id, 42)
        self.assertFalse(self.here())
        self.strava(private=False)
        sync_strava_activity_task(self.user.id, 42)
        self.assertTrue(self.here())

    def test_a_restored_one_stays_deleted_while_switched_off(self):
        sync_strava_activity_task(self.user.id, 42, restored=timezone.now().isoformat())
        self.assertFalse(self.here())
        self.assertTrue(IgnoredSource.objects.filter(user=self.user, external_id="42").exists())

    def silence(self, **kwargs):
        """What the import tells the parser."""
        with mock.patch("activities.tasks.sync_strava_activity") as parser:
            sync_strava_activity_task(self.user.id, 42, **kwargs)
        return {key: parser.call_args.kwargs.get(key) for key in ("write_back", "notify")}

    def test_only_an_older_private_day_arrives_quietly(self):
        switch(self.user, True)
        quiet, usual = {"write_back": False, "notify": False}, {"write_back": None, "notify": None}
        for private, days, expected in ((True, 8, quiet), (True, 6, usual), (False, 8, usual)):
            with self.subTest(private=private, days=days):
                self.strava(private, timedelta(days=days))
                self.assertEqual(self.silence(), expected)
        # Here already: nothing arrives
        make_activity(self.user, strava_id=42)
        self.strava(True, timedelta(days=8))
        self.assertEqual(self.silence(update=True), usual)


class ListingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("a", "a@example.com")
        UserProfile.objects.get_or_create(user=self.user)
        make_activity(self.user, strava_id=1)
        IgnoredSource.objects.create(user=self.user, provider="strava", external_id="2")

    def listed(self, update=False):
        activities = [
            SimpleNamespace(id=pk, type="AlpineSki" if pk != 5 else "Run", private=pk != 4) for pk in range(1, 6)
        ]
        with (
            mock.patch("activities.tasks.load_activities", return_value=activities),
            mock.patch("activities.tasks.drain_strava_sync_task.delay") as drain,
        ):
            _list_and_queue_strava_activities(self.user.id, False, update)
        return drain.call_args.args[1]

    def test_switched_off_private_ones_are_left_out(self):
        self.assertEqual(self.listed(), [4])
        skipped = sync_status.get(self.user.id)["skipped"]
        self.assertEqual(skipped, {"not_ski": 1, "deleted": 1, "already_imported": 1})
        # One that is here is processed again
        self.assertEqual(self.listed(update=True), [1, 4])

    def test_switched_on_they_are_queued(self):
        switch(self.user, True)
        self.assertEqual(self.listed(), [3, 4])


class HistoryTests(HistoryBase):
    """The older days, with a daily allowance."""

    def fake_listing(self, user, before=None, after=None):
        for activity in super().fake_listing(user, before, after):
            activity.private = activity.id == 1
            yield activity

    def test_private_ones_only_when_switched_on(self):
        user = self.add_user("a", days_ago=[400, 500])
        self.run_chain()
        self.assertEqual(self.ids(), [2])
        # The full import that follows the switch walks back again
        switch(user, True)
        history_import.reset(user.id, self.now)
        self.run_chain()
        self.assertEqual(self.ids(), [2, 1])
