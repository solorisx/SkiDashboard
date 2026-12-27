"""The older ski days from Polar. Ids, sports, tracks and answers are invented; nothing leaves the test."""

import threading
from collections import Counter
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from unittest import mock

import httpx
from celery.exceptions import SoftTimeLimitExceeded
from django.core.cache import cache
from django.db import DatabaseError
from django.test import override_settings
from django.utils import timezone as django_timezone

from activities import polar_history, polar_sync, tasks
from activities.delete_day import delete_day
from activities.models import Activity, IgnoredSource, PolarConnection
from activities.sources import ensure_source, restore_ignored
from core.tasks import clean_up_deleted_user

from .test_ingest_uploads import imports_locked, make_activity
from .test_polar_sync import HOUR, RUN, SyncTestCase, make_exercise, make_session, make_track, simple_session
from .test_strava_token import WAIT_SECONDS, Call

NOW = datetime(2026, 2, 10, 12, tzinfo=timezone.utc)
TODAY = NOW.date()
TEN_YEARS_AGO = TODAY - timedelta(days=3653)
DAY = timedelta(days=1)


class HistoryTestCase(SyncTestCase):
    """The time stands still, the chain runs step by step, and Polar's list gives the dates that were asked for."""

    def setUp(self):
        self.now = NOW
        self.enterContext(mock.patch.object(django_timezone, "now", lambda: self.now))
        super().setUp()
        self.fetched = []

    def polar(self, request):
        query = request.url.params
        if "features" in query:
            self.fetched.append(query["from"][:10])
            return super().polar(request)
        everything = self.sessions
        self.sessions = [s for s in everything if query["from"] <= s["startTime"] < query["to"]]
        try:
            return super().polar(request)
        finally:
            self.sessions = everything

    def add(self, number, days_ago, **changes):
        self.sessions.append(simple_session(number, NOW - timedelta(days=days_ago), minutes=2, **changes))

    def next_step(self):
        """The queued step's token and countdown, or None."""
        if not self.steps.called:
            return None
        ((token,),), options = self.steps.call_args
        self.steps.reset_mock()
        return token, options["countdown"]

    def step(self):
        """One step, started if none is queued. Whether somebody had work."""
        if not self.steps.called:
            polar_history.kick()
        queued = self.next_step()
        if queued:
            tasks.polar_history_step_task(queued[0])
        return self.steps.called

    def make_connection(self, user=None, expires_in=None, **fields):
        # The token outlasts the days that pass here
        return super().make_connection(user, 100 * DAY, **{"connected_on": NOW, **fields})

    def run_out(self, limit=100):
        """Until the chain ends; the number of its steps."""
        for number in range(limit):
            if not self.step():
                return number
        self.fail("no end")

    def run_with_rests(self):
        """Until nothing is left, an hour later whenever the chain has ended."""
        for _ in range(200):
            self.run_out()
            if not polar_history.running(self.row()):
                return
            self.now += HOUR
        self.fail("no end")

    def lists(self):
        return [r.url.params["from"][:10] for r in self.requests if "features" not in r.url.params]

    def window(self, user=None):
        return cache.get(polar_history.user_key((user or self.user).pk))

    def days(self):
        return sorted(Activity.objects.values_list("sources__external_id", flat=True))

    def other(self, **fields):
        return self.make_connection(type(self.user).objects.create_user("other"), HOUR, **fields)

    def step_logged(self, level="WARNING"):
        with self.assertLogs("activities.polar_sync", "WARNING") as logs:
            self.step()
        self.assertEqual([record.levelname for record in logs.records], [level])
        self.assertIn("a step of the history", logs.output[0])
        self.assert_nothing_secret(logs.output)


