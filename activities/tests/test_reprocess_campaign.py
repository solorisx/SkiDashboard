"""The one-time background reprocess of every activity."""

from datetime import timedelta
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from celery.exceptions import Retry
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from stravalib.exc import Fault

from activities import activity_parser
from activities import reprocess_campaign as campaign
from activities import ride_edits, tasks
from activities.models import Activity, Lap, StravaSyncSettings
from activities.sources import ensure_source, lock_user_imports
from core.models import UserProfile

from .test_process_track import admin_email_on
from .test_reprocess_upload import ReprocessTestCase
from .test_strava_attach import strava_payload
from .regression.resort import build_resort
from .regression.test_parser_regression import _strava_import
from .regression.tracks import day

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "reprocess-campaign"}}
LOGGERS = ("activities.reprocess_campaign", "activities.tasks")
STARTED_BY = "0031_reprocess_parser_chain"  # any applied migration would do


@override_settings(CACHES=LOCMEM, DEBUG=False, STRAVA_FANOUT_STAGGER_SECONDS=60)
class CampaignTestCase(TestCase):
    migration = STARTED_BY  # what MIGRATION names during the test

    def setUp(self):
        cache.clear()
        self.start_patch("activities.reprocess_campaign.MIGRATION", new=self.migration)
        self.now = timezone.now()
        self.applied(self.now - timedelta(hours=1))
        self.toggles = StravaSyncSettings.objects.create(enable_scheduled_sync=True, enable_webhook_sync=False)
        self.user = get_user_model().objects.create_user("zebra", "zebra@example.com")
        self.usage = self.start_patch(
            "activities.strava_quota.current_usage", return_value={"short": 0.0, "daily": 0.0}
        )
        self.steps = self.start_patch("activities.tasks.reprocess_campaign_step_task.apply_async")
        self.strava = self.start_patch("activities.tasks.reprocess_strava_activity_task.apply_async")
        self.files = self.start_patch("activities.tasks.reprocess_uploaded_activity_task.delay")
        self.corrected = self.start_patch("activities.tasks.reprocess_corrected_day_task.delay")

    def start_patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def applied(self, when):
        """The time the migration was applied."""
        MigrationRecorder.Migration.objects.filter(app="activities", name=STARTED_BY).update(applied=when)
        self.marker = when + timedelta(seconds=600)

    def activity(self, strava_id=None, provider=None, processed_on=None, **fields):
        activity = Activity.objects.create(
            user=self.user,
            name="Zebra day",
            timestamp=self.now,
            start_time=self.now,
            total_elapsed_time=timedelta(hours=1),
            total_timer_time=timedelta(hours=1),
            total_distance=0,
            start_position="SRID=4326;POINT(7 46)",
            strava_id=strava_id,
            processed_on=processed_on,
            **fields,
        )
        if provider:
            ensure_source(activity, provider, str(strava_id or activity.pk), canonical=True)
        return activity

    def finish(self):
        """Step until the campaign is done; the number of steps."""
        for number in range(1, 20):
            campaign.step()
            if cache.get(campaign.cache_key(campaign.DONE)):
                return number
        self.fail("The campaign does not end")

    def queued(self):
        """Ids queued for Strava and for a stored file."""
        return [c.kwargs["args"][0] for c in self.strava.call_args_list], [c.args[0] for c in self.files.call_args_list]


class HeldBackTests(CampaignTestCase):
    """Without a MIGRATION, whatever was applied and whenever."""

    migration = None

    def setUp(self):
        super().setUp()
        self.day = self.activity(1, "strava", processed_on=self.now - timedelta(days=30))
        self.file_day = self.activity(None, "file")
        StravaSyncSettings.objects.update(enable_webhook_sync=True)

    def test_nothing_is_queued_or_marked_as_done(self):
        left_over = {
            "fresh": {},
            "cursor": {campaign.cache_key(campaign.CURSOR): self.day.pk - 1},
            "done": {campaign.cache_key(campaign.DONE): True},
            "lease": {campaign.cache_key(campaign.LEASE): True},
        }
        for applied in (self.now - timedelta(hours=1), self.now - timedelta(days=365)):
            self.applied(applied)
            for name, values in left_over.items():
                for call in (campaign.kick, campaign.step):
                    with self.subTest(name, call=call.__name__, applied=applied):
                        cache.clear()
                        cache.set_many(values)
                        for queue in (self.steps, self.strava, self.files):
                            queue.reset_mock()
                        call()

                        self.assertEqual(self.queued(), ([], []))
                        self.steps.assert_not_called()
                        self.assertEqual(
                            cache.get(campaign.cache_key(campaign.DONE)), values.get(campaign.cache_key(campaign.DONE))
                        )

    def test_a_task_still_queued_does_not_call_strava(self):
        detail = self.start_patch("activities.tasks.load_activity")
        tasks.reprocess_strava_activity_task(self.day.pk)

        detail.assert_not_called()


