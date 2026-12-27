"""Which pistes and segments count as ridden: downhill laps only, within a buffer in metres."""

import random
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from itertools import count
from math import cos, radians, sin
from types import SimpleNamespace
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.gis.geos import LineString, MultiLineString, MultiPolygon, Point, Polygon
from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from pyproj import Geod

from activities import activity_parser
from activities.activity_parser import ActivityParser, _lap_line, calc_ridden_segments
from activities.models import ActivityPisteSegment, Lap, PisteRide
from activities.tasks import recompute_activity_segments_task
from osm.geodesy import metric_buffer, utm_srid
from osm.models import Piste, PisteSegment, SkiArea, Way

from .helpers import make_activity
from .regression.resort import lonlat

START = datetime(2026, 1, 15, 9, 0, tzinfo=timezone.utc)

# Megabytes a day with many stops takes to buffer, in a process of its own so that nothing else counts
STOPPING_DAY = """
import random
from django.contrib.gis.geos import LineString, MultiLineString
from osm.geodesy import metric_buffer

def status(key):
    return next(int(line.split()[1]) for line in open("/proc/self/status") if line.startswith(key)) / 1024

random.seed(1)
degree = 1 / 111_320  # of latitude, in metres


def run(stop):
    # Down to the same place, then there for ``stop`` samples, one every 2 s
    xy = [(random.gauss(0, 4), 8.0 * step + random.gauss(0, 4)) for step in range(200)]
    xy += [(random.gauss(0, 4), 1600 + random.gauss(0, 4)) for _ in range(stop)]
    return LineString([(7.5 + x * degree / 0.695, 46.0 + y * degree) for x, y in xy], srid=4326)


runs = [run(150) for _ in range(16)] + [run(900)]  # 5 min each, and one run with half an hour
day = MultiLineString(runs, srid=4326)
metric_buffer(LineString(runs[0].coords[:2], srid=4326), 50)  # what a process loads only once
before = status("VmRSS")
metric_buffer(day, 50)
print(status("VmHWM") - before)
"""


def buffered_whole(geom, metres):
    """The buffer as it is made for a whole geometry at once."""
    buffered = geom.transform(utm_srid(geom.centroid), clone=True).buffer(metres)
    buffered.transform(4326)
    return buffered


def noisy_line(points, x=7.5, seed=1):
    """A line going north, about 8 m per point, with a few metres of noise."""
    noise = random.Random(seed)
    return LineString(
        [(x + noise.gauss(0, 4e-5), 46.0 + 7e-5 * i + noise.gauss(0, 3e-5)) for i in range(points)], srid=4326
    )


