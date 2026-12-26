"""Account deletion against other writers (real connections and threads), the Strava revoke and the clean-up.

Every wait has a timeout, and every database statement of a thread has one, so no test can hang.
"""

import json
import logging
import os
import socket
import threading
import time
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest import mock

from allauth.account.internal.flows.login import record_authentication
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.contrib.auth.models import User
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.db import IntegrityError, OperationalError, connection, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from activities import sync_status
from activities.ingest.uploads import import_upload, store_upload
from activities.models import Activity, ActivitySource, IgnoredSource, Lap, LiftRide, Trip, UploadedFile
from activities.sources import (
    USER_IMPORT_LOCK_NAMESPACE,
    ImportsRunning,
    delete_strava_import,
    lock_user_imports,
)
from activities.tasks import sync_strava_activity
from activities.tests.test_account_deletion_speed import BADGE_TASK, WHEN, seed
from activities.tests.test_ingest_uploads import make_gpx
from activities.tests.test_strava_attach import StravaApiMixin
from activities.trips import recluster_user_trips
from activities.utils import completeness_cache
from core import account_deletion, data_download
from core.models import DataDownload, DataDownloadPart
from core.tasks import clean_up_deleted_user

WAIT = 15
BUSY_TEXT = "Your account is busy. Nothing was deleted. Please try again in a minute."
STRAVA_TEXT = "We could not disconnect Slopelog at Strava. Remove it in your Strava settings under My Apps."
DELETED_TEXT = "Account successfully deleted"


def after(*fragments, params=None):
    """Matches the first statement that contains every fragment (and has these first parameters)."""

    def match(sql, args):
        return all(f in sql for f in fragments) and (params is None or list(args or [])[:1] == params)

    return match


IMPORT_LOCK = after("pg_advisory_xact_lock", params=[USER_IMPORT_LOCK_NAMESPACE])


def errors_body(errors):
    return json.dumps({"message": "message-of-strava", "errors": errors}).encode()