class LaterStartTests(CampaignTestCase):
    migration = "9999_later_start"

    def test_every_day_processed_before_it_is_pending(self):
        MigrationRecorder(connection).record_applied("activities", self.migration)
        later = campaign.marker()
        processed = (None, self.marker - timedelta(days=30), self.marker + timedelta(minutes=1), self.now)
        days = [self.activity(n, "strava", processed_on=when) for n, when in enumerate(processed, start=1)]
        self.activity(5, "strava", processed_on=self.now, manually_modified=True)
        self.activity(6, "strava", processed_on=later)

        with patch.object(campaign.timezone, "now", return_value=later):
            campaign.kick()
        campaign.step()

        self.assertEqual(self.queued()[0], [activity.pk for activity in days])


class ShippedCampaignTests(CampaignTestCase):
    """The campaign that the shipped MIGRATION names."""

    migration = campaign.MIGRATION

    def setUp(self):
        super().setUp()
        self.days = [self.activity(n, "strava", processed_on=self.now - timedelta(days=30)) for n in (1, 2)]
        self.migrated = MigrationRecorder(connection).migration_qs.filter(app="activities", name=self.migration)

    def test_an_empty_migration(self):
        module = import_module(f"activities.migrations.{self.migration}")

        self.assertEqual(module.Migration.operations, [])

    def test_every_pending_day_once_and_only_after_the_marker(self):
        self.migrated.update(applied=timezone.now() - timedelta(seconds=590))
        campaign.kick()
        self.steps.assert_not_called()

        self.migrated.update(applied=timezone.now() - timedelta(seconds=610))
        campaign.kick()
        campaign.step()
        Activity.objects.update(processed_on=timezone.now())
        campaign.step()

        self.assertEqual(self.queued()[0], [day_.pk for day_ in self.days])

    def test_keys_of_another_campaign_count_for_nothing(self):
        self.migrated.update(applied=timezone.now() - timedelta(hours=1))
        with patch.object(campaign, "MIGRATION", STARTED_BY):
            cache.set_many({campaign.cache_key(campaign.CURSOR): 10**9, campaign.cache_key(campaign.DONE): True})
            cache.set(campaign.cache_key(campaign.LEASE), True)
        # And the ones without a name, as the first campaign wrote them
        cache.set_many({"zz-reprocess:cursor": 10**9, "zz-reprocess:done": True, "zz-reprocess:lease": True})

        campaign.kick()
        self.steps.assert_called_once()
        campaign.step()

        self.assertEqual(self.queued()[0], [day_.pk for day_ in self.days])

    def test_a_second_start_after_the_end_queues_nothing(self):
        self.migrated.update(applied=timezone.now() - timedelta(hours=1))
        self.finish()
        for queue in (self.steps, self.strava):
            queue.reset_mock()

        campaign.kick()

        self.steps.assert_not_called()
        self.strava.assert_not_called()


class MarkerTests(CampaignTestCase):
    def test_ten_minutes_after_the_migration(self):
        self.assertEqual(campaign.marker(), self.marker)

    def test_none_without_the_migration(self):
        MigrationRecorder(connection).migration_qs.filter(app="activities", name=STARTED_BY).delete()

        self.assertIsNone(campaign.marker())
        campaign.kick()
        self.steps.assert_not_called()


