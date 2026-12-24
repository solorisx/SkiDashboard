"""Lift matching where the plain station-to-station match is not enough: first lap, fallbacks, graph, exceptions."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model

from activities.activity_parser import _ride_samples
from activities.ingest.track import Track, TrackPoint, track_to_streams
from activities.models import Activity, LiftRide
from osm.models import Aerialway, Station, Way, WayNode

from .regression.resort import build_resort, lonlat
from .regression.tracks import DAYS, day, lift, pause, run
from .test_lift_ranking import BOTTOM, TOP, LiftRankingTestCase, point, ride_along

START = datetime(2026, 1, 15, 8, 0, tzinfo=timezone.utc)
REPLACED_OSM_ID, REPLACEMENT_OSM_ID = 29258980, 20011874


def names(lifts):
    return [lift.name for lift in lifts]


class FallbackTestCase(LiftRankingTestCase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user("skier", "skier@example.com")

    def bare_lift(self, name, *corners, kind="chair_lift"):
        """A lift without stations along ``corners``."""
        way = Way.objects.create(osm_id=next(self.osm_ids))
        for sequence, xy in enumerate(corners):
            WayNode.objects.create(way=way, node=self.node(xy), sequence=sequence)
        return Aerialway.objects.create(way=way, aerialway=kind, name=name)

    def lift_rides(self, track):
        """(lift name, uphill, timestamp) per lap of a day, without the steps that follow the lift matching."""
        streams = track_to_streams(track)
        lon, lat = track.points[0].lon, track.points[0].lat
        activity = Activity.objects.create(
            user=self.user,
            name="Day",
            timestamp=track.start_time,
            start_time=track.start_time,
            total_elapsed_time=track.duration,
            total_timer_time=track.duration,
            total_distance=0,
            start_position=f"SRID=4326;POINT({lon} {lat})",
            sport_profile_name="AlpineSki",
        )
        self.parser.split_activity(activity, streams)
        self.parser._process_lift_rides(activity, streams)
        rides = LiftRide.objects.order_by("timestamp", "id")
        return [
            [(ride.aerialway.name, ride.uphill, ride.timestamp) for ride in rides.filter(lap=lap)]
            for lap in activity.laps.order_by("lap_index")
        ]


def track(*corners, per_leg=60):
    """A day through (x, y, altitude) corners, one sample every 2 s."""
    points = []
    for a, b in zip(corners, corners[1:]):
        for step in range(per_leg):
            x, y, altitude = (p + step / per_leg * (q - p) for p, q in zip(a, b))
            lon, lat = lonlat(x, y)
            points.append(TrackPoint(START + timedelta(seconds=2 * len(points)), lat, lon, altitude))
    return Track(provider="file", external_id="t", points=points, timezone="UTC")


class FirstLapTests(FallbackTestCase):
    def test_day_starting_in_the_valley_follows_the_track(self):
        # The other lift's top is nearer to the start of the first run
        self.lift("other", bottom=(1500, 0), top=(20, 1040))
        self.lift("ridden")

        laps = self.lift_rides(track((0, 0, 1500), (0, 1000, 1900), (20, 1035, 1905), (0, 0, 1500)))

        self.assertEqual(laps, [[("ridden", True, START)]])

    def test_parallel_first_lifts_are_ranked_by_the_ride(self):
        self.lift("west", via=[(-60, 500)])
        self.lift("east", via=[(60, 500)])

        laps = self.lift_rides(track((0, 0, 1500), (60, 500, 1700), (0, 1000, 1900), (0, 0, 1500)))

        self.assertEqual([[ride[:2] for ride in rides] for rides in laps], [[("east", True)]])

    def test_day_starting_at_the_top_has_the_first_lift(self):
        self.lift("lift")

        laps = self.lift_rides(track((0, 1000, 1900), (0, 0, 1500), (0, 1000, 1900), (0, 0, 1500)))

        self.assertEqual([[ride[:2] for ride in rides] for rides in laps], [[("lift", True)], [("lift", True)]])

    def test_recording_that_starts_on_the_lift(self):
        # 500 m from both stations, with a tower nearby
        self.lift("ridden", via=[(0, 500)])

        laps = self.lift_rides(track((0, 480, 1700), (0, 1000, 1900), (0, 0, 1500)))

        self.assertEqual(laps, [[("ridden", True, START)]])

    def test_recording_that_starts_away_from_the_lift(self):
        # 600 m from the bottom station: nothing connects the start with the top
        self.lift("ridden")

        laps = self.lift_rides(track((600, 0, 1500), (0, 0, 1500), (0, 1000, 1900), (0, 0, 1500)))

        self.assertEqual(laps, [[("ridden", True, START)]])

    def test_samples_before_the_first_lap(self):
        streams = track_to_streams(track((0, 0, 1500), (0, 1000, 1900), per_leg=20))
        lap = type("Lap", (), {"start_index_stream": 10})

        samples = _ride_samples(streams, None, lap)

        self.assertEqual(len(samples), 11)
        self.assertAlmostEqual(samples[0][1], lonlat(0, 0)[1])


class NodeFallbackTests(FallbackTestCase):
    def closest(self, xy, **kwargs):
        return self.parser.get_closest_aerialways(point(xy), use_nodes=True, **kwargs)

    def test_lifts_within_the_distance_nearest_first(self):
        self.bare_lift("far", (90, 0), (90, 1000))
        self.bare_lift("near", (30, 0), (30, 1000))
        self.bare_lift("beyond", (110, 0), (110, 1000))

        self.assertEqual(names(self.closest((0, 0), max_distance=100)), ["near", "far"])
        self.assertEqual(
            self.parser.get_closest_aerialway(point((0, 0)), max_distance=100, use_nodes=True).name, "near"
        )

    def test_nothing_beyond_the_distance(self):
        self.bare_lift("beyond", (110, 0), (110, 1000))

        self.assertEqual(names(self.closest((0, 0), max_distance=100)), [])
        self.assertIsNone(self.parser.get_closest_aerialway(point((0, 0)), max_distance=100, use_nodes=True))

    def test_equal_distances_go_to_the_lowest_id(self):
        for use_nodes in (True, False):
            first = self.lift("first")
            self.lift("second")
            Aerialway.objects.filter(pk=first.pk).update(name="first")  # moves the row behind the second one
            with self.subTest(use_nodes=use_nodes):
                found = self.parser.get_closest_aerialways(point(BOTTOM), use_nodes=use_nodes)
                self.assertEqual(names(found), ["first", "second"])
            Aerialway.objects.all().delete()

    def test_excluded_types_are_left_out(self):
        self.bare_lift("goods", (0, 0), (0, 1000), kind="goods")

        self.assertEqual(names(self.closest((0, 0))), [])

    def test_the_operation_always_ends(self):
        self.bare_lift("lift", (0, 0), (0, 1000))
        for xy in ((0, 0), (5000, 0)):
            for use_nodes in (True, False):
                with self.subTest(xy=xy, use_nodes=use_nodes):
                    self.parser.get_closest_aerialways(point(xy), use_nodes=use_nodes)
                    self.assertEqual(self.parser.profiler.current_operations, {})
        with self.assertRaises(ValueError):
            self.parser.get_closest_aerialways(point((0, 0)), bottom_only=True, top_only=True)
        self.assertEqual(self.parser.profiler.current_operations, {})

    def test_lift_without_stations_is_found_by_its_line(self):
        self.bare_lift("bare", BOTTOM, TOP)

        found = self.parser.get_aerialways(point(BOTTOM), point(TOP))
        self.assertEqual([(lift.name, uphill) for lift, uphill in found], [("bare", True)])

    def test_lift_near_one_end_only_is_not_ridden(self):
        self.bare_lift("passing", (-1000, 0), (50, 0), (1000, 0))

        self.assertEqual(self.parser.get_aerialways(point(BOTTOM), point(TOP)), [])
        self.assertEqual(self.parser.get_aerialways(point(TOP), point(BOTTOM)), [])

    def test_climb_on_foot_past_a_tower_has_no_lift(self):
        self.bare_lift("passing", (-1000, 0), (50, 0), (1000, 0))

        laps = self.lift_rides(track((0, 0, 1500), (0, 1000, 1900), (0, 0, 1500)))

        self.assertEqual(laps, [[]])

    def test_nearest_lift_that_reaches_the_other_end_wins(self):
        self.bare_lift("passing", (-1000, 0), (10, 0), (1000, 0))
        self.bare_lift("ridden", (60, 0), (60, 1000))

        self.assertEqual([lift.name for lift, _ in self.parser.get_aerialways(point(BOTTOM), point(TOP))], ["ridden"])


class StationFallbackTests(FallbackTestCase):
    """One end of the ride has stations nearby, the other has none within 250 m."""

    def found(self, start, end):
        return [lift.name for lift, _ in self.parser.get_aerialways(point(start), point(end))]

    def test_lift_that_ends_400_m_away_is_ignored(self):
        self.lift("lift")

        self.assertEqual(self.found(BOTTOM, (0, 1400)), [])
        self.assertEqual(self.found((0, 1400), BOTTOM), [])

    def test_lift_passing_the_end_without_stations_is_ignored(self):
        self.lift("lift")
        self.bare_lift("passing", (-1000, 1500), (50, 1500), (1000, 1500))

        self.assertEqual(self.found(BOTTOM, (0, 1500)), [])
        self.assertEqual(self.found((0, 1500), BOTTOM), [])

    def test_lift_with_a_node_near_the_other_end_is_found(self):
        self.lift("lift", via=[(0, 500)])
        self.lift("elsewhere", top=(3000, 1000))

        self.assertEqual(self.found(BOTTOM, (0, 400)), ["lift"])
        self.assertEqual(self.found((0, 600), BOTTOM), ["lift"])


class GraphOrderTests(LiftRankingTestCase):
    MID = (0, 600)

    def three_stations(self, altitudes=(None, None, None), with_line=True):
        """Stations created top, bottom, mid; the line runs from bottom to top."""
        top, bottom, mid = (
            self.station(xy, kind) for xy, kind in ((TOP, "top"), (BOTTOM, "bottom"), (self.MID, "mid"))
        )
        for station, altitude in zip((top, bottom, mid), altitudes):
            Station.objects.filter(pk=station.pk).update(altitude=altitude)
        lift = self.lift("lift", via=[(20, 300), (10, 610)], with_line=with_line)
        lift.station_nodes.add(mid)
        return lift

    def joined(self):
        graph = self.parser.build_lift_graph(point(BOTTOM))
        return {frozenset((a.station, b.station)) for a, edges in graph.items() for _, b, lift in edges if lift}

    EXPECTED = {frozenset(("bottom", "mid")), frozenset(("mid", "top"))}

    def test_stations_are_joined_along_the_line(self):
        self.three_stations()

        self.assertEqual(self.joined(), self.EXPECTED)

    def test_without_a_line_they_are_joined_by_altitude(self):
        self.three_stations(altitudes=(2000, 1500, 1800), with_line=False)

        self.assertEqual(self.joined(), self.EXPECTED)

    def test_one_lift_over_two_legs_is_one_ride(self):
        self.three_stations()
        self.lift("upper", bottom=TOP, top=(0, 2500))

        found = self.parser.get_aerialways(point(BOTTOM), point((0, 2500)))

        self.assertEqual(names(lift for lift, _ in found), ["lift", "upper"])


class LegScoringTests(LiftRankingTestCase):
    def test_parallel_lifts_on_a_short_leg_are_ranked_by_that_leg(self):
        bottom, junction, saddle, summit = (0, -1500), (0, 0), (0, 400), (2000, 300)
        self.lift("lower", bottom=bottom, top=junction)
        self.lift("west", bottom=junction, top=saddle, via=[(-50, 200)])
        self.lift("east", bottom=junction, top=saddle, via=[(50, 200)])
        # Most samples are on this lift; all of them are nearer to the east lift
        self.lift("upper", bottom=saddle, top=summit)

        for name, x in (("west", -50), ("east", 50)):
            ride = ride_along(bottom, junction, per_leg=8) + ride_along(junction, (x, 200), saddle, per_leg=3)
            ride += ride_along(saddle, summit, per_leg=16)
            with self.subTest(ride=name):
                found = self.parser.get_aerialways(point(bottom), point(summit), ride=ride)
                self.assertEqual(names(lift for lift, _ in found), ["lower", name, "upper"])


class ExceptionTests(FallbackTestCase):
    def setUp(self):
        super().setUp()
        self.original = self.lift("original")
        self.original.way.osm_id = REPLACED_OSM_ID
        self.original.way.save()
        self.day = track((0, 0, 1500), (0, 1000, 1900), (0, 0, 1500))

    def test_missing_replacement_keeps_the_lift_and_warns(self):
        with self.assertLogs("core", "WARNING") as logs:
            laps = self.lift_rides(self.day)

        self.assertEqual([[ride[0] for ride in rides] for rides in laps], [["original"]])
        warning = next(line for line in logs.output if "replacement" in line)
        self.assertNotRegex(warning, r"\d")

    def test_replacement_is_used_when_present(self):
        replacement = self.lift("replacement", bottom=(3000, 0), top=(3000, 1000))
        replacement.way.osm_id = REPLACEMENT_OSM_ID
        replacement.way.save()

        self.assertEqual(self.parser.apply_exceptions(self.original), replacement)


class SyntheticDayTests(FallbackTestCase):
    """The first lap on the regression resort, with noise."""

    def test_first_lift(self):
        build_resort()
        leg = [pause(), lift("Bravo West"), pause(), run("Bravo Blue"), pause()]
        with patch.dict(DAYS, {"valley": leg}):
            laps = self.lift_rides(day("valley"))

        self.assertEqual([[ride[:2] for ride in rides] for rides in laps], [[("Bravo West", True)]])
