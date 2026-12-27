"""The write of the Strava description: what is retried, deferred or given up, and at which log level.

Strava is faked at the client: one stored text, which get_activity returns and update_activity replaces, so the token
handling and the parser run as they are.
"""

import logging
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import requests
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from celery.exceptions import Reject, Retry
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from stravalib.exc import AccessUnauthorized, Fault, ObjectNotFound

from activities import strava_interface, write_access
from activities.activity_parser import ActivityParser
from activities.models import Activity, Lap, LiftRide
from activities.tasks import (
    drain_strava_sync_task,
    parse_strava_activities_task,
    sync_strava_activity_task,
    update_strava_description_task,
)
from activities.tests.helpers import make_activity
from core.models import UserProfile
from osm.models import Aerialway

SECRET = "quoted-by-strava"
NOW = timezone.now


def fault(status, cls=Fault, text=SECRET):
    return cls(f"{status} {text}", response=SimpleNamespace(status_code=status))


class FakeStrava:
    """One activity's text on Strava. ``fail[call]`` is a list of errors that the next such calls raise."""

    def __init__(self, description=""):
        self.description = description
        self.fail = {"get": [], "put": [], "refresh": []}
        self.calls = []
        self.puts = []
        self.timeouts = []
        self.put_is_saved_before_failing = False

    def client(self, access_token=None, requests_session=None):
        timeout = getattr(requests_session, "timeout", None)

        def call(name):
            self.calls.append(name)
            if name != "refresh":
                self.timeouts.append((name, timeout))
            if self.fail[name]:
                raise self.fail[name].pop(0)

        def get_activity(activity_id):
            call("get")
            return SimpleNamespace(description=self.description)

        def update_activity(activity_id, description):
            if self.put_is_saved_before_failing:
                self.description = description
            call("put")
            self.description = description
            self.puts.append(description)

        def refresh_access_token(**kwargs):
            call("refresh")
            return {"access_token": "new", "refresh_token": "new-refresh", "expires_at": 4000000000}

        return SimpleNamespace(
            get_activity=get_activity, update_activity=update_activity, refresh_access_token=refresh_access_token
        )


class DescriptionBase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        self.profile = UserProfile.objects.create(user=self.user, opt_in_strava_write=True, profile_confirmed=True)
        self.app = SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        self.account = SocialAccount.objects.create(user=self.user, provider="strava", uid="1")
        self.token = SocialToken.objects.create(
            app=self.app,
            account=self.account,
            token="t",
            token_secret="r",
            expires_at=NOW() + timedelta(days=1),
        )
        self.activity = make_activity(self.user, NOW(), 77)
        self.lap = Lap.objects.create(
            activity=self.activity,
            lap_index=1,
            timestamp=NOW(),
            start_time=NOW(),
            start_position=self.activity.start_position,
            end_position=self.activity.start_position,
            total_elapsed_time=timedelta(minutes=5),
            total_timer_time=timedelta(minutes=5),
            total_distance=1000,
        )
        self.ride("Gondola")
        self.strava = FakeStrava("My day")
        patcher = mock.patch.object(strava_interface, "_client", self.strava.client)
        patcher.start()
        self.addCleanup(patcher.stop)

    def ride(self, name):
        lift = Aerialway.objects.create(aerialway="gondola", name=name)
        return LiftRide.objects.create(lap=self.lap, aerialway=lift, uphill=True, timestamp=NOW())

    def run_task(self, **kwargs):
        """One run as a worker makes it; returns the arguments of its retry, or None."""
        task = update_strava_description_task
        task.push_request(called_directly=False, retries=0)
        try:
            with mock.patch.object(task, "retry", side_effect=Retry()) as retry:
                try:
                    task.run(self.activity.id, **kwargs)
                except Retry:
                    pass
        finally:
            task.pop_request()
        if not retry.called:
            return None
        retry.assert_called_once()
        return retry.call_args.kwargs

    def run_retry(self, retried):
        kwargs = dict(retried["kwargs"])
        self.assertEqual(kwargs.pop("activity_id"), self.activity.id)
        return self.run_task(**kwargs)

    def assert_one_block(self):
        self.assertEqual(self.strava.description.count("tracked by Slopelog.com"), 1)

    def levels(self, logs):
        return [record.levelname for record in logs.records if record.name == "activities.tasks"]

    def assert_nothing_quoted(self, logs):
        formatter = logging.Formatter()
        self.assertNotIn(SECRET, "\n".join(formatter.format(record) for record in logs.records))


