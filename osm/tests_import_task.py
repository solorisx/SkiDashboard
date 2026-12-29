"""The OSM import task: single run, time limits, status for the staff page and follow-ups."""

import contextlib
import inspect
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock

from billiard.exceptions import SoftTimeLimitExceeded
from celery import current_app
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from api.tests.test_areas import make_covered_area, make_pass
from osm import import_status, network_files, osm_downloader, osm_parser, places, tasks
from osm.models import Node, Piste, SkiArea, SkiAreaNetwork, Way, WayNode
from osm.tests_network_files import FIRST, Files, listed, rows, text
from osm.tests_streaming import ALL, COUNTS, FIXTURE

SCOPE = [True, True, False, False]


class DownloadFailureTests(SimpleTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        chdir = contextlib.chdir(directory.name)
        chdir.__enter__()
        self.addCleanup(chdir.__exit__, None, None, None)
        Path("planet_pistes-osmium.osm").write_bytes(b"old data")
        Path("planet_pistes-state.txt").write_text("1")

    def assert_old_files_kept(self):
        self.assertEqual(Path("planet_pistes-osmium.osm").read_bytes(), b"old data")
        self.assertEqual(Path("planet_pistes-state.txt").read_text(), "1")

    def load(self, *responses):
        with mock.patch("requests.get", side_effect=responses):
            return osm_downloader.load_osm()

    def test_unchanged_returns_false(self):
        self.assertFalse(self.load(mock.Mock(status_code=200, text="1\n")))
        self.assert_old_files_kept()

    def test_state_error_status_raises(self):
        with self.assertRaises(osm_downloader.OSMDownloadError):
            self.load(mock.Mock(status_code=500, text="oops"))
        self.assert_old_files_kept()

    def test_file_error_status_raises(self):
        with self.assertRaises(osm_downloader.OSMDownloadError):
            self.load(mock.Mock(status_code=200, text="2"), mock.Mock(status_code=404))
        self.assert_old_files_kept()


class ImportTaskTests(TestCase):
    def setUp(self):
        cache.clear()
        self.load = self.patch(tasks, "load_osm", return_value=True)
        self.parse = self.patch(tasks, "parse_osm_file", return_value=COUNTS)
        self.followups = self.patch(tasks.osm_import_followups_task, "delay")
        self.places = self.patch(tasks.update_places_task, "delay")

    def patch(self, target, name, **kwargs):
        patcher = mock.patch.object(target, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def run_task(self, scope=SCOPE, **kwargs):
        tasks.parse_osm_file_task("file.osm", scope, **kwargs)

    def assert_lock_free(self):
        self.assertIsNone(cache.get(tasks.OSM_IMPORT_LOCK_KEY))

    def test_time_limits(self):
        self.assertEqual(tasks.parse_osm_file_task.soft_time_limit, 2 * 3600)
        self.assertEqual(tasks.parse_osm_file_task.time_limit, 2 * 3600 + 600)
        self.assertEqual(import_status.LOCK_SECONDS, tasks.parse_osm_file_task.time_limit + 600)
        self.assertEqual(tasks.osm_import_followups_task.time_limit, 3600)

    def test_success_records_both_runs_and_queues_follow_ups_once(self):
        self.run_task()

        for run in (import_status.last_run(), import_status.last_success()):
            self.assertEqual(run["state"], import_status.DONE)
            self.assertEqual(run["counts"], COUNTS)
            self.assertGreater(run["peak_rss"], 0)
            self.assertIsNotNone(run["started_at"])
            self.assertIsNotNone(run["finished_at"])
            self.assertIsNotNone(run["duration"])
        self.followups.assert_called_once_with()
        self.assert_lock_free()

    def test_a_refused_confirmation_is_shown_on_the_staff_page(self):
        user = get_user_model().objects.create_user("staff", "staff@example.com", "x", is_staff=True)
        self.client.force_login(user)

        def refuse(*args, refused, **kwargs):
            refused()
            return COUNTS

        self.parse.side_effect = refuse
        self.run_task()

        for run in (import_status.last_run(), import_status.last_success()):
            self.assertEqual((run["state"], run["reason"]), (import_status.DONE, "no lifts or pistes confirmed"))
        self.assertContains(self.client.get(reverse("sync_osm")), "done (no lifts or pistes confirmed)")

        self.parse.side_effect = None
        self.run_task()

        self.assertIsNone(import_status.last_run()["reason"])
        self.assertNotContains(self.client.get(reverse("sync_osm")), "no lifts or pistes confirmed")

    def test_status_keys_do_not_expire(self):
        with mock.patch.object(import_status.cache, "set") as cache_set:
            import_status.finish(import_status.start(), import_status.DONE)

        for call in cache_set.call_args_list:
            self.assertTrue(call.args[0].startswith("zz-"))
            self.assertIsNone(call.args[2])

    def test_places_alone_after_relations_alone(self):
        self.run_task([False, False, True, False])

        self.places.assert_called_once_with()
        self.followups.assert_not_called()

    def test_after_relations_alone_the_network_files_are_loaded_before_the_places(self):
        SkiArea.objects.create(osm_id=1)
        order = mock.Mock()
        self.patch(tasks.network_files, "load", new=order.load)
        self.patch(tasks.places, "update_places", new=order.places)
        self.patch(tasks, "_queue_warm_up", new=order.warm_up)
        self.places.side_effect = tasks.update_places_task

        self.run_task([False, False, True, False])

        self.assertEqual(
            order.mock_calls[:3], [mock.call.load(recalculate=True), mock.call.places(), mock.call.warm_up()]
        )

    def test_places_are_part_of_the_follow_ups_otherwise(self):
        self.run_task([False, False, True, True])

        self.places.assert_not_called()

    def test_no_follow_ups_with_relations_alone(self):
        self.run_task([False, False, True, False])

        self.followups.assert_not_called()

    def test_follow_ups_after_areas_alone_for_the_days_on_outlines(self):
        self.run_task([False, False, False, True])

        self.followups.assert_called_once_with()

    def test_held_lock_leaves_everything_alone(self):
        cache.add(tasks.OSM_IMPORT_LOCK_KEY, 1)

        self.run_task()

        self.load.assert_not_called()
        self.parse.assert_not_called()
        self.followups.assert_not_called()
        self.assertIsNone(import_status.last_run())
        self.assertIsNotNone(cache.get(tasks.OSM_IMPORT_LOCK_KEY))

    def test_parse_failure_is_recorded_and_releases_the_lock(self):
        self.run_task()
        self.followups.reset_mock()
        self.parse.side_effect = ValueError("secret detail")

        with self.assertRaises(ValueError):
            self.run_task()

        run = import_status.last_run()
        self.assertEqual((run["state"], run["reason"]), (import_status.FAILED, "ValueError"))
        self.assertNotIn("secret detail", str(run))
        self.assertEqual(import_status.last_success()["state"], import_status.DONE)
        self.followups.assert_not_called()
        self.assert_lock_free()

    def test_download_error_fails_without_parsing_in_both_modes(self):
        self.load.side_effect = osm_downloader.OSMDownloadError("status 503")

        for only_if_changed in (False, True):
            with self.subTest(only_if_changed=only_if_changed):
                with self.assertRaises(osm_downloader.OSMDownloadError):
                    self.run_task(only_if_changed=only_if_changed)
                run = import_status.last_run()
                self.assertEqual((run["state"], run["reason"]), (import_status.FAILED, "OSMDownloadError"))
        self.parse.assert_not_called()

    def test_unchanged_is_skipped_only_if_asked(self):
        self.load.return_value = False

        self.run_task(only_if_changed=True)

        self.assertEqual(import_status.last_run()["state"], import_status.SKIPPED)
        self.assertIsNone(import_status.last_success())
        self.parse.assert_not_called()
        self.followups.assert_not_called()
        self.assert_lock_free()

        self.run_task()

        self.assertEqual(import_status.last_run()["state"], import_status.DONE)
        self.parse.assert_called_once()

    def test_soft_time_limit_is_recorded(self):
        self.parse.side_effect = SoftTimeLimitExceeded()

        with self.assertRaises(SoftTimeLimitExceeded):
            self.run_task()

        run = import_status.last_run()
        self.assertEqual((run["state"], run["reason"]), (import_status.FAILED, "time limit"))
        self.assert_lock_free()

    def test_swallowed_soft_time_limit_stops_at_the_next_batch(self):
        """The parser's per-item error handling can swallow the signal's exception."""
        clock = self.patch(tasks, "monotonic", return_value=0)

        def parse(path, scope, progress, **kwargs):
            clock.return_value = tasks.OSM_IMPORT_SOFT_TIME_LIMIT
            progress("ways", 1000)
            self.fail("not stopped")

        self.parse.side_effect = parse

        with self.assertRaises(SoftTimeLimitExceeded):
            self.run_task()

        self.assertEqual(import_status.last_run()["reason"], "time limit")

    def test_swallowed_soft_time_limit_is_noticed_at_the_end(self):
        clock = self.patch(tasks, "monotonic", return_value=0)

        def parse(path, scope, progress, **kwargs):
            clock.return_value = tasks.OSM_IMPORT_SOFT_TIME_LIMIT
            return COUNTS

        self.parse.side_effect = parse

        with self.assertRaises(SoftTimeLimitExceeded):
            self.run_task()

        self.assertEqual(import_status.last_run()["state"], import_status.FAILED)
        self.followups.assert_not_called()

    def test_progress_is_written_at_most_once_per_minute(self):
        clock = self.patch(import_status.time, "monotonic", return_value=1000.0)
        seen = []

        def parse(path, scope, progress, **kwargs):
            for seconds, phase, count in ((0, "nodes", 1000), (59, "ways", 1000), (60, "ways", 2000)):
                clock.return_value = 1000.0 + seconds
                progress(phase, count)
                run = import_status.last_run()
                seen.append((run["state"], run["phase"], run["progress"]))
            raise ValueError

        self.parse.side_effect = parse

        with self.assertRaises(ValueError):
            self.run_task()

        running = import_status.RUNNING
        self.assertEqual(seen, [(running, "nodes", 1000), (running, "nodes", 1000), (running, "ways", 2000)])

    def test_running_past_the_hard_limit_did_not_finish(self):
        import_status.start()
        self.assertEqual(import_status.last_run()["state"], import_status.RUNNING)

        later = timezone.now() + timedelta(seconds=import_status.TIME_LIMIT + 1)
        with mock.patch.object(import_status.timezone, "now", return_value=later):
            self.assertEqual(import_status.last_run()["state"], import_status.STOPPED)

    def test_status_never_raises(self):
        with mock.patch.object(import_status, "cache") as broken:
            broken.get.side_effect = broken.set.side_effect = RuntimeError

            run = import_status.start()
            import_status.progress(run, "nodes", 1)
            import_status.finish(run, import_status.DONE)
            import_status.note("text")

            self.assertIsNone(import_status.last_run())
            self.assertIsNone(import_status.last_success())


class WeeklyImportTests(SimpleTestCase):
    def run_weekly(self):
        with mock.patch.object(tasks.parse_osm_file_task, "delay") as delay:
            tasks.weekly_osm_import_task()
        return delay

    def test_is_scheduled_on_wednesdays(self):
        entry = settings.CELERY_BEAT_SCHEDULE["osm-weekly-import"]

        self.assertEqual(entry["task"], "osm.tasks.weekly_osm_import_task")
        self.assertIn(entry["task"], current_app.tasks)
        self.assertNotIn("args", entry)
        schedule = entry["schedule"]
        self.assertEqual((schedule.day_of_week, schedule.hour, schedule.minute), ({3}, {2}, {40}))

    @override_settings(OSM_WEEKLY_IMPORT_ENABLED=True)
    def test_enabled_queues_a_full_import_of_a_changed_file(self):
        delay = self.run_weekly()

        delay.assert_called_once_with("planet_pistes-osmium.osm", [True, True, True, True], only_if_changed=True)
        inspect.signature(tasks.parse_osm_file_task.run).bind(*delay.call_args.args, **delay.call_args.kwargs)

    @override_settings(OSM_WEEKLY_IMPORT_ENABLED=False)
    def test_disabled_queues_nothing(self):
        with self.assertLogs("osm.tasks", "INFO"):
            delay = self.run_weekly()

        delay.assert_not_called()


class ParserProgressTests(TestCase):
    def test_progress_reports_each_batch_per_kind(self):
        calls = []

        with mock.patch.object(osm_parser, "OSM_IMPORT_BATCH", 4):
            counts = osm_parser.parse_osm_file(FIXTURE, ALL, progress=lambda *call: calls.append(call))

        self.assertEqual(counts, COUNTS)
        self.assertEqual([count for phase, count in calls if phase == "nodes"], [4, 8, 10])
        self.assertEqual(list(dict(calls)), ["nodes", "ways", "relations", "areas"])
        self.assertEqual(dict(calls), COUNTS)


class FollowupTests(TestCase):
    def setUp(self):
        cache.clear()
        self.order = mock.Mock()
        for name in ("update_piste_geometry_task", "create_aerialway_stations_task"):
            patcher = mock.patch.object(tasks, name, getattr(self.order, name))
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch("activities.redrawn_lifts.move_rides", self.order.move_rides)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch("activities.area_moves.move_days", self.order.move_days)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(tasks, "update_places_task", self.order.places)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(tasks.update_piste_segments_task, "delay", self.order.segments)
        patcher.start()
        self.addCleanup(patcher.stop)
        import_status.finish(import_status.start(), import_status.DONE)

    def test_runs_in_order_and_queues_segments_under_the_lock(self):
        tasks.osm_import_followups_task()

        self.assertEqual(
            self.order.mock_calls,
            [
                mock.call.update_piste_geometry_task(),
                mock.call.create_aerialway_stations_task(),
                mock.call.move_rides(),
                mock.call.move_days(),
                mock.call.segments(None),
                mock.call.places(),
            ],
        )
        self.assertIsNotNone(cache.get(tasks.segment_update_lock_key(None)))

    def test_rides_that_cannot_be_moved_do_not_stop_the_segments(self):
        self.order.move_rides.side_effect = RuntimeError

        with self.assertLogs("osm.tasks", "ERROR"):
            tasks.osm_import_followups_task()

        self.order.segments.assert_called_once_with(None)

    def test_days_that_cannot_be_moved_do_not_stop_the_segments(self):
        self.order.move_days.side_effect = RuntimeError

        with self.assertLogs("osm.tasks", "ERROR"):
            tasks.osm_import_followups_task()

        self.order.segments.assert_called_once_with(None)

    def test_days_are_moved_also_if_the_rides_cannot_be(self):
        self.order.move_rides.side_effect = RuntimeError

        with self.assertLogs("osm.tasks", "ERROR"):
            tasks.osm_import_followups_task()

        self.order.move_days.assert_called_once_with()

    def test_rides_are_moved_also_while_segments_are_running(self):
        cache.add(tasks.segment_update_lock_key(None), 1)

        tasks.osm_import_followups_task()

        self.order.move_rides.assert_called_once_with()

    def test_places_that_fail_are_logged(self):
        self.order.places.side_effect = RuntimeError

        with self.assertLogs("osm.tasks", "ERROR"):
            tasks.osm_import_followups_task()

        self.order.segments.assert_called_once_with(None)

    def test_places_are_updated_also_while_segments_are_running_or_cannot_be_queued(self):
        cache.add(tasks.segment_update_lock_key(None), 1)
        tasks.osm_import_followups_task()
        self.order.places.assert_called_once_with()

        cache.clear()
        self.order.segments.side_effect = OSError
        with self.assertRaises(OSError):
            tasks.osm_import_followups_task()
        self.assertEqual(self.order.places.call_count, 2)

    def test_held_segment_lock_is_noted(self):
        cache.add(tasks.segment_update_lock_key(None), 1)

        tasks.osm_import_followups_task()

        self.order.segments.assert_not_called()
        for run in (import_status.last_run(), import_status.last_success()):
            self.assertEqual(run["note"], "segments already running")

    def test_failed_queueing_releases_the_segment_lock(self):
        self.order.segments.side_effect = OSError

        with self.assertRaises(OSError):
            tasks.osm_import_followups_task()

        self.assertIsNone(cache.get(tasks.segment_update_lock_key(None)))


class ImportLoadsNetworkFilesTests(Files, TestCase):
    """``update_places_task``, the last step of every map import."""

    def setUp(self):
        super().setUp()
        self.area = make_covered_area("A")
        self.user = get_user_model().objects.create_user("skier")
        for target, name in ((places, "update_places"), (tasks, "_queue_warm_up")):
            patcher = mock.patch.object(target, name)
            setattr(self, name.strip("_"), patcher.start())
            self.addCleanup(patcher.stop)

    def run_task(self):
        with mock.patch("cost.tasks.recompute_activity_costs.delay") as queued:
            with self.captureOnCommitCallbacks(execute=True):
                tasks.update_places_task()
        return [call.args for call in queued.call_args_list]

    def test_an_area_that_an_import_brings_with_its_outline_becomes_a_member(self):
        self.write(text(listed(FIRST, self.area)))
        listed_id = self.area.osm_id
        SkiArea.objects.filter(pk=self.area.pk).update(osm_id=999999)  # not on the map yet
        with self.assertLogs("core", "WARNING"):
            self.run_task()
        network = SkiAreaNetwork.objects.get()
        make_pass(self.user, skiarea_network=network)
        self.assertEqual(rows(network), [])

        SkiArea.objects.filter(pk=self.area.pk).update(osm_id=listed_id)

        self.assertEqual(self.run_task(), [(self.user.pk,)])
        self.assertEqual(rows(network), [("A", FIRST, None, 365)])

    def test_without_a_change_nothing_is_written_and_each_holder_is_queued_once(self):
        self.write(text(listed(FIRST, self.area)))
        self.write(text(listed(FIRST, self.area), name="Other"), "other")
        self.run_task()
        for network in SkiAreaNetwork.objects.all():
            make_pass(self.user, skiarea_network=network)

        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.run_task(), [(self.user.pk,)])

        written = [q["sql"] for q in queries if q["sql"].split()[0] in ("INSERT", "UPDATE", "DELETE")]
        self.assertEqual([sql for sql in written if "django_cache_table" not in sql], [])

    def test_a_wrong_file_is_logged_and_the_rest_of_the_task_runs(self):
        self.write("name = ")

        with self.assertLogs("core", "ERROR"):
            self.run_task()

        self.update_places.assert_called_once_with()
        self.queue_warm_up.assert_called_once_with()

    def test_the_files_are_loaded_before_the_places_and_the_warm_up(self):
        order = mock.Mock()
        self.update_places.side_effect = order.places
        self.queue_warm_up.side_effect = order.warm_up

        with mock.patch.object(network_files, "load", order.load):
            tasks.update_places_task()

        self.assertEqual(order.mock_calls, [mock.call.load(recalculate=True), mock.call.places(), mock.call.warm_up()])

    def test_a_database_without_a_map_gets_no_networks(self):
        self.write(text(listed(FIRST, self.area)))
        SkiArea.objects.all().delete()

        self.run_task()

        self.assertFalse(SkiAreaNetwork.objects.exists())


class StaffPageTests(TestCase):
    def setUp(self):
        cache.clear()
        user = get_user_model().objects.create_user("staff", "staff@example.com", "x", is_staff=True)
        self.client.force_login(user)

    def page(self):
        response = self.client.get(reverse("sync_osm"))
        self.assertEqual(response.status_code, 200)
        return response

    def test_without_status_falls_back_to_ways_verified(self):
        verified = timezone.now().replace(year=2025, month=3, day=4)
        Way.objects.create(osm_id=1, tags={}, verified_on=verified)

        response = self.page()

        self.assertEqual(response.context["ways_verified_on"], verified)
        self.assertContains(response, "Ways last verified")

    def test_shows_the_failed_run_and_the_last_success(self):
        import_status.finish(import_status.start(), import_status.DONE, counts=COUNTS)
        import_status.finish(import_status.start(), import_status.FAILED, reason="OSMDownloadError")

        response = self.page()

        self.assertContains(response, "failed")
        self.assertContains(response, "OSMDownloadError")
        self.assertContains(response, "Last successful run")
        self.assertContains(response, "nodes: 10")
        self.assertNotContains(response, "Ways last verified")

    def test_shows_the_weekly_schedule_and_whether_it_is_on(self):
        for enabled, state in ((True, "on"), (False, "off")):
            with self.subTest(enabled=enabled), override_settings(OSM_WEEKLY_IMPORT_ENABLED=enabled):
                self.assertContains(self.page(), f"Wednesdays 02:40 UTC, {state}")

    def test_shows_progress_of_a_running_import(self):
        run = import_status.start()
        import_status.progress(run, "ways", 4000)

        self.assertContains(self.page(), "ways, 4000 so far")

    def test_shows_a_run_that_did_not_finish(self):
        import_status.start()
        later = timezone.now() + timedelta(seconds=import_status.TIME_LIMIT + 1)

        with mock.patch.object(import_status.timezone, "now", return_value=later):
            self.assertContains(self.page(), "did not finish (stopped or killed)")

    def post_sync(self):
        data = {"sync_nodes": "on", "sync_ways": "on"}
        with mock.patch.object(tasks.parse_osm_file_task, "delay") as delay:
            response = self.client.post(reverse("sync-osm-file"), data, follow=True)
        return delay, [str(message) for message in response.context["messages"]]

    def test_sync_is_queued(self):
        delay, _ = self.post_sync()

        delay.assert_called_once()

    def test_sync_is_not_queued_while_an_import_runs(self):
        cache.add(tasks.OSM_IMPORT_LOCK_KEY, 1)

        delay, messages = self.post_sync()

        delay.assert_not_called()
        self.assertEqual(messages, ["An OSM import is already running."])


class PisteGeometryUpdateTests(TestCase):
    """The staff page's geometry update, for one ski area or all of them."""

    def setUp(self):
        cache.clear()
        self.area, self.piste = self.make_area(1)
        self.other_area, self.other_piste = self.make_area(2)
        self.client.force_login(get_user_model().objects.create_superuser("admin", "admin@example.test", "pw"))

    def make_area(self, number):
        """A ski area holding the way of one piste without geometry."""
        way = Way.objects.create(osm_id=number)
        for sequence in range(2):
            node = Node.objects.create(osm_id=number * 10 + sequence, geom=f"SRID=4326;POINT(7.{number} 46.{sequence})")
            WayNode.objects.create(way=way, node=node, sequence=sequence)
        boundary = Way.objects.create(osm_id=number + 100)
        area = SkiArea.objects.create(osm_id=number, name=f"Area {number}", way=boundary)
        area.ways.add(way)
        return area, Piste.objects.create(way=way)

    def update(self, data):
        """Post the form, then run the queued task here."""
        with mock.patch.object(tasks.update_piste_geometry_task, "delay") as delay:
            response = self.client.post(reverse("update_piste_geometry"), data, follow=True)
        summary = tasks.update_piste_geometry_task(*delay.call_args.args)
        self.piste.refresh_from_db()
        self.other_piste.refresh_from_db()
        return [str(message) for message in response.context["messages"]], summary

    def test_one_area(self):
        messages, summary = self.update({"ski_area": self.area.pk})

        self.assertEqual(len(messages), 1)
        self.assertIn("for 1 pistes in Area 1.", messages[0])
        self.assertEqual(summary["updated"], 1)
        self.assertIsNotNone(self.piste.geom)
        self.assertIsNone(self.other_piste.geom)

    def test_all_areas(self):
        messages, summary = self.update({})

        self.assertEqual(len(messages), 1)
        self.assertIn("for 2 pistes across all ski areas.", messages[0])
        self.assertEqual(summary["updated"], 2)
        self.assertIsNotNone(self.piste.geom)
        self.assertIsNotNone(self.other_piste.geom)
