"""Lengths are geodesic metres: the helper, the model saves, the recompute command and the detail page."""

from datetime import datetime, timedelta, timezone as dt_timezone
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiLineString, Point
from django.core.cache import cache
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from activities.models import Activity, Lap, PisteRide
from activities.utils import completeness_cache
from core.models import UserProfile
from osm import topology
from osm.geodesy import line_length_m, utm_srid
from osm.models import Node, Piste, PisteSegment, Way, WayNode

# 0.009 degrees north-south at 46°N: 1000.4 m on WGS84 (1442.4 m in EPSG:3857)
NORTH_SOUTH = LineString((7.0, 46.0), (7.0, 46.009), srid=4326)
# 0.013 degrees east-west at 46°N: 1007.0 m on WGS84
EAST_WEST = LineString((7.0, 46.0), (7.013, 46.0), srid=4326)
# About 400 m on WGS84, 576 m in EPSG:3857
SHORT_RUN = LineString((7.0, 46.0), (7.0, 46.0036), srid=4326)
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "geodesy"}}


def make_way(osm_id, coords):
    """A way with one node per coordinate; repeating the first coordinate last closes it."""
    way = Way.objects.create(osm_id=osm_id)
    nodes = {}
    for sequence, coord in enumerate(coords):
        if coord not in nodes:
            nodes[coord] = Node.objects.create(osm_id=osm_id * 100 + sequence, geom=Point(*coord, srid=4326))
        WayNode.objects.create(way=way, node=nodes[coord], sequence=sequence)
    return way


def make_piste(osm_id, geom, **kwargs):
    return Piste.objects.create(way=make_way(osm_id, geom.coords), geom=geom, **kwargs)


class LineLengthTests(SimpleTestCase):
    def test_north_south_line_is_geodesic(self):
        self.assertAlmostEqual(line_length_m(NORTH_SOUTH), 1000.4, delta=0.5)

    def test_east_west_line_is_geodesic(self):
        self.assertAlmostEqual(line_length_m(EAST_WEST), 1007.0, delta=0.5)

    def test_multi_line_string_sums_its_parts(self):
        geom = MultiLineString(NORTH_SOUTH, EAST_WEST, srid=4326)
        self.assertAlmostEqual(line_length_m(geom), line_length_m(NORTH_SOUTH) + line_length_m(EAST_WEST), places=6)

    def test_empty_or_missing_geometry_has_no_length(self):
        self.assertIsNone(line_length_m(LineString(srid=4326)))
        self.assertIsNone(line_length_m(MultiLineString(srid=4326)))
        self.assertIsNone(line_length_m(None))

    def test_utm_srid(self):
        self.assertEqual(utm_srid(Point(7.5, 46.5, srid=4326)), 32632)
        self.assertEqual(utm_srid(Point(-70.3, -33.3, srid=4326)), 32719)
        self.assertEqual(utm_srid(Point(180, 10, srid=4326)), 32660)


class StoredLengthTests(TestCase):
    def test_piste_stores_geodesic_length(self):
        piste = make_piste(1, NORTH_SOUTH)
        piste.refresh_from_db()
        self.assertAlmostEqual(piste.length, 1000.4, delta=0.5)

    def test_area_piste_stores_no_length(self):
        ring = LineString((7.0, 46.0), (7.001, 46.0), (7.001, 46.001), (7.0, 46.0), srid=4326)
        piste = make_piste(2, ring)
        piste.refresh_from_db()
        self.assertIsNone(piste.length)

    def test_segment_stores_geodesic_length(self):
        segment = PisteSegment.objects.create(geom=EAST_WEST)
        segment.refresh_from_db()
        self.assertAlmostEqual(segment.length, 1007.0, delta=0.5)