class DeferralTests(DescriptionBase):
    def test_429_is_deferred_and_the_text_written_once(self):
        for call in ("get", "put", "refresh"):
            with self.subTest(call=call):
                cache.clear()
                self.strava.description = "My day"
                self.strava.puts.clear()
                if call == "refresh":
                    SocialToken.objects.filter(pk=self.token.pk).update(expires_at=NOW())
                self.strava.fail[call] = [fault(429)]
                retried = self.run_task()
                self.assertEqual(retried["kwargs"], {"activity_id": self.activity.id, "_deferrals": 1})
                self.assertTrue(1 <= retried["countdown"] <= 1500)
                self.assertEqual(self.strava.puts, [])

                cache.clear()  # the next window
                self.assertIsNone(self.run_retry(retried))
                self.assertEqual(len(self.strava.puts), 1)
                self.assert_one_block()

    def test_error_count_survives_a_deferral(self):
        self.strava.fail["get"] = [fault(429)]
        retried = self.run_task(_errors=2)
        self.assertEqual(retried["kwargs"], {"activity_id": self.activity.id, "_errors": 2, "_deferrals": 1})

        # also when the run is deferred before it calls Strava
        self.strava.calls.clear()
        with mock.patch("activities.strava_quota.worker_defer_seconds", return_value=60):
            retried = self.run_task(_errors=2)
        self.assertEqual(retried["kwargs"], {"activity_id": self.activity.id, "_errors": 2, "_deferrals": 1})
        self.assertEqual(self.strava.calls, [])

    def test_retry_after_an_error_keeps_the_deferrals(self):
        self.strava.fail["get"] = [fault(500)]
        retried = self.run_task(_deferrals=4)
        self.assertEqual(retried["kwargs"], {"activity_id": self.activity.id, "_deferrals": 4, "_errors": 1})


class OutageTests(DescriptionBase):
    ERRORS = [
        ("500", lambda: fault(500)),
        ("503", lambda: fault(503)),
        ("read timeout", lambda: requests.ReadTimeout(SECRET)),
        ("connect timeout", lambda: requests.ConnectTimeout(SECRET)),
        ("no connection", lambda: requests.ConnectionError(SECRET)),
        ("answer cut off", lambda: requests.exceptions.ChunkedEncodingError(SECRET)),
    ]

    def test_three_retries_then_one_warning(self):
        for name, error in self.ERRORS:
            for call in ("get", "put", "refresh"):
                with self.subTest(name, call=call):
                    self.strava.description = "My day"
                    self.strava.fail[call] = [error() for _ in range(4)]
                    countdowns, kwargs = [], {}
                    with self.assertLogs("activities", "INFO") as logs:
                        while True:
                            if call == "refresh":
                                SocialToken.objects.filter(pk=self.token.pk).update(expires_at=NOW())
                            retried = self.run_task(**kwargs)
                            if retried is None:
                                break
                            countdowns.append(retried["countdown"])
                            kwargs = dict(retried["kwargs"])
                            kwargs.pop("activity_id")
                    self.assertEqual(countdowns, [300, 900, 2700])
                    self.assertEqual(self.levels(logs), ["INFO", "INFO", "INFO", "WARNING"])
                    if call != "refresh":  # a failed refresh logs an ERROR with Strava's text (#353)
                        self.assertNotIn("ERROR", [record.levelname for record in logs.records])
                        self.assert_nothing_quoted(logs)

    def test_put_that_timed_out_but_was_saved_is_not_repeated(self):
        self.strava.put_is_saved_before_failing = True
        self.strava.fail["put"] = [requests.ReadTimeout()]
        retried = self.run_task()
        self.strava.calls.clear()
        with self.assertLogs("activities.tasks", "INFO") as logs:
            self.assertIsNone(self.run_retry(retried))
        self.assertEqual(self.strava.calls, ["get"])
        self.assertIn("description updated", logs.output[-1])
        self.assert_one_block()

    def test_a_broker_error_is_not_retried_as_a_strava_error(self):
        self.strava.fail["get"] = [fault(500)]
        task = update_strava_description_task
        task.push_request(called_directly=False, retries=0)
        try:
            with mock.patch.object(task, "apply_async", side_effect=requests.ConnectionError("broker")) as publish:
                with self.assertRaises(Reject):
                    task.run(self.activity.id)
        finally:
            task.pop_request()
        publish.assert_called_once()


