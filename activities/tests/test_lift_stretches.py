"""Lifts that go down on the way: the drop is part of the ride, and no run."""

from dataclasses import replace
from datetime import timedelta

from activities.activity_parser import ActivityParser, _without_stretches, process_track
from activities.ingest.track import track_to_streams
from activities.models import LiftRide
from osm.models import Aerialway, WayNode

from .regression.resort import lonlat
from .test_lift_fallbacks import FallbackTestCase, track

# A climb on foot away from every lift, to end a day without a turning point there
AWAY = (0, -600, 1460)
# Up, 60 m down and up again, along x = 0
BOTTOM_, HUMP, DIP, TOP_ = (0, 0, 1400), (0, 400, 1700), (0, 600, 1640), (0, 1000, 2000)
RUN_BESIDE = ((300, 500, 1700), BOTTOM_)


class StretchTestCase(FallbackTestCase):
    def import_day(self, *corners):
        self.activity = process_track(self.user, track(*corners), notify=False, notify_admin=False)
        self.laps = list(self.activity.laps.order_by("lap_index"))
        rides = LiftRide.objects.select_related("aerialway").order_by("timestamp", "id")
        return [[ride.aerialway.name for ride in rides.filter(lap=lap)] for lap in self.laps]

    def assert_near(self, position, xy, metres=30):
        lon, lat = lonlat(*xy[:2])
        self.assertLess(abs(position.x - lon) * 76000 + abs(position.y - lat) * 111000, metres)


class DipTests(StretchTestCase):
    def setUp(self):
        super().setUp()
        self.lift("gondola", bottom=(0, 0), top=(0, 1000), via=[HUMP[:2], DIP[:2]], kind="gondola")

    def test_a_ride_with_a_drop_is_one_ride_and_no_run(self):
        up = (HUMP, DIP, TOP_)

        self.assertEqual(self.import_day(BOTTOM_, *up, *RUN_BESIDE, AWAY), [["gondola"]])

    def test_ridden_twice(self):
        up = (HUMP, DIP, TOP_)

        laps = self.import_day(BOTTOM_, *up, *RUN_BESIDE, *up, *RUN_BESIDE, AWAY)

        self.assertEqual(laps, [["gondola"], ["gondola"]])

    def test_a_run_straight_under_the_line_is_still_a_run(self):
        laps = self.import_day(BOTTOM_, HUMP, DIP, TOP_, BOTTOM_, AWAY)

        self.assertEqual(laps, [["gondola"]])
        [run] = self.laps
        self.assert_near(run.start_position, TOP_)
        self.assert_near(run.end_position, BOTTOM_)

    def test_the_days_figures_leave_the_drop_out(self):
        self.import_day(BOTTOM_, HUMP, DIP, TOP_, *RUN_BESIDE, AWAY)

        [run] = self.laps
        self.assertAlmostEqual(self.activity.total_descent, 600, delta=10)
        self.assertAlmostEqual(self.activity.avg_speed, run.total_distance / run.total_elapsed_time.total_seconds(), 2)
        self.assertAlmostEqual(self.activity.total_distance, run.total_distance, delta=1)

    def test_a_run_down_the_line_and_a_walk_on_below_are_no_ride(self):
        # Both go the same way along the line: down
        self.lift("from below", bottom=(0, -800), top=(0, 1000))

        stretches = ActivityParser()._lift_stretches(track_to_streams(track(TOP_, BOTTOM_, (0, -400, 1560))), [60])

        self.assertEqual(stretches, [])

    def test_the_stations_tell_the_way_up_whichever_way_the_line_is_drawn(self):
        day = track_to_streams(track(BOTTOM_, HUMP, DIP, TOP_))
        for lift in Aerialway.objects.all():
            lift.way.waynode_set.all().delete()
            for sequence, xy in enumerate(((0, 1000), DIP[:2], HUMP[:2], (0, 0))):
                WayNode.objects.create(way=lift.way, node=self.node(xy), sequence=sequence)

        self.assertEqual(len(ActivityParser()._lift_stretches(day, [60])), 1)

    def test_a_stretch_ends_where_the_samples_turn_back(self):
        # Up to 900 m, a run back under the line, and farther up than before
        self.lift("long", bottom=(0, 0), top=(0, 1300))
        day = track(BOTTOM_, HUMP, DIP, (0, 900, 1900), BOTTOM_, (0, 1200, 2100))

        [stretch] = ActivityParser()._lift_stretches(track_to_streams(day), [60])

        self.assertLessEqual(stretch[1], 181)

    def test_a_turning_point_at_a_middle_station_stays(self):
        Aerialway.objects.all().delete()  # the gondola without that station
        lift = self.lift("in two sections", bottom=(0, 0), top=(0, 1000), via=[DIP[:2]])
        lift.station_nodes.add(self.station(DIP[:2], "mid"))
        streams = track_to_streams(track(BOTTOM_, HUMP, DIP, TOP_))

        self.assertEqual(ActivityParser()._lift_stretches(streams, [120]), [])

    def test_of_two_lifts_that_fit_the_longer_stretch_counts(self):
        self.lift("short", bottom=(10, 200), top=(10, 800))
        self.lift("long", bottom=(0, 0), top=(0, 1000))
        streams = track_to_streams(track(BOTTOM_, HUMP, DIP, TOP_))

        [(first, last)] = ActivityParser()._lift_stretches(streams, [60])

        self.assertLess(first, 5)
        self.assertGreater(last, 175)

    def test_a_recording_gap_ends_the_stretch(self):
        day = track(BOTTOM_, HUMP, DIP, TOP_, *RUN_BESIDE)
        # 10 minutes are missing in the middle of the drop
        points = [replace(p, time=p.time + timedelta(minutes=10 if i > 100 else 0)) for i, p in enumerate(day.points)]
        streams = track_to_streams(replace(day, points=points))

        stretches = ActivityParser()._lift_stretches(streams, [60, 150])

        self.assertEqual(len(stretches), 2)
        self.assertLessEqual(stretches[0][1], 100)
        self.assertGreaterEqual(stretches[1][0], 101)