class Worker:
    """Runs ``work`` in a thread with its own connection, pausing once after the statement ``pause`` matches."""

    def __init__(self, work, pause=None):
        self.work, self.pause = work, pause
        self.paused, self.release = threading.Event(), threading.Event()
        self.result = self.error = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _wrapper(self, execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if self.pause and not self.paused.is_set() and self.pause(sql, params):
            self.paused.set()
            self.release.wait(WAIT)
        return result

    def _run(self):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET statement_timeout = '30s'")
            with connection.execute_wrapper(self._wrapper):
                self.result = self.work()
        except BaseException as exc:
            self.error = exc
        finally:
            connection.close()


def blocked_backends():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        return cursor.fetchone()[0]


def confirmed(client, ago=0):
    """As if ``client``'s user had given the password ``ago`` seconds ago, which a deletion asks for."""
    session = client.session
    user = User.objects.get(pk=session["_auth_user_id"])
    request = SimpleNamespace(session=session)
    with mock.patch("time.time", return_value=time.time() - ago):
        record_authentication(request, user, method="password", reauthenticated=True)
    session.save()


class AccountTestMixin:
    def start_patch(self, target, **kwargs):
        patcher = mock.patch(target, **kwargs)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def patch_tasks(self):
        """There is no broker here."""
        self.start_patch(BADGE_TASK)
        self.start_patch("activities.tasks.recalculate_completeness_task.delay")
        self.clean_up = self.start_patch("core.views.clean_up_deleted_user.delay")

    def client_for(self, user):
        client = self.client_class()
        client.force_login(user)
        confirmed(client)
        return client

    def delete_account(self, client):
        return lambda: client.post(reverse("account_delete"), {"confirm": "DELETE"})

    def link_strava(self, user, expires_in=timedelta(hours=5)):
        app = SocialApp.objects.first() or SocialApp.objects.create(
            provider="strava", name="Strava", client_id="1", secret="app-secret"
        )
        account = SocialAccount.objects.create(user=user, provider="strava", uid=str(user.pk))
        return SocialToken.objects.create(
            app=app,
            account=account,
            token="access-SECRET",
            token_secret="refresh-SECRET",
            expires_at=timezone.now() + expires_in,
        )


class RaceTests(AccountTestMixin, TransactionTestCase):
    def setUp(self):
        self.patch_tasks()
        self.user = seed("skier", 2, 2)
        self.activity = Activity.objects.filter(user=self.user).order_by("pk").first()
        Activity.objects.filter(pk=self.activity.pk).update(strava_id=77)
        ActivitySource.objects.create(
            activity=self.activity, user=self.user, provider="strava", external_id="77", canonical=True
        )

    def attach_file(self):
        source = ActivitySource.objects.create(
            activity=self.activity, user=self.user, provider="file", external_id="a" * 64, canonical=False
        )
        UploadedFile.objects.create(
            user=self.user,
            sha256="a" * 64,
            data=b"x",
            size_bytes=1,
            compressed_bytes=1,
            status=UploadedFile.Status.ATTACHED,
            source=source,
        )

    def run_overlapping(self, first, second):
        """``first`` stops after its pause; ``second`` runs until it ends or waits for a lock; then ``first`` goes on."""
        first.thread.start()
        try:
            self.assertTrue(first.paused.wait(WAIT), f"never reached the pause: {first.error!r}")
            second.thread.start()
            deadline = time.monotonic() + WAIT
            while second.thread.is_alive() and not blocked_backends() and time.monotonic() < deadline:
                time.sleep(0.02)
        finally:
            first.release.set()
        for worker in (first, second):
            worker.thread.join(40)
            self.assertFalse(worker.thread.is_alive(), "a thread hangs")

    def race(self, first, second, pause):
        """``run_overlapping`` for two pieces of work that must both succeed. Returns their results."""
        first, second = Worker(first, pause), Worker(second)
        self.run_overlapping(first, second)
        self.assertEqual([first.error, second.error], [None, None])
        return first.result, second.result

    def assert_account_gone(self):
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())
        for model in (Activity, ActivitySource, Trip, UploadedFile):
            self.assertFalse(model.objects.filter(user_id=self.user.pk).exists(), model.__name__)
        self.assertFalse(LiftRide.objects.filter(lap__activity__user_id=self.user.pk).exists())

    def ride_edit(self):
        ride = LiftRide.objects.filter(lap__activity=self.activity).first()
        client = self.client_for(self.user)
        return lambda: client.delete(reverse("lift_ride_api", args=[ride.pk]))

    def day_deletion(self):
        client = self.client_for(self.user)
        return lambda: client.delete(reverse("activity_api", args=[self.activity.pk]))

    def strava_day_deletion(self):
        return lambda: delete_strava_import(self.user, 77)

    def account_deletion(self):
        return self.delete_account(self.client_for(self.user))

    # The edit has locked the activity; the deletion has deleted rides
    EDIT_LOCKED = staticmethod(after('"activities_activity"', "FOR NO KEY UPDATE"))
    RIDES_DELETED = staticmethod(after('DELETE FROM "activities_liftride"'))

    def assert_day_gone(self):
        self.assertFalse(Activity.objects.filter(pk=self.activity.pk).exists())

    def test_account_deletion_after_ride_edit(self):
        edit, deletion = self.race(self.ride_edit(), self.account_deletion(), self.EDIT_LOCKED)
        self.assertEqual((edit.status_code, deletion.status_code), (204, 302))
        self.assert_account_gone()

    def test_ride_edit_after_account_deletion(self):
        deletion, edit = self.race(self.account_deletion(), self.ride_edit(), self.RIDES_DELETED)
        self.assertEqual((deletion.status_code, edit.status_code), (302, 404))
        self.assert_account_gone()

    def test_day_deletion_after_ride_edit(self):
        edit, deletion = self.race(self.ride_edit(), self.day_deletion(), self.EDIT_LOCKED)
        self.assertEqual((edit.status_code, deletion.status_code), (204, 204))
        self.assert_day_gone()

    def test_ride_edit_after_day_deletion(self):
        deletion, edit = self.race(self.day_deletion(), self.ride_edit(), self.RIDES_DELETED)
        self.assertEqual((deletion.status_code, edit.status_code), (204, 404))
        self.assert_day_gone()

    def test_strava_day_deletion_after_ride_edit(self):
        edit, _ = self.race(self.ride_edit(), self.strava_day_deletion(), self.EDIT_LOCKED)
        self.assertEqual(edit.status_code, 204)
        self.assert_day_gone()

    def test_ride_edit_after_strava_day_deletion(self):
        _, edit = self.race(self.strava_day_deletion(), self.ride_edit(), self.RIDES_DELETED)
        self.assertEqual(edit.status_code, 404)
        self.assert_day_gone()

    def test_account_deletion_after_day_deletion(self):
        self.attach_file()
        day, deletion = self.race(self.day_deletion(), self.account_deletion(), IMPORT_LOCK)
        self.assertEqual((day.status_code, deletion.status_code), (204, 302))
        self.assert_account_gone()

    def test_day_deletion_after_account_deletion(self):
        self.attach_file()
        deletion, day = self.race(self.account_deletion(), self.day_deletion(), self.RIDES_DELETED)
        self.assertEqual((deletion.status_code, day.status_code), (302, 404))
        self.assert_account_gone()

    def test_account_deletion_after_strava_day_deletion(self):
        self.attach_file()
        _, deletion = self.race(self.strava_day_deletion(), self.account_deletion(), IMPORT_LOCK)
        self.assertEqual(deletion.status_code, 302)
        self.assert_account_gone()

    def test_strava_day_deletion_after_account_deletion(self):
        self.attach_file()
        deletion, _ = self.race(self.account_deletion(), self.strava_day_deletion(), self.RIDES_DELETED)
        self.assertEqual(deletion.status_code, 302)
        self.assert_account_gone()

    def pending_upload(self):
        with mock.patch("activities.ingest.uploads._queue_import"):
            upload = store_upload(self.user, "run.gpx", make_gpx()).upload
        return lambda: import_upload(upload.pk)

    def test_account_deletion_during_file_import(self):
        work = self.pending_upload()
        row_locked = after('FROM "activities_uploadedfile"', "FOR UPDATE")
        _, deletion = self.race(work, self.account_deletion(), row_locked)
        self.assertEqual(deletion.status_code, 302)
        self.assert_account_gone()

    def test_file_import_during_account_deletion(self):
        work = self.pending_upload()
        deletion, imported = Worker(self.account_deletion(), self.RIDES_DELETED), Worker(work)
        self.run_overlapping(deletion, imported)
        self.assertIsNone(deletion.error)
        self.assertEqual(deletion.result.status_code, 302)
        self.assertIsInstance(imported.error, ImportsRunning)  # not waited for
        self.assert_account_gone()
        work()  # the next try ends quietly

    def stale_trip(self):
        """A trip that the next clustering rewrites before it moves an activity into it."""
        first, second = Activity.objects.filter(user=self.user).order_by("timestamp")
        trip = Trip.objects.create(
            user=self.user, name="Old", start_date=WHEN.date(), end_date=WHEN.date() + timedelta(days=9)
        )
        Activity.objects.filter(pk=first.pk).update(trip=trip)
        Activity.objects.filter(pk=second.pk).update(trip=None)

    def test_account_deletion_during_trip_clustering(self):
        self.stale_trip()
        cluster = lambda: recluster_user_trips(self.user.pk)  # noqa: E731
        _, deletion = self.race(cluster, self.account_deletion(), after('UPDATE "activities_trip"'))
        self.assertEqual(deletion.status_code, 302)
        self.assert_account_gone()

    def test_trip_clustering_during_account_deletion(self):
        self.stale_trip()
        cluster = lambda: recluster_user_trips(self.user.pk)  # noqa: E731
        deletion, _ = self.race(self.account_deletion(), cluster, self.RIDES_DELETED)
        self.assertEqual(deletion.status_code, 302)
        self.assert_account_gone()

    def test_recluster_button_during_account_deletion(self):
        self.stale_trip()
        client = self.client_for(self.user)
        cluster = lambda: client.post(reverse("recluster_trips"))  # noqa: E731
        deletion, button = self.race(self.account_deletion(), cluster, self.RIDES_DELETED)
        self.assertEqual((deletion.status_code, button.status_code), (302, 200))
        self.assert_account_gone()

    def test_insert_referencing_the_user_during_account_deletion(self):
        # Nothing of the deletion's earlier locks stops this insert: only the final lock on the user row does
        def ignore():
            IgnoredSource.objects.create(user_id=self.user.pk, provider="strava", external_id="5")

        deletion = Worker(self.account_deletion(), after('DELETE FROM "activities_ignoredsource"'))
        insert = Worker(ignore)
        self.run_overlapping(deletion, insert)
        self.assertIsNone(deletion.error)
        self.assertEqual(deletion.result.status_code, 302)
        self.assertIsInstance(insert.error, IntegrityError)
        self.assert_account_gone()
        self.assertFalse(IgnoredSource.objects.filter(user_id=self.user.pk).exists())

    def test_revokes_the_token_of_a_refresh_that_is_being_saved(self):
        token = self.link_strava(self.user)

        def refresh():
            with transaction.atomic():
                SocialToken.objects.filter(pk=token.pk).update(token="rotated")

        with mock.patch("core.account_deletion.Client") as client:
            self.race(refresh, self.account_deletion(), after('UPDATE "socialaccount_socialtoken"'))
        self.assertEqual(client.call_args.args, ("rotated",))

    def test_two_deletions_at_once(self):
        first, second = self.race(
            self.account_deletion(), self.account_deletion(), after('"auth_user"', "FOR NO KEY UPDATE")
        )
        for response in (first, second):
            self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)
            self.assertIn(DELETED_TEXT, [str(m) for m in response.wsgi_request._messages])
        self.assert_account_gone()
        self.clean_up.assert_called_once_with(self.user.pk)


