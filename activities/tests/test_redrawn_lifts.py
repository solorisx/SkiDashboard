"""After a map import the rides on a redrawn lift move to the new one, so it never counts as new again. Invented rows."""

import os
import tempfile
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon, Polygon
from django.core.cache import cache
from django.db import connection
from django.db.models import F
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext

from activities import days, redrawn_lifts, ride_edits, summary_mail
from activities.badges import assign_badges, refresh_badges
from activities.models import Activity, ActivityBadge, LiftRide, RideCorrection
from activities.utils.completeness import calculate_activity_completeness, calculate_ski_area_completeness
from api.base import Scope
from api.tests.support import make_activity, make_lap
from osm import history, osm_parser, topology
from osm.models import Aerialway, SkiArea, Way
from osm.tests_area_map import make_lift
from osm.tests_history import ALL, age

from .regression.resort import lonlat
from .test_map_history import IMPORT, SEEN, HistoryTestCase

FIRST = datetime(2026, 1, 15, 9, tzinfo=timezone.utc)
SECOND = FIRST + timedelta(days=5)


class RedrawnMixin:
    def setUp(self):
        super().setUp()
        self.area = SkiArea.objects.create(osm_id=1, name="Fictive Peak")
        for target in ("activities.tasks.refresh_badges_task.delay",):
            patcher = patch(target)
            self.refresh = patcher.start()
            self.addCleanup(patcher.stop)

    def redrawn(self, kind="chair_lift", top=(10, 1000), name="New"):
        """A gone lift, beside which a newer one was drawn."""
        old = self.gone(self.lift("Old", bottom=(0, 0), top=(0, 1000)))
        new = self.stored(self.lift(name, kind=kind, bottom=(10, 0), top=top), SEEN + timedelta(days=200))
        for lift in (old, new):
            lift.way.ski_areas.add(self.area)
        self.import_done()
        return old, new

    def ridden(self, lift, start=FIRST, **fields):
        fields.setdefault("ski_area", self.area)
        activity = make_activity(self.user, start_time=start, num_lift_rides=1, **fields)
        LiftRide.objects.create(lap=make_lap(activity), aerialway=lift, uphill=True, timestamp=start)
        return activity

    def lift_of(self, activity):
        return LiftRide.objects.get(lap__activity=activity).aerialway

    def cover(self, box=None):
        """Give the area a boundary around the lifts, which its badges need, and judge them as the worker does."""
        box = box or (*lonlat(-500, -500), *lonlat(5000, 5000))
        SkiArea.objects.filter(pk=self.area.pk).update(geom=MultiPolygon(Polygon.from_bbox(box), srid=4326))
        topology.bump()
        self.refresh.side_effect = refresh_badges

    def keys(self):
        return sorted(ActivityBadge.objects.values_list("badge__natural_key", flat=True))