class WalkTests(HistoryTestCase):
    def test_ten_years_newest_first(self):
        ago = (0, 40, 41, 89, 90, 500, 1400, 3652)
        for number, days in enumerate(ago):
            self.add(number, days)
        self.add(98, 3654)
        order = []
        self.fetch = lambda request: order.append(request.url.params["from"][:10])
        with mock.patch.object(polar_sync, "process_track", wraps=polar_sync.process_track) as processed:
            self.run_out()

        dates = [str(TODAY - timedelta(days=days)) for days in ago]
        self.assertEqual(order, dates, "each once, newest first")
        self.assertEqual(self.days(), [f"session-{n}" for n in range(len(ago))])
        self.assertLessEqual(len(self.lists()), 42)
        for call in processed.call_args_list:
            self.assertEqual(call.kwargs, {"notify": False, "notify_admin": False})
        self.mail.assert_not_called()
        self.assertEqual(self.row().history_from, TEN_YEARS_AGO)
        self.assertFalse(polar_history.running(self.row()))
        self.assertIsNone(self.window())
        self.requests.clear()
        self.assertFalse(self.step())
        self.assertEqual(self.requests, [])

    def test_the_lists_are_of_90_days_without_a_gap(self):
        self.run_out()
        spans = [[date.fromisoformat(r.url.params[name][:10]) for name in ("from", "to")] for r in self.requests]
        self.assertEqual((spans[0][1], spans[-1][0]), (TODAY + DAY, TEN_YEARS_AGO))
        self.assertTrue(all(until - since <= timedelta(days=90) for since, until in spans))
        self.assertTrue(all(later[0] + DAY == earlier[1] for later, earlier in zip(spans, spans[1:])))

    def test_one_list_or_day_per_step(self):
        self.add(1, 40)
        self.add(2, 50)
        polar_history.kick()
        self.assertEqual(self.steps.call_args.kwargs, {"countdown": 0})
        for asked in ([False], [True], [True], [False]):
            self.requests.clear()
            self.step()
            self.assertEqual(self.asked(), asked)
            self.assertEqual(self.steps.call_args.kwargs, {"countdown": 5})

    def test_known_attached_and_deleted_days_and_other_sports(self):
        start = NOW - timedelta(days=100)
        ensure_source(make_activity(self.user, start), "polar", "session-1")
        make_activity(self.user, start - 5 * DAY)
        IgnoredSource.objects.create(user=self.user, provider="polar", external_id="session-3")
        IgnoredSource.objects.create(
            user=self.user, provider="strava", external_id="4", start=start - 20 * DAY, end=start - 20 * DAY + HOUR
        )
        PolarConnection.objects.update(tries={"session-5": 3})
        for number, days in ((1, 100), (2, 105), (3, 110), (4, 120), (5, 130)):
            self.add(number, days)
        self.sessions.append(make_session(6, make_exercise(make_track(start - 40 * DAY, 2), RUN)))
        self.run_out()
        self.assertEqual(self.fetched, [])
        self.assertIn(("polar", "session-2", False), self.sources())
        self.assertEqual((Activity.objects.count(), self.row().tries), (2, {"session-5": 3}))

    def test_a_day_that_came_otherwise_is_not_fetched(self):
        self.add(1, 40)
        self.add(2, 50)
        self.step()
        ensure_source(make_activity(self.user, NOW - 40 * DAY), "polar", "session-1")
        IgnoredSource.objects.create(user=self.user, provider="polar", external_id="session-2")
        self.run_out()
        self.assertEqual(self.fetched, [])

    def test_sessions_without_an_offset_are_passed_over(self):
        """Their time is unknown. Also where a window has nothing else, and never asked for again."""
        for number, days in ((1, 40), (2, 500)):
            self.sessions.append(
                make_session(number, make_exercise(make_track(NOW - timedelta(days=days), 2)), offset=None)
            )
        self.add(3, 50)
        with self.assertNoLogs("activities.polar_sync", "WARNING"):
            self.run_out()
        self.assertEqual((self.days(), self.fetched), (["session-3"], [str(TODAY - 50 * DAY)]))
        self.assertLessEqual(len(self.lists()), 42)
        self.assertEqual(len(self.lists()), len(set(self.lists())), "a window was listed again")
        self.assertEqual((self.row().history_from, self.row().tries), (TEN_YEARS_AGO, {}))

    def test_the_tick_starts_it(self):
        with (
            mock.patch.object(tasks, "run_scheduled_strava_sync"),
            mock.patch.object(tasks.reprocess_campaign, "kick"),
        ):
            tasks.scheduled_strava_sync()
            self.assertEqual(self.steps.call_count, 1)
            tasks.scheduled_strava_sync()
        self.assertEqual(self.steps.call_count, 1, "a second chain")

    def test_not_set_up(self):
        polar_history.kick()
        token, _ = self.next_step()
        for off in (
            override_settings(POLAR_CLIENT_ID=""),
            override_settings(POLAR_CLIENT_SECRET=""),
        ):
            with self.subTest(off), off:
                polar_history.kick()
                tasks.polar_history_step_task(token)
                self.assertFalse(polar_history.running(self.row()))
                self.steps.assert_not_called()
                self.assertEqual(self.requests, [])


