import time
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from allauth.socialaccount.models import SocialAccount
from celery.exceptions import Retry
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from stravalib.exc import AccessUnauthorized, Fault

from activities import strava_quota, sync_status
from activities.tasks import (
    drain_strava_sync_task,
    parse_strava_activities_task,
    sync_strava_activity_task,
)
from core.models import UserProfile

SECRET_TEXT = "secret-exception-text"
NOTHING_SKIPPED = {"not_ski": 0, "deleted": 0, "already_imported": 0}


def ski(strava_id):
    return SimpleNamespace(id=strava_id, type="AlpineSki")


def fault(status_code):
    return Fault(SECRET_TEXT, response=SimpleNamespace(status_code=status_code))


class SyncStatusBase(TestCase):
    def setUp(self):
        cache.clear()
        strava_quota.flush_pending()
        cache.clear()
        self.user = User.objects.create_user(username="skier", email="s@example.com", password="x")
        UserProfile.objects.get_or_create(user=self.user)
        SocialAccount.objects.create(user=self.user, provider="strava", uid="123")
        # An import task calls Strava before it calls the parser
        for name, loaded in (("load_activity", SimpleNamespace(type="AlpineSki")), ("load_activity_streams", {})):
            patcher = mock.patch(f"activities.tasks.{name}", return_value=loaded)
            patcher.start()
            self.addCleanup(patcher.stop)

    def state(self, user=None):
        return sync_status.get((user or self.user).id)

    def run_listing(self, activities=(), ignored=(), imported=None, **load_kwargs):
        load_kwargs = load_kwargs or {"return_value": list(activities)}
        with (
            mock.patch("activities.tasks.load_activities", **load_kwargs),
            mock.patch("activities.tasks.ignored_external_ids", return_value={str(i) for i in ignored}),
            mock.patch("activities.tasks.find_strava_imports", return_value=imported or {}),
            mock.patch("activities.tasks.drain_strava_sync_task.delay") as drain,
        ):
            parse_strava_activities_task(self.user.id)
        return drain


class SyncStravaViewTests(SyncStatusBase):
    def test_queued_after_the_listing_is_queued(self):
        self.client.force_login(self.user)
        with mock.patch("activities.views.sync.sync_user_new_activities_task.delay"):
            self.client.post(reverse("sync_strava"))
        self.assertEqual(self.state()["state"], "queued")

    def test_failed_if_queuing_fails(self):
        self.client.force_login(self.user)
        with (
            mock.patch("activities.views.sync.sync_user_new_activities_task.delay", side_effect=OSError("down")),
            self.assertLogs("activities.views.sync", "ERROR"),
        ):
            self.client.post(reverse("sync_strava"))
        self.assertEqual(self.state()["state"], "failed")


class ListingStateTests(SyncStatusBase):
    def test_counts_listed_and_skipped_activities(self):
        activities = [ski(i) for i in (1, 2, 3, 4, 5)] + [SimpleNamespace(id=i, type="Run") for i in (6, 7)]
        drain = self.run_listing(activities, ignored=[1], imported={"2": False})

        drain.assert_called_once_with(self.user.id, [3, 4, 5], False, track=self.state()["run"])
        status = self.state()
        self.assertEqual(status["state"], "importing")
        self.assertEqual((status["total"], status["ok"], status["failed"]), (3, 0, 0))
        self.assertEqual(status["skipped"], {"not_ski": 2, "deleted": 1, "already_imported": 1})

    def test_total_is_set_before_the_drain_is_queued(self):
        states = []
        with (
            mock.patch("activities.tasks.load_activities", return_value=[ski(1)]),
            mock.patch(
                "activities.tasks.drain_strava_sync_task.delay",
                side_effect=lambda *a, **k: states.append(self.state()["state"]),
            ),
        ):
            parse_strava_activities_task(self.user.id)
        self.assertEqual(states, ["importing"])

    def test_nothing_new_is_done(self):
        drain = self.run_listing([ski(2)], imported={"2": False})

        drain.assert_not_called()
        status = self.state()
        self.assertEqual((status["state"], status["total"]), ("done", 0))

    def test_no_account_is_not_connected(self):
        SocialAccount.objects.all().delete()
        with self.assertRaises(ValueError):
            parse_strava_activities_task(self.user.id)
        status = self.state()
        self.assertEqual((status["state"], status["reason"]), ("failed", "not_connected"))

    def assert_failed(self, error, reason, **load_kwargs):
        with self.assertRaises(type(error)):
            self.run_listing(**load_kwargs)
        status = self.state()
        self.assertEqual((status["state"], status["reason"]), ("failed", reason))
        self.assertNotIn(SECRET_TEXT, str(cache.get(sync_status.key(self.user.id))))

    def test_rejected_refresh_is_reconnect(self):
        for status_code in (400, 401):
            with self.subTest(status_code=status_code):
                error = fault(status_code)
                self.assert_failed(error, "reconnect", side_effect=error)

    def test_unauthorized_while_listing_is_reconnect(self):
        error = AccessUnauthorized(SECRET_TEXT)

        def listing():
            raise error
            yield

        self.assert_failed(error, "reconnect", return_value=listing())

    def test_other_errors_are_strava_error(self):
        error = fault(500)
        self.assert_failed(error, "strava_error", side_effect=error)

    def test_invalid_listing_data_is_not_reported_as_not_connected(self):
        error = ValueError(SECRET_TEXT)  # e.g. a validation error while paging

        def listing():
            raise error
            yield

        self.assert_failed(error, "strava_error", return_value=listing())


