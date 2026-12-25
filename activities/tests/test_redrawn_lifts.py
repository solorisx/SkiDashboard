"""After a map import the rides on a redrawn lift move to the new one, so it never counts as new again. Invented rows."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext

from activities import days, redrawn_lifts, ride_edits, summary_mail
from activities.badges import assign_badges
from activities.models import Activity, ActivityBadge, LiftRide, RideCorrection
from activities.utils.completeness import calculate_activity_completeness, calculate_ski_area_completeness
from api.base import Scope
from api.tests.support import make_activity, make_lap
from osm import history, topology
from osm.models import Aerialway, SkiArea
from osm.tests_area_map import make_lift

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
        activity = make_activity(self.user, start_time=start, ski_area=self.area, num_lift_rides=1, **fields)
        LiftRide.objects.create(lap=make_lap(activity), aerialway=lift, uphill=True, timestamp=start)
        return activity

    def lift_of(self, activity):
        return LiftRide.objects.get(lap__activity=activity).aerialway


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
        activity = self.ridden(old)
        assign_badges(activity)
        keys = lambda: sorted(ActivityBadge.objects.values_list("badge__natural_key", flat=True))
        self.assertNotIn("DAILY_COMPLETENESS_100", keys())

        self.move()

        self.assertIn("DAILY_COMPLETENESS_100", keys())
        self.assertIn("COMPLETENESS_100", keys())
        self.assertEqual(len(keys()), len(set(keys())))

    def test_a_moved_day_has_the_other_days_badges_refreshed(self):
        old, new = self.redrawn()
        self.ridden(old)

        self.move()

        (user_id, changes), _ = self.refresh.call_args
        self.assertEqual((self.refresh.call_count, user_id), (1, self.user.pk))
        self.assertEqual(changes, [[FIRST.isoformat(), None, [self.area.pk]]])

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