class KickTests(CampaignTestCase):
    def test_starts_one_chain(self):
        campaign.kick()
        campaign.kick()

        self.steps.assert_called_once_with(countdown=0)

    def test_either_toggle_is_enough(self):
        StravaSyncSettings.objects.update(enable_scheduled_sync=False, enable_webhook_sync=True)
        campaign.kick()

        self.steps.assert_called_once()

    def test_nothing_happens_under_debug(self):
        with self.settings(DEBUG=True), self.assertNumQueries(0):
            campaign.kick()

        self.steps.assert_not_called()

    def test_nothing_happens_before_the_marker(self):
        self.applied(self.now - timedelta(seconds=590))
        campaign.kick()

        self.steps.assert_not_called()

    def test_nothing_happens_with_both_toggles_off(self):
        StravaSyncSettings.objects.update(enable_scheduled_sync=False)
        campaign.kick()
        StravaSyncSettings.objects.all().delete()
        campaign.kick()

        self.steps.assert_not_called()

    def test_one_cache_read_when_done(self):
        cache.set(campaign.cache_key(campaign.DONE), True, None)
        with patch.object(campaign, "cache", wraps=cache) as spy, self.assertNumQueries(0):
            campaign.kick()

        self.assertEqual([call[0] for call in spy.mock_calls], ["get"])
        self.steps.assert_not_called()

    def test_a_failed_start_is_tried_again(self):
        self.steps.side_effect = [ConnectionError(), None]
        with self.assertRaises(ConnectionError):
            campaign.kick()
        campaign.kick()

        self.assertEqual(self.steps.call_count, 2)

    def test_an_error_does_not_stop_the_sweep(self):
        with (
            patch.object(campaign, "kick", side_effect=RuntimeError("zebra@example.com")),
            patch.object(tasks, "run_scheduled_strava_sync", return_value="swept") as sweep,
            self.assertLogs("activities.tasks", "ERROR") as logs,
        ):
            self.assertEqual(tasks.scheduled_strava_sync(), "swept")

        sweep.assert_called_once()
        self.assertIn("RuntimeError", logs.output[0])
        self.assertNotIn("zebra", "".join(logs.output))


