"""The lift before the first run of a recording and the one after its last run."""

from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.gis.geos import LineString
from django.core.cache import cache
from django.db import connections
from django.test import TransactionTestCase

from activities.activity_parser import ActivityParser, process_track
from activities.ingest.track import Track
from activities.models import Activity, ActivityBadge, Lap, LiftRide
from osm.models import Aerialway, Node, Station, Way, WayNode

from .regression.resort import build_resort, lonlat
from .regression.tracks import DAYS, _samples, day, gap, lift, pause, run
from .test_lift_fallbacks import START, FallbackTestCase, track
from .test_lift_ranking import BOTTOM, TOP, LiftRankingTestCase, point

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
    def test_a_station_tagged_bottom_is_no_upper_end(self):
        # Both ends tagged so: the altitudes would still call this one the upper end
        self.lift("lift")
        Station.objects.filter(pk=self.stations[TOP].pk).update(station="bottom", altitude=1900)
        Station.objects.filter(pk=self.stations[BOTTOM].pk).update(altitude=1500)

        self.assertEqual(self.day_of(SUMMIT, VALLEY, AWAY), [[]])

    def test_one_station_without_a_tag_tells_no_direction(self):
        lift_ = self.lift("lift")
        lift_.station_nodes.remove(self.stations[BOTTOM])
        Station.objects.filter(pk=self.stations[TOP].pk).update(station="")

        self.assertEqual(self.day_of(SUMMIT, VALLEY, AWAY), [[]])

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

    def test_twins_count_once(self):
        first = self.lift("first")
        self.lift("second")
        Aerialway.objects.filter(pk=first.pk).update(name="first")  # moves the row behind the second one

        self.assertEqual(self.day_of(SUMMIT, VALLEY, AWAY), [["first"]])

    def test_a_day_without_a_run_is_left_alone(self):
        self.lift("lift")

        self.assertEqual(self.day_of(VALLEY, SUMMIT), [])
        self.assertFalse(LiftRide.objects.exists())