class GivingUpTests(DescriptionBase):
    def test_other_4xx_give_up_with_a_warning(self):
        for error in (fault(400), fault(401, AccessUnauthorized), fault(403), fault(404, ObjectNotFound)):
            for call in ("get", "put"):
                with self.subTest(error=type(error).__name__, status=error.response.status_code, call=call):
                    self.strava.fail[call] = [error]
                    with self.assertLogs("activities", "INFO") as logs:
                        self.assertIsNone(self.run_task())
                    self.assertEqual(self.levels(logs), ["WARNING"])
                    self.assertNotIn("ERROR", [record.levelname for record in logs.records])
                    self.assert_nothing_quoted(logs)

    def test_missing_write_permission_resets_the_opt_in(self):
        self.strava.fail["put"] = [fault(401, AccessUnauthorized, f"activity:write_permission missing {SECRET}")]
        with self.assertLogs("activities", "INFO") as logs, self.assertLogs("core", "INFO") as core_logs:
            self.assertIsNone(self.run_task())
        self.assertEqual(self.levels(logs), ["WARNING"])
        self.assertEqual({record.levelname for record in core_logs.records} - {"INFO"}, {"WARNING"})
        self.assertNotIn("ERROR", [record.levelname for record in logs.records])
        self.assert_nothing_quoted(logs)
        self.assert_nothing_quoted(core_logs)
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.opt_in_strava_write)
        self.assertTrue(write_access.is_lost(self.user.pk))

    def test_switched_off_while_the_write_was_in_flight(self):
        def switched_off_then_refused(*args, **kwargs):
            UserProfile.objects.filter(user=self.user).update(opt_in_strava_write=False)
            raise strava_interface.StravaWritePermissionError("refused")

        refused = mock.patch("activities.activity_parser.update_activity_description", switched_off_then_refused)
        with refused, self.assertLogs("activities", "INFO"):
            self.assertIsNone(self.run_task())
        self.assertFalse(write_access.is_lost(self.user.pk))

    def test_other_errors_do_not_count_as_lost_access(self):
        errors = [fault(code) for code in (400, 403, 429, 500, 503)]
        errors += [fault(401, AccessUnauthorized), requests.ReadTimeout(), requests.ConnectionError()]
        for error in errors:
            for call in ("get", "put"):
                with self.subTest(error=str(error), call=call):
                    cache.clear()
                    self.strava.fail[call] = [error]
                    self.run_task()
                    self.assertFalse(write_access.is_lost(self.user.pk))

    def test_a_refused_write_with_the_cache_down(self):
        self.strava.fail["put"] = [fault(401, AccessUnauthorized, "activity:write_permission missing")]
        with mock.patch("activities.write_access.cache.set", side_effect=RuntimeError):
            with self.assertLogs("activities", "INFO") as logs:
                self.assertIsNone(self.run_task())
        self.assertEqual(self.levels(logs), ["WARNING"])
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.opt_in_strava_write)

    def assert_ends_without_strava(self, text):
        with self.assertLogs("activities", "INFO") as logs:
            self.assertIsNone(self.run_task())
        self.assertEqual(self.levels(logs), ["INFO"])
        self.assertEqual(len(logs.records), 1)
        self.assertIn(text, logs.output[0])
        self.assertEqual(self.strava.calls, [])

    def test_no_strava_link(self):
        self.token.delete()
        self.assert_ends_without_strava("no Strava link")
        self.account.delete()
        self.assert_ends_without_strava("no Strava link")

    def test_no_strava_id(self):
        Activity.objects.filter(pk=self.activity.pk).update(strava_id=None)
        self.assert_ends_without_strava("not a Strava activity")

    def test_unexpected_errors_are_raised_and_logged_once(self):
        for error in (RuntimeError("boom"), ValueError("bad data"), Fault("no response"), fault(302)):
            with self.subTest(error=repr(error)):
                self.strava.fail["get"] = [error]
                with mock.patch.object(update_strava_description_task, "retry") as retry:
                    with self.assertLogs("celery", "INFO") as celery_logs, self.assertNoLogs("activities", "WARNING"):
                        result = update_strava_description_task.apply(args=(self.activity.id,))
                self.assertIs(result.result, error)
                retry.assert_not_called()
                self.assertEqual([r.levelname for r in celery_logs.records], ["ERROR"])


