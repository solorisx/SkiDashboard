"""The lift before the first run of a recording and the one after its last run."""

from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.gis.geos import LineString

from activities.activity_parser import ActivityParser, process_track
from activities.ingest.track import Track
from activities.models import Activity, Lap, LiftRide
from osm.models import Aerialway, Station

from .regression.resort import build_resort, lonlat
from .regression.tracks import DAYS, day, gap, lift, pause, run
from .test_lift_fallbacks import START, FallbackTestCase, track
from .test_lift_ranking import BOTTOM, TOP

VALLEY, SUMMIT = (0, 0, 1500), (0, 1000, 1900)
# A climb on foot away from every lift: without a turning point there is no run
AWAY = (0, -400, 1560)


class EdgeTestCase(FallbackTestCase):
    def day_of(self, *corners, timezone_name="UTC"):
        """[lift names] per run of a day through (x, y, altitude) corners."""
        a_day = track(*corners)
        a_day.timezone = timezone_name
        return [[ride[0] for ride in rides] for rides in self.lift_rides(a_day)]


class FirstRunTests(EdgeTestCase):
    def test_start_at_the_top(self):
        self.lift("lift")

        self.assertEqual(self.lift_rides(track(SUMMIT, VALLEY, AWAY)), [[("lift", True, START)]])

    def test_start_shortly_before_the_top(self):
        self.lift("lift")

        # 100 m and 160 m before it: with 40 m and 64 m still to climb
        for corner in ((0, 900, 1860), (0, 840, 1836)):
            with self.subTest(corner=corner):
                self.assertEqual(self.day_of(corner, SUMMIT, VALLEY, AWAY), [["lift"]])
                Activity.objects.all().delete()

    def test_start_during_the_ride_takes_the_lift_along_the_samples(self):
        self.lift("ridden")
        # Its top is at the start of the run, so it was the one taken before: the nearest station of all
        self.lift("other", bottom=(300, 0), top=(20, 1040))

        self.assertEqual(self.day_of((0, 600, 1740), (20, 1040, 1900), VALLEY, AWAY), [["ridden"]])

    def test_no_lift_that_ends_there(self):
        # One starts where the run starts, one ends out of reach
        self.lift("from here", bottom=TOP, top=(0, 2000))
        self.lift("far", bottom=(900, 0), top=(400, 1000))

        self.assertEqual(self.day_of(SUMMIT, VALLEY, AWAY), [[]])

    def test_start_at_a_bottom_station(self):
        self.lift("from here", bottom=TOP, top=(0, 2000))

        self.assertEqual(self.day_of(SUMMIT, VALLEY, AWAY), [[]])

    def test_without_tags_the_altitudes_tell_the_upper_end(self):
        for top_altitude, expected in ((1900, [["lift"]]), (1200, [[]])):
            with self.subTest(top_altitude=top_altitude):
                self.lift("lift")
                Station.objects.filter(node__geom__dwithin=(self.stations[TOP].node.geom, 0.0001)).update(
                    station="", altitude=top_altitude
                )
                Station.objects.filter(pk=self.stations[BOTTOM].pk).update(station="", altitude=1500)

                self.assertEqual(self.day_of(SUMMIT, VALLEY, AWAY), expected)

                Activity.objects.all().delete()
                Aerialway.objects.all().delete()
                Station.objects.all().delete()
                self.stations.clear()
                self.parser = ActivityParser()

    def test_two_tops_equally_near_with_different_bottoms(self):
        self.lift("west", bottom=(-300, 0), top=(-20, 1000))
        self.lift("east", bottom=(300, 0), top=(30, 1000))

        self.assertEqual(self.day_of(SUMMIT, VALLEY, AWAY), [[]])

    def test_a_top_at_least_50_m_farther_is_no_rival(self):
        self.lift("far", bottom=(-300, 0), top=(-80, 1000))
        self.lift("near", bottom=(300, 0), top=(10, 1000))

        self.assertEqual(self.day_of(SUMMIT, VALLEY, AWAY), [["near"]])

    def test_twins_count_once(self):
        first = self.lift("first")
        self.lift("second")
        Aerialway.objects.filter(pk=first.pk).update(name="first")  # moves the row behind the second one

        self.assertEqual(self.day_of(SUMMIT, VALLEY, AWAY), [["first"]])

    def test_a_day_without_a_run_is_left_alone(self):
        self.lift("lift")

        self.assertEqual(self.day_of(VALLEY, SUMMIT), [])
        self.assertFalse(LiftRide.objects.exists())