class RedrawnLiftTests(RedrawnMixin, HistoryTestCase):
    def move(self):
        with self.captureOnCommitCallbacks(execute=True):
            redrawn_lifts.move_rides()

    def is_new(self, activity):
        bounds = days.season_of(activity)[1]
        laps = days.day_rides(Scope(self.user), self.user, [activity.pk], bounds)[activity.pk]
        (ride,) = [ride for lap in laps.values() for ride in lap["lifts"]]
        return ride["is_new_ever"], ride["is_new_season"]

    def test_it_is_not_new_again(self):
        old, new = self.redrawn()
        self.ridden(old)
        second = self.ridden(new, SECOND)
        self.assertEqual(self.is_new(second), (True, True))
        self.assertEqual(calculate_activity_completeness(second)["new_lifts_discovered"], 1)
        self.assertIn("new lift", summary_mail.build(second, "a@example.com").subject)

        self.move()

        self.assertEqual(self.is_new(second), (False, False))
        self.assertEqual(calculate_activity_completeness(second)["new_lifts_discovered"], 0)
        mail = summary_mail.build(second, "a@example.com")
        self.assertNotIn("new lift", mail.subject)
        self.assertNotIn("New", mail.body.split("Fictive Peak")[0])

    def test_the_area_counts_it_once_as_ridden(self):
        old, new = self.redrawn()
        self.ridden(old)
        self.assertEqual(calculate_ski_area_completeness(self.user, self.area)["total_ridden"], 0)

        self.move()

        found = calculate_ski_area_completeness(self.user, self.area)
        self.assertEqual((found["total_available"], found["total_ridden"]), (1, 1))

    def test_what_is_no_redrawing_stays(self):
        cases = {"another type": {"kind": "gondola"}, "an end 150 m away": {"top": (150, 1000)}, "two": {}}
        for name, case in cases.items():
            with self.subTest(name):
                old, new = self.redrawn(**case)
                if name == "two":
                    other = self.stored(self.lift("Other", bottom=(20, 0), top=(20, 1000)), SEEN + timedelta(days=200))
                    Aerialway.objects.filter(pk=other.pk).update(verified_on=IMPORT)
                activity = self.ridden(old)

                self.move()

                self.assertEqual(self.lift_of(activity), old)
                LiftRide.objects.all().delete()
                Activity.objects.all().delete()
                Aerialway.objects.filter(name__in=("Old", "New", "Other")).delete()

    def test_only_the_lift_of_a_ride_changes_also_on_a_corrected_day(self):
        old, new = self.redrawn()
        made = [
            self.ridden(old, version=3, processed_on=SECOND),
            self.ridden(old, SECOND, version=3, processed_on=SECOND, manually_modified=True),
        ]
        RideCorrection.objects.create(activity=made[1], kind="lift_add", ride_id=1, activity_version=3)
        rides = list(LiftRide.objects.order_by("pk").values("pk", "lap_id", "timestamp", "uphill"))
        rows = list(Activity.objects.order_by("pk").values("version", "processed_on", "manually_modified"))

        self.move()

        self.assertEqual([self.lift_of(activity) for activity in made], [new, new])
        self.assertEqual(list(LiftRide.objects.order_by("pk").values("pk", "lap_id", "timestamp", "uphill")), rides)
        self.assertEqual(
            list(Activity.objects.order_by("pk").values("version", "processed_on", "manually_modified")), rows
        )
        self.assertEqual(RideCorrection.objects.count(), 1)

    def test_badges_of_a_moved_day_are_brought_up_to_date(self):
        old, new = self.redrawn()
        self.cover()
        activity = self.ridden(old)
        assign_badges(activity)
        refresh_badges(self.user.pk, [[FIRST.isoformat(), "UTC", [self.area.pk]]])
        self.assertNotIn("AREA:1:LIFTS:100", self.keys())

        self.move()

        self.assertEqual(self.keys(), ["AREA:1:LIFTS:100", "FIRST_SKI_AREA"])

    def test_the_badges_of_a_crossed_area_are_brought_up_to_date_too(self):
        old, new = self.redrawn()
        self.cover()
        # Assigned to the area next door, with a line through both
        line = LineString(lonlat(0, 500), lonlat(20, 500), srid=4326)
        self.ridden(old, geom=line, ski_area=SkiArea.objects.create(osm_id=2, name="Next Peak"))

        self.move()

        self.assertIn("AREA:1:LIFTS:100", self.keys())

    def test_a_moved_day_has_the_other_days_badges_refreshed(self):
        old, new = self.redrawn()
        self.ridden(old)

        self.move()

        (user_id, changes), _ = self.refresh.call_args
        self.assertEqual((self.refresh.call_count, user_id), (1, self.user.pk))
        # The area of the day, and the same as an area to judge, where nothing may be taken away
        self.assertEqual(changes, [[FIRST.isoformat(), None, [self.area.pk, -2 * self.area.pk]]])

    def test_the_log_names_the_old_and_new_lifts(self):
        old, new = self.redrawn()
        self.ridden(old)

        with self.assertLogs(redrawn_lifts.logger, "INFO") as log:
            self.move()

        self.assertTrue(log.output[-1].endswith(f"; {old.pk}->{new.pk}"), log.output[-1])

    def test_the_log_line_names_only_so_many_pairs(self):
        old, new = self.redrawn()
        self.ridden(old)

        with patch.object(redrawn_lifts, "LOGGED_PAIRS", 0), self.assertLogs(redrawn_lifts.logger, "INFO") as log:
            self.move()

        self.assertTrue(log.output[-1].endswith(" and 1 more"), log.output[-1])
        self.assertNotIn(f"{old.pk}->{new.pk}", log.output[-1])

    def test_a_second_run_writes_nothing(self):
        old, new = self.redrawn()
        self.ridden(old)
        self.move()

        with CaptureQueriesContext(connection) as queries:
            self.move()

        written = [q["sql"] for q in queries if q["sql"].startswith(("INSERT", "UPDATE", "DELETE"))]
        self.assertEqual([sql for sql in written if "django_cache_table" not in sql], [])

    def test_without_rides_on_gone_lifts_it_is_one_query(self):
        old, new = self.redrawn()
        self.ridden(new)
        history.cutoff()
        with CaptureQueriesContext(connection) as cutoff:
            history.cutoff()

        with self.assertNumQueries(len(cutoff) + 1):
            self.move()

    def test_what_a_person_changes_before_the_day_is_locked_stays(self):
        old, new = self.redrawn()
        activity = self.ridden(old)
        other = self.lift("Other", bottom=(500, 0), top=(500, 1000))
        lock = ride_edits._lock_activity

        def edited_first(*args):
            LiftRide.objects.update(aerialway=other)
            return lock(*args)

        with patch.object(redrawn_lifts, "_lock_activity", edited_first):
            self.move()

        self.assertEqual(self.lift_of(activity), other)

    def test_an_error_on_one_day_leaves_the_others(self):
        old, new = self.redrawn()
        first, second = self.ridden(old), self.ridden(old, SECOND)

        def failing(activity):
            if activity.pk == first.pk:
                raise ValueError("private detail")

        with (
            patch.object(redrawn_lifts, "assign_badges", failing),
            self.assertLogs(redrawn_lifts.logger, "INFO") as log,
        ):
            self.move()

        # Nothing of the failed day is kept
        self.assertEqual((self.lift_of(first), self.lift_of(second)), (old, new))
        self.assertIn(f"activity {first.pk} not moved: ValueError", log.output[0])
        self.assertNotIn("private detail", "".join(log.output))
        self.assertIn("1 lifts, 1 rides on 1 days moved, 1 days skipped", log.output[-1])

    def test_the_days_beyond_the_time_budget_wait(self):
        old, new = self.redrawn()
        activity = self.ridden(old)

        with patch.object(redrawn_lifts, "BUDGET_SECONDS", 0):
            self.move()

        self.assertEqual(self.lift_of(activity), old)