class WhileWaitingTests(DescriptionBase):
    def setUp(self):
        super().setUp()
        self.strava.fail["get"] = [fault(503)]
        self.retried = self.run_task()
        self.strava.calls.clear()

    def test_opt_in_turned_off(self):
        UserProfile.objects.filter(pk=self.profile.pk).update(opt_in_strava_write=False)
        self.assertIsNone(self.run_retry(self.retried))
        self.assertEqual(self.strava.calls, [])

    def test_day_deleted(self):
        Activity.objects.filter(pk=self.activity.pk).delete()
        with self.assertLogs("activities.tasks", "INFO") as logs:
            self.assertIsNone(self.run_retry(self.retried))
        self.assertEqual(self.levels(logs), ["INFO"])
        self.assertEqual(self.strava.calls, [])

    def test_rides_corrected(self):
        self.ride("T-bar")
        self.assertIsNone(self.run_retry(self.retried))
        self.assertIn("T-bar", self.strava.description)
        self.assert_one_block()

    def test_text_edited_on_strava(self):
        self.strava.description = "Edited meanwhile"
        self.assertIsNone(self.run_retry(self.retried))
        self.assertTrue(self.strava.description.endswith("Edited meanwhile"))
        self.assert_one_block()


class RepeatTests(DescriptionBase):
    def test_unchanged_text_is_not_written_again(self):
        self.assertIsNone(self.run_task())
        self.strava.calls.clear()
        with self.assertLogs("activities.tasks", "INFO") as logs:
            self.assertIsNone(self.run_task())
        self.assertEqual(self.strava.calls, ["get"])
        self.assertIn("description updated", logs.output[-1])

    def test_two_updates_of_the_same_day_leave_one_block(self):
        self.run_task()
        self.ride("T-bar")
        self.run_task()
        self.assertEqual(len(self.strava.puts), 2)
        self.assertIn("T-bar", self.strava.description)
        self.assertTrue(self.strava.description.endswith("My day"))
        self.assert_one_block()


class BlockTests(DescriptionBase):
    BLOCK = "🎿 1x Gondola - tracked by Slopelog.com 🎿"

    def generate(self, existing):
        return ActivityParser().generate_strava_description(self.activity, existing)

    def test_only_our_own_block_is_replaced(self):
        old = "🎿 9x Old - tracked by SlopeLog.com 🎿"
        cases = {
            "no block": ("Great day", "Great day"),
            "no block, emoji": ("🎿 powder 🎿", "🎿 powder 🎿"),
            "emoji above": (f"🎿 powder\n\n{old}", "🎿 powder"),
            "emoji below": (f"{old}\n\nmore 🎿", "more 🎿"),
            "emoji on both sides": (f"🎿 first\n{old}\n🎿 last", "🎿 first\n\n🎿 last"),
            "doubled emoji next to it": (f"🎿🎿{old}🎿", "🎿🎿🎿"),
            "two blocks": (f"{old}\n\n{old}\n\nGreat day", "Great day"),
            "line break and dash in a name": ("🎿 2x Alp-Express\nII - tracked by SlopeLog.com 🎿\n\nOK", "OK"),
            "new block": (f"{self.BLOCK}\n\nGreat day", "Great day"),
            "old and new block": (f"{old}\n\n{self.BLOCK}\n\nGreat day", "Great day"),
            "the user names the old spelling": (f"{old}\n\nsee SlopeLog.com", "see SlopeLog.com"),
        }
        for name, (existing, kept) in cases.items():
            with self.subTest(name):
                result = self.generate(existing)
                self.assertEqual(result, f"{self.BLOCK}\n\n{kept}")
                self.assertEqual(self.generate(result), result)

    def test_alone(self):
        self.assertEqual(self.generate(""), self.BLOCK)
        self.assertEqual(self.generate(self.BLOCK), self.BLOCK)