class MetricBufferTests(SimpleTestCase):
    def test_distance_is_in_metres_in_every_direction(self):
        geod = Geod(ellps="WGS84")
        lines = {
            90: LineString((7.5, 46.0), (7.5, 46.01), srid=4326),  # north-south, probed to the east
            0: LineString((7.5, 46.0), (7.51, 46.0), srid=4326),  # east-west, probed to the north
        }
        for azimuth, line in lines.items():
            buffered = metric_buffer(line, 50)
            self.assertEqual(buffered.srid, 4326)
            start = line.interpolate_normalized(0.5)
            for distance, inside in ((45, True), (55, False)):
                with self.subTest(azimuth=azimuth, distance=distance):
                    lon, lat, _ = geod.fwd(start.x, start.y, azimuth, distance)
                    self.assertEqual(buffered.contains(Point(lon, lat, srid=4326)), inside)

    def test_input_is_not_changed(self):
        line = LineString((7.5, 46.0), (7.5, 46.01), srid=4326)
        long_lines = MultiLineString(noisy_line(400), noisy_line(10, x=7.6), srid=4326)
        for geom in (line, long_lines):
            coords = geom.coords
            buffered = metric_buffer(geom, 50)
            self.assertEqual((geom.srid, geom.coords, buffered.srid), (4326, coords, 4326))

    def test_a_line_of_up_to_300_points_is_buffered_whole(self):
        for points in (2, 101, 300):
            with self.subTest(points=points):
                line = noisy_line(points)
                self.assertTrue(metric_buffer(line, 50).equals_exact(buffered_whole(line, 50)))

    def test_pieces_cover_the_same_area_as_the_whole(self):
        crossing = LineString([(7.49 + 1e-4 * i, 46.01) for i in range(200)], srid=4326)
        for name, geom in (
            ("long line", noisy_line(3000)),
            ("several lines", MultiLineString(noisy_line(450), noisy_line(60, x=7.5004, seed=2), crossing, srid=4326)),
        ):
            with self.subTest(name):
                whole = buffered_whole(geom, 50)
                self.assertLess(whole.sym_difference(metric_buffer(geom, 50)).area / whole.area, 0.001)

    def test_the_distance_holds_beside_a_cut(self):
        geod = Geod(ellps="WGS84")
        points = [(7.5, 46.0)]
        for _ in range(400):  # 100 m apart, so that a missing step shows as a gap
            points.append(geod.fwd(*points[-1], 0, 100)[:2])
        buffered = metric_buffer(LineString(points, srid=4326), 50)
        for index in (99, 100, 199, 200, 299, 300):
            middle = geod.fwd(*points[index], 0, 50)[:2]
            for distance, inside in ((45, True), (55, False)):
                with self.subTest(after_point=index, distance=distance):
                    probe = Point(*geod.fwd(*middle, 90, distance)[:2], srid=4326)
                    self.assertEqual(buffered.contains(probe), inside)

    def test_lines_on_both_sides_of_a_zone_border(self):
        border = 6.0  # UTM zones 31 and 32
        west = LineString([(border - 0.002 + 5e-6 * i, 46.0) for i in range(401)], srid=4326)
        east = LineString([(border + 5e-6 * i, 46.0) for i in range(401)], srid=4326)

        buffered = metric_buffer(MultiLineString(west, east, srid=4326), 50)

        self.assertEqual(buffered.geom_type, "Polygon")
        for x in (border - 0.0019, border, border + 0.0019):
            with self.subTest(longitude=x):
                self.assertTrue(buffered.contains(Point(x, 46.0003, srid=4326)))

    def test_a_day_with_many_stops_takes_little_memory(self):
        output = subprocess.run(
            [sys.executable, "-c", STOPPING_DAY], cwd=settings.BASE_DIR, capture_output=True, check=True, text=True
        ).stdout
        self.assertLess(float(output.split()[-1]), 60)


def along(start, end, step=20):
    """(x, y) metres every ``step`` m from ``start`` to ``end``, both included."""
    steps = max(1, round(((end[0] - start[0]) ** 2 + (end[1] - start[1]) ** 2) ** 0.5 / step))
    return [tuple(a + (b - a) * i / steps for a, b in zip(start, end)) for i in range(steps + 1)]