@override_settings(PREMIUM_ENABLED=True, FREE_TIER_MAX_SYNC_DAYS=100)
class PlanTests(HistoryTestCase):
    def test_free_then_premium(self):
        for number, days in ((1, 50), (2, 99), (3, 102), (4, 2000)):
            self.add(number, days)
        self.run_out()
        self.assertEqual((self.days(), len(self.lists())), (["session-1", "session-2"], 2))
        self.assertEqual(self.row().history_from, TODAY - 100 * DAY)
        self.user.userprofile.is_premium = True
        self.user.userprofile.save()
        self.requests.clear()
        self.run_out()
        self.assertEqual(self.days(), ["session-1", "session-2", "session-3", "session-4"])
        self.assertEqual((self.lists()[0], self.row().history_from), (str(TODAY - 189 * DAY), TEN_YEARS_AGO))

    def test_without_premium_everybody_gets_all(self):
        with override_settings(PREMIUM_ENABLED=False):
            self.run_out()
        self.assertEqual(self.row().history_from, TEN_YEARS_AGO)

    def test_a_restored_day_beyond_the_limit_stays_away(self):
        self.add(1, 400)
        row = IgnoredSource.objects.create(
            user=self.user, provider="polar", external_id="session-1", start=NOW - 400 * DAY, end=NOW - 400 * DAY + HOUR
        )
        self.run_out()
        restore_ignored(self.user, row.pk)
        self.run_out()
        self.assertEqual((self.days(), self.row().history_from), ([], TODAY - 100 * DAY))