class ImportStateTests(SyncStatusBase):
    def listed(self, total):
        sync_status.listed(self.user.id, total, NOTHING_SKIPPED)

    def test_tracked_imports_add_up_to_done(self):
        self.listed(3)
        with mock.patch("activities.tasks.sync_strava_activity", side_effect=[None, ValueError(SECRET_TEXT), None]):
            sync_strava_activity_task(self.user.id, 1, track=True)
            self.assertEqual(self.state()["state"], "importing")
            with self.assertRaises(ValueError), self.assertLogs("activities.tasks", "WARNING"):
                sync_strava_activity_task(self.user.id, 2, track=True)
            sync_strava_activity_task(self.user.id, 3, track=True)

        status = self.state()
        self.assertEqual((status["state"], status["ok"], status["failed"]), ("done", 2, 1))

    def test_skipped_deleted_activity_counts_as_ok(self):
        self.listed(1)
        with mock.patch("activities.tasks.is_ignored", return_value=True):
            sync_strava_activity_task(self.user.id, 1, track=True)
        self.assertEqual((self.state()["state"], self.state()["ok"]), ("done", 1))

    def test_untracked_imports_change_nothing(self):
        self.listed(1)
        before = self.state()
        with mock.patch("activities.tasks.sync_strava_activity", side_effect=[None, ValueError("x")]):
            sync_strava_activity_task(self.user.id, 1)
            with self.assertRaises(ValueError), self.assertLogs("activities.tasks", "WARNING"):
                sync_strava_activity_task(self.user.id, 2)
        self.assertEqual(self.state(), before)

    def test_an_older_chain_cannot_finish_a_new_sync_before_it_is_listed(self):
        for state in ("queued", "listing"):
            with self.subTest(state=state):
                sync_status.start(self.user.id, state)
                sync_status.advance(self.user.id, ok=1)
                self.assertEqual((self.state()["state"], self.state()["ok"]), (state, 0))

    def test_drain_counts_popped_ids_and_queues_tracked(self):
        self.listed(3)
        with (
            mock.patch("activities.tasks.is_ignored", side_effect=lambda user, provider, pk: pk in (1, 2)),
            mock.patch("activities.tasks.sync_strava_activity_task.delay") as delay,
        ):
            drain_strava_sync_task(self.user.id, [1, 2, 3])

        delay.assert_called_once_with(self.user.id, 3, False, track=True)
        status = self.state()
        self.assertEqual((status["state"], status["ok"], status["failed"]), ("importing", 2, 0))

    def test_drain_counts_a_failed_queue_as_failed(self):
        self.listed(1)
        with (
            mock.patch("activities.tasks.sync_strava_activity_task.delay", side_effect=OSError("down")),
            self.assertLogs("activities.tasks", "WARNING"),
        ):
            drain_strava_sync_task(self.user.id, [1])
        self.assertEqual((self.state()["state"], self.state()["failed"]), ("done", 1))

    def test_a_failing_status_write_does_not_fail_the_import(self):
        self.listed(1)
        with (
            mock.patch("activities.sync_status.lock_user_imports", side_effect=RuntimeError("db")),
            mock.patch("activities.tasks.sync_strava_activity"),
            self.assertLogs("activities.sync_status", "WARNING"),
        ):
            sync_strava_activity_task(self.user.id, 1, track=True)


