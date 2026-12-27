"""Badges of counted pistes after corrections, deleted days and re-reads, through the queued task."""

import json
from contextlib import contextmanager
from unittest.mock import patch

from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext

from activities import ride_edits, tasks
from activities.activity_parser import process_track, sync_strava_activity
from activities.badges import reassign_all_badges, refresh_badges, ridden_lines
from activities.ingest.track import track_to_streams
from activities.models import Activity, LiftRide, PisteRide
from activities.tests.test_area_badges import CHAIN, AreaBadgesTestCase, on_the_map
from activities.tests.test_process_track import make_track, strava_day
from api.tests.test_areas import at, make_covered_area
from api.tests.test_gone import import_without, run
from osm import topology
from osm.models import Piste


class QueuedTestCase(AreaBadgesTestCase):
    @contextmanager
    def queued(self):
        """What the block queues runs at its end, with arguments as a broker delivers them."""

        def deliver(*args):
            tasks.refresh_badges_task(*json.loads(json.dumps(args)))

        with (
            patch.object(tasks.refresh_badges_task, "delay", side_effect=deliver),
            self.captureOnCommitCallbacks(execute=True),
        ):
            yield

    def way(self, number, start=0, end=5, name="", area=None):
        """A way of a piste of its own, or with the same ``name`` a part of one; ``number`` places it."""
        name = name or f"Piste {number}"
        found = run(area or self.area, name, (start, 3 * number), (end, 3 * number), piste_difficulty="easy")
        on_the_map(found)
        return found

    def delete_ride(self, day, way):
        ride_edits.delete_piste_ride(self.user, day.pk, PisteRide.objects.get(lap__activity=day, piste=way).pk)

    def reread(self, day):
        """Read the day again from a track that meets none of its lines."""
        process_track(self.user, make_track(f"day-{day.pk}"), activity=Activity.objects.get(pk=day.pk), force=True)


class NewNames(QueuedTestCase):
    """Four unnamed ways in a chain are one piste, ridden; with names they are four, of which one is ridden."""

    def setUp(self):
        super().setUp()
        self.ways = [run(self.area, None, start, end, piste_difficulty="easy") for start, end in CHAIN]
        on_the_map(*self.ways)
        self.holder = self.day(at(2026, 1, 1), self.ways[:1])
        lifts = self.lifts(2)
        self.other, self.third = self.day(at(2026, 1, 2), lifts), self.day(at(2026, 1, 3), lifts)
        self.judge()
        self.assertEqual(self.held()["PISTES:100"], self.holder.pk)
        for way in self.ways:
            Piste.objects.filter(pk=way.pk).update(name=f"Piste {way.pk}")
        topology.bump_map()

    def assert_stays(self):
        held = self.held()
        self.assertEqual(held["PISTES:100"], self.holder.pk)
        self.assertEqual(held["PISTES:25"], self.holder.pk, "the badges were judged on the new names")

    def test_after_a_correction_elsewhere_in_the_area(self):
        lift_ride = LiftRide.objects.filter(lap__activity=self.other)[0]
        with self.queued():
            ride_edits.delete_lift_ride(self.user, self.other.pk, lift_ride.pk)
        self.assert_stays()

    def test_after_another_day_is_deleted(self):
        with self.queued():
            Activity.objects.get(pk=self.other.pk).delete()
        self.assert_stays()

    def test_after_another_day_is_read_again(self):
        with self.queued():
            self.reread(self.third)
        self.assert_stays()

    def test_after_a_reassignment(self):
        reassign_all_badges(self.user)
        self.assert_stays()