class PisteCase(TestCase):
    def setUp(self):
        self.parser = ActivityParser()
        self.osm_ids = count(1)
        user = get_user_model().objects.create_user("skier", "skier@example.com")
        self.activity = make_activity(user, START, "1")
        self.samples = []  # (x, y) metres, one every 2 s

    def piste(self, name, *points, **fields):
        way = Way.objects.create(osm_id=next(self.osm_ids))
        geom = LineString([lonlat(*p) for p in points], srid=4326)
        piste = Piste.objects.create(way=way, name=name, geom=geom, **{"piste_type": "downhill", **fields})
        segment = PisteSegment.objects.create(geom=geom)
        segment.piste.add(piste)
        return piste

    def lap(self, points, ascent=0.0, descent=300.0):
        first = len(self.samples)
        self.samples += points
        start_time = START + timedelta(seconds=2 * first)
        coords = [lonlat(*p) for p in points]
        return Lap.objects.create(
            activity=self.activity,
            lap_index=self.activity.laps.count() + 1,
            geom=LineString(coords, srid=4326),
            start_index_stream=first,
            end_index_stream=len(self.samples) - 1,
            timestamp=start_time,
            start_time=start_time,
            start_position=Point(*coords[0], srid=4326),
            end_position=Point(*coords[-1], srid=4326),
            total_elapsed_time=timedelta(seconds=2 * len(points)),
            total_timer_time=timedelta(seconds=2 * len(points)),
            total_distance=1000,
            total_ascent=ascent,
            total_descent=descent,
        )

    def streams(self):
        latlng = [list(reversed(lonlat(*p))) for p in self.samples]
        return {
            "time": SimpleNamespace(data=[2 * i for i in range(len(latlng))]),
            "latlng": SimpleNamespace(data=latlng),
        }

    def match(self, streams=None):
        self.parser.calc_ridden_segments(self.activity)
        self.parser._process_piste_rides(self.activity, streams)

    def ridden(self):
        rides = PisteRide.objects.filter(lap__activity=self.activity).order_by("timestamp", "id")
        return [ride.piste.name for ride in rides]

    def linked(self):
        links = ActivityPisteSegment.objects.filter(activity=self.activity)
        return sorted(piste.name for link in links for piste in link.piste_segment.piste.all())

    def clear(self):
        """Removes laps, rides and pistes, for the next subtest."""
        Lap.objects.all().delete()
        ActivityPisteSegment.objects.all().delete()
        Piste.objects.all().delete()
        PisteSegment.objects.all().delete()
        self.samples = []