class OtherLiftsTests(StretchTestCase):
    def test_a_cable_car_that_hangs_down_after_a_chair(self):
        self.lift("chair", bottom=(0, 0), top=(0, 600))
        self.lift("cable car", bottom=(0, 700), top=(0, 1900), kind="cable_car")

        laps = self.import_day(
            (0, 0, 1400),
            (0, 600, 2000),
            (0, 700, 2000),
            (0, 1300, 1880),
            (0, 1900, 2030),
            (500, 900, 1700),
            (0, 0, 1400),
            AWAY,
        )

        self.assertEqual(laps, [["chair", "cable car"]])

    def test_a_run_before_a_lift_that_first_goes_down_ends_at_the_station(self):
        self.lift("down first", bottom=(0, 0), top=(0, 1000), via=[(0, 300)])
        above = (600, 0, 1700)

        laps = self.import_day(above, BOTTOM_, (0, 300, 1330), (0, 1000, 1800), above, AWAY)

        self.assertEqual(laps[1], ["down first"])
        self.assert_near(self.laps[0].end_position, BOTTOM_)
        self.assert_near(self.laps[1].start_position, (0, 1000))

    def test_a_run_from_a_station_below_the_highest_point_starts_there(self):
        self.lift("over the top", bottom=(0, 0), top=(0, 1000), via=[(0, 600)])
        station = (0, 1000, 1840)

        laps = self.import_day(BOTTOM_, (0, 600, 1900), station, (500, 600, 1600), BOTTOM_, AWAY)

        self.assertEqual(laps, [["over the top"]])
        self.assert_near(self.laps[0].start_position, station)

    def test_two_lifts_that_meet_at_a_station_in_a_dip(self):
        self.lift("first", bottom=(0, 0), top=DIP[:2], via=[HUMP[:2]])
        self.lift("second", bottom=DIP[:2], top=(0, 1000))

        laps = self.import_day(BOTTOM_, HUMP, DIP, TOP_, *RUN_BESIDE, AWAY)

        self.assertEqual(laps, [["first", "second"]])


class LookupTests(StretchTestCase):
    def test_3_queries_however_many_lifts_are_near_and_none_without_a_turning_point(self):
        for x in range(32):
            self.lift(f"lift {x}", bottom=(20 * x, 0), top=(20 * x, 1000))
        streams = track_to_streams(track(BOTTOM_, HUMP, DIP, TOP_))

        with self.assertNumQueries(3):
            ActivityParser()._lift_stretches(streams, [60])
        with self.assertNumQueries(0):
            ActivityParser()._lift_stretches(streams, [])

    def test_what_remains_beside_the_stretches(self):
        self.assertEqual(_without_stretches(10, 50, [(0, 5), (20, 30), (45, 60)]), [(10, 20), (30, 45)])
        self.assertEqual(_without_stretches(10, 50, [(0, 60)]), [])
        self.assertEqual(_without_stretches(10, 50, []), [(10, 50)])