class FunicularTests(EdgeTestCase):
    """The day starts at SUMMIT, the top of a lift, where nothing of the ride up is recorded."""

    FAR = (900, 700)

    def setUp(self):
        super().setUp()
        self.lift("lift")

    def railway(self, *corners, tags=None):
        """A line along ``corners``; a corner that a line has already is the same node."""
        way = Way.objects.create(osm_id=next(self.osm_ids), tags=tags or {"railway": "funicular"})
        for sequence, xy in enumerate(corners):
            if xy not in self.nodes:
                self.nodes[xy] = self.node(xy)
            WayNode.objects.create(way=way, node=self.nodes[xy], sequence=sequence)

    def guessed(self, *lines, start=(), **kwargs):
        self.nodes = {}
        for corners in lines:
            self.railway(*corners, **kwargs)
        self.parser = ActivityParser()
        names = self.day_of(*start, SUMMIT, VALLEY, AWAY)[0]
        Activity.objects.all().delete()
        Way.objects.filter(aerialway=None).delete()
        Node.objects.filter(waynode=None, station=None).delete()
        return names

    def test_no_lift_where_a_funicular_ends(self):
        for metres, expected in ((100, []), (190, []), (210, ["lift"])):
            with self.subTest(metres=metres):
                self.assertEqual(self.guessed([self.FAR, (metres, 1000)]), expected)

    def test_a_refused_lift_stays_refused_where_the_recording_climbs_first(self):
        for metres in (10, 60, 120, 180, 230):
            for lower in (60, 200):
                with self.subTest(metres=metres, lower=lower):
                    start = (0, 1000 - metres, 1900 - lower)
                    self.assertEqual(self.guessed([self.FAR, (100, 1000)], start=(start,)), [])

    def test_without_a_funicular_such_a_start_keeps_the_lift(self):
        self.assertEqual(self.guessed(start=((0, 880, 1800),)), ["lift"])

    def test_a_recorded_ride_is_found_where_a_funicular_ends(self):
        for start in ((0, 0, 1500), (0, 500, 1700)):
            with self.subTest(start=start):
                self.assertEqual(self.guessed([self.FAR, (100, 1000)], start=(start,)), ["lift"])

    def test_a_piece_left_over_from_a_merge_makes_no_joint(self):
        old, joint, end = self.FAR, (500, 1000), (100, 1000)

        self.assertEqual(self.guessed([old, joint, end], [old, joint]), [])
        self.assertEqual(self.guessed([old, joint, end], [joint, end]), [])

    def test_the_lower_end_counts_too(self):
        self.assertEqual(self.guessed([(100, 1000), self.FAR]), [])

    def test_a_joint_of_two_pieces_is_no_end(self):
        joint = (100, 1000)

        self.assertEqual(self.guessed([self.FAR, joint], [joint, (900, 1300)]), ["lift"])

    def test_a_line_that_passes_by_does_not_end_there(self):
        self.assertEqual(self.guessed([self.FAR, (100, 1000), (900, 1300)]), ["lift"])

    def test_the_outer_end_of_a_line_of_two_pieces(self):
        self.assertEqual(self.guessed([(100, 1000), (500, 1000)], [(500, 1000), self.FAR]), [])

    def test_a_closed_line_or_a_single_node_has_no_end(self):
        self.assertEqual(self.guessed([(100, 1000), self.FAR, (100, 1000)], [(-100, 1000)]), ["lift"])

    def test_other_railways_do_not_count(self):
        for tags in ({"railway": "narrow_gauge", "rack": "abt"}, {"railway": "abandoned"}):
            with self.subTest(tags=tags):
                self.assertEqual(self.guessed([self.FAR, (100, 1000)], tags=tags), ["lift"])

    def test_a_recorded_ride_stays(self):
        self.nodes = {}
        self.railway(self.FAR, (100, 1000))
        # All of it, and from halfway up
        for start in (VALLEY, (0, 600, 1740)):
            with self.subTest(start=start):
                self.parser = ActivityParser()
                self.assertEqual(self.day_of(start, SUMMIT, VALLEY, AWAY), [["lift"]])
                Activity.objects.all().delete()

    def test_one_query_and_only_when_a_lift_would_be_guessed(self):
        with self.assertNumQueries(1):
            self.assertFalse(self.parser._funicular_ends_near(point(SUMMIT[:2])))

        with patch.object(ActivityParser, "_funicular_ends_near", autospec=True) as search:
            Aerialway.objects.all().delete()
            self.day_of(SUMMIT, VALLEY, AWAY)

        search.assert_not_called()