class DataDownloadTests(AccountTestMixin, TransactionTestCase):
    """The account and its prepared download (core/data_download.py)."""

    run_overlapping = RaceTests.run_overlapping
    race = RaceTests.race

    def setUp(self):
        self.patch_tasks()
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = seed("skier", 2, 1)
        queue = self.start_patch("core.tasks.prepare_data_download.delay")
        data_download.request_download(self.user)
        self.prepare = lambda: data_download.prepare(*queue.call_args.args)
        self.deletion = self.delete_account(self.client_for(self.user))

    def assert_gone(self, response):
        self.assertEqual(response.status_code, 302)
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())
        self.assertFalse(DataDownload.objects.exists() or DataDownloadPart.objects.exists())

    def test_ready(self):
        self.prepare()
        self.assertTrue(DataDownloadPart.objects.exists())
        self.assert_gone(self.deletion())

    def test_while_it_is_built(self):
        worker = Worker(self.prepare, after('FROM "activities_activity"'))
        worker.thread.start()
        try:
            self.assertTrue(worker.paused.wait(WAIT), worker.error)
            started = time.monotonic()
            with self.assertNoLogs("core.data_download", "WARNING"):
                self.assert_gone(self.deletion())  # doesn't wait for the task
                self.assertLess(time.monotonic() - started, 4)
                worker.release.set()
                worker.thread.join(WAIT)
        finally:
            worker.release.set()
        self.assertEqual((worker.error, worker.result), (None, True))
        self.assertFalse(DataDownload.objects.exists() or DataDownloadPart.objects.exists())

    def test_while_it_is_saved(self):
        _, response = self.race(self.prepare, self.deletion, after('INSERT INTO "core_datadownloadpart"'))
        self.assert_gone(response)

    def test_saving_holds_the_row_of_the_user(self):
        """So a deletion waits there, for up to WAIT_SECONDS, and not in the middle of deleting."""
        worker = Worker(self.prepare, after('INSERT INTO "core_datadownloadpart"'))
        worker.thread.start()
        try:
            self.assertTrue(worker.paused.wait(WAIT), worker.error)
            with self.assertRaises(OperationalError), transaction.atomic():
                list(User.objects.select_for_update(no_key=True, nowait=True).filter(pk=self.user.pk))
        finally:
            worker.release.set()
            worker.thread.join(WAIT)
        self.assertEqual((worker.error, worker.result), (None, True))

    def test_saved_after_the_deletion_has_begun(self):
        response, _ = self.race(self.deletion, self.prepare, after('DELETE FROM "activities_liftride"'))
        self.assert_gone(response)