class LostTests(HistoryTestCase):
    def setUp(self):
        super().setUp()
        PolarConnection.objects.update(history_from=TODAY - 100 * DAY)
        self.add(1, 110)
        self.add(2, 120)

    def assert_all_once(self):
        self.assertEqual(self.days(), ["session-1", "session-2"])
        self.assertEqual(max(Counter(self.fetched).values()), 1)

    def test_a_lost_task(self):
        self.step()
        self.step()
        self.next_step()
        self.assertFalse(self.step(), "the lease of the lost chain still counts")
        cache.delete(polar_history.CHAIN_KEY)
        self.run_out()
        self.assert_all_once()

    def test_a_lost_cache(self):
        self.step()
        self.step()
        cache.clear()
        self.run_out()
        self.assert_all_once()
        self.assertEqual(self.lists()[:2], [str(TODAY - 189 * DAY)] * 2, "another window")

    def test_a_chain_that_was_replaced_ends(self):
        self.step()
        old, _ = self.next_step()
        cache.delete(polar_history.CHAIN_KEY)
        polar_history.kick()
        self.requests.clear()
        tasks.polar_history_step_task(old)
        self.assertEqual((self.requests, self.steps.call_count), ([], 1))
        self.run_out()
        self.assert_all_once()

    def test_two_chains_and_a_look_during_a_fetch(self):
        self.step()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        self.fetch = lambda request: entered.set() or release.wait(WAIT_SECONDS) and None
        first = Call(self.step)
        self.assertTrue(entered.wait(WAIT_SECONDS))
        number = len(self.requests)
        cache.delete(polar_history.CHAIN_KEY)
        self.steps.reset_mock()
        polar_history.kick()
        token, _ = self.next_step()
        tasks.polar_history_step_task(token)
        polar_sync.look(self.user.pk, 180)
        self.assertEqual(len(self.requests), number, "a second request for the user")
        ((user_id,), kwargs), options = self.queued.call_args
        self.assertEqual((user_id, kwargs), (self.user.pk, {"minutes": 180, "tried": []}))
        self.assertTrue(20 <= options["countdown"] <= 40, "the look comes later")
        release.set()
        self.assertIsNone(first.finish().error)
        self.fetch = None
        self.run_out()
        self.assert_all_once()

    def test_a_look_is_at_work(self):
        other = self.other(history_from=TODAY - 3600 * DAY)
        cache.set(polar_sync.LEASE_KEY % self.user.pk, True, 300)
        self.step()
        self.assertEqual(self.requests, [])
        self.step()
        row = PolarConnection.objects.get(pk=other.pk)
        self.assertEqual(row.history_from, TEN_YEARS_AGO, "the next user's turn")
        cache.delete(polar_sync.LEASE_KEY % self.user.pk)
        self.run_out()
        self.assert_all_once()

    def test_an_import_is_running(self):
        for number in (0, 1):  # before the list and before the fetch
            with imports_locked(self.user.pk):
                self.step()
                self.assertEqual(len(self.requests), number)
            self.step()
        self.run_out()
        self.assert_all_once()