class EarlierRecordingTests(EdgeTestCase):
    """The day here begins at the top at 08:00 UTC."""

    def setUp(self):
        super().setUp()
        self.lift("lift")

    def recording(self, hours_before, end=(0, 1000), user=None, zone="UTC", lasting=timedelta(minutes=30)):
        start = START - timedelta(hours=hours_before)
        return Activity.objects.create(
            user=user or self.user,
            name="Earlier",
            timestamp=start,
            start_time=start,
            timezone=zone,
            total_elapsed_time=lasting,
            total_timer_time=lasting,
            total_distance=0,
            start_position="SRID=4326;POINT(7.5 46.5)",
            geom=LineString(lonlat(0, 0), lonlat(*end), srid=4326),
            sport_profile_name="AlpineSki",
        )

    def lifts(self, timezone_name="UTC"):
        return self.day_of(SUMMIT, VALLEY, AWAY, timezone_name=timezone_name)

    def test_going_on_from_an_earlier_one(self):
        self.recording(1, end=(0, 1450))

        self.assertEqual(self.lifts(), [[]])

    def test_the_earlier_one_ended_elsewhere(self):
        self.recording(1, end=(0, 1550))

        self.assertEqual(self.lifts(), [["lift"]])

    def test_another_users_recording_does_not_count(self):
        self.recording(1, user=get_user_model().objects.create_user("other", "other@example.com"))

        self.assertEqual(self.lifts(), [["lift"]])

    def test_a_recording_that_ended_later_does_not_count(self):
        self.recording(1, lasting=timedelta(hours=2))

        self.assertEqual(self.lifts(), [["lift"]])

    def test_the_same_local_date_on_another_utc_date(self):
        # 21:00 on 15 January there, the earlier one at 01:00
        self.recording(20, zone="Pacific/Auckland")

        self.assertEqual(self.lifts("Pacific/Auckland"), [[]])

    def test_the_same_utc_date_on_another_local_date(self):
        # 00:00 on 15 January there, the earlier one at 23:00 the day before
        self.recording(1, zone="Pacific/Pitcairn")

        self.assertEqual(self.lifts("Pacific/Pitcairn"), [["lift"]])


class AfterTheLastRunTests(EdgeTestCase):
    def test_the_ride_belongs_to_the_last_lap_at_its_end(self):
        self.lift("lift")

        laps = self.lift_rides(track(VALLEY, SUMMIT, VALLEY, SUMMIT))

        self.assertEqual([[ride[0] for ride in rides] for rides in laps], [["lift", "lift"]])
        self.assertEqual(laps[0][1][2], Lap.objects.get().end_time)

    def test_end_during_the_ride(self):
        self.lift("ridden")
        self.lift("other", bottom=(20, -30), top=(600, 900))

        self.assertEqual(self.day_of(VALLEY, SUMMIT, VALLEY, (0, 600, 1740)), [["ridden", "ridden"]])

    def test_climb_on_foot_at_the_end(self):
        self.lift("lift")

        self.assertEqual(self.day_of(VALLEY, SUMMIT, VALLEY, (600, 0, 1580)), [["lift"]])

    def test_a_lift_that_ends_there_is_not_taken(self):
        self.lift("lift")
        self.lift("down here", bottom=(0, -1000), top=(10, -10))

        self.assertEqual(self.day_of(VALLEY, SUMMIT, VALLEY, (0, -600, 1580)), [["lift"]])


class ResortDayTests(EdgeTestCase):
    """Whole days on the regression resort, with noise."""

    def setUp(self):
        super().setUp()
        build_resort()

    def rides(self, *legs):
        with patch.dict(DAYS, {"edge": list(legs)}):
            return [[ride[0] for ride in rides] for rides in self.lift_rides(day("edge"))]

    def test_end_at_the_top(self):
        up = lift("Alpha Gondola")
        down = run("Alpha Upper"), run("Alpha Valley")

        self.assertEqual(
            self.rides(pause(), up, pause(), *down, pause(), up, pause()), [["Alpha Gondola", "Alpha Gondola"]]
        )

    def test_a_recording_gap_on_the_last_lift_leaves_one_ride(self):
        down = run("Alpha Upper"), run("Alpha Valley")
        lower, upper = lift("Alpha Gondola", leave="alpha_mid"), lift("Alpha Gondola", board="alpha_mid")

        self.assertEqual(
            self.rides(pause(), *down, pause(), lower, gap(600), upper, pause()), [["Alpha Gondola", "Alpha Gondola"]]
        )

    def test_at_most_two_more_searches_on_a_long_day(self):
        up = lift("Alpha Gondola"), pause()
        down = run("Alpha Upper"), run("Alpha Valley"), pause()
        legs = [pause(), *[leg for _ in range(5) for leg in (*down, *up)]]
        counts = {}
        for name in ("get_aerialways", "_lifts_ending_near"):
            original = getattr(ActivityParser, name)
            patcher = patch.object(ActivityParser, name, autospec=True, side_effect=original)
            counts[name] = patcher.start()
            self.addCleanup(patcher.stop)

        self.assertEqual(self.rides(*legs), [["Alpha Gondola"]] * 4 + [["Alpha Gondola"] * 2])
        # Four ways between runs, one after the last, and one look for the lift before the first run
        self.assertEqual(counts["get_aerialways"].call_count, 5)
        self.assertEqual(counts["_lifts_ending_near"].call_count, 1)


class TwoRecordingsTests(FallbackTestCase):
    def test_a_recording_split_at_the_top_counts_the_lift_once(self):
        build_resort()
        up = lift("Alpha Gondola")
        down = run("Alpha Upper"), run("Alpha Valley")
        with patch.dict(DAYS, {"one": [pause(), up, pause(), *down, pause(), up, pause()]}):
            first = day("one")
        with patch.dict(DAYS, {"two": [pause(), *down, pause()]}):
            second = day("two")
        later = first.duration + timedelta(minutes=10)
        points = [replace(point, time=point.time + later) for point in second.points]
        for a_day in (first, Track(provider="file", external_id="two", points=points, timezone="Europe/Zurich")):
            process_track(self.user, a_day, notify=False, notify_admin=False)

        self.assertEqual(Activity.objects.count(), 2)
        self.assertEqual(LiftRide.objects.count(), 2)
