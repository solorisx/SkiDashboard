"""The kept lines of the areas and the warm-up after an import (``area_map.members``, ``tasks.warm_up_maps_task``)."""

from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from celery.signals import worker_ready
from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon, Polygon
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from activities import area_badges
from activities.tests.regression.resort import build_resort, lonlat
from api.tests.support import make_activity
from osm import area_map, piste_groups, tasks, topology
from osm.models import Aerialway, Piste, SkiArea
from osm.osm_parser import confirm_lifts_and_pistes
from osm.tests_area_map import make_lift, make_piste
from osm.tests_history import import_file, ways

NO_PISTE_GROUP_QUERY = "WITH RECURSIVE link"


def member_queries(queries):
    return [q["sql"] for q in queries if "FROM osm_skiarea area" in q["sql"]]


@contextmanager
def map_changes_during(fragment):
    """A new map version right after the first query that holds ``fragment``: between a read and what is kept of it."""
    changed = []

    def run(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if fragment in sql and not changed:
            changed.append(sql)
            topology.bump_map()
        return result

    with connection.execute_wrapper(run):
        yield changed


def drop_cutoff():
    """As when the 15 minutes of ``history.cutoff()`` are over."""
    cache.delete(f"osm_history_cutoff:{topology.version()}")


class Base(TestCase):
    def setUp(self):
        piste_groups._held = None
        cache.clear()
        build_resort()
        self.area = SkiArea.objects.get(name="Fictive Peak")
        self.other = SkiArea.objects.exclude(pk=self.area.pk).filter(geom__isnull=False).first()

    def read(self, ids=None, **kwargs):
        with CaptureQueriesContext(connection) as queries:
            found = area_map.members(ids or [self.area.pk], **kwargs)
        return found, len(member_queries(queries))


class KeptMembers(Base):
    def test_the_second_read_takes_no_member_query(self):
        first, read = self.read(cutoff=None)
        self.assertEqual(read, 2)
        self.assertEqual(self.read(cutoff=None), (first, 0))
        self.assertTrue(first.lifts[self.area.pk] and first.pistes[self.area.pk])

    def test_one_entry_answers_every_cutoff(self):
        gone = make_lift("Gone", [(10, 10), (20, 20)], verified_on=timezone.now() - timedelta(days=900))
        seen = make_piste("Old", [(10, 10), (200, 200)], verified_on=timezone.now() - timedelta(days=900))
        everything, _ = self.read(cutoff=None)
        living, read = self.read(cutoff=timezone.now() - timedelta(days=1))
        self.assertEqual(read, 0)
        self.assertIn(gone.pk, everything.lifts[self.area.pk])
        self.assertIn(seen.pk, everything.pistes[self.area.pk])
        self.assertNotIn(gone.pk, living.lifts[self.area.pk])
        self.assertNotIn(seen.pk, living.pistes[self.area.pk])

    def test_a_new_map_version_or_format_reads_again(self):
        self.read()
        lift = make_lift("New", [(10, 10), (20, 20)])
        topology.bump_map()
        found, read = self.read()
        self.assertEqual(read, 2)
        self.assertIn(lift.pk, found.lifts[self.area.pk])
        with patch.object(area_map, "MEMBERS_FORMAT", area_map.MEMBERS_FORMAT + 1):
            self.assertEqual(self.read()[1], 2)

    def test_only_the_areas_without_an_entry_are_read(self):
        self.read()
        with CaptureQueriesContext(connection) as queries:
            area_map.members([self.area.pk, self.other.pk])
        read = member_queries(queries)
        self.assertEqual(len(read), 2)
        for sql in read:
            self.assertIn(str(self.other.pk), sql)
            self.assertNotIn(str(self.area.pk), sql.split("ANY(")[1].split(")")[0])

    def test_one_entry_per_area_that_does_not_expire(self):
        for _ in range(3):
            topology.bump_map()
            self.read()
        with connection.cursor() as cursor:
            cursor.execute("SELECT expires FROM django_cache_table WHERE cache_key LIKE %s", ["%area-members:%"])
            expires = [row[0] for row in cursor.fetchall()]
        self.assertEqual(len(expires), 1)
        self.assertEqual(expires[0].year, 9999)

    def test_a_full_cache_keeps_what_belongs_to_the_map_version(self):
        self.read()
        area_map.without_lines()
        for number in range(1100):
            cache.set(f"other:{number}", 1)
        self.assertEqual(self.read()[1], 0)
        self.assertIsNotNone(cache.get(area_map.WITHOUT_LINES_KEY))

    def test_lines_read_while_the_map_changes_are_read_again(self):
        with map_changes_during("FROM osm_skiarea area") as changed:
            self.read()
        self.assertTrue(changed)
        self.assertEqual(self.read()[1], 2)

    def test_the_set_of_empty_areas_read_while_the_map_changes_is_read_again(self):
        with map_changes_during("unnest") as changed:
            area_map.without_lines()
        self.assertTrue(changed)
        with CaptureQueriesContext(connection) as queries:
            area_map.without_lines()
        self.assertTrue([q for q in queries if "unnest" in q["sql"]])


class KeptBadgeLines(Base):
    def rows(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT expires FROM django_cache_table WHERE cache_key LIKE %s", ["%area-badges%"])
            return [row[0].year for row in cursor.fetchall()]

    def test_one_entry_per_area_that_is_read_again_after_a_new_version(self):
        area_badges._areas([self.area.pk])
        with patch.object(area_badges, "_build") as build:
            area_badges._areas([self.area.pk])
        build.assert_not_called()
        lift = make_lift("New", [(10, 10), (20, 20)])
        for _ in range(3):
            topology.bump_map()
            self.assertIn(lift.pk, area_badges._areas([self.area.pk])[self.area.pk]["lifts"])
        self.assertEqual(self.rows(), [9999])
        with patch.object(area_badges, "FORMAT", area_badges.FORMAT + 1):
            with patch.object(area_badges, "_build", wraps=area_badges._build) as build:
                area_badges._areas([self.area.pk])
        build.assert_called_once()

    def test_lines_built_while_the_map_changes_are_built_again(self):
        real = area_badges._build

        def change(ids):
            built = real(ids)
            topology.bump_map()
            return built

        with patch.object(area_badges, "_build", change):
            area_badges._areas([self.area.pk])
        with patch.object(area_badges, "_build", wraps=real) as build:
            area_badges._areas([self.area.pk])
        build.assert_called_once()


class NewDates(TestCase):
    """The dates of an import say which lines are gone: what is kept must change with them (``osm.history``)."""

    def setUp(self):
        cache.clear()
        import_file(ways())
        week_ago = timezone.now() - timedelta(days=7)
        Aerialway.objects.update(created_on=week_ago, verified_on=week_ago)
        Piste.objects.update(created_on=week_ago, verified_on=week_ago)
        topology.bump()
        square = MultiPolygon(Polygon.from_bbox((6.9, 45.9, 7.1, 46.1)), srid=4326)
        self.area = SkiArea.objects.create(osm_id=424242, name="Invented", geom=square)
        self.before = area_map.members([self.area.pk])
        self.assertEqual((len(self.before.lifts[self.area.pk]), len(self.before.pistes[self.area.pk])), (10, 10))

    def test_between_the_confirmation_and_the_end_of_the_import(self):
        handler = SimpleNamespace(
            lift_ids=set(Aerialway.objects.values_list("way__osm_id", flat=True)),
            piste_ids=set(Piste.objects.values_list("way__osm_id", flat=True)),
        )
        key = f"osm_history_cutoff:{topology.version()}"
        self.assertTrue(confirm_lifts_and_pistes(handler))
        cache.delete(key)
        self.assertEqual(area_map.members([self.area.pk]), self.before)

    def test_throughout_a_real_import(self):
        seen = []

        def progress(kind, count):
            drop_cutoff()
            seen.append((kind, area_map.members([self.area.pk])))

        import_file(ways(), progress=progress)
        self.assertIn("ways", [kind for kind, _ in seen])
        self.assertEqual([found for _, found in seen if found != self.before], [])


class VersionAfterATask(TestCase):
    def setUp(self):
        cache.clear()

    def versions(self):
        return topology.version(), topology.map_version()

    def test_a_task_with_nothing_to_do_keeps_the_versions(self):
        before = self.versions()
        tasks.update_piste_geometry_task()
        tasks.create_aerialway_stations_task()
        self.assertEqual(self.versions(), before)

    def test_a_change_renews_them(self):
        lift = make_lift("Bare", [(10, 10), (20, 20)])
        lift.station_nodes.clear()
        before = self.versions()
        tasks.create_aerialway_stations_task()
        self.assertNotEqual(topology.version(), before[0])
        piste = make_piste("Run", [(10, 10), (200, 200)])
        Piste.objects.filter(pk=piste.pk).update(geom=None)
        before = self.versions()
        tasks.update_piste_geometry_task()
        self.assertNotEqual(topology.map_version(), before[1])

    def test_an_error_renews_them(self):
        lift = make_lift("Bare", [(10, 10), (20, 20)])
        lift.station_nodes.clear()
        piste = make_piste("Run", [(10, 10), (200, 200)])
        Piste.objects.filter(pk=piste.pk).update(geom=None)
        with patch.object(tasks, "create_stations_from_way_endpoints", side_effect=ValueError):
            with self.assertLogs("osm.tasks", "ERROR"):
                before = self.versions()
                tasks.create_aerialway_stations_task()
        self.assertNotEqual(topology.version(), before[0])
        with patch.object(Piste, "update_geometry", side_effect=ValueError):
            with self.assertLogs("osm.tasks", "ERROR"):
                before = self.versions()
                tasks.update_piste_geometry_task()
        self.assertNotEqual(topology.map_version(), before[1])


class WarmUp(Base):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user("skier")
        self.queued = patch.object(tasks.warm_up_maps_task, "apply_async").start()
        self.addCleanup(patch.stopall)
        patch.object(tasks.piste_groups, "_queue").start()

    def visit(self, area, **fields):
        return make_activity(self.user, ski_area=area, **fields)

    def cross(self):
        """A day that runs through the area but is assigned to none."""
        track = LineString(lonlat(0, 0), lonlat(300, 300), srid=4326)
        return make_activity(self.user, geom=track)

    def warmed(self):
        return [
            pk
            for pk in SkiArea.objects.values_list("pk", flat=True)
            if cache.get(area_map.MEMBERS_KEY.format(pk)) is not None
        ]

    def test_it_keeps_the_grouping_and_the_lines_of_the_visited_areas(self):
        self.visit(self.area)
        tasks.warm_up_maps_task()
        self.assertEqual(self.warmed(), [self.area.pk])
        self.assertIsNotNone(piste_groups.kept())
        with CaptureQueriesContext(connection) as queries:
            found = area_map.whole_pistes([self.area.pk])
        self.assertTrue(found[self.area.pk])
        self.assertEqual(member_queries(queries), [])
        self.assertFalse([q for q in queries if NO_PISTE_GROUP_QUERY in q["sql"]])
        self.queued.assert_not_called()

    def test_it_keeps_which_areas_have_nothing_to_ride(self):
        tasks.warm_up_maps_task()
        with CaptureQueriesContext(connection) as queries:
            area_map.without_lines()
        self.assertEqual(member_queries(queries) + [q for q in queries if "unnest" in q["sql"]], [])

    def test_an_area_that_was_only_crossed_counts_as_visited(self):
        self.cross()
        tasks.warm_up_maps_task()
        self.assertIn(self.area.pk, self.warmed())

    def test_no_visit_no_lines(self):
        tasks.warm_up_maps_task()
        self.assertEqual(self.warmed(), [])

    def test_the_latest_visits_come_first_up_to_the_cap(self):
        now = timezone.now()
        self.visit(self.area, start_time=now - timedelta(days=9))
        self.visit(self.other, start_time=now)
        with patch.object(tasks, "WARM_UP_AREAS", 1):
            tasks.warm_up_maps_task()
        self.assertEqual(self.warmed(), [self.other.pk])

    def test_the_areas_are_read_in_batches(self):
        self.visit(self.area)
        self.visit(self.other)
        with patch.object(tasks, "WARM_UP_BATCH", 1), patch.object(area_map, "members") as members:
            tasks.warm_up_maps_task()
        self.assertEqual([len(call.args[0]) for call in members.call_args_list], [1, 1])

    def test_the_grouping_comes_first_under_its_lock(self):
        self.visit(self.area)
        order = []

        def build():
            order.append(("grouping", cache.get(piste_groups.LOCK_KEY)))

        with patch.object(piste_groups, "build", build):
            with patch.object(area_map, "members", side_effect=lambda ids: order.append("lines")):
                tasks.warm_up_maps_task()
        self.assertEqual(order, [("grouping", 1), "lines"])
        self.assertIsNone(cache.get(piste_groups.LOCK_KEY))

    def test_a_second_run_for_the_same_map_builds_nothing(self):
        self.visit(self.area)
        tasks.warm_up_maps_task()
        with patch.object(piste_groups, "build") as build, CaptureQueriesContext(connection) as queries:
            tasks.warm_up_maps_task()
        build.assert_not_called()
        self.assertEqual(member_queries(queries), [])

    def test_a_run_beside_another_does_nothing(self):
        self.visit(self.area)
        cache.add(tasks.WARM_UP_LOCK_KEY, 1)
        with patch.object(piste_groups, "build") as build:
            tasks.warm_up_maps_task()
        build.assert_not_called()
        self.assertEqual(self.warmed(), [])

    def test_a_map_that_changes_during_a_run_is_warmed_again(self):
        self.visit(self.area)
        build = piste_groups.build
        runs = []

        def change_once():
            build()
            if not runs:
                topology.bump_map()
            runs.append(1)

        with patch.object(piste_groups, "build", change_once):
            tasks.warm_up_maps_task()
        self.assertEqual(len(runs), 2)
        self.assertEqual(cache.get(area_map.MEMBERS_KEY.format(self.area.pk))["version"], topology.map_version())
        self.assertIsNotNone(piste_groups.kept())

    def test_a_queued_build_of_the_grouping_is_left_alone_and_looked_at_again(self):
        self.visit(self.area)
        cache.add(piste_groups.LOCK_KEY, 1)
        with patch.object(piste_groups, "build") as build:
            tasks.warm_up_maps_task()
        build.assert_not_called()
        self.assertEqual(self.warmed(), [self.area.pk])
        self.assertIsNotNone(cache.get(piste_groups.LOCK_KEY))
        self.queued.assert_called_once_with(kwargs={"retries": 1}, countdown=tasks.WARM_UP_RETRY_SECONDS)
        self.queued.reset_mock()
        tasks.warm_up_maps_task(retries=tasks.WARM_UP_RETRIES)
        self.queued.assert_not_called()

    def test_a_broken_off_run_frees_its_lock(self):
        self.visit(self.area)
        with patch.object(piste_groups, "build", side_effect=ValueError), self.assertRaises(ValueError):
            tasks.warm_up_maps_task()
        self.assertIsNone(cache.get(tasks.WARM_UP_LOCK_KEY))
        # As after a build that fails in its own task: a pause before the next try
        self.assertIsNotNone(cache.get(piste_groups.LOCK_KEY))


class Queued(TestCase):
    def setUp(self):
        cache.clear()
        self.queued = patch.object(tasks.warm_up_maps_task, "apply_async").start()
        self.addCleanup(patch.stopall)

    def test_after_the_segment_update_and_ahead_of_the_recompute(self):
        order = []
        self.queued.side_effect = lambda **kwargs: order.append("warm-up")
        with patch("osm.osm_segments.update_piste_segments", side_effect=lambda *a, **k: order.append("update") or {1}):
            with patch("activities.tasks.recompute_activity_segments_task.delay") as recompute:
                recompute.side_effect = lambda ids: order.append("recompute")
                tasks.update_piste_segments_task()
        self.assertEqual(order, ["update", "warm-up", "recompute"])

    def test_the_segment_update_leaves_the_maps_to_the_warm_up(self):
        with patch("osm.osm_segments.update_piste_segments", return_value=set()):
            with patch.object(area_map, "without_lines", side_effect=ValueError) as without:
                tasks.update_piste_segments_task()
        without.assert_not_called()
        self.queued.assert_called_once_with()

    def test_also_after_a_segment_update_that_failed(self):
        with patch("osm.osm_segments.update_piste_segments", side_effect=ValueError), self.assertRaises(ValueError):
            tasks.update_piste_segments_task()
        self.queued.assert_called_once_with()

    def test_after_an_import_of_relations_alone(self):
        with patch.object(tasks, "_import_osm_file", return_value=True):
            with patch.object(tasks.update_places_task, "delay"):
                tasks.parse_osm_file_task("file", [False, False, True, False])
        self.queued.assert_called_once_with()

    def test_when_a_worker_starts(self):
        with patch.object(tasks.update_places_task, "apply_async"):
            worker_ready.send(sender=None)
        self.queued.assert_called_once_with(countdown=tasks.WARM_UP_START_DELAY)

    def test_a_broker_that_is_down_harms_nothing(self):
        self.queued.side_effect = ConnectionError("redis://secret")
        with self.assertLogs("osm.tasks", "WARNING") as logs:
            tasks._queue_warm_up()
        self.assertNotIn("secret", "".join(logs.output))