class PisteMatchingTests(PisteCase):
    def test_noisy_run_rides_its_piste_but_not_one_60_m_away(self):
        self.piste("Skied", (0, 1000), (0, 0))
        self.piste("Parallel", (60, 1000), (60, 0))
        rng = random.Random(162)
        self.lap([(x + rng.uniform(-15, 15), y) for x, y in along((0, 1000), (0, 0))])
        self.match()
        self.assertEqual(self.ridden(), ["Skied"])
        self.assertEqual(self.linked(), ["Skied"])

    def test_piste_under_a_ridden_lift_is_not_ridden(self):
        self.piste("Skied", (0, 1000), (0, 0))
        self.piste("Under the lift", (400, 0), (400, 1000))
        self.lap(along((0, 1000), (0, 0)))
        # The activity's line also has the lift ride, which belongs to no lap
        track = along((0, 1000), (0, 0)) + along((400, 0), (400, 1000))
        self.activity.geom = LineString([lonlat(*p) for p in track], srid=4326)
        self.activity.save()
        self.match()
        self.assertEqual(self.ridden(), ["Skied"])
        self.assertEqual(self.linked(), ["Skied"])

    def test_lap_that_climbs_rides_nothing(self):
        self.piste("Climbed", (0, 1000), (0, 0))
        self.lap(along((0, 0), (0, 1000)), ascent=300.0, descent=10.0)
        self.match()
        self.assertEqual(self.ridden(), [])
        self.assertEqual(self.linked(), [])

    def test_no_downhill_lap_clears_old_segment_links(self):
        self.piste("Old", (0, 1000), (0, 0))
        ActivityPisteSegment.objects.create(activity=self.activity, piste_segment=PisteSegment.objects.get())
        self.match()
        self.assertEqual(self.linked(), [])

    def beside_blue(self, **fields):
        """The names ridden by a run along Blue 1, with a second way 20 m beside it."""
        self.piste("Blue 1", (0, 1000), (0, 0))
        self.piste("Lantern", (20, 1000), (20, 0), **fields)
        self.lap(along((0, 1000), (0, 0)))
        self.match()
        ridden = self.ridden()
        self.clear()
        return sorted(ridden)

    def test_only_downhill_pistes_connections_and_fun_parks_are_ridden(self):
        cases = {
            True: ("downhill", "connection", "snow_park", "downhill;sled", "sled; downhill", " Downhill ", "Snow_Park")
            + ("hike;connection", None, ""),
            False: ("sled", "nordic", "skitour", "hike", "playground", "sled;hike", "downhill_bike", "x_downhill"),
        }
        for ridden, types in cases.items():
            for piste_type in types:
                with self.subTest(piste_type=piste_type):
                    expected = ["Blue 1", "Lantern"] if ridden else ["Blue 1"]
                    self.assertEqual(self.beside_blue(piste_type=piste_type), expected)

    def test_freeride_and_backcountry_stay_excluded(self):
        for field in ({"piste_difficulty": "freeride"}, {"piste_grooming": "backcountry"}):
            for piste_type in ("downhill", None):
                with self.subTest(piste_type=piste_type, **field):
                    self.assertEqual(self.beside_blue(piste_type=piste_type, **field), ["Blue 1"])

    def test_other_types_add_no_query(self):
        def queries():
            with CaptureQueriesContext(connection) as context:
                self.parser._process_piste_rides(self.activity)
            return len(context)

        self.piste("Blue 1", (0, 1000), (0, 0))
        self.lap(along((0, 1000), (0, 0)))
        queries()  # so that both counted runs replace a ride
        alone = queries()
        for x, piste_type in enumerate(("sled", "nordic", "hike"), 1):
            self.piste(piste_type, (5 * x, 1000), (5 * x, 0), piste_type=piste_type)

        self.assertEqual(queries(), alone)
        self.assertEqual(self.ridden(), ["Blue 1"])

    def crossing(self, length, angle=90.0, at=0.5, reach=300):
        """A run that crosses a way of ``length`` m from (0, 0) to the north, ``at`` this share of it."""
        y, angle = length * at, radians(angle)
        dx, dy = sin(angle) * reach, cos(angle) * reach
        return self.lap(along((-dx, y + dy), (dx, y - dy)))

    def test_crossing_a_short_way_is_no_ride(self):
        for length in (60, 110, 125):
            for at in (0.1, 0.5, 0.9):
                with self.subTest(length=length, at=at):
                    self.piste("Crossed", (0, length), (0, 0))
                    self.crossing(length, at=at)
                    self.match()
                    self.assertEqual(self.ridden(), [])
                    self.clear()

    def test_crossing_at_an_angle_is_no_ride(self):
        # The run stays near less than half of the way, though near more than a third of it
        self.piste("Crossed", (0, 125), (0, 0))
        self.crossing(125, angle=60.0)
        self.match()
        self.assertEqual(self.ridden(), [])

    def test_passing_a_crossed_way_far_off_in_the_same_run_is_no_ride(self):
        self.piste("Crossed", (0, 110), (0, 0))
        self.lap(
            along((-300, 55), (300, 55))
            + along((300, 55), (200, -100))
            + along((200, -100), (200, 200))  # along the whole way, 200 m off
        )
        self.match()
        self.assertEqual(self.ridden(), [])

    def test_short_way_skied_from_end_to_end_is_a_ride(self):
        rng = random.Random(371)
        for length in (60, 110, 125):
            line = along((0, length + 100), (0, -100), step=10)
            tracks = {
                "clean": line,
                "noisy": [(x + rng.uniform(-15, 15), y + rng.uniform(-15, 15)) for x, y in line],
                "sparse": along((0, length + 100), (0, -100), step=60),
                "against the way's direction": line[::-1],
            }
            for name, points in tracks.items():
                with self.subTest(length=length, track=name):
                    self.piste("Skied", (0, length), (0, 0))
                    self.lap(points)
                    self.match()
                    self.assertEqual(self.ridden(), ["Skied"])
                    self.clear()

    def test_way_joined_and_left_30_m_from_its_ends_is_a_ride(self):
        self.piste("Joined", (0, 125), (0, 0))
        # in from the west, along the middle of the way, out to the east
        self.lap(along((-300, 95), (0, 95)) + along((0, 95), (0, 30)) + along((0, 30), (300, 30)))
        self.match()
        self.assertEqual(self.ridden(), ["Joined"])

    def test_points_far_apart_on_both_sides_of_the_way_are_followed(self):
        # No recorded point is within 50 m: only the line between them runs along the way
        self.piste("Gap", (0, 125), (0, 0))
        self.lap([(0, 300), (0, -200)])
        self.match()
        self.assertEqual(self.ridden(), ["Gap"])

    def test_long_curve_is_a_ride_in_both_directions(self):
        arc = [(500 * sin(radians(a)), 500 * cos(radians(a))) for a in range(0, 181, 15)]
        self.piste("Curve", *arc)
        points = [p for a, b in zip(arc, arc[1:]) for p in along(a, b)]
        for name, track in (("with", points), ("against", points[::-1])):
            with self.subTest(direction=name):
                self.lap(track)
                self.match()
                self.assertEqual(self.ridden(), ["Curve"])
                Lap.objects.all().delete()

    def test_crossed_in_one_run_and_skied_in_another_is_one_ride(self):
        self.piste("Way", (0, 125), (0, 0))
        self.crossing(125)
        second = self.lap(along((0, 300), (0, -200)))
        self.match()
        self.assertEqual([ride.lap for ride in PisteRide.objects.all()], [second])

    def test_crossed_and_later_skied_in_the_same_run_is_one_ride(self):
        self.piste("Way", (0, 125), (0, 0))
        self.lap(
            along((-300, 60), (300, 60))
            + along((300, 60), (300, 300))
            + along((300, 300), (0, 300))
            + along((0, 300), (0, -200))
        )
        self.match()
        self.assertEqual(self.ridden(), ["Way"])

    def test_hairpin_is_a_ride(self):
        # The arms are 40 m apart, closer than the buffer, so a point can be projected onto either
        corners = [(0, 0), (200, 0), (200, 40), (0, 40)]
        self.piste("Hairpin", *corners)
        rng = random.Random(372)
        points = [p for a, b in zip(corners, corners[1:]) for p in along(a, b, step=10)]
        self.lap([(x + rng.uniform(-15, 15), y + rng.uniform(-15, 15)) for x, y in points])
        self.match()
        self.assertEqual(self.ridden(), ["Hairpin"])

    def test_noisy_sparse_run_and_recording_gap_on_the_way_are_rides(self):
        rng = random.Random(373)
        tracks = {
            "noisy and sparse": [(x + rng.uniform(-15, 15), y) for x, y in along((0, 400), (0, -100), step=60)],
            "recording gap": along((0, 400), (0, 150)) + along((0, 20), (0, -100)),
        }
        for name, points in tracks.items():
            with self.subTest(track=name):
                self.piste("Skied", (0, 200), (0, 0))
                self.lap(points)
                self.match()
                self.assertEqual(self.ridden(), ["Skied"])
                self.clear()

    def test_short_way_at_the_end_of_a_run_is_a_ride(self):
        # The stored lap line stops short of the run's last samples, which are on this way
        self.piste("Last", (0, 60), (0, 0))
        lap = self.lap(along((0, 400), (0, 0), step=10))
        lap.geom = _lap_line(self.streams(), lap.start_index_stream, lap.end_index_stream)
        lap.save()
        self.match(self.streams())
        self.assertEqual(self.ridden(), ["Last"])

    def test_timestamps_follow_riding_order(self):
        # Created bottom first, so database order is the reverse of riding order
        self.piste("Lower", (0, 500), (0, 0))
        self.piste("Upper", (0, 1000), (0, 500))
        lap = self.lap(along((0, 1000), (0, 0)))
        self.match(self.streams())
        rides = list(PisteRide.objects.order_by("id"))
        self.assertEqual([ride.piste.name for ride in rides], ["Upper", "Lower"])
        self.assertEqual(rides[0].timestamp, lap.start_time)
        # the first sample within 50 m of the lower piste is at y=540, the 24th of the lap
        self.assertEqual(rides[1].timestamp, lap.start_time + timedelta(seconds=46))

    def test_timestamps_without_streams_count_from_the_lap_start(self):
        self.piste("Upper", (0, 1000), (0, 500))
        self.piste("Lower", (0, 500), (0, 0))
        lap = self.lap(along((0, 1000), (0, 0)))
        self.match()
        self.assertEqual(
            sorted(PisteRide.objects.values_list("timestamp", flat=True)),
            [lap.start_time, lap.start_time + timedelta(seconds=1)],
        )

    def test_segments_without_streams(self):
        self.piste("Skied", (0, 1000), (0, 0))
        self.lap(along((0, 1000), (0, 0)))
        calc_ridden_segments(self.activity)
        self.assertEqual(self.linked(), ["Skied"])

    def legacy_activity(self):
        """An activity with a segment link, parsed before laps had a geometry."""
        piste = self.piste("Old", (0, 1000), (0, 0))
        lap = self.lap(along((0, 1000), (0, 0)))
        Lap.objects.filter(pk=lap.pk).update(geom=None)
        segment = PisteSegment.objects.get()
        return piste, ActivityPisteSegment.objects.create(activity=self.activity, piste_segment=segment)

    def assert_kept(self, link):
        self.assertEqual(list(ActivityPisteSegment.objects.all()), [link])

    def test_recompute_keeps_links_of_laps_without_geometry(self):
        _, link = self.legacy_activity()
        with self.assertLogs("core", level="WARNING") as logs:
            recompute_activity_segments_task([self.activity.id])
        self.assert_kept(link)
        self.assertIn(str(self.activity.id), logs.output[0])

    def test_update_segments_reset_keeps_links_of_laps_without_geometry(self):
        piste, link = self.legacy_activity()
        call_command("update_segments", "--reset")
        self.assert_kept(link)
        self.assertTrue(piste.segments.filter(pk=link.piste_segment_id).exists())

    def test_update_segment_reset_keeps_links_of_laps_without_geometry(self):
        piste, link = self.legacy_activity()
        ring = [lonlat(x, y) for x, y in ((-100, -100), (100, -100), (100, 1100), (-100, 1100), (-100, -100))]
        SkiArea.objects.create(osm_id=900, name="Area", geom=MultiPolygon(Polygon(ring), srid=4326))
        call_command("update_segment", "900", "--reset")
        self.assert_kept(link)
        self.assertTrue(piste.segments.filter(pk=link.piste_segment_id).exists())

    def test_reset_still_rebuilds_links_of_laps_with_geometry(self):
        self.piste("Skied", (0, 1000), (0, 0))
        self.lap(along((0, 1000), (0, 0)))
        old = PisteSegment.objects.get()
        ActivityPisteSegment.objects.create(activity=self.activity, piste_segment=old)
        call_command("update_segments", "--reset")
        self.assertFalse(PisteSegment.objects.filter(pk=old.pk).exists())