class LostRides(QueuedTestCase):
    """The only ride on a piste that the badge needs goes: so does the badge, also if the map grew since."""

    def setUp(self):
        super().setUp()
        self.ways = [self.way(number) for number in range(3)]
        self.lost = self.day(at(2026, 1, 1), self.ways[:2])
        self.holder = self.day(at(2026, 1, 2), self.ways[2:])
        self.judge()
        self.assertEqual(self.held()["PISTES:100"], self.holder.pk)

    def changes(self):
        return {
            "corrected away": lambda: self.delete_ride(self.lost, self.ways[0]),
            "deleted": lambda: Activity.objects.get(pk=self.lost.pk).delete(),
            "lost by a re-read": lambda: self.reread(self.lost),
        }

    def test_it_goes(self):
        for grown in (False, True):
            if grown:
                run(self.area, "Later", (0, 20), (5, 20), piste_difficulty="easy")  # stored after the award
                topology.bump()
            for how, change in self.changes().items():
                with self.subTest(how, grown=grown), transaction.atomic():
                    with self.queued():
                        change()
                    self.assertNotIn("PISTES:100", self.held())
                    self.assertNotIn("BLUE", self.held())
                    transaction.set_rollback(True)

    def test_a_change_queued_by_older_code_takes_nothing_away(self):
        PisteRide.objects.filter(lap__activity=self.lost).delete()
        for second_place in ("Europe/Zurich", "", None):
            refresh_badges(self.user.pk, [["2026-01-01T12:00:00+00:00", second_place, [-(2 * self.area.pk + 1)]]])
        self.assertEqual(self.held()["PISTES:100"], self.holder.pk)

    def test_the_rides_are_read_in_two_queries_and_cost_nothing_while_no_badge_goes(self):
        change = ["2026-01-02T12:00:00+00:00", "UTC", [-(2 * self.area.pk + 1)]]
        rides = [[], [way.pk for way in self.ways]]

        def queries(entry):
            with CaptureQueriesContext(connection) as context:
                refresh_badges(self.user.pk, [entry])
            return len(context.captured_queries)

        queries(change)
        self.assertEqual(queries([change[0], rides, change[2]]), queries(change))
        with self.assertNumQueries(2):
            ridden_lines(self.lost.pk)


class TwoChanges(QueuedTestCase):
    def test_count_together(self):
        # One piste of three ways: the two ridden ones are needed together for more than half of it
        parts = [self.way(0, 0, 4, "A"), self.way(0, 4, 8, "A"), self.way(0, 8, 10, "A")]
        other = self.way(1)
        first, second = self.day(at(2026, 1, 1), parts[:1]), self.day(at(2026, 1, 2), parts[1:2])
        holder = self.day(at(2026, 1, 3), [other])
        self.judge()
        self.assertEqual(self.held()["PISTES:100"], holder.pk)

        with self.queued(), transaction.atomic():
            Activity.objects.get(pk=first.pk).delete()
            Activity.objects.get(pk=second.pk).delete()

        self.assertNotIn("PISTES:100", self.held())


class LinesSinceRedrawn(QueuedTestCase):
    """Half of four pistes, one of which has since been drawn anew or left the map; then its ride goes."""

    def setUp(self):
        super().setUp()
        self.lifts(1)  # what is gone is told by the lifts that the latest import confirmed
        self.ways = [self.way(number) for number in range(4)]
        self.lost = self.day(at(2026, 1, 1), self.ways[:1])
        self.day(at(2026, 1, 2), self.ways[1:2])
        self.judge()
        self.assertIn("PISTES:50", self.held())

    def grow(self):
        for number in range(10, 14):
            run(self.area, f"Later {number}", (10, 3 * number - 30), (15, 3 * number - 30), piste_difficulty="easy")
        topology.bump()

    def assert_goes_with_the_ride_on(self, way):
        self.judge(removing=True)
        self.assertIn("PISTES:50", self.held())
        with self.queued():
            self.delete_ride(self.lost, way)
        self.assertNotIn("PISTES:50", self.held())

    def test_drawn_anew_with_the_rides_on_the_new_way(self):
        anew = run(self.area, "Piste 0", (20, 30), (25, 30), piste_difficulty="easy")
        PisteRide.objects.filter(piste=self.ways[0]).update(piste=anew)
        Piste.objects.filter(pk=self.ways[0].pk).delete()
        self.grow()
        self.assert_goes_with_the_ride_on(anew)

    def test_gone_from_the_map(self):
        import_without(self.ways[0])
        self.grow()
        self.assert_goes_with_the_ride_on(self.ways[0])


class StravaReread(QueuedTestCase):
    def test_the_change_carries_the_rides_from_before(self):
        area = make_covered_area("S")
        streams = track_to_streams(make_track())
        with (
            patch("activities.activity_parser.load_activity", return_value=strava_day()),
            patch("activities.activity_parser.load_activity_streams", return_value=streams),
            patch("activities.activity_parser.update_activity_description"),
            patch("activities.tasks.update_strava_description_task.delay"),
            patch("activities.tasks.send_activity_summary_email_task.delay"),
            patch.object(tasks.refresh_badges_task, "delay") as delay,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                activity = sync_strava_activity(self.user, "42")
            way = self.way(0, area=area)
            PisteRide.objects.create(lap=activity.laps.first(), piste=way, timestamp=activity.start_time)
            delay.reset_mock()
            with self.captureOnCommitCallbacks(execute=True):
                sync_strava_activity(self.user, "42", update=True)

        (_, changes), _ = delay.call_args
        self.assertEqual([change[1] for change in changes], [[[], [way.pk]]] * len(changes))