class SpellingTests(DescriptionBase):
    OLD = "🎿 1x Gondola - tracked by SlopeLog.com 🎿"
    NEW = "🎿 1x Gondola - tracked by Slopelog.com 🎿"

    def assert_read_only(self, description):
        self.strava.description = description
        self.strava.calls.clear()
        self.assertIs(ActivityParser().update_strava_description(self.activity), True)
        self.assertEqual(self.strava.calls, ["get"])
        self.assertEqual(self.strava.description, description)

    def assert_written_once(self, description, expected):
        self.strava.description = description
        self.strava.puts.clear()
        self.assertIsNone(self.run_task())
        self.assertEqual(self.strava.puts, [expected])

    def test_old_block_with_the_same_rides_is_left(self):
        for text in (self.OLD, f"{self.OLD}\n\nMy day"):
            with self.subTest(text):
                self.assert_read_only(text)

    def test_old_block_with_other_rides_gets_the_new_spelling(self):
        self.ride("T-bar")
        self.strava.description = f"{self.OLD}\n\nMy day"
        self.assertIsNone(self.run_task())
        self.assertEqual(len(self.strava.puts), 1)
        self.assertIn("T-bar", self.strava.description)
        self.assertTrue(self.strava.description.endswith("My day"))
        self.assertNotIn("SlopeLog", self.strava.description)
        self.assert_one_block()

    def test_more_than_one_block_becomes_one(self):
        for blocks in (f"{self.OLD}\n\n{self.NEW}", f"{self.NEW}\n\n{self.OLD}", f"{self.OLD}\n\n{self.OLD}"):
            with self.subTest(blocks):
                self.assert_written_once(f"{blocks}\n\nMy day", f"{self.NEW}\n\nMy day")

    def test_new_block_with_the_same_rides_is_left(self):
        self.assert_read_only(f"{self.NEW}\n\nMy day")

    def test_the_users_own_old_spelling_stays(self):
        own_texts = ("SlopeLog.com is great", "Mine - tracked by SlopeLog.com 🎿")
        for own in own_texts:
            with self.subTest(own):
                self.assert_written_once(own, f"{self.NEW}\n\n{own}")
                self.assert_read_only(f"{self.NEW}\n\n{own}")
                self.assert_read_only(f"{self.OLD}\n\n{own}")


class TimeoutTests(DescriptionBase):
    def test_task_timeouts(self):
        self.run_task()
        self.assertEqual(self.strava.timeouts, [("get", (3, 30)), ("put", (3, 30))])

    def test_button_timeouts(self):
        Activity.objects.filter(pk=self.activity.pk).update(manually_modified=True)
        self.client.force_login(self.user)
        self.client.post(reverse("update_strava_description_api", args=[self.activity.id]))
        self.assertEqual(self.strava.timeouts, [("get", (3, 5)), ("put", (3, 5))])

    def test_session_hands_its_timeout_to_requests(self):
        with mock.patch.object(requests.Session, "request") as request:
            strava_interface._TimeoutSession((3, 5)).put("https://example.invalid")
        self.assertEqual(request.call_args.kwargs["timeout"], (3, 5))

    def test_imports_keep_their_own_session(self):
        strava_interface.load_activity(self.user, 77)
        self.assertEqual(self.strava.timeouts, [("get", None)])