class DeadlineTests(AccountTestMixin, TransactionTestCase):
    """One limit for all the waits of a deletion, on real connections."""

    def setUp(self):
        self.user = seed("skier", 3, 1)
        self.activities = list(Activity.objects.filter(user=self.user).order_by("pk").values_list("pk", flat=True))

    def holder(self, lock):
        """A thread that takes ``lock`` in a transaction and keeps it until it is released."""
        held = threading.Event()

        def hold():
            with transaction.atomic():
                lock()
                held.set()
                worker.release.wait(WAIT)

        worker = Worker(hold)
        worker.thread.start()
        self.addCleanup(worker.thread.join, 20)
        self.addCleanup(worker.release.set)
        self.assertTrue(held.wait(WAIT), worker.error)
        return worker

    def row(self, pk):
        return lambda: list(Activity.objects.select_for_update().filter(pk=pk))

    def delete_while_held(self, *releases):
        """Delete while locks are held; each holder lets go after its seconds. Returns the worker and its duration."""
        timers = [threading.Timer(seconds, holder.release.set) for holder, seconds in releases]
        worker = Worker(lambda: account_deletion.delete_account(self.user.pk))
        started = time.monotonic()
        for timer in timers:
            timer.start()
            self.addCleanup(timer.cancel)
        worker.thread.start()
        worker.thread.join(30)
        self.assertFalse(worker.thread.is_alive(), "the deletion hangs")
        return worker, time.monotonic() - started

    def assert_busy(self, worker):
        self.assertIsInstance(worker.error, OperationalError)
        self.assertTrue(account_deletion.is_busy(worker.error), worker.error.__cause__)

    def test_waits_for_two_locks_count_together(self):
        self.assertEqual(account_deletion.WAIT_SECONDS, 5)
        self.link_strava(self.user)
        imports = self.holder(lambda: lock_user_imports(self.user.pk))
        day = self.holder(self.row(self.activities[0]))

        worker, took = self.delete_while_held((imports, 3), (day, 6))

        self.assert_busy(worker)
        self.assertTrue(4.5 < took < 5.9, took)
        self.assertEqual(Activity.objects.filter(user=self.user).count(), 3)
        self.assertTrue(SocialToken.objects.filter(account__user=self.user).exists())
        day.release.set()
        day.thread.join(20)
        self.assertIsNotNone(account_deletion.delete_account(self.user.pk))
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())

    def test_days_freed_one_by_one_count_together(self):
        self.start_patch("core.account_deletion.WAIT_SECONDS", new=1.5)
        holders = [self.holder(self.row(pk)) for pk in self.activities]

        worker, took = self.delete_while_held(*zip(holders, (0.8, 1.6, 2.4)))

        self.assert_busy(worker)
        self.assertTrue(1.2 < took < 2.2, took)
        self.assertEqual(Activity.objects.filter(user=self.user).count(), 3)

    def test_no_time_left_is_not_no_limit(self):
        self.start_patch("core.account_deletion.WAIT_SECONDS", new=0)
        imports = self.holder(lambda: lock_user_imports(self.user.pk))

        worker, took = self.delete_while_held((imports, 1.5))

        self.assert_busy(worker)
        self.assertLess(took, 1)

    def test_a_locked_ride_stops_the_delete_after_a_second(self):
        self.assertEqual(account_deletion.DELETE_LOCK_TIMEOUT, "1s")
        ride = LiftRide.objects.filter(lap__activity__user=self.user).first()
        holder = self.holder(lambda: list(LiftRide.objects.select_for_update().filter(pk=ride.pk)))

        worker, took = self.delete_while_held((holder, 4))

        self.assert_busy(worker)
        self.assertTrue(0.8 < took < 3, took)
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def test_a_long_delete_is_not_cancelled(self):
        self.start_patch("core.account_deletion.WAIT_SECONDS", new=0.5)
        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE FUNCTION slow_delete() RETURNS trigger LANGUAGE plpgsql "
                "AS $$ BEGIN PERFORM pg_sleep(1.5); RETURN NULL; END $$;"
                "CREATE TRIGGER slow_delete AFTER DELETE ON auth_user EXECUTE FUNCTION slow_delete()"
            )

        def drop():
            with connection.cursor() as cursor:
                cursor.execute("DROP TRIGGER slow_delete ON auth_user; DROP FUNCTION slow_delete()")

        self.addCleanup(drop)

        self.assertIsNotNone(account_deletion.delete_account(self.user.pk))
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())

    def test_the_connection_has_its_limits_again(self):
        def limits():
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_setting('statement_timeout'), current_setting('lock_timeout')")
                return cursor.fetchone()

        with connection.cursor() as cursor:
            cursor.execute("SET statement_timeout = '20s'; SET lock_timeout = '7s'")

        def reset():
            with connection.cursor() as cursor:
                cursor.execute("RESET statement_timeout; RESET lock_timeout")

        self.addCleanup(reset)
        with transaction.atomic():  # as inside another transaction
            self.assertIsNotNone(account_deletion.delete_account(self.user.pk))
            self.assertEqual(limits(), ("20s", "7s"))
            self.assertIsNone(account_deletion.delete_account(self.user.pk))
            self.assertEqual(limits(), ("20s", "7s"))
        self.assertEqual(limits(), ("20s", "7s"))