class GuessRuleTests(EdgeTestCase):
    """The day starts at a top, so nothing of the ride there is recorded. The first run starts at SUMMIT."""

    def first_run(self):
        self.parser = ActivityParser()  # it keeps the stations it has looked up
        names = self.day_of(SUMMIT, VALLEY, AWAY)[0]
        Activity.objects.all().delete()
        return names

    def remove(self, lift):
        """Without its top station, so that another lift of the same name can be built elsewhere."""
        top = lift.station_nodes.get(station="top")
        lift.delete()
        for xy, station in list(self.stations.items()):
            if station.pk == top.pk and not station.aerialways.exists():
                del self.stations[xy]
                station.delete()

    def stored(self, lift, days_ago):
        Aerialway.objects.filter(pk=lift.pk).update(created_on=START - timedelta(days=days_ago))

    def test_the_lift_from_the_valley_beside_its_short_upper_section(self):
        self.lift("upper section", bottom=(100, 600), top=SUMMIT[:2])
        self.lift("from the valley", bottom=(0, -800), top=SUMMIT[:2])

        self.assertEqual(self.first_run(), ["from the valley"])

    def test_a_longer_one_has_to_be_one_and_a_half_times_as_long(self):
        self.lift("near", bottom=(0, 0), top=(0, 1000))
        for length, expected in ((1490, "near"), (1510, "longer")):
            with self.subTest(length=length):
                longer = self.lift("longer", bottom=(30, 1000 - length), top=(30, 1000))

                self.assertEqual(self.first_run(), [expected])

                self.remove(longer)

    def test_a_longer_one_has_to_end_within_100_m_of_the_nearest(self):
        # The nearest ends 40 m from the run
        self.lift("near", bottom=(0, 0), top=(40, 1000))
        for x, expected in ((-138, "longer"), (-142, "near")):
            with self.subTest(x=x):
                longer = self.lift("longer", bottom=(x, -1000), top=(x, 1000))

                self.assertEqual(self.first_run(), [expected])

                self.remove(longer)

    def test_of_lifts_at_one_station_the_longest_counts_as_the_nearest(self):
        # 1.4 times as long: not enough for a lift that ends farther off, whichever was stored first
        for order in ((1000, 1400), (1400, 1000)):
            with self.subTest(stored=order):
                lifts = [self.lift(f"{length} m", bottom=(0, 1000 - length), top=SUMMIT[:2]) for length in order]

                self.assertEqual(self.first_run(), ["1400 m"])

                for stored in lifts:
                    self.remove(stored)

    def test_ends_up_to_5_m_apart_are_equally_near(self):
        self.lift("short", bottom=(0, 0), top=(0, 1000))
        for x, expected in ((4, "longer"), (6, "short")):
            with self.subTest(x=x):
                longer = self.lift("longer", bottom=(x, -400), top=(x, 1000))

                self.assertEqual(self.first_run(), [expected])

                self.remove(longer)

    def test_the_longer_of_equally_near_ones_is_the_measure_for_a_longer_one(self):
        self.lift("short", bottom=(0, 0), top=SUMMIT[:2])
        self.lift("middle", bottom=(0, -400), top=SUMMIT[:2])
        # 1.5 times the short one, not the middle one
        self.lift("far", bottom=(60, -900), top=(60, 1000))

        self.assertEqual(self.first_run(), ["middle"])

    def test_the_length_is_that_of_the_line(self):
        self.lift("near", bottom=(0, 0), top=(0, 1000))
        # Its stations are 1000 m apart too, its line is 1800 m long
        self.lift("winding", bottom=(30, 0), top=(30, 1000), via=[(780, 500)])

        self.assertEqual(self.first_run(), ["winding"])

    def test_of_two_lifts_of_similar_length_the_nearer_is_taken(self):
        self.lift("east", bottom=(300, 0), top=(30, 1000))
        self.lift("west", bottom=(-300, 0), top=(-10, 1000))

        self.assertEqual(self.first_run(), ["west"])

    def test_a_lift_ridden_later_does_not_decide(self):
        self.lift("east", bottom=(300, 0), top=(30, 1000))
        self.lift("west", bottom=(-300, 0), top=(-10, 1000))

        laps = self.day_of(SUMMIT, (300, 0, 1500), SUMMIT, VALLEY, AWAY)

        self.assertEqual(laps, [["west"], ["east"]])

    def test_of_twins_the_one_stored_first_is_taken(self):
        older = self.lift("older", bottom=(40, 0), top=(40, 1000))
        newer = self.lift("newer", bottom=(10, 0), top=(10, 1000))
        for older_days, newer_days, expected in ((10, 5, "older"), (5, 10, "newer"), (10, 10, "newer")):
            with self.subTest(older_days=older_days, newer_days=newer_days):
                self.stored(older, older_days)
                self.stored(newer, newer_days)

                self.assertEqual(self.first_run(), [expected])

        # Stored in one day's import, the one a few seconds earlier: the nearer one
        self.stored(older, 10)
        Aerialway.objects.filter(pk=newer.pk).update(created_on=START - timedelta(days=10) + timedelta(seconds=5))
        self.assertEqual(self.first_run(), ["newer"])

    def test_twins_have_about_the_same_length_and_lower_end(self):
        self.lift("nearer", bottom=(10, 0), top=(10, 1000))
        # Lengths 4 and 6 % apart, lower ends 90 and 110 m apart
        for bottom, expected in (
            ((40, -40), "older"),
            ((40, -62), "nearer"),
            ((100, 0), "older"),
            ((120, 0), "nearer"),
        ):
            with self.subTest(bottom=bottom):
                other = self.lift("older", bottom=bottom, top=(40, 1000))
                self.stored(other, 500)

                self.assertEqual(self.first_run(), [expected])

                self.remove(other)

    def test_in_a_later_recording_of_the_day_the_nearest_is_taken(self):
        self.lift("upper section", bottom=(100, 600), top=SUMMIT[:2])
        self.lift("from the valley", bottom=(0, -800), top=(40, 1000))

        for hours, expected in ((1, "upper section"), (30, "from the valley")):
            with self.subTest(hours_before=hours):
                start = START - timedelta(hours=hours)
                Activity.objects.create(
                    user=self.user,
                    name="Earlier",
                    timestamp=start,
                    start_time=start,
                    timezone="UTC",
                    total_elapsed_time=timedelta(minutes=30),
                    total_timer_time=timedelta(minutes=30),
                    total_distance=0,
                    start_position="SRID=4326;POINT(7.5 46.5)",
                    sport_profile_name="AlpineSki",
                )

                self.assertEqual(self.first_run(), [expected])