# Way ids of lifts drawn side by side, a few metres apart, and how far east each runs
A, B, C, TWIN, TBAR = 100, 101, 102, 103, 104
EAST = {A: 0, B: 0.0001, C: 0.0002, TWIN: 0.0001, TBAR: 0.0002}
# Lifts far away that every file holds, so that it is never much smaller than the one before
FAR = range(200, 220)
WEEK = timedelta(days=7)


def import_lifts(present):
    """One real import of an invented file that holds the lifts ``present``, by way id, and the far ones."""
    nodes, ways = [], []
    for way in (*present, *FAR):
        lon = 7 + EAST[way] if way in EAST else 8 + way / 1000
        nodes += [
            f'<node id="{way * 10 + end}" version="1" lat="{46.5 + end / 100}" lon="{lon:.4f}"/>' for end in (0, 1)
        ]
        ways.append(
            f'<way id="{way}" version="1"><nd ref="{way * 10}"/><nd ref="{way * 10 + 1}"/>'
            f'<tag k="aerialway" v="{"t-bar" if way == TBAR else "chair_lift"}"/></way>'
        )
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "invented.osm")
        with open(path, "w") as file:
            file.write(f'<?xml version="1.0" encoding="UTF-8"?><osm version="0.6">{"".join(nodes + ways)}</osm>')
        osm_parser.parse_osm_file(path, ALL)