class StravaImportRaceTests(AccountTestMixin, StravaApiMixin, TransactionTestCase):
    run_overlapping = RaceTests.run_overlapping
    race = RaceTests.race
    assert_account_gone = RaceTests.assert_account_gone

    def setUp(self):
        self.patch_tasks()
        self.patch_strava()
        self.user = seed("skier", 1, 1)

    def sync(self):
        return sync_strava_activity(self.user, "42")

    def test_account_deletion_during_strava_import(self):
        _, deletion = self.race(self.sync, self.delete_account(self.client_for(self.user)), IMPORT_LOCK)
        self.assertEqual(deletion.status_code, 302)
        self.assert_account_gone()

    def test_strava_import_during_account_deletion(self):
        deletion = self.delete_account(self.client_for(self.user))
        first, second = Worker(deletion, after('DELETE FROM "activities_liftride"')), Worker(self.sync)
        self.run_overlapping(first, second)
        self.assertIsNone(first.error)
        self.assertEqual(first.result.status_code, 302)
        # The import of a deleted user fails at its commit, and nothing else
        self.assertNotIsInstance(second.error, OperationalError)
        self.assert_account_gone()


class StravaStub(BaseHTTPRequestHandler):
    def do_POST(self):
        path = self.path.split("?")[0]
        self.server.seen.append((path, self.headers.get("Authorization")))
        # Runs while the request is being served: what another connection sees at the time of the call
        self.server.on_request()
        status = self.server.statuses.get(path, 200)
        body = {"message": "error", "errors": []} if status >= 400 else {}
        if path == "/oauth/token" and status == 200:
            body = {"access_token": "new-access", "refresh_token": "new-refresh", "expires_at": 4102444800}
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(self.server.bodies.get(path, json.dumps(body).encode()))

    def log_message(self, *args):
        pass


