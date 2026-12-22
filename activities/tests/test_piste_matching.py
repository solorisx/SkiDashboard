"""Which pistes and segments count as ridden: downhill laps only, within a buffer in metres."""

import random
from datetime import datetime, timedelta, timezone
from itertools import count
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.contrib.gis.geos import LineString, MultiPolygon, Point, Polygon
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from pyproj import Geod

from activities.activity_parser import ActivityParser, calc_ridden_segments
from activities.models import ActivityPisteSegment, Lap, PisteRide
from activities.tasks import recompute_activity_segments_task
from osm.geodesy import metric_buffer
from osm.models import Piste, PisteSegment, SkiArea, Way

from .helpers import make_activity
from .regression.resort import lonlat

START = datetime(2026, 1, 15, 9, 0, tzinfo=timezone.utc)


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
        metric_buffer(line, 50)
        self.assertEqual((line.srid, line.coords[0]), (4326, (7.5, 46.0)))


def along(start, end, step=20):
    """(x, y) metres every ``step`` m from ``start`` to ``end``, both included."""
    steps = max(1, round(((end[0] - start[0]) ** 2 + (end[1] - start[1]) ** 2) ** 0.5 / step))
    return [tuple(a + (b - a) * i / steps for a, b in zip(start, end)) for i in range(steps + 1)]


class PisteMatchingTests(TestCase):
    def setUp(self):
        self.parser = ActivityParser()
        self.osm_ids = count(1)
        user = get_user_model().objects.create_user("skier", "skier@example.com")
        self.activity = make_activity(user, START, "1")
        self.samples = []  # (x, y) metres, one every 2 s

    def piste(self, name, *points):
        way = Way.objects.create(osm_id=next(self.osm_ids))
        geom = LineString([lonlat(*p) for p in points], srid=4326)
        piste = Piste.objects.create(way=way, name=name, geom=geom, piste_type="downhill")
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