class EarlierRecordingTests(EdgeTestCase):
    """The day here begins at the top at 08:00 UTC."""

    def setUp(self):
        super().setUp()
        self.lift("lift")

    def recording(self, hours_before, end=(0, 1000), user=None, zone="UTC", lasting=timedelta(minutes=30), held="lift"):
        """An earlier recording, which holds a ride on the lift ``held`` after its run."""
        start = START - timedelta(hours=hours_before)
        activity = Activity.objects.create(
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
        if held:
            run_end = start + timedelta(minutes=10)
            lap = Lap.objects.create(
                activity=activity,
                lap_index=1,
                timestamp=start,
                start_time=start,
                end_time=run_end,
                start_position="SRID=4326;POINT(7.5 46.5)",
                end_position="SRID=4326;POINT(7.5 46.5)",
                total_elapsed_time=run_end - start,
                total_timer_time=run_end - start,
                total_distance=0,
            )
            aerialway = Aerialway.objects.get(name=held)
            LiftRide.objects.create(lap=lap, aerialway=aerialway, uphill=True, timestamp=run_end)

    def lifts(self, timezone_name="UTC"):
        rides = self.day_of(SUMMIT, VALLEY, AWAY, timezone_name=timezone_name)
        return rides[-1]

    def test_the_earlier_one_stopped_within_500_m(self):
        for end, expected in (((0, 1450), []), ((0, 550), []), ((0, 1550), ["lift"]), ((0, 450), ["lift"])):
            with self.subTest(end=end):
                self.recording(1, end=end)
                self.assertEqual(self.lifts(), expected)
                Activity.objects.all().delete()

    def test_starting_farther_down_the_lift_was_ridden_again(self):
        self.lift("short", bottom=(0, 600), top=(20, 1000))
        self.recording(1, held="short")

        self.assertEqual(self.day_of((0, 600, 1740), (20, 1000, 1900), VALLEY, AWAY), [["short"]])

    def test_the_earlier_one_holds_no_ride(self):
        self.recording(1, held=None)

        self.assertEqual(self.lifts(), ["lift"])

    def test_the_earlier_one_holds_a_ride_on_another_lift(self):
        self.lift("elsewhere", bottom=(900, 0), top=(900, 1000))
        self.recording(1, held="elsewhere")

        self.assertEqual(self.lifts(), ["lift"])

    def test_a_twin_of_the_held_lift_is_the_same_ride(self):
        self.lift("twin")
        self.recording(1, held="twin")

        self.assertEqual(self.lifts(), [])

    def test_a_neighbour_whose_last_run_has_no_end_is_left_alone(self):
        for hours_before in (1, -1):
            with self.subTest(hours_before=hours_before):
                self.recording(hours_before)
                Lap.objects.update(end_time=None)

                self.assertEqual(self.lifts(), ["lift"])

                Activity.objects.all().delete()

    def test_another_users_recording_does_not_count(self):
        self.recording(1, user=get_user_model().objects.create_user("other", "other@example.com"))

        self.assertEqual(self.lifts(), ["lift"])

    def test_a_recording_that_ended_later_does_not_count(self):
        self.recording(1, lasting=timedelta(hours=2))

        self.assertEqual(self.lifts(), ["lift"])

    def test_the_same_local_date_on_another_utc_date(self):
        # 21:00 on 15 January there, the earlier one at 01:00
        self.recording(20, zone="Pacific/Auckland")

        self.assertEqual(self.lifts("Pacific/Auckland"), [])

    def test_the_same_utc_date_on_another_local_date(self):
        # 00:00 on 15 January there, the earlier one at 23:00 the day before
        self.recording(1, zone="Pacific/Pitcairn")

        self.assertEqual(self.lifts("Pacific/Pitcairn"), ["lift"])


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

    def test_nothing_is_guessed_for_a_short_way_up_after_the_run(self):
        self.lift("lift")

        # 150 m along the line: too short a way to match, and too short to tell a ride
        self.assertEqual(self.day_of(VALLEY, SUMMIT, VALLEY, (0, 150, 1560)), [["lift"]])

    def test_climb_on_foot_at_the_end(self):
        self.lift("lift")

        self.assertEqual(self.day_of(VALLEY, SUMMIT, VALLEY, (600, 0, 1580)), [["lift"]])

    def test_a_lift_that_ends_there_is_not_taken(self):
        self.lift("lift")
        self.lift("down here", bottom=(0, -1000), top=(10, -10))

        self.assertEqual(self.day_of(VALLEY, SUMMIT, VALLEY, (0, -600, 1580)), [["lift"]])


class TwoRecordings:
    """A day recorded in two parts, parsed whole: the first stops after its last ride up, the second starts later."""

    # The first one stops at the top, the second one begins there: it has no more than a guess of the ride up
    EARLIER, LATER = (VALLEY, SUMMIT, VALLEY, SUMMIT), (SUMMIT, VALLEY, AWAY)

    def recording(self, name, corners, hours=0):
        recorded = track(*corners)
        points = [replace(point, time=point.time + timedelta(hours=hours)) for point in recorded.points]
        return replace(recorded, points=points, external_id=name)

    def parts(self, earlier=EARLIER, later=LATER):
        return self.recording("earlier", earlier), self.recording("later", later, hours=1)

    def parse(self, recorded, activity=None, user=None):
        with patch("activities.tasks.refresh_badges_task.delay"):
            return process_track(user or self.user, recorded, activity=activity, notify=False, notify_admin=False)

    def rides(self, activity):
        """The names of the lifts, in the order they were ridden, and the stored lift count."""
        activity.refresh_from_db()
        rides = LiftRide.objects.filter(lap__activity=activity).order_by("timestamp", "id")
        return [ride.aerialway.name for ride in rides], activity.num_lift_rides


class RecordedRideTests(TwoRecordings, FallbackTestCase):
    """A ride that one recording holds and the other only guessed stays on the one that recorded it."""

    def setUp(self):
        super().setUp()
        self.lift("lift")

    def both_orders(self, earlier, later):
        """The activities of (earlier, later) once for each order of parsing them."""
        for order in ((0, 1), (1, 0)):
            with self.subTest(first=("earlier", "later")[order[0]]):
                Activity.objects.all().delete()
                cache.clear()
                recordings, parsed = self.parts(earlier, later), {}
                for index in order:
                    parsed[index] = self.parse(recordings[index])
                yield order, recordings, (parsed[0], parsed[1])

    def test_the_ride_stays_on_the_recording_of_the_way_up(self):
        # A badge for the lift count, so that the day which loses its ride loses the badge too
        with patch("activities.badges.LIFT_RIDE_TIERS", ((1, "LIFTS_5_DAY"),)):
            for order, recordings, (earlier, later) in self.both_orders(self.EARLIER, self.LATER):
                for again in (None, 0, 1, 0):
                    if again is not None:
                        self.parse(recordings[again], activity=(earlier, later)[again])
                    self.assertEqual(self.rides(earlier), (["lift", "lift"], 2))
                    self.assertEqual(self.rides(later), ([], 0))
                    badges = ActivityBadge.objects.filter(badge__natural_key="LIFTS_5_DAY")
                    self.assertEqual(list(badges.values_list("activity", flat=True)), [earlier.pk])

    def test_a_guess_of_another_lift_that_ends_there_gives_way_too(self):
        self.lift("longer", bottom=(20, -800), top=(20, 1000))

        for order, recordings, (earlier, later) in self.both_orders(self.EARLIER, self.LATER):
            self.assertEqual(self.rides(earlier), (["lift", "lift"], 2))
            self.assertEqual(self.rides(later), ([], 0))

    def test_the_other_rides_of_the_later_day_stay(self):
        for order, recordings, (earlier, later) in self.both_orders(
            self.EARLIER, (SUMMIT, VALLEY, SUMMIT, *self.LATER[1:])
        ):
            self.assertEqual(self.rides(earlier), (["lift", "lift"], 2))
            self.assertEqual(self.rides(later), (["lift"], 1))

    def test_a_day_that_lost_its_guess_has_a_new_version(self):
        recordings = self.parts()
        later = self.parse(recordings[1])
        version = later.version

        self.parse(recordings[0])

        later.refresh_from_db()
        self.assertEqual(later.version, version + 1)

    def test_the_badges_of_the_day_that_lost_its_guess_are_refreshed(self):
        recordings = self.parts()
        later = self.parse(recordings[1])

        with patch("activities.activity_parser.schedule_badge_refresh") as refresh:
            self.parse(recordings[0])

        refreshed = [call.args[1] for call in refresh.call_args_list]
        self.assertIn(later.start_time, refreshed)

    def test_a_later_one_that_recorded_part_of_the_ride_is_left_out_if_parsed_second(self):
        halfway = (0, 600, 1740)
        earlier_corners, later_corners = (VALLEY, SUMMIT, VALLEY, halfway), (halfway, SUMMIT, VALLEY, AWAY)
        for order, recordings, activities in self.both_orders(earlier_corners, later_corners):
            counts = [self.rides(activity)[1] for activity in activities]
            self.assertEqual(counts, [2, 0] if order[0] == 0 else [1, 1])

    def test_a_later_day_corrected_by_hand_stays(self):
        recordings = self.parts()
        later = self.parse(recordings[1])
        Activity.objects.filter(pk=later.pk).update(manually_modified=True)
        later.refresh_from_db()

        earlier = self.parse(recordings[0])

        self.assertEqual((self.rides(earlier), self.rides(later)), ((["lift"], 1), (["lift"], 1)))
        self.assertEqual(Activity.objects.get(pk=later.pk).version, later.version)

    def test_another_users_day_is_not_touched(self):
        other = get_user_model().objects.create_user("other", "other@example.com")
        theirs = self.parse(self.parts()[1], user=other)

        earlier = self.parse(self.parts()[0])

        self.assertEqual((self.rides(earlier), self.rides(theirs)), ((["lift", "lift"], 2), (["lift"], 1)))


class SecondRecordingGuessTests(TwoRecordings, FallbackTestCase):
    """The later recording starts at the top and only guesses; the earlier one ends in the valley."""

    EARLIER, LATER = (VALLEY, SUMMIT, VALLEY, AWAY), (SUMMIT, VALLEY, AWAY)

    def setUp(self):
        super().setUp()
        self.lift("upper section", bottom=(100, 600), top=SUMMIT[:2])
        self.lift("from the valley", bottom=(0, -800), top=(40, 1000))

    def day(self, order, gap_hours=1):
        Activity.objects.all().delete()
        cache.clear()
        recordings = self.recording("earlier", self.EARLIER), self.recording("later", self.LATER, hours=gap_hours)
        parsed = {index: self.parse(recordings[index]) for index in order}
        return recordings, (parsed[0], parsed[1])

    def test_the_guess_is_the_same_in_both_orders(self):
        for order in ((0, 1), (1, 0)):
            with self.subTest(order=order):
                recordings, (earlier, later) = self.day(order)

                self.assertEqual(self.rides(later), (["upper section"], 1))
                self.parse(recordings[0], activity=earlier)
                self.parse(recordings[1], activity=later)
                self.assertEqual(self.rides(later), (["upper section"], 1))

    def test_at_one_station_a_later_recording_takes_the_longest_too(self):
        self.lift("longest", bottom=(20, -1200), top=SUMMIT[:2])
        for order in ((0, 1), (1, 0)):
            with self.subTest(order=order):
                self.assertEqual(self.rides(self.day(order)[1][1]), (["longest"], 1))

    def test_a_guess_judged_again_gives_the_day_a_new_version(self):
        recorded = self.recording("later", self.LATER, hours=1)
        later = self.parse(recorded)
        self.assertEqual(self.rides(later), (["from the valley"], 1))
        version = later.version

        self.parse(self.recording("earlier", self.EARLIER))

        later.refresh_from_db()
        self.assertEqual((self.rides(later), later.version), ((["upper section"], 1), version + 1))

    def test_a_day_corrected_by_hand_keeps_its_guess(self):
        later = self.parse(self.recording("later", self.LATER, hours=1))
        Activity.objects.filter(pk=later.pk).update(manually_modified=True)

        self.parse(self.recording("earlier", self.EARLIER))

        self.assertEqual(self.rides(later), (["from the valley"], 1))

    def test_another_day_and_another_users_day_keep_their_guess(self):
        other = get_user_model().objects.create_user("other", "other@example.com")
        theirs = self.parse(self.recording("theirs", self.LATER, hours=1), user=other)
        next_day = self.parse(self.recording("next day", self.LATER, hours=25))

        self.parse(self.recording("earlier", self.EARLIER))

        for activity in (theirs, next_day):
            self.assertEqual(self.rides(activity), (["from the valley"], 1))

    def test_a_ride_that_is_not_the_first_guess_is_left_alone(self):
        later = self.parse(self.recording("later", self.LATER, hours=1))
        self.lift("elsewhere", bottom=(900, 0), top=(900, 1000))
        LiftRide.objects.filter(lap__activity=later).update(aerialway=Aerialway.objects.get(name="elsewhere"))

        self.parse(self.recording("earlier", self.EARLIER))

        self.assertEqual(self.rides(later), (["elsewhere"], 1))

    def test_of_recordings_that_start_together_the_shorter_one_is_the_first(self):
        # The longer one starts at the top as well, at the same moment
        longer = self.LATER + (VALLEY,)
        for order in ((0, 1), (1, 0)):
            with self.subTest(order=order):
                Activity.objects.all().delete()
                cache.clear()
                recordings = self.recording("shorter", self.LATER), self.recording("longer", longer)
                parsed = {index: self.parse(recordings[index]) for index in order}

                self.assertEqual(self.rides(parsed[0])[0], ["from the valley"])
                self.assertEqual(self.rides(parsed[1])[0], ["upper section"])


class LockedDayTests(TwoRecordings, TransactionTestCase):
    setUp = LiftRankingTestCase.setUp
    lift, station, node = LiftRankingTestCase.lift, LiftRankingTestCase.station, LiftRankingTestCase.node

    def test_a_day_that_something_else_is_changing_is_not_waited_for(self):
        self.user = get_user_model().objects.create_user("skier", "skier@example.com")
        self.lift("lift")
        recordings = self.parts()
        later = self.parse(recordings[1])
        other = connections.create_connection("default")
        self.addCleanup(other.close)
        other.set_autocommit(False)
        with other.cursor() as cursor:
            cursor.execute("SELECT id FROM activities_activity WHERE id = %s FOR UPDATE", [later.pk])

        try:
            earlier = self.parse(recordings[0])
        finally:
            other.rollback()

        # As if the guess had been parsed first
        self.assertEqual((self.rides(earlier), self.rides(later)), ((["lift"], 1), (["lift"], 1)))


class GuessedLiftTests(EdgeTestCase):
    """Beginners' lifts where the day starts at the top."""

    def test_a_beginners_lift_whose_end_is_nearer_is_not_taken(self):
        self.lift("chair", top=(30, 1060))
        for kind in ("magic_carpet", "rope_tow"):
            with self.subTest(kind=kind):
                beginners = self.lift(kind, bottom=(100, 900), top=(0, 1005), kind=kind)

                self.assertEqual(self.day_of(SUMMIT, VALLEY, AWAY), [["chair"]])

                Activity.objects.all().delete()
                beginners.delete()

    def test_nothing_but_beginners_lifts_gives_none(self):
        self.lift("carpet", kind="magic_carpet")
        self.lift("tow", bottom=(300, 0), top=(20, 1000), kind="rope_tow")

        self.assertEqual(self.day_of(SUMMIT, VALLEY, AWAY), [[]])

    def test_one_that_was_partly_recorded_is_taken(self):
        self.lift("carpet", kind="magic_carpet")

        self.assertEqual(self.day_of((0, 500, 1700), SUMMIT, VALLEY, AWAY), [["carpet"]])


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

    def test_two_rides_after_the_last_run_with_a_gap_between(self):
        down = run("Alpha Upper"), run("Alpha Valley")
        up = lift("Alpha Gondola")

        # The way down between them is not recorded
        rides = self.rides(pause(), *down, pause(), up, gap(900), up, pause())

        self.assertEqual(rides, [["Alpha Gondola"] * 3])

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


class SplitRecordingTests(FallbackTestCase):
    """One day, up and down twice, recorded in two parts."""

    DOWN = run("Alpha Upper"), run("Alpha Valley")
    UP = lift("Alpha Gondola")

    def setUp(self):
        super().setUp()
        build_resort()

    def parts(self, share, lost=30):
        """The recording stops after ``share`` of the second ride up, and the next one begins ``lost`` samples on."""
        before = [pause(), *self.DOWN, pause()]
        with patch.dict(DAYS, {"whole": [*before, self.UP, pause(), *self.DOWN, pause()]}):
            whole = day("whole")
        cut = len(list(_samples(before))) + round(share * (len(list(_samples([self.UP])))))
        return [
            Track(provider="file", external_id=name, points=points, timezone="Europe/Zurich")
            for name, points in (("one", whole.points[:cut]), ("two", whole.points[cut + lost :]))
        ]

    def parse(self, track, activity=None):
        return process_track(self.user, track, activity=activity, notify=False, notify_admin=False)

    def rides(self):
        return LiftRide.objects.count()

    def test_the_ride_counts_once_in_either_order_and_after_parsing_again(self):
        for share in (0.3, 0.5, 0.7, 1.05):
            one, two = self.parts(share)
            for order in ((one, two), (two, one)):
                with self.subTest(share=share, first=order[0].external_id):
                    cache.clear()
                    parsed = {track.external_id: self.parse(track) for track in order}
                    self.assertEqual(self.rides(), 2)
                    for again in (one, two, one):
                        self.parse(again, activity=parsed[again.external_id])
                        self.assertEqual(self.rides(), 2)
                    Activity.objects.all().delete()

    def test_the_first_part_is_only_the_way_up(self):
        later_legs = [pause(), *self.DOWN, pause(), self.UP, pause(), *self.DOWN, pause()]
        with patch.dict(DAYS, {"up": [pause(), self.UP, pause()], "down": later_legs}):
            up, down = day("up"), day("down")
        later = up.duration + timedelta(minutes=10)
        points = [replace(point, time=point.time + later) for point in down.points]
        self.parse(up)
        self.parse(Track(provider="file", external_id="down", points=points, timezone="Europe/Zurich"))

        # The first one has no run and so holds no ride: the lift before the second one's first run counts
        self.assertEqual(self.rides(), 2)