class StepTests(CampaignTestCase):
    def test_fresh_database(self):
        campaign.kick()
        campaign.step()

        self.assertEqual(self.queued(), ([], []))
        self.steps.assert_called_once_with(countdown=0)  # by the kick
        self.assertTrue(cache.get(campaign.cache_key(campaign.DONE)))
        self.assertIsNone(cache.get(campaign.cache_key(campaign.LEASE)))

    def test_which_activities_are_queued(self):
        old = self.now - timedelta(days=30)
        never = self.activity(1, "strava")
        before_rollout = self.activity(2, "strava", processed_on=old)
        without_source_row = self.activity(3, processed_on=old)
        during_rollout = self.activity(4, "strava", processed_on=self.marker - timedelta(seconds=1))
        stored_file = self.activity(None, "file", processed_on=old)
        self.activity(5, "strava", processed_on=self.marker)
        strava_corrected = self.activity(6, "strava", processed_on=old, manually_modified=True)
        file_corrected = self.activity(None, "file", processed_on=old, manually_modified=True)
        self.activity(None, processed_on=old)  # no source
        self.activity(None, processed_on=old, manually_modified=True)

        campaign.step()

        self.assertEqual(
            [c.args for c in self.corrected.call_args_list], [(strava_corrected.pk,), (file_corrected.pk,)]
        )

        strava = [activity.pk for activity in (never, before_rollout, without_source_row, during_rollout)]
        self.assertEqual(self.queued(), (strava, [stored_file.pk]))
        self.files.assert_called_once_with(stored_file.pk, notify_admin=False)
        self.assertEqual([call.kwargs["countdown"] for call in self.strava.call_args_list], [0, 60, 120, 180])
        self.steps.assert_called_once_with(countdown=240)

    def test_batches_queue_every_activity_once(self):
        ids = [self.activity(n, "strava").pk for n in range(1, 24)]

        for size in (10, 10, 3):
            self.steps.reset_mock()
            campaign.step()
            self.steps.assert_called_once_with(countdown=size * 60)
            self.assertIsNone(cache.get(campaign.cache_key(campaign.DONE)))
        self.assertEqual(self.queued()[0], ids)

        Activity.objects.update(processed_on=self.now)
        self.steps.reset_mock()
        campaign.step()
        self.assertEqual(self.queued()[0], ids)
        self.steps.assert_not_called()
        self.assertTrue(cache.get(campaign.cache_key(campaign.DONE)))

    def test_files_do_not_wait_for_strava(self):
        self.activity(None, "file")
        campaign.step()

        self.steps.assert_called_once_with(countdown=30)

    def test_a_live_lease_queues_nothing(self):
        self.activity(1, "strava")
        campaign.step()
        self.steps.reset_mock()
        campaign.kick()

        self.steps.assert_not_called()

    def test_waits_while_usage_is_high(self):
        self.activity(1, "strava")
        for usage in ({"short": 0.5, "daily": 0.0}, {"short": 0.0, "daily": 0.6}):
            with self.subTest(usage=usage):
                self.steps.reset_mock()
                self.usage.return_value = usage
                campaign.step()
                self.assertEqual(self.queued(), ([], []))
                self.steps.assert_called_once_with(countdown=900)
                self.assertIsNone(cache.get(campaign.cache_key(campaign.CURSOR)))

        self.usage.return_value = {"short": 0.49, "daily": 0.59}
        campaign.step()
        self.assertEqual(len(self.queued()[0]), 1)

    def test_stops_when_both_toggles_are_off(self):
        self.activity(1, "strava")
        campaign.kick()
        self.steps.reset_mock()
        StravaSyncSettings.objects.update(enable_scheduled_sync=False)
        campaign.step()

        self.assertEqual(self.queued(), ([], []))
        self.steps.assert_not_called()
        self.assertIsNone(cache.get(campaign.cache_key(campaign.LEASE)))
        self.assertIsNone(cache.get(campaign.cache_key(campaign.DONE)))

    def test_a_lost_chain_resumes_at_the_cursor(self):
        ids = [self.activity(n, "strava").pk for n in range(1, 13)]
        campaign.step()  # its follow-up is lost
        self.steps.reset_mock()
        campaign.kick()
        self.steps.assert_not_called()

        cache.delete(campaign.cache_key(campaign.LEASE))  # expired
        campaign.kick()
        self.steps.assert_called_once()
        campaign.step()
        self.assertEqual(self.queued()[0], ids)

    def test_the_lease_outlives_every_wait(self):
        self.assertGreater(campaign.LEASE_SECONDS, campaign.USAGE_WAIT_SECONDS)
        self.assertGreater(campaign.LEASE_SECONDS, campaign.BATCH_SIZE * 60)
        with patch.object(campaign, "cache", wraps=cache) as spy:
            campaign.step()
        spy.set.assert_any_call(campaign.cache_key(campaign.LEASE), True, 3600)

    def test_with_a_lost_cursor_only_pending_activities_are_queued(self):
        done, open_ = (self.activity(n, "strava") for n in (1, 2))
        campaign.step()
        Activity.objects.filter(pk=done.pk).update(processed_on=timezone.now())
        cache.delete(campaign.cache_key(campaign.CURSOR))
        self.strava.reset_mock()
        campaign.step()

        self.assertEqual(self.queued()[0], [open_.pk])

    def test_final_log(self):
        self.activity(1, "strava", processed_on=self.now)
        self.activity(None)
        listed, complete, no_laps = (self.activity(n, "strava", manually_modified=True) for n in (2, 3, 4))
        for activity, geom in ((listed, None), (listed, None), (complete, "SRID=4326;LINESTRING(7 46, 8 47)")):
            Lap.objects.create(
                activity=activity,
                lap_index=activity.laps.count() + 1,
                timestamp=self.now,
                start_time=self.now,
                end_time=self.now,
                total_elapsed_time=timedelta(0),
                total_timer_time=timedelta(0),
                total_distance=0,
                start_position="SRID=4326;POINT(7 46)",
                end_position="SRID=4326;POINT(7 46)",
                geom=geom,
            )
        with self.assertLogs("activities.reprocess_campaign", "INFO") as logs:
            self.finish()

        self.assertIn("processed=1 not_processed=4 manual=3", logs.output[-3])
        self.assertIn(f"3 days with a source left: {[listed.pk, complete.pk, no_laps.pk]}", logs.output[-2])
        self.assertIn(f"1 manually corrected activities have laps without geometry: [{listed.pk}]", logs.output[-1])
        self.assertNotRegex("".join(logs.output), "(?i)zebra")