class DeferralStateTests(SyncStatusBase):
    def defer(self, task, *args, **kwargs):
        task.push_request(called_directly=False, retries=0)
        try:
            with (
                mock.patch("activities.strava_quota.worker_defer_seconds", return_value=600),
                mock.patch.object(task, "retry", side_effect=Retry()) as retry,
                self.assertRaises(Retry),
            ):
                task.run(*args, **kwargs)
        finally:
            task.pop_request()
        return retry.call_args.kwargs["kwargs"]

    def assert_waiting(self):
        status = self.state()
        self.assertEqual(status["state"], "waiting")
        wait = (parse_datetime(status["resume_at"]) - timezone.now()).total_seconds()
        self.assertTrue(590 < wait <= 600, wait)

    def test_listing_drain_and_tracked_import_report_waiting(self):
        for task, args, kwargs in (
            (parse_strava_activities_task, (self.user.id,), {}),
            (drain_strava_sync_task, (self.user.id, [1]), {}),
            (sync_strava_activity_task, (self.user.id, 1), {"track": True}),
        ):
            with self.subTest(task=task.name):
                cache.clear()
                sync_status.listed(self.user.id, 1, NOTHING_SKIPPED)
                self.defer(task, *args, **kwargs)
                self.assert_waiting()

    def test_retry_keeps_track(self):
        retry_kwargs = self.defer(sync_strava_activity_task, self.user.id, 1, track=True)
        self.assertIs(retry_kwargs["track"], True)

    def test_untracked_import_does_not_report_waiting(self):
        self.defer(sync_strava_activity_task, self.user.id, 1)
        self.assertEqual(self.state()["state"], "idle")

    def test_waiting_import_finishes_as_done(self):
        sync_status.listed(self.user.id, 1, NOTHING_SKIPPED)
        sync_status.waiting(self.user.id, 600)
        sync_status.advance(self.user.id, ok=1)
        status = self.state()
        self.assertEqual((status["state"], status["resume_at"]), ("done", None))

    def test_waiting_after_a_finished_sync_drops_the_old_counts(self):
        sync_status.listed(self.user.id, 1, NOTHING_SKIPPED)
        sync_status.advance(self.user.id, ok=1)
        sync_status.waiting(self.user.id, 600)
        self.assertEqual((self.state()["total"], self.state()["ok"]), (0, 0))