class TroubleTests(HistoryTestCase):
    def setUp(self):
        super().setUp()
        PolarConnection.objects.update(history_from=TODAY - 100 * DAY)
        self.add(1, 110)
        self.add(2, 120)
        self.bad = str(TODAY - 110 * DAY)

    def fail_bad(self, answer):
        """``answer`` for session 1 only."""
        return lambda request: answer if request.url.params["from"][:10] == self.bad else None

    def test_a_day_that_never_answers(self):
        for answer in (httpx.Response(500), httpx.ReadTimeout("foreign-text")):
            with self.subTest(answer):
                cache.clear()
                Activity.objects.all().delete()
                self.now = NOW
                PolarConnection.objects.update(history_from=TODAY - 100 * DAY)
                self.fetch = self.fail_bad(answer)
                self.step()
                self.step_logged()
                self.assertEqual([number for number, _ in self.window()["days"]], ["session-2", "session-1"])
                self.assertEqual(self.window()["tries"], {"session-1": (1, TODAY)})
                self.assertFalse(self.step(), "the user rests")
                with self.assertLogs("activities.polar_sync", "WARNING"):
                    self.run_with_rests()
                self.assertEqual(self.days(), ["session-2"])
                self.assertEqual(self.now.date(), TODAY + 2 * DAY, "one try a day")
                self.assertEqual(self.row().history_from, TEN_YEARS_AGO)

    def test_an_outage_of_some_hours_costs_no_day(self):
        self.step()
        self.fetch = httpx.Response(503)
        with self.assertLogs("activities.polar_sync", "WARNING"):
            for _ in range(8):
                self.step()
                self.now += HOUR
        self.assertEqual({number for number, _ in self.window()["tries"].values()}, {1})
        self.fetch = None
        self.run_out()
        self.assertEqual(self.days(), ["session-1", "session-2"])

    def test_other_users_go_on_meanwhile(self):
        other = self.other(history_from=TODAY - 3600 * DAY)
        self.step()
        self.fetch = httpx.Response(500)
        with self.assertLogs("activities.polar_sync", "WARNING"):
            self.run_out()
        self.assertEqual(PolarConnection.objects.get(pk=other.pk).history_from, TEN_YEARS_AGO)
        self.assertTrue(self.window()["rest_until"] > self.now)

    def test_a_day_without_a_track(self):
        self.fetch = self.fail_bad(self.answer_with([]))
        with self.assertLogs("activities.polar_sync", "WARNING") as logs:
            self.run_out()
        self.assertEqual((self.fetched.count(self.bad), len(logs.output)), (3, 3))
        self.assertEqual((self.days(), self.row().history_from), (["session-2"], TEN_YEARS_AGO))
        self.assertEqual(self.row().tries, {}, "of the look")

    def test_a_worker_that_does_not_survive(self):
        other = self.other(history_from=TODAY - 3600 * DAY)
        plain = polar_sync.process_track

        def stops(user, track, **kwargs):
            if track.external_id == "session-1":
                raise SystemExit
            return plain(user, track, **kwargs)

        stopped = 0
        with mock.patch.object(polar_sync, "process_track", stops):
            for _ in range(100):
                try:
                    if not self.step():
                        break
                except SystemExit:
                    stopped += 1
                    if stopped == 1:
                        cache.delete(polar_history.CHAIN_KEY)  # as once its time is over
                        self.step()
                        row = PolarConnection.objects.get(pk=other.pk)
                        self.assertEqual(row.history_from, TEN_YEARS_AGO, "the other user has to wait")
                    cache.delete(polar_history.CHAIN_KEY)
        self.assertEqual((stopped, self.days()), (3, ["session-2"]))
        self.assertEqual(self.row().history_from, TEN_YEARS_AGO)

    def test_a_database_error_is_no_reason_to_give_up(self):
        self.step()
        with mock.patch.object(polar_sync, "process_track", side_effect=DatabaseError("foreign-text")):
            self.step_logged("ERROR")
            self.assertFalse(self.step())
        self.now += HOUR
        self.run_out()
        self.assertEqual(self.days(), ["session-1", "session-2"])

    def test_an_answer_nobody_can_read_or_too_little_time_costs_no_day(self):
        slow = mock.patch.object(polar_sync, "process_track", side_effect=SoftTimeLimitExceeded)
        for fetch, processing, level in (
            (httpx.Response(200, text="<html>foreign-text"), nullcontext(), "WARNING"),
            (None, slow, "ERROR"),
        ):
            with self.subTest(level):
                cache.clear()
                Activity.objects.all().delete()
                PolarConnection.objects.update(history_from=TODAY - 100 * DAY)
                self.step()
                self.fetch = fetch
                with processing:
                    for _ in range(5):
                        self.step_logged(level)
                        self.assertFalse(self.step(), "the user rests")
                        self.now += HOUR
                self.assertEqual({number for number, _ in self.window()["tries"].values()}, {1})
                self.fetch = None
                self.run_out()
                self.assertEqual(self.days(), ["session-1", "session-2"])

    def test_a_list_that_stops_the_worker(self):
        with mock.patch.object(polar_sync, "ask", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.step()
        cache.delete(polar_history.CHAIN_KEY)  # as once its time is over
        self.steps.reset_mock()
        self.assertFalse(self.step(), "the user rests")
        self.now += HOUR
        self.run_out()
        self.assertEqual(self.days(), ["session-1", "session-2"])

    def test_no_rest_if_an_import_starts_during_the_list(self):
        with mock.patch.object(polar_sync, "without_known_days", side_effect=polar_sync.ImportsRunning):
            self.assertTrue(self.step())
        self.assertIsNone(self.window()["rest_until"])
        self.run_out()
        self.assertEqual(self.days(), ["session-1", "session-2"])

    def test_what_is_not_counted(self):
        self.step()
        before = self.window()
        self.fetch = httpx.Response(429)
        self.step_logged()
        self.assertEqual(self.window(), before)
        self.assertTrue(polar_sync.paused())
        self.assertFalse(self.step(), "no request for anybody")
        cache.delete(polar_sync.PAUSE_KEY)

        self.fetch = None
        with mock.patch.object(polar_sync, "process_track", side_effect=polar_sync.ImportsRunning):
            self.step()
        self.assertEqual(self.window(), before)

        self.fetch = httpx.Response(403)
        self.step_logged()
        self.assertEqual((self.window(), self.row().reconnect), (before, True))
        self.assertFalse(polar_history.running(self.row()))
        self.assertFalse(self.step())

    def test_a_list_that_fails(self):
        good = self.answer
        for self.answer in (httpx.Response(500), httpx.ReadTimeout("foreign-text"), httpx.Response(200, text="x")):
            self.step_logged()
            self.assertFalse(self.step(), "the user rests")
            self.now += HOUR
        self.answer = httpx.Response(429)
        self.step_logged()
        self.assertIsNone(self.window()["rest_until"], "the pause is enough")
        cache.delete(polar_sync.PAUSE_KEY)
        self.assertEqual(self.row().history_from, TODAY - 100 * DAY)
        self.answer = good
        self.run_out()
        self.assertEqual(self.days(), ["session-1", "session-2"])

    def test_no_token(self):
        good = self.answer
        for _ in range(2):  # for the list and for the day
            PolarConnection.objects.update(expires_at=self.now)
            self.answer = httpx.ReadTimeout("foreign-text")
            with self.assertLogs("activities.polar_link", "WARNING"):
                self.step_logged()
                self.assertFalse(self.step(), "the user rests")
            self.now += HOUR
            self.answer = good
            PolarConnection.objects.update(expires_at=self.now + HOUR)
            self.step()
        self.assertEqual((self.days(), self.window()["tries"]), (["session-1"], {}))


class MeanwhileTests(HistoryTestCase):
    """What the user does while Polar answers."""

    def setUp(self):
        super().setUp()
        PolarConnection.objects.update(history_from=TODAY - 100 * DAY)
        self.add(1, 110)

    def during(self, action, listing):
        """The answer of Polar during which ``action`` runs once."""
        plain, done = self.polar, []

        def answer(request):
            if ("features" not in request.url.params) == listing and not done:
                done.append(action())
            return plain(request)

        self.answer = answer

    def connect_again(self):
        self.now += timedelta(minutes=1)
        PolarConnection.objects.update(connected_on=self.now, history_from=None, tries={})

    def test_connected_again(self):
        for listing in (True, False):
            with self.subTest(listing=listing):
                self.during(self.connect_again, listing)
                self.step()
                if not listing:
                    self.step()
                self.assertIsNone(self.row().history_from)
                self.assertFalse(Activity.objects.exists(), "it may be of another account")
                self.requests.clear()
                PolarConnection.objects.update(history_from=TODAY - 100 * DAY, connected_on=NOW)
                cache.clear()
        self.connect_again()
        self.requests.clear()
        self.run_out()
        self.assertEqual(self.lists()[0], str(TODAY - 89 * DAY), "not from today")
        self.assertEqual(self.days(), ["session-1"])

    def test_disconnected(self):
        here = make_activity(self.user, NOW - 120 * DAY)
        self.add(2, 120)
        for listing in (True, False):
            with self.subTest(listing=listing):
                self.during(lambda: PolarConnection.objects.all().delete(), listing)
                if not listing:
                    cache.clear()
                    self.make_connection(expires_in=HOUR, connected_on=NOW, history_from=TODAY - 100 * DAY)
                    self.step()
                    here.sources.all().delete()
                self.step()
                self.assertEqual((Activity.objects.count(), self.sources()), (1, []))
                self.assertFalse(PolarConnection.objects.exists())

    def test_the_window_of_an_earlier_connection_is_not_used(self):
        self.step()
        self.assertTrue(self.window()["days"])
        self.connect_again()
        self.requests.clear()
        self.step()
        self.assertEqual((self.lists(), self.fetched), ([str(TODAY - 89 * DAY)], []))

    def test_no_window_is_left_after_disconnecting(self):
        def disconnect():
            PolarConnection.objects.all().delete()
            polar_history.forget(self.user.pk)

        self.add(2, 120)
        for listing in (True, False):
            with self.subTest(listing=listing):
                self.during(disconnect, listing)
                self.step()
                if not listing:
                    self.step()
                self.assertFalse(PolarConnection.objects.exists())
                self.assertIsNone(self.window())
                self.make_connection(history_from=TODAY - 100 * DAY)

        def disconnect_and_fail():
            disconnect()
            raise httpx.ReadTimeout("foreign-text")

        self.during(disconnect_and_fail, listing=True)
        self.step_logged()
        self.assertIsNone(self.window())

    def test_deleting_the_account_takes_the_window(self):
        self.step()
        clean_up_deleted_user(self.user.pk)
        self.assertIsNotNone(self.window())
        pk = self.user.pk
        self.during(lambda: type(self.user).objects.filter(pk=pk).delete(), listing=False)
        self.step()
        clean_up_deleted_user(pk)
        self.assertIsNone(cache.get(polar_history.user_key(pk)))
        self.assertFalse(Activity.objects.exists())

    def ignore(self, days_ago, number=1, provider="polar", times=True):
        start = NOW - days_ago * DAY
        span = {"start": start, "end": start + HOUR} if times else {}
        return IgnoredSource.objects.create(user=self.user, provider=provider, external_id=f"session-{number}", **span)

    def test_a_restored_day_of_three_years_ago(self):
        self.add(2, 1100)
        self.run_out()
        delete_day(self.user, Activity.objects.get(sources__external_id="session-2").pk)
        self.assertFalse(self.step())
        restore_ignored(self.user, IgnoredSource.objects.get().pk)
        self.assertEqual(self.row().history_from, TODAY - 1099 * DAY)
        self.fetched.clear()
        self.run_out()
        self.assertEqual(self.days(), ["session-1", "session-2"])
        self.assertEqual(self.fetched, [str(TODAY - 1100 * DAY)])

    def test_restored_during_a_step_in_its_window(self):
        for listing in (True, False):
            with self.subTest(listing=listing):
                Activity.objects.all().delete()
                PolarConnection.objects.update(history_from=TODAY - 100 * DAY)
                self.sessions = self.sessions[:1]
                self.add(2, 130)
                row = self.ignore(130, 2)
                self.during(lambda: restore_ignored(self.user, row.pk), listing)
                self.fetched.clear()
                self.run_out()
                self.assertEqual(self.days(), ["session-1", "session-2"])
                self.assertEqual(self.fetched, [str(TODAY - 110 * DAY), str(TODAY - 130 * DAY)])

    def test_restoring_never_goes_down(self):
        self.step()
        restore_ignored(self.user, self.ignore(500).pk)
        self.assertEqual((self.row().history_from, self.window()), (TODAY - 100 * DAY, None))
        PolarConnection.objects.update(history_from=None)
        restore_ignored(self.user, self.ignore(500).pk)
        self.assertIsNone(self.row().history_from)

    def test_which_restored_days_the_history_takes(self):
        far, near = TODAY - 3000 * DAY, 20
        for row, expected in (
            (dict(days_ago=near), far),
            (dict(days_ago=40), TODAY - 39 * DAY),
            (dict(days_ago=40, provider="strava"), TODAY - 39 * DAY),
            (dict(days_ago=40, times=False), None),
            (dict(days_ago=40, times=False, provider="strava"), far),
        ):
            with self.subTest(row):
                PolarConnection.objects.update(history_from=far)
                restore_ignored(self.user, self.ignore(**row).pk)
                self.assertEqual(self.row().history_from, expected)