class ExtraRoundTests(CampaignTestCase):
    """A queued task can be lost: what is still pending at the end is queued once more."""

    def setUp(self):
        super().setUp()
        self.ids = [self.activity(n, "strava").pk for n in range(1, 13)]
        self.activity(None)  # no source: pending for good

    def parsed(self, *ids):
        Activity.objects.filter(pk__in=ids).update(processed_on=timezone.now())

    def test_days_dropped_by_a_rollback_are_queued_again(self):
        campaign.step()  # the old code, back for a while, drops these ten
        campaign.step()
        self.parsed(*self.ids[10:])
        self.strava.reset_mock()

        with self.assertLogs("activities.reprocess_campaign", "INFO") as logs:
            campaign.step()  # the end of the first round
            self.steps.assert_called_with(countdown=900)
            campaign.step()
            self.assertEqual(self.queued()[0], self.ids[:10])
            self.parsed(*self.ids)
            self.finish()

        self.assertIn("0 days with a source left: []", logs.output[-2])

    def test_a_day_of_a_killed_worker_is_queued_again(self):
        campaign.step()
        campaign.step()
        self.parsed(*self.ids[:4], *self.ids[5:])
        self.strava.reset_mock()

        campaign.step()
        campaign.step()

        self.assertEqual(self.queued()[0], [self.ids[4]])

    def test_a_day_that_always_fails_ends_the_campaign_after_one_more_round(self):
        self.parsed(*self.ids[1:])

        with self.assertLogs("activities.reprocess_campaign", "INFO") as logs:
            self.assertEqual(self.finish(), 4)  # queued, round's end, queued, done

        self.assertEqual(self.queued()[0], [self.ids[0]] * 2)
        self.assertIn(f"1 days with a source left: [{self.ids[0]}]", logs.output[-2])


class StravaTaskTests(CampaignTestCase):
    def setUp(self):
        super().setUp()
        self.sync = self.start_patch("activities.activity_parser.ActivityParser.sync_strava_activity")
        self.start_patch("activities.activity_parser.ActivityParser.log_performance_summary")
        self.detail = self.start_patch("activities.tasks.load_activity", return_value=strava_payload())
        self.streams = self.start_patch("activities.tasks.load_activity_streams")
        self.task = tasks.reprocess_strava_activity_task

    def run_task(self, activity_id, **kwargs):
        """Run the task as a worker does, where it can defer itself; returns the arguments of the retry, if any."""
        self.task.push_request(called_directly=False)
        try:
            with patch.object(self.task, "retry", side_effect=Retry()) as retry:
                try:
                    self.task.run(activity_id, **kwargs)
                except Retry:
                    return retry.call_args.kwargs
        finally:
            self.task.pop_request()

    def test_syncs_without_write_back(self):
        activity = self.activity(1, "strava", processed_on=self.marker - timedelta(seconds=1))

        self.assertIsNone(self.run_task(activity.pk))
        self.sync.assert_called_once_with(
            self.user,
            1,
            update=True,
            force=False,
            write_back=False,
            prefetched=(self.detail.return_value, self.streams.return_value),
        )

    def test_skips_what_changed_after_queueing(self):
        manual = self.activity(1, "strava")
        Activity.objects.filter(pk=manual.pk).update(manually_modified=True)
        processed = self.activity(2, "strava", processed_on=self.marker)
        deleted = self.activity(3, "strava")
        deleted_id = deleted.pk
        deleted.delete()

        for activity_id in (manual.pk, processed.pk, deleted_id, self.activity(None, "file").pk):
            self.run_task(activity_id)
        self.sync.assert_not_called()
        self.detail.assert_not_called()

    def test_defers_while_usage_is_high(self):
        activity = self.activity(1, "strava")
        for usage in ({"short": 0.5, "daily": 0.0}, {"short": 0.0, "daily": 0.6}):
            with self.subTest(usage=usage):
                self.usage.return_value = usage
                retry = self.run_task(activity.pk, _deferrals=3)
                self.assertEqual(
                    retry, {"args": (), "kwargs": {"activity_id": activity.pk, "_deferrals": 4}, "countdown": 900}
                )
        self.assertIsNone(self.run_task(activity.pk, _deferrals=tasks.MAX_STRAVA_DEFERRALS))
        self.sync.assert_not_called()

    def test_a_429_defers(self):
        activity = self.activity(1, "strava")
        self.detail.side_effect = Fault("429", response=SimpleNamespace(status_code=429))

        retry = self.run_task(activity.pk)
        self.assertEqual(retry["kwargs"], {"activity_id": activity.pk, "_deferrals": 1})
        self.sync.assert_not_called()

    def test_strava_is_called_before_the_lock_and_outside_a_transaction(self):
        activity = self.activity(1, "strava")
        calls = []
        depth = len(connection.atomic_blocks)  # the test's own transactions

        def record(name, result):
            def side_effect(*args):
                calls.append((name, len(connection.atomic_blocks) - depth))
                return result

            return side_effect

        self.detail.side_effect = record("detail", strava_payload())
        self.streams.side_effect = record("streams", None)

        def locked(user_id):
            calls.append(("lock", None))
            lock_user_imports(user_id)

        with patch.object(tasks, "lock_user_imports", side_effect=locked):
            self.run_task(activity.pk)

        self.assertEqual(calls, [("detail", 0), ("streams", 0), ("lock", None)])
        self.sync.assert_called_once()

    def test_a_non_ski_activity_needs_no_streams(self):
        activity = self.activity(1, "strava")
        self.detail.return_value = strava_payload(type="Run")

        self.run_task(activity.pk)

        self.streams.assert_not_called()
        self.assertEqual(self.sync.call_args.kwargs["prefetched"], (self.detail.return_value, None))

    def test_a_day_changed_during_the_fetch_is_left_alone(self):
        changes = {
            "deleted": lambda pk: Activity.objects.filter(pk=pk).delete(),
            "corrected": lambda pk: Activity.objects.filter(pk=pk).update(manually_modified=True),
            "processed": lambda pk: Activity.objects.filter(pk=pk).update(processed_on=self.marker),
            "another id": lambda pk: Activity.objects.filter(pk=pk).update(strava_id=1000 + pk),
        }
        for number, (name, change) in enumerate(changes.items(), start=1):
            with self.subTest(name):
                activity = self.activity(number, "strava")

                def fetch(*args, pk=activity.pk, change=change):
                    change(pk)

                self.streams.side_effect = fetch
                self.run_task(activity.pk)

                self.streams.assert_called()
                self.sync.assert_not_called()

    def test_a_failure_is_logged_and_not_retried(self):
        activity = self.activity(1, "strava")
        self.sync.side_effect = ValueError("zebra@example.com")
        with self.assertLogs("activities.tasks", "ERROR") as logs:
            self.assertIsNone(self.run_task(activity.pk))

        self.assertEqual(len(logs.output), 1)
        self.assertIn(str(activity.pk), logs.output[0])
        self.assertNotIn("zebra", logs.output[0])
        self.assertIsNone(logs.records[0].exc_info)