class DeletionViewTests(AccountTestMixin, TransactionTestCase):
    def setUp(self):
        self.patch_tasks()
        self.user = seed("skier", 1, 1)
        self.sign_in()
        environment = mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"})
        environment.start()
        self.addCleanup(environment.stop)

    def sign_in(self):
        self.client.force_login(self.user)
        confirmed(self.client)

    def strava_at(self, port):
        def resolve_url(protocol, url):
            return f"http://127.0.0.1:{port}/{url.split('/api/v3/')[-1].split('strava.com/')[-1].lstrip('/')}"

        self.start_patch("stravalib.protocol.ApiV3.resolve_url", new=resolve_url)

    def stub(self, statuses=None, on_request=lambda: None, bodies=None):
        server = ThreadingHTTPServer(("127.0.0.1", 0), StravaStub)
        server.seen, server.statuses, server.on_request = [], statuses or {}, on_request
        server.bodies = bodies or {}
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.strava_at(server.server_port)
        return server

    def post(self):
        return self.client.post(reverse("account_delete"), {"confirm": "DELETE"}, follow=True)

    def assert_deleted(self, response, warned):
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())
        self.assertNotIn("_auth_user_id", self.client.session)
        messages = [str(m) for m in response.context["messages"]]
        self.assertIn(DELETED_TEXT, messages)
        self.assertEqual(STRAVA_TEXT in messages, warned)
        self.assertEqual(STRAVA_TEXT in response.content.decode(), warned)

    def test_revokes_after_the_commit(self):
        self.link_strava(self.user)
        seen_users = []

        def look():
            seen_users.append(User.objects.filter(pk=self.user.pk).exists())
            connection.close()

        server = self.stub(on_request=look)
        self.assert_deleted(self.post(), warned=False)
        self.assertEqual(server.seen, [("/oauth/deauthorize", "Bearer access-SECRET")])
        self.assertEqual(seen_users, [False])
        self.clean_up.assert_called_once_with(self.user.pk)

    def test_expired_token_is_refreshed_then_revoked(self):
        self.link_strava(self.user, expires_in=timedelta(seconds=-1))
        server = self.stub()
        self.assert_deleted(self.post(), warned=False)
        self.assertEqual(server.seen, [("/oauth/token", None), ("/oauth/deauthorize", "Bearer new-access")])

    def test_token_that_expires_soon_is_not_refreshed(self):
        self.link_strava(self.user, expires_in=timedelta(minutes=5))
        server = self.stub()
        self.assert_deleted(self.post(), warned=False)
        self.assertEqual([path for path, _ in server.seen], ["/oauth/deauthorize"])

    def test_already_revoked(self):
        for path, status, expires in (
            ("/oauth/deauthorize", 401, timedelta(hours=1)),
            ("/oauth/token", 400, timedelta(hours=-1)),
        ):
            with self.subTest(status=status):
                self.user = seed(f"revoked{status}", 1, 1)
                self.sign_in()
                self.link_strava(self.user, expires_in=expires)
                bodies = {"/oauth/token": errors_body([{"resource": "RefreshToken"}])}
                self.stub({path: status}, bodies=bodies)
                self.assert_deleted(self.post(), warned=False)

    def refused(self, name, path, status, body=b"", warned=True):
        """One deletion that Strava refuses at ``path``. Checks the page and the only line that is logged."""
        self.user = seed(name, 1, 1)
        self.sign_in()
        self.link_strava(self.user, expires_in=timedelta(hours=-1 if path == "/oauth/token" else 1))
        self.clean_up.reset_mock()
        self.stub({path: status}, bodies={path: body})
        with self.assertLogs("core.account_deletion", level=logging.INFO) as logs:
            self.assert_deleted(self.post(), warned=warned)
        self.clean_up.assert_called_once_with(self.user.pk)
        [record] = logs.records
        self.assertEqual(record.levelno, logging.WARNING if warned else logging.INFO)
        line = logging.Formatter().format(record)
        for secret in ("SECRET", "app-secret", "Bad Request", "message-of-strava"):
            self.assertNotIn(secret, line)
        step = "refresh" if path == "/oauth/token" else "revoke"
        self.assertIn(f"refused the {step} for user {self.user.pk} with {status} (", line)
        return line

    def test_refresh_refused_for_the_token(self):
        for i, errors in enumerate(([{"resource": "RefreshToken"}], {"resource": "RefreshToken"})):
            line = self.refused(f"token{i}", "/oauth/token", 400, errors_body(errors), warned=False)
            self.assertIn("(RefreshToken): revoked before", line)

    def test_refresh_refused_for_the_application(self):
        for status in (400, 401):
            line = self.refused(f"app{status}", "/oauth/token", status, errors_body([{"resource": "Application"}]))
            self.assertIn("(Application): not revoked", line)

    def test_refresh_refused_with_unreadable_errors(self):
        bodies = [b"not json", b"", b"null", b"[]", b'["text"]', b"1", b"{}"]
        shapes = [
            None,
            [],
            ["text"],
            "text",
            1,
            [None],
            [{}],
            [{"resource": ["RefreshToken"]}],
            [{"resource": "Other"}],
        ]
        bodies += [errors_body(shape) for shape in shapes]
        for i, body in enumerate(bodies):
            with self.subTest(body=body):
                line = self.refused(f"shape{i}", "/oauth/token", 400 if i % 2 else 401, body)
                self.assertIn("(other): not revoked", line)

    def test_revoke_refused(self):
        line = self.refused("unknown", "/oauth/deauthorize", 401, errors_body([]), warned=False)
        self.assertIn("(other): revoked before", line)
        # Also when it names the refresh token: at this step only a 401 says that the token is gone
        line = self.refused("bad", "/oauth/deauthorize", 400, errors_body([{"resource": "RefreshToken"}]))
        self.assertIn("(RefreshToken): not revoked", line)

    def test_strava_error(self):
        self.link_strava(self.user)
        self.stub({"/oauth/deauthorize": 500})
        self.assert_deleted(self.post(), warned=True)
        self.clean_up.assert_called_once_with(self.user.pk)

    def test_strava_never_answers(self):
        self.assertEqual(account_deletion.STRAVA_TIMEOUT, (3, 5))
        self.link_strava(self.user)
        silent = socket.socket()
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        self.addCleanup(silent.close)
        self.strava_at(silent.getsockname()[1])
        self.start_patch("core.account_deletion.STRAVA_TIMEOUT", new=(0.5, 0.5))
        worker = Worker(self.post)
        worker.thread.start()
        worker.thread.join(20)
        self.assertFalse(worker.thread.is_alive(), "the revoke has no timeout")
        self.assertIsNone(worker.error)
        self.assert_deleted(worker.result, warned=True)

    def test_more_than_ten_seconds_passed(self):
        self.assertEqual(account_deletion.REVOKE_DEADLINE, timedelta(seconds=10))
        self.link_strava(self.user)
        server = self.stub()
        now = time.monotonic()
        with mock.patch("core.views.monotonic", return_value=now - 10.1):
            self.assert_deleted(self.post(), warned=True)
        self.assertEqual(server.seen, [])

    def test_linked_without_a_token(self):
        self.link_strava(self.user).delete()
        self.assert_deleted(self.post(), warned=True)

    def test_without_strava(self):
        server = self.stub()
        self.assert_deleted(self.post(), warned=False)
        self.assertEqual(server.seen, [])

    def test_queueing_error_and_logs(self):
        self.link_strava(self.user)
        self.clean_up.side_effect = RuntimeError("broker-SECRET")
        with mock.patch("core.account_deletion.Client", side_effect=RuntimeError("access-SECRET")):
            with self.assertLogs("core", level=logging.INFO) as logs:
                self.assert_deleted(self.post(), warned=True)
        output = "\n".join(logging.Formatter().format(record) for record in logs.records)
        self.assertIn(f"Failed to deauthorize Strava for user {self.user.pk}: RuntimeError", output)
        self.assertIn(f"Clean-up of user {self.user.pk} not queued: RuntimeError", output)
        self.assertNotIn("SECRET", output)

    def test_import_lock_held(self):
        self.assertEqual(account_deletion.LOCK_TIMEOUT, "5s")
        self.link_strava(self.user)
        server = self.stub()
        self.start_patch("core.account_deletion.LOCK_TIMEOUT", new="300ms")
        held, release = threading.Event(), threading.Event()

        def hold():
            with transaction.atomic():
                lock_user_imports(self.user.pk)
                held.set()
                release.wait(WAIT)

        holder = Worker(hold)
        holder.thread.start()
        try:
            self.assertTrue(held.wait(WAIT))
            response = self.post()
        finally:
            release.set()
            holder.thread.join(20)
        self.assertContains(response, BUSY_TEXT, status_code=503)
        self.assertNotContains(response, DELETED_TEXT, status_code=503)
        self.assertEqual(self.client.session["_auth_user_id"], str(self.user.pk))
        self.assertEqual(Activity.objects.filter(user=self.user).count(), 1)
        self.assertEqual(Lap.objects.filter(activity__user=self.user).count(), 1)
        self.assertTrue(SocialToken.objects.filter(account__user=self.user).exists())
        self.assertEqual(server.seen, [])
        self.clean_up.assert_not_called()

    def test_other_database_error_is_not_reported_as_busy(self):
        with mock.patch("core.views.delete_account", side_effect=OperationalError("gone")):
            with self.assertRaises(OperationalError):
                self.post()
        self.assertEqual(self.client.session["_auth_user_id"], str(self.user.pk))

    def test_page_names_my_apps(self):
        self.assertContains(self.client.get(reverse("account_delete")), "My Apps")