class ListingNumberTests(SyncStatusBase):
    """``run`` is the listing whose progress the entry shows, ``full`` the newest listing of the whole history."""

    def entry(self):
        return cache.get(sync_status.key(self.user.id))

    def listing(self, run, full=False, total=2):
        sync_status.start(self.user.id, sync_status.LISTING, run=run)
        sync_status.listed(self.user.id, total, NOTHING_SKIPPED, run=run)
        if full:
            sync_status.listed_in_full(self.user.id, run)

    def test_the_newest_full_listing_survives_every_replacement(self):
        self.listing(2000, full=True)
        for name, replace in (
            ("web start", lambda: sync_status.start(self.user.id, sync_status.QUEUED)),
            ("sync now", lambda: self.listing(3000)),
            ("older full", lambda: self.listing(1000, full=True)),
            ("fail", lambda: sync_status.fail(self.user.id, sync_status.STRAVA_ERROR)),
            ("waiting", lambda: sync_status.waiting(self.user.id, 60)),
        ):
            with self.subTest(name):
                replace()
                self.assertEqual(self.entry()["full"], 2000)
                self.assertTrue(sync_status.superseded(self.user.id, 1999))
                self.assertFalse(sync_status.superseded(self.user.id, 2000))

    def test_a_listing_takes_the_entry_back_from_an_older_one(self):
        self.listing(1000, full=True)
        old = self.entry()
        sync_status.start(self.user.id, sync_status.LISTING, run=2000)
        cache.set(sync_status.key(self.user.id), old)  # a count of the old chain that crossed the start

        sync_status.listed(self.user.id, 5, NOTHING_SKIPPED, run=2000)
        sync_status.listed_in_full(self.user.id, 2000)

        self.assertEqual((self.state()["run"], self.state()["total"], self.entry()["full"]), (2000, 5, 2000))
        self.assertTrue(sync_status.superseded(self.user.id, 1000))

    def test_messages_without_a_number_are_never_superseded(self):
        self.listing(2000, full=True)
        for track in (True, False, None):
            self.assertFalse(sync_status.superseded(self.user.id, track))

    def test_only_the_listing_of_the_entry_writes_its_progress(self):
        self.listing(2000)
        before = self.entry()
        for other in (1000, True):
            sync_status.advance(self.user.id, ok=1, run=other)
            sync_status.waiting(self.user.id, 60, run=other)
            sync_status.fail(self.user.id, sync_status.STRAVA_ERROR, run=other)
        sync_status.listed(self.user.id, 9, NOTHING_SKIPPED, run=1000)
        self.assertEqual(self.entry(), before)
        sync_status.advance(self.user.id, ok=1, run=2000)
        self.assertEqual(self.state()["ok"], 1)

    def test_an_entry_and_messages_from_before_the_numbers_are_counted(self):
        sync_status.listed(self.user.id, 2, NOTHING_SKIPPED)
        with (
            mock.patch("activities.tasks.sync_strava_activity_task.delay") as queued,
            mock.patch("activities.tasks.drain_strava_sync_task.apply_async") as next_drain,
        ):
            drain_strava_sync_task(self.user.id, [1, 2])
        queued.assert_called_once_with(self.user.id, 1, False, track=True)
        self.assertNotIn("kwargs", next_drain.call_args.kwargs)
        with mock.patch("activities.tasks.sync_strava_activity"):
            sync_strava_activity_task(self.user.id, 1, track=True)
            sync_strava_activity_task(self.user.id, 2, track=True)
        self.assertEqual((self.state()["state"], self.state()["ok"]), ("done", 2))

    def test_deferred_and_queued_messages_keep_the_number(self):
        self.listing(2000)
        retry = self.defer(sync_strava_activity_task, self.user.id, 1, track=2000)
        self.assertEqual(retry["track"], 2000)
        self.assertEqual(self.state()["state"], "waiting")
        self.assertEqual(self.defer(drain_strava_sync_task, self.user.id, [1], track=2000)["track"], 2000)
        with (
            mock.patch("activities.tasks.sync_strava_activity_task.delay") as queued,
            mock.patch("activities.tasks.drain_strava_sync_task.apply_async") as next_drain,
        ):
            drain_strava_sync_task(self.user.id, [1, 2], track=2000)
        queued.assert_called_once_with(self.user.id, 1, False, track=2000)
        self.assertEqual(next_drain.call_args.kwargs["kwargs"], {"track": 2000})

    def test_a_listing_deferred_part_way_leaves_a_newer_one_alone(self):
        def limited(*args, **kwargs):
            self.listing(10**15)
            raise fault(429)

        with (
            mock.patch("activities.tasks.load_activities", side_effect=limited),
            mock.patch.object(parse_strava_activities_task, "retry", side_effect=Retry()),
        ):
            parse_strava_activities_task.apply(args=(self.user.id,))
        self.assertEqual((self.state()["state"], self.state()["run"]), ("importing", 10**15))

    defer = DeferralStateTests.defer

    def test_numbered_writes_do_not_make_the_web_wait(self):
        with mock.patch("activities.sync_status.lock_user_imports") as lock:
            self.listing(2000)
        lock.assert_not_called()


class SyncStatusViewTests(SyncStatusBase):
    url = "/activities/sync/status/"

    def test_no_entry_is_idle(self):
        self.client.force_login(self.user)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertEqual(
            response.json(),
            {
                "state": "idle",
                "total": 0,
                "ok": 0,
                "failed": 0,
                "skipped": NOTHING_SKIPPED,
                "reason": None,
                "resume_at": None,
                "last_synced": None,
                "history": None,
            },
        )

    def test_returns_own_state_and_last_sync(self):
        synced = timezone.now()
        UserProfile.objects.filter(user=self.user).update(last_strava_sync=synced)
        sync_status.listed(self.user.id, 2, NOTHING_SKIPPED)
        self.client.force_login(self.user)

        data = self.client.get(self.url).json()

        self.assertEqual((data["state"], data["total"]), ("importing", 2))
        self.assertEqual(parse_datetime(data["last_synced"]).replace(microsecond=0), synced.replace(microsecond=0))

    def test_another_users_state_is_not_shown(self):
        sync_status.listed(self.user.id, 2, NOTHING_SKIPPED)
        other = User.objects.create_user(username="other", email="o@example.com", password="x")
        self.client.force_login(other)

        data = self.client.get(self.url, {"user_id": self.user.id}).json()

        self.assertEqual((data["state"], data["total"]), ("idle", 0))

    def test_anonymous_goes_to_login(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("account_login"), response["Location"])

    def test_post_is_not_allowed(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(self.url).status_code, 405)

    def test_no_exception_text_is_returned(self):
        with self.assertRaises(Fault):
            self.run_listing(side_effect=fault(401))
        self.client.force_login(self.user)

        response = self.client.get(self.url)

        self.assertEqual(response.json()["reason"], "reconnect")
        self.assertNotIn(SECRET_TEXT, response.content.decode())