class StravaReprocessTests(CampaignTestCase):
    """The whole path for one Strava activity over the regression resort."""

    def test_reprocess_only_changes_the_activity(self):
        build_resort()
        UserProfile.objects.create(user=self.user, profile_confirmed=True, opt_in_summary_email=True)
        write_back = self.start_patch("activities.tasks.update_strava_description_task.delay")
        # No worker: the queued email task runs here
        self.start_patch(
            "activities.tasks.send_activity_summary_email_task.delay", new=tasks.send_activity_summary_email_task
        )
        self.start_patch("activities.tasks.refresh_badges_task.delay")
        self.start_patch("activities.activity_parser.assign_badges")
        # The admin email is off by default, and without an address none could be sent
        self.start_patch("activities.activity_parser.ActivityParserConfig.ADMIN_EMAIL", new="admin@example.com")
        admin_email = admin_email_on()
        admin_email.start()
        self.addCleanup(admin_email.stop)
        track = day("same_lift_twice")
        with self.captureOnCommitCallbacks(execute=True):
            activity = _strava_import(self.user, track)
        Activity.objects.filter(pk=activity.pk).update(processed_on=self.marker - timedelta(days=1))
        activity.laps.all().delete()
        self.assertTrue(mail.outbox)  # a normal import does send emails
        mail.outbox.clear()
        write_back.reset_mock()
        status = [
            self.start_patch(f"activities.sync_status.{name}") for name in ("start", "advance", "waiting", "fail")
        ]

        campaign.step()
        self.assertEqual(self.queued()[0], [activity.pk])
        detail = self.start_patch("activities.tasks.load_activity")
        streams = self.start_patch("activities.tasks.load_activity_streams")

        def reprocess(user, strava_id):
            # What _strava_import has patched into the parser's loaders, now handed to the task's
            detail.return_value = activity_parser.load_activity(user, strava_id)
            streams.return_value = activity_parser.load_activity_streams(user, strava_id)
            tasks.reprocess_strava_activity_task(activity.pk)

        with (
            patch("activities.tests.regression.test_parser_regression.sync_strava_activity") as run,
            self.captureOnCommitCallbacks(execute=True),
        ):
            run.side_effect = reprocess
            _strava_import(self.user, track)  # with Strava's answers patched in
        detail.assert_called_once()

        activity.refresh_from_db()
        self.assertEqual((activity.laps.count(), activity.version), (2, 2))
        self.assertGreaterEqual(activity.processed_on, self.marker)
        write_back.assert_not_called()
        self.assertEqual(mail.outbox, [])
        for call in status:
            call.assert_not_called()

        campaign.step()
        self.assertTrue(cache.get(campaign.cache_key(campaign.DONE)))
        self.assertEqual(self.queued()[0], [activity.pk])