def run_through(*corners, step=20):
    """(x, y) metres every ``step`` m from each corner to the next."""
    points = [corners[0]]
    for a, b in zip(corners, corners[1:]):
        points += along(a, b, step)[1:]
    return points


class TraceTests(PisteCase):
    """The figures that a run's match notes on demand are those it went by."""

    def test_a_trace_changes_no_result(self):
        self.piste("Blue 1", (0, 1000), (0, 0))
        self.piste("Red 2", (40, 1000), (40, 0))
        self.piste("Half", (0, 1000), (0, 1700))
        self.piste("Crossed", (0, 500), (60, 500))
        lap = self.lap(along((0, 1050), (0, 0)))
        # What is covered goes by the first line only, also where the followed one is longer
        followed = LineString([lonlat(0, 1700), lonlat(0, 0)], srid=4326)
        trace = {}

        with CaptureQueriesContext(connection) as plain:
            expected = self.parser._pistes_of_run(lap, lap.geom, followed)
        with CaptureQueriesContext(connection) as traced:
            found = self.parser._pistes_of_run(lap, lap.geom, followed, trace)

        self.assertEqual(found, expected)
        self.assertEqual(len(traced), len(plain))
        notes = {piste.name: trace["ways"][piste.pk] for piste in Piste.objects.all()}
        self.assertEqual({name: note.get("reason") for name, note in notes.items()}, {
            "Blue 1": None, "Red 2": "beside", "Half": "share", "Crossed": "crossed",
        })  # fmt: skip
        self.assertAlmostEqual(notes["Half"]["share"], 100 / 700, places=2)
        for piste in Piste.objects.all():
            line = piste.geom.transform(trace["near"].srid, clone=True)
            near = line.intersection(trace["near"])
            with self.subTest(piste.name):
                self.assertAlmostEqual(notes[piste.name]["share"], near.length / line.length, places=9)
                self.assertAlmostEqual(notes[piste.name]["covered"].length, near.length, places=6)

    def test_the_share_is_compared_as_noted(self):
        self.piste("Way", (0, 1000), (0, 0))
        lap = self.lap(along((0, 1000), (0, 300)))  # 75 %
        for percent, kept in ((74, 1), (76, 0)):
            trace = {}
            with self.subTest(percent), mock.patch.object(activity_parser, "PISTE_RIDDEN_PERCENT", percent):
                self.assertEqual(len(self.parser._pistes_of_run(lap, lap.geom, lap.geom, trace)[1]), kept)
                [note] = trace["ways"].values()
                self.assertEqual(note["share"] >= percent / 100, bool(kept))