@override_settings(CACHES=LOCMEM)
class RecomputePisteLengthsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        self.idle = User.objects.create_user("idle", "idle@example.com", "pw")
        make_activity(self.user)

        self.piste = make_piste(1, NORTH_SOUTH)
        ring = LineString((7.0, 46.0), (7.001, 46.0), (7.001, 46.001), (7.0, 46.0), srid=4326)
        self.area_piste = make_piste(2, ring)
        self.segment = PisteSegment.objects.create(geom=NORTH_SOUTH)
        self.segment.piste.add(self.piste)

        # The stored values from before the fix
        Piste.objects.filter(pk=self.piste.pk).update(length=1442.4)
        Piste.objects.filter(pk=self.area_piste.pk).update(length=500)
        PisteSegment.objects.filter(pk=self.segment.pk).update(length=1442.4)

    def run_command(self, *args):
        out = StringIO()
        call_command("recompute_piste_lengths", *args, stdout=out)
        return out.getvalue()

    def state(self):
        return (
            list(Piste.objects.order_by("pk").values_list("length", "modified_on")),
            list(PisteSegment.objects.order_by("pk").values_list("pk", "length", "modified_on", "piste")),
        )

    def test_dry_run_reports_and_writes_nothing(self):
        before = self.state()
        version = completeness_cache.user_version(self.user.id)

        output = self.run_command("--dry-run")

        self.assertEqual(self.state(), before)
        self.assertEqual(completeness_cache.user_version(self.user.id), version)
        self.assertIn("Pistes: 2 checked, 2 to change, median old/new ratio 1.442", output)
        self.assertIn("Segments: 1 checked, 1 to change, median old/new ratio 1.442", output)

    def test_run_fixes_lengths_and_nothing_else(self):
        pistes, segments = self.state()
        version = completeness_cache.user_version(self.user.id)
        idle_version = completeness_cache.user_version(self.idle.id)

        output = self.run_command()

        new_pistes, new_segments = self.state()
        self.assertAlmostEqual(new_pistes[0][0], 1000.4, delta=0.5)
        self.assertIsNone(new_pistes[1][0])
        self.assertAlmostEqual(new_segments[0][1], 1000.4, delta=0.5)
        self.assertEqual([row[1] for row in new_pistes], [row[1] for row in pistes])
        self.assertEqual([(r[0], r[2], r[3]) for r in new_segments], [(r[0], r[2], r[3]) for r in segments])
        self.assertNotEqual(completeness_cache.user_version(self.user.id), version)
        self.assertEqual(completeness_cache.user_version(self.idle.id), idle_version)
        self.assertIn("Pistes: 2 checked, 2 changed", output)

    def test_the_map_version_changes_except_after_a_dry_run(self):
        before = topology.map_version()
        self.run_command("--dry-run")
        self.assertEqual(topology.map_version(), before)
        self.run_command()
        self.assertNotEqual(topology.map_version(), before)

    def test_the_map_version_changes_when_the_run_raises(self):
        before = topology.map_version()
        with patch("core.management.commands.recompute_piste_lengths.line_length_m", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.run_command()
        self.assertNotEqual(topology.map_version(), before)

    def test_second_run_changes_nothing(self):
        self.run_command()
        before = self.state()

        output = self.run_command()

        self.assertEqual(self.state(), before)
        self.assertIn("Pistes: 2 checked, 0 changed", output)
        self.assertIn("Segments: 1 checked, 0 changed", output)


def make_activity(user):
    when = datetime(2025, 1, 15, 12, 0, tzinfo=dt_timezone.utc)
    return Activity.objects.create(
        user=user,
        name="Ski day",
        strava_id=user.id,
        timestamp=when,
        start_time=when,
        total_elapsed_time=timedelta(hours=1),
        total_timer_time=timedelta(hours=1),
        total_distance=1000,
        start_position=Point(7.0, 46.0, srid=4326),
        geom=LineString((7.0, 46.0), (7.0, 46.01), srid=4326),
        sport_profile_name="AlpineSki",
    )


class DetailPagePisteListTests(TestCase):
    def test_only_pistes_longer_than_500_true_metres_are_listed(self):
        user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.create(user=user, profile_confirmed=True)
        activity = make_activity(user)
        lap = Lap.objects.create(
            activity=activity,
            lap_index=1,
            timestamp=activity.start_time,
            start_time=activity.start_time,
            start_position=Point(7.0, 46.0, srid=4326),
            end_position=Point(7.0, 46.01, srid=4326),
            total_elapsed_time=timedelta(minutes=5),
            total_timer_time=timedelta(minutes=5),
            total_distance=1000,
        )
        long_run = make_piste(1, NORTH_SOUTH, name="Long Run")
        short_run = make_piste(2, SHORT_RUN, name="Short Run")
        for piste in (long_run, short_run):
            PisteRide.objects.create(lap=lap, piste=piste, timestamp=activity.start_time)

        self.client.force_login(user)
        response = self.client.get(reverse("activity_detail", args=[activity.id]))

        listed = {ride.piste.name: ride.length_meters for ride in response.context["piste_rides"]}
        self.assertEqual(listed, {"Long Run": 1000})