class AdvanceTransactionTests(SyncStatusBase):
    def test_a_rolled_back_import_is_still_counted(self):
        sync_status.listed(self.user.id, 1, NOTHING_SKIPPED)

        def failing_import(*args, **kwargs):
            with transaction.atomic():
                raise ValueError("x")

        with mock.patch("activities.tasks.sync_strava_activity", side_effect=failing_import):
            with self.assertRaises(ValueError), self.assertLogs("activities.tasks", "WARNING"):
                sync_strava_activity_task(self.user.id, 1, track=True)
        self.assertEqual(self.state()["failed"], 1)


class StaleStateTests(SyncStatusBase):
    def store(self, state, age, resume_in=None):
        entry = sync_status._entry(state)
        entry.update(total=5, ok=1, updated_at=time.time() - age)
        if resume_in is not None:
            entry["resume_at"] = (timezone.now() + timedelta(seconds=resume_in)).isoformat()
        cache.set(sync_status.key(self.user.id), entry)

    def test_every_write_is_stamped(self):
        writes = {
            "start": lambda: sync_status.start(self.user.id, sync_status.QUEUED),
            "listed": lambda: sync_status.listed(self.user.id, 2, NOTHING_SKIPPED),
            "advance": lambda: sync_status.advance(self.user.id, ok=1),
            "waiting": lambda: sync_status.waiting(self.user.id, 60),
            "fail": lambda: sync_status.fail(self.user.id, sync_status.STRAVA_ERROR),
        }
        for name, write in writes.items():
            with self.subTest(name=name), mock.patch("activities.sync_status.time") as clock:
                clock.time.return_value = 1234.0
                if name == "advance":
                    self.store(sync_status.IMPORTING, age=0)
                write()
                self.assertEqual(cache.get(sync_status.key(self.user.id))["updated_at"], 1234.0)

    def test_an_old_active_state_reads_as_idle(self):
        for state in sync_status.ACTIVE_STATES:
            with self.subTest(state=state):
                self.store(state, age=2 * 3600)
                self.assertEqual(self.state(), sync_status._entry())

    def test_a_recent_active_state_is_kept(self):
        for state in sync_status.ACTIVE_STATES:
            with self.subTest(state=state):
                self.store(state, age=3500)
                self.assertEqual(self.state()["state"], state)

    def test_an_active_state_without_a_stamp_is_stale(self):
        cache.set(sync_status.key(self.user.id), sync_status._entry(sync_status.IMPORTING))
        self.assertEqual(self.state()["state"], "idle")

    def test_finished_states_do_not_go_stale(self):
        for state in (sync_status.DONE, sync_status.FAILED):
            with self.subTest(state=state):
                self.store(state, age=2 * 3600)
                self.assertEqual(self.state()["state"], state)

    def test_waiting_is_stale_only_an_hour_after_it_resumes(self):
        self.store(sync_status.WAITING, age=10 * 3600, resume_in=-3500)
        self.assertEqual(self.state()["state"], "waiting")
        self.store(sync_status.WAITING, age=10 * 3600, resume_in=-3700)
        self.assertEqual(self.state()["state"], "idle")

    def test_a_late_import_revives_a_stale_state(self):
        self.store(sync_status.IMPORTING, age=2 * 3600)
        sync_status.advance(self.user.id, ok=1)
        self.assertEqual((self.state()["state"], self.state()["ok"]), ("importing", 2))

    def test_the_endpoint_returns_a_stale_state_as_idle(self):
        self.store(sync_status.IMPORTING, age=2 * 3600)
        self.client.force_login(self.user)
        data = self.client.get("/activities/sync/status/").json()
        self.assertEqual((data["state"], data["total"]), ("idle", 0))

    def test_the_sweep_shows_progress_over_a_stale_state(self):
        self.store(sync_status.IMPORTING, age=2 * 3600)
        with (
            mock.patch("activities.tasks.load_activities", return_value=[ski(1)]),
            mock.patch("activities.tasks.drain_strava_sync_task.delay") as drain,
        ):
            parse_strava_activities_task(self.user.id, scheduled=True)
        drain.assert_called_once_with(self.user.id, [1], False, track=self.state()["run"])
        self.assertEqual((self.state()["state"], self.state()["total"]), ("importing", 1))