class PisteBesideTests(PisteCase):
    """One run doesn't count for the piste beside it."""

    def ride(self, *corners):
        self.lap(run_through(*corners))
        self.match()
        return sorted(self.ridden())

    def two(self, *corners, x=40):
        self.piste("Blue 1", (0, 1000), (0, 0))
        self.piste("Red 2", (x, 1000), (x, 0))
        return self.ride(*corners)

    def test_only_the_piste_the_run_was_on(self):
        self.assertEqual(self.two((0, 1000), (0, 0)), ["Blue 1"])
        self.assertEqual(self.linked(), ["Blue 1", "Red 2"])  # segments are another rule

    def test_between_them_both_stay(self):
        self.assertEqual(self.two((20, 1000), (20, 0)), ["Blue 1", "Red 2"])

    def test_from_one_to_the_other_halfway_both_stay(self):
        self.assertEqual(self.two((0, 1000), (0, 500), (40, 500), (40, 0)), ["Blue 1", "Red 2"])

    def test_a_single_piste_35_m_beside_its_line_stays(self):
        self.piste("Blue 1", (0, 1000), (0, 0))
        self.assertEqual(self.ride((35, 1000), (35, 0)), ["Blue 1"])

    def test_the_piste_must_run_beside(self):
        # Bad GPS on the lower one, and one higher up that fits
        self.piste("Upper", (0, 900), (0, 500))
        self.piste("Lower", (0, 400), (0, 0))
        self.assertEqual(self.ride((0, 900), (0, 500), (35, 400), (35, 0)), ["Lower", "Upper"])
        self.clear()
        # Fits, but lies beside less than half of it
        self.piste("Long", (0, 1000), (0, 0))
        self.piste("Below", (35, 400), (35, -300))
        self.assertEqual(self.ride((35, 1000), (35, -300)), ["Below", "Long"])

    def test_a_piste_takes_no_place_if_it_does_not_fit_itself(self):
        # Beside both, 30 m from Blue 1 and 45 m from Red 2: neither is within 25 m of the run
        self.assertEqual(self.two((-30, 1000), (-30, 0), x=15), ["Blue 1", "Red 2"])

    def test_the_other_is_at_least_half_as_long(self):
        for length, expected in ((90, ["Long", "Short"]), (110, ["Short"])):
            with self.subTest(length=length):
                self.piste("Long", (0, 200), (0, 0))
                self.piste("Short", (35, 40 + length), (35, 40))
                self.assertEqual(self.ride((35, 200), (35, 0)), expected)
                self.clear()

    def test_the_other_is_at_least_10_m_nearer(self):
        self.assertEqual(self.two((28, 1000), (28, 0), x=48), ["Blue 1", "Red 2"])  # 8 m
        self.clear()
        self.assertEqual(self.two((30, 1000), (30, 0), x=48), ["Red 2"])  # 12 m

    def test_a_piste_that_was_the_nearer_one_for_a_good_part_stays(self):
        self.assertEqual(self.two((0, 1000), (0, 600), (40, 600), (40, 0)), ["Blue 1", "Red 2"])

    def test_points_up_to_100_m_from_the_piste_are_compared(self):
        # 26 % nearer to Blue 1, but 32 % if the part 60 m from it were left out
        self.assertEqual(self.two((8, 1000), (8, 740), (40, 740), (40, 200), (60, 200), (60, 0)), ["Red 2"])

    def test_only_where_the_two_are_side_by_side(self):
        # The run goes along O, then past the end of the next piste up, a little beside it
        self.piste("Next", (0, 560), (0, 500))
        self.piste("O", (0, 500), (0, 0))
        self.assertEqual(self.ride((28, 530), (28, 505), (0, 495), (0, 0)), ["Next", "O"])

    def test_a_bend_with_many_vertices_does_not_change_the_share(self):
        self.piste("Bend", (0, 1000), *[(0, 100 - i / 2) for i in range(200)], (0, 0))
        self.piste("Red 2", (35, 1000), (35, 0))
        self.assertEqual(self.ride((35, 1000), (35, 100), (0, 100), (0, 0)), ["Red 2"])

    def test_areas_are_left_alone(self):
        self.piste("Area", (0, 500), (0, 0), (-5, 0), (0, 500))
        self.piste("Red 2", (40, 500), (40, 0))
        area, red = Piste.objects.order_by("name")
        run = LineString([(x, y) for x, y in ((0, 500), (0, 0))], srid=4326)
        for x, expected in ((40, [area, red]), (0, [area, red])):
            with self.subTest(x=x):
                track = LineString([lonlat(x, 500), lonlat(x, 0)], srid=4326)
                run = track.transform(32632, clone=True)
                with self.assertNumQueries(0):
                    self.assertEqual(self.parser._without_pistes_beside([area, red], run, 32632), expected)

    def test_a_kept_ride_keeps_its_time(self):
        for with_streams in (True, False):
            with self.subTest(with_streams=with_streams):
                self.piste("Red 2", (40, 1000), (40, 0))
                self.piste("Blue 1", (0, 1000), (0, 0))
                lap = self.lap(run_through((0, 1100), (0, 0)))
                streams = self.streams() if with_streams else None
                red, blue = Piste.objects.order_by("-name")
                expected = {r.piste: r.timestamp for r in self.parser._timed_piste_rides(lap, [red, blue], streams)}

                self.match(streams)

                ride = PisteRide.objects.get()
                self.assertEqual((ride.piste, ride.timestamp), (blue, expected[blue]))
                self.clear()


class SegmentMatchingTests(PisteCase):
    def test_a_segment_covered_only_by_two_runs_together_is_linked(self):
        self.piste("long", (0, 0), (0, -400))
        self.lap(along((0, 0), (0, -220)))
        self.lap(along((0, -180), (0, -400)))

        calc_ridden_segments(self.activity)

        self.assertEqual(ActivityPisteSegment.objects.filter(activity=self.activity).count(), 1)