class CleanUpTests(TransactionTestCase):
    def session(self, user_id):
        store = SessionStore()
        store["_auth_user_id"] = str(user_id)
        store.create()
        return store.session_key

    def remember(self, user_id):
        """The cache entries and a session of a user, and the keys that hold them."""
        parts = [("completeness", "all"), ("activity_piste_completeness", 1), ("overall_completeness",)]
        keys = [completeness_cache.key(kind, user_id, *rest) for kind, *rest in parts]
        for key in keys:
            cache.set(key, "result")
        cache.set(sync_status.key(user_id), {"state": "done"})
        return keys + [f"completeness_ver_{user_id}", sync_status.key(user_id)], self.session(user_id)

    def left(self, keys, session):
        return [key for key in keys if cache.get(key) is not None], Session.objects.filter(pk=session).exists()

    def test_removes_only_the_data_of_the_deleted_user(self):
        cache.clear()
        User.objects.create_user("twelve", id=12)
        User.objects.create_user("eleven", id=11)
        one, twelve, eleven = self.remember(1), self.remember(12), self.remember(11)
        anonymous = SessionStore()
        anonymous.create()

        for _ in range(2):  # it can run twice
            clean_up_deleted_user(1)
            self.assertEqual(self.left(*one), ([], False))
            self.assertEqual(self.left(*twelve), (twelve[0], True))
            self.assertEqual(self.left(*eleven), (eleven[0], True))
        self.assertTrue(Session.objects.filter(pk=anonymous.session_key).exists())

    def test_does_nothing_for_a_user_who_exists(self):
        cache.clear()
        User.objects.create_user("one", id=1)
        one = self.remember(1)
        clean_up_deleted_user(1)
        self.assertEqual(self.left(*one), (one[0], True))


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class CleanUpOtherCacheTests(TransactionTestCase):
    def test_without_the_database_cache(self):
        completeness_cache.bump(1)
        clean_up_deleted_user(1)
        self.assertIsNone(cache.get("completeness_ver_1"))