@override_settings(CACHES=LOCMEM, DEBUG=False)
class FileReprocessTests(ReprocessTestCase):
    """The parser's admin email when an activity is reprocessed from its stored file."""

    def setUp(self):
        super().setUp()
        patcher = patch("activities.activity_parser.ActivityParserConfig.ADMIN_EMAIL", new="admin@example.com")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.activity = self.make_file_activity()
        mail.outbox.clear()
        # On, so that the tests can tell who suppresses it
        patcher = admin_email_on()
        patcher.start()
        self.addCleanup(patcher.stop)

    def reprocess(self, trigger):
        """Run the task with the arguments ``trigger`` queued it with."""
        run = tasks.reprocess_uploaded_activity_task
        with (
            patch.object(run, "delay", side_effect=lambda *args, **kwargs: run(*args, **kwargs)) as queue,
            patch("activities.tasks.refresh_badges_task.delay"),
            self.captureOnCommitCallbacks(execute=True),
        ):
            trigger()
        queue.assert_called_once()
        self.activity.refresh_from_db()
        self.assertEqual(self.activity.version, 2)

    def test_the_campaign_sends_none(self):
        applied = timezone.now() - timedelta(hours=1)
        MigrationRecorder.Migration.objects.filter(app="activities", name=STARTED_BY).update(applied=applied)
        StravaSyncSettings.objects.create(enable_scheduled_sync=True)
        with (
            patch.object(campaign, "MIGRATION", STARTED_BY),
            patch("activities.tasks.reprocess_campaign_step_task.apply_async"),
        ):
            self.reprocess(campaign.step)

        self.assertEqual(mail.outbox, [])

    def test_a_user_still_causes_one(self):
        self.reprocess(lambda: self.client.post(reverse("reprocess_activity", args=[self.activity.pk])))

        self.assertEqual([message.to for message in mail.outbox], [["admin@example.com"]])


class CorrectedDayTaskTests(CampaignTestCase):
    def setUp(self):
        super().setUp()
        self.redo = self.start_patch("activities.corrected_days.reprocess")
        self.task = tasks.reprocess_corrected_day_task
        self.day = self.activity(1, "strava", manually_modified=True)

    def test_redoes_the_day_up_to_the_marker(self):
        self.task(self.day.pk)
        self.redo.assert_called_once_with(self.day.pk, self.marker)

    def test_nothing_without_a_marker(self):
        with patch.object(campaign, "MIGRATION", None):
            self.task(self.day.pk)
        self.redo.assert_not_called()

    def test_a_busy_day_is_tried_again_and_at_last_given_up(self):
        self.redo.side_effect = ride_edits.Busy
        with patch.object(self.task, "retry", side_effect=Retry()) as retry, self.assertRaises(Retry):
            self.task(self.day.pk)
        retry.assert_called_once_with()

        self.task.push_request(retries=self.task.max_retries)
        try:
            with self.assertLogs("activities.tasks", "WARNING"):
                self.task.run(self.day.pk)
        finally:
            self.task.pop_request()

    def test_a_failure_is_logged_by_its_type(self):
        self.redo.side_effect = ValueError("zebra")
        with self.assertLogs("activities.tasks", "ERROR") as logs:
            self.task(self.day.pk)
        self.assertIn("ValueError", logs.output[0])
        self.assertNotIn("zebra", logs.output[0])