class ComingBackTests(RedrawnMixin, TestCase):
    """A lift that was redrawn comes back, by imports a week apart with their follow-up."""

    move = RedrawnLiftTests.move
    is_new = RedrawnLiftTests.is_new

    def setUp(self):
        cache.clear()
        super().setUp()
        self.user = User.objects.create_user("skier", "skier@example.com")

    def lift(self, way):
        return Aerialway.objects.get(way__osm_id=way)

    def created(self):
        return dict(Aerialway.objects.values_list("way__osm_id", "created_on"))

    def ride_lifts(self):
        return list(LiftRide.objects.order_by("pk").values_list("aerialway__way__osm_id", flat=True))

    def one_import(self, present):
        age(WEEK)
        Way.objects.update(created_on=F("created_on") - WEEK)
        topology.bump()
        created = self.created()
        import_lifts(present)
        for lift in Aerialway.objects.filter(way__osm_id__in=EAST):
            lift.way.ski_areas.add(self.area)
        self.move()
        return created

    def week(self, *present):
        """An import and its follow-up, then the same file again, which moves and dates nothing."""
        self.one_import(present)
        rides = self.ride_lifts()
        before = self.one_import(present)
        self.assertEqual(self.ride_lifts(), rides)
        self.assertEqual(self.created(), before)

    def on(self, *ways):
        self.assertEqual(self.ride_lifts(), list(ways))

    def start(self):
        self.week(A)
        return self.ridden(self.lift(A))

    def test_a_b_a(self):
        self.start()
        self.week(B)
        self.on(B)

        self.week(A)

        self.on(A)
        found = calculate_ski_area_completeness(self.user, self.area)
        self.assertEqual((found["total_available"], found["total_ridden"]), (1, 1))
        self.assertEqual(self.is_new(self.ridden(self.lift(A), SECOND)), (False, False))

    def test_a_b_a_b_a(self):
        self.start()
        for way in (B, A, B, A):
            with self.subTest(way=way):
                self.week(way)
                self.on(way)

    def test_both_on_the_map_then_the_first_one_again(self):
        for times in (1, 3):
            with self.subTest(times=times):
                self.start()
                self.week(B)
                for _ in range(times):
                    self.week(A, B)
                    self.on(B)

                self.week(A)

                self.on(A)
                self.clear()

    def test_both_on_the_map_then_the_second_one_stays(self):
        self.start()
        self.week(B)
        self.week(A, B)

        self.week(B)

        self.on(B)

    def test_both_after_both_were_away(self):
        self.start()
        self.week(B)
        self.week()

        self.week(A, B)
        self.on(B)
        self.week(A)
        self.on(A)

    def test_none_on_the_map_in_between(self):
        self.start()
        self.week(B)
        self.week()
        self.on(B)

        self.week(A)

        self.on(A)

    def test_a_day_that_was_busy_on_b_gets_back_too(self):
        busy = self.start()
        self.ridden(self.lift(A), SECOND)
        self.week(B)
        lock = ride_edits._lock_activity

        def skip(activity_id, owner):
            return None if activity_id == busy.pk else lock(activity_id, owner)

        with patch.object(redrawn_lifts, "_lock_activity", skip):
            self.week(C)
        self.on(B, C)

        self.week(A)

        self.on(A, A)

    def test_twins_stored_by_one_import(self):
        self.week(A, TWIN)
        self.ridden(self.lift(A))
        self.ridden(self.lift(TWIN), SECOND)

        for present in ((A,), (A, TWIN), (TWIN,)):
            with self.subTest(present=present):
                self.week(*present)
                self.on(A, TWIN)

    def test_a_twin_keeps_its_rides_when_the_other_one_comes_back(self):
        self.week(A, TWIN)
        self.ridden(self.lift(A))
        self.ridden(self.lift(TWIN), SECOND)
        for present in ((B, TWIN), (B,), (A,), (A, TWIN)):
            with self.subTest(present=present):
                self.week(*present)

        self.on(A, TWIN)

    def test_a_lift_that_came_back_is_not_absent_on_old_days_for_another_type(self):
        self.week(A, TBAR)
        for present in ((A,), (B,), (A,)):
            self.week(*present)

        day = (datetime.now(timezone.utc) - 5 * WEEK).date()
        absent = history.absent_lifts(day, (-180, -90, 180, 90))

        self.assertNotIn(self.lift(A).pk, absent)

    def test_a_lift_drawn_in_the_import_that_brings_the_other_back_keeps_its_rides(self):
        for left in (A, B):
            with self.subTest(left=left):
                self.start()
                self.week()
                self.week(A, B)
                self.ridden(self.lift(B), SECOND)

                self.week(left)

                self.on(A, B)
                self.clear()

    def assert_not_absent(self, presents, weeks_ago):
        for present in presents:
            self.week(*present)
        day = (datetime.now(timezone.utc) - weeks_ago * WEEK).date()

        self.assertNotIn(self.lift(A).pk, history.absent_lifts(day, (-180, -90, 180, 90)))

    def test_a_lift_that_came_back_is_not_absent_for_one_drawn_beside_it_of_another_type(self):
        self.assert_not_absent([(A,), (A, TBAR), (B, TBAR), (A, TBAR), (A,)], 6)

    def test_a_lift_that_came_back_is_not_absent_for_one_it_had_replaced(self):
        self.assert_not_absent([(TBAR,), (A,), (B,), (A,)], 4)

    def test_rides_from_the_time_both_were_there_move_to_the_one_left(self):
        self.start()
        self.week(B)
        self.week(A, B)
        self.ridden(self.lift(A), SECOND)

        for present, rides in (((B,), (B, B)), ((A,), (A, A)), ((A, B), (A, A)), ((B,), (B, B)), ((A, B), (B, B))):
            with self.subTest(present=present):
                self.week(*present)
                self.on(*rides)

    def test_a_lift_that_was_away_with_nothing_in_its_place_keeps_its_date(self):
        self.week(A)
        self.week()
        stored = self.lift(A).created_on

        self.one_import((A,))

        # Aged by that import's week only
        self.assertEqual(self.lift(A).created_on, stored - WEEK)

    def test_an_import_that_confirms_nothing_dates_no_lift_anew(self):
        self.week(A)
        self.week(B)
        with patch.object(osm_parser, "MIN_SHARE", 2), self.assertLogs("osm.osm_parser", "ERROR"):
            before = self.one_import((A,))

        self.assertEqual(self.created(), before)

    def test_a_corrected_day_moves_back(self):
        self.week(A)
        activity = self.ridden(self.lift(A), version=3, processed_on=SECOND, manually_modified=True)
        RideCorrection.objects.create(activity=activity, kind="lift_add", ride_id=1, activity_version=3)
        self.week(B)

        self.week(A)

        self.on(A)
        activity.refresh_from_db()
        self.assertEqual((activity.version, activity.manually_modified, activity.processed_on), (3, True, SECOND))
        self.assertEqual(RideCorrection.objects.count(), 1)

    def test_badges_are_up_to_date_after_the_way_back(self):
        self.cover((6.9, 46.4, 7.5, 46.6))  # around the imported lifts, without the far ones
        self.week(A)
        self.week(B)
        self.ridden(self.lift(B))

        self.week(A)

        self.assertEqual(self.keys(), ["AREA:1:LIFTS:100", "FIRST_SKI_AREA"])

    def clear(self):
        LiftRide.objects.all().delete()
        Activity.objects.all().delete()
        Aerialway.objects.filter(way__osm_id__in=EAST).delete()


class LockedDayTests(RedrawnMixin, TransactionTestCase):
    """Committed rows, so that another connection can hold one of them."""

    def redrawn_and_committed(self):
        old = make_lift("Old", [(0, 0), (0, 1000)], verified_on=SEEN)
        new = make_lift("New", [(10, 0), (10, 1000)], verified_on=IMPORT)
        Aerialway.objects.filter(pk=old.pk).update(created_on=SEEN - timedelta(days=900))
        topology.bump()
        return old, new

    def setUp(self):
        cache.clear()
        super().setUp()
        self.user = User.objects.create_user("skier", "skier@example.com")

    def test_a_locked_day_is_skipped_and_the_others_move(self):
        old, new = self.redrawn_and_committed()
        busy, free = self.ridden(old), self.ridden(old, SECOND)
        other = connection.get_new_connection(connection.get_connection_params())
        try:
            other.execute("SELECT 1 FROM activities_activity WHERE id = %s FOR UPDATE", [busy.pk])
            with patch.object(redrawn_lifts, "LOCK_TIMEOUT", "100ms"):
                redrawn_lifts.move_rides()
        finally:
            other.close()

        self.assertEqual((self.lift_of(busy), self.lift_of(free)), (old, new))