class ButtonTests(DescriptionBase):
    def setUp(self):
        super().setUp()
        Activity.objects.filter(pk=self.activity.pk).update(manually_modified=True)
        self.client.force_login(self.user)

    def post(self):
        return self.client.post(reverse("update_strava_description_api", args=[self.activity.id]))

    FAILED = {"error": "Failed to update Strava description. Check logs for details."}

    def post_logged(self):
        """The response, and every record of our logger and of Django's request logger."""
        records = []
        handler = logging.Handler()
        handler.emit = records.append
        for name in ("activities", "django.request"):
            logging.getLogger(name).addHandler(handler)
            self.addCleanup(logging.getLogger(name).removeHandler, handler)
        try:
            response = self.post()
        finally:
            for name in ("activities", "django.request"):
                logging.getLogger(name).removeHandler(handler)
        formatter = logging.Formatter()
        self.assertNotIn(SECRET, "\n".join(formatter.format(record) for record in records))
        return response, [(record.name.split(".")[0], record.levelname) for record in records]

    def test_429_says_strava_is_busy(self):
        for call in ("get", "put", "refresh"):
            with self.subTest(call=call):
                if call == "refresh":
                    SocialToken.objects.filter(pk=self.token.pk).update(expires_at=NOW())
                self.strava.fail[call] = [fault(429)]
                if call == "refresh":  # a failed refresh logs an ERROR with Strava's text (#353)
                    response = self.post()
                else:
                    response, logged = self.post_logged()
                    self.assertEqual(logged, [("activities", "WARNING"), ("django", "WARNING")])
                self.assertEqual(response.status_code, 429)
                self.assertEqual(response.json(), {"error": "Strava is busy, please try again later"})

    def test_other_strava_errors_log_one_warning(self):
        for error in (fault(503), fault(404, ObjectNotFound), requests.ReadTimeout(SECRET)):
            with self.subTest(error=type(error).__name__):
                self.strava.fail["put"] = [error]
                response, logged = self.post_logged()
                self.assertEqual(response.status_code, 500)
                self.assertEqual(response.json(), self.FAILED)
                self.assertEqual(logged, [("activities", "WARNING")])

    def test_unexpected_error_is_one_error_without_its_message(self):
        self.strava.fail["put"] = [ValueError(SECRET)]
        response, logged = self.post_logged()
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), self.FAILED)
        self.assertEqual(logged, [("activities", "ERROR")])

    def test_unchanged_text_reports_success(self):
        self.assertEqual(self.post().status_code, 200)
        self.strava.calls.clear()
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual(self.strava.calls, ["get"])
        self.activity.refresh_from_db()
        self.assertTrue(self.activity.strava_description_updated)


class DeletedUserTests(TestCase):
    def test_tasks_end_with_one_info_and_queue_nothing(self):
        user = User.objects.create_user("gone", "gone@example.com", "pw")
        user_id = user.id
        user.delete()
        cases = [
            (sync_strava_activity_task, (user_id, 42), {"track": True}),
            (drain_strava_sync_task, (user_id, [42, 43]), {}),
            (parse_strava_activities_task, (user_id,), {}),
        ]
        for task, args, kwargs in cases:
            for usage_high in (None, 60):
                with self.subTest(task=task.name, usage_high=usage_high):
                    task.push_request(called_directly=False, retries=0)
                    try:
                        with (
                            mock.patch("activities.strava_quota.worker_defer_seconds", return_value=usage_high),
                            mock.patch.object(strava_interface, "_client") as client,
                            mock.patch.object(sync_strava_activity_task, "delay") as queue_import,
                            mock.patch.object(drain_strava_sync_task, "delay") as queue_drain,
                            mock.patch.object(drain_strava_sync_task, "apply_async") as next_drain,
                            mock.patch.object(task, "retry") as retry,
                            self.assertLogs("activities", "INFO") as logs,
                        ):
                            task.run(*args, **kwargs)
                    finally:
                        task.pop_request()
                    self.assertEqual([record.levelname for record in logs.records], ["INFO"])
                    for queued in (client, queue_import, queue_drain, next_drain, retry):
                        queued.assert_not_called()
