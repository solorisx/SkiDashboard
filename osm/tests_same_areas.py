"""An area without a boundary is the same place as a named polygon around enough of its lifts. Invented rows."""

from datetime import datetime, timedelta, timezone

from django.contrib.gis.geos import MultiPolygon, Polygon
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from activities.tests.regression.resort import lonlat
from osm import history, topology
from osm.models import Aerialway, SkiArea
from osm.same_areas import polygon_of
from osm.tests_area_map import make_lift

IMPORT = datetime(2026, 6, 1, tzinfo=timezone.utc)


def make_polygon(osm_id, west, east, name="Fictive Peak Resort", south=-50, north=1050):
    """An area with a boundary, a box in resort metres."""
    ring = [lonlat(x, y) for x, y in ((west, south), (east, south), (east, north), (west, north), (west, south))]
    return SkiArea.objects.create(osm_id=osm_id, name=name, geom=MultiPolygon(Polygon(ring), srid=4326))


def make_relation(lifts, osm_id=1):
    """An area without a boundary, with ``lifts`` chair lifts side by side, 100 m apart."""
    area = SkiArea.objects.create(osm_id=osm_id, name="Fictive Peak")
    made = []
    for index in range(lifts):
        lift = make_lift(f"Lift {index}", [(index * 100, 0), (index * 100, 1000)], verified_on=IMPORT)
        area.ways.add(lift.way)
        made.append(lift)
    return area, made


def around(count, osm_id=100, **fields):
    """A polygon around the first ``count`` lifts of ``make_relation``."""
    return make_polygon(osm_id, -50, count * 100 - 50, **fields)


class SamePlaceTests(TestCase):
    def setUp(self):
        cache.clear()

    def found(self, area):
        topology.bump()
        return polygon_of([area.pk]).get(area.pk)

    def test_how_many_lifts_it_takes(self):
        cases = [(20, 12, True), (20, 10, True), (20, 9, False), (2, 2, False), (3, 3, True), (6, 3, True)]
        cases += [(7, 3, False), (4, 2, False)]
        for number, (lifts, inside, same) in enumerate(cases):
            with self.subTest(lifts=lifts, inside=inside):
                area, _ = make_relation(lifts, osm_id=number + 1)
                polygon = around(inside)

                self.assertEqual(self.found(area), polygon.pk if same else None)

                SkiArea.objects.all().delete()
                Aerialway.objects.all().delete()

    def test_one_station_inside_is_enough(self):
        area, _ = make_relation(3)
        polygon = make_polygon(100, -50, 250, south=900)

        self.assertEqual(self.found(area), polygon.pk)

    def test_a_polygon_without_a_name_does_not_count(self):
        area, _ = make_relation(5)
        for osm_id, name in ((100, None), (101, ""), (102, "Unnamed area 102")):
            around(5, osm_id=osm_id, name=name)

        self.assertIsNone(self.found(area))

    def test_an_area_with_a_boundary_is_never_led_on(self):
        area, lifts = make_relation(5)
        polygon = around(5)
        other = around(5, osm_id=101)
        polygon.ways.add(*[lift.way for lift in lifts])

        self.assertIsNone(self.found(polygon))
        self.assertIsNone(self.found(other))
        self.assertIsNotNone(self.found(area))

    def test_the_most_lifts_win_then_the_smaller_then_the_lower_id(self):
        area, _ = make_relation(10)
        most = make_polygon(100, -500, 2000, south=-500)
        around(8, osm_id=101)
        self.assertEqual(self.found(area), most.pk)

        smaller = around(10, osm_id=102)
        self.assertEqual(self.found(area), smaller.pk)

        around(10, osm_id=103)
        self.assertEqual(self.found(area), smaller.pk)

    def test_types_that_are_excluded_do_not_count(self):
        area, lifts = make_relation(8)
        polygon = around(3)
        self.assertIsNone(self.found(area))

        for lift, kind in zip(lifts[3:5], ("zip_line", "goods")):
            Aerialway.objects.filter(pk=lift.pk).update(aerialway=kind)

        self.assertEqual(self.found(area), polygon.pk)

    def test_types_that_only_users_leave_out_count(self):
        area, lifts = make_relation(6)
        polygon = around(3)
        Aerialway.objects.filter(pk__in=[lift.pk for lift in lifts[:3]]).update(aerialway="magic_carpet")

        self.assertEqual(self.found(area), polygon.pk)

    def test_lifts_that_are_gone_do_not_count(self):
        area, lifts = make_relation(8)
        polygon = around(3)
        Aerialway.objects.filter(pk__in=[lift.pk for lift in lifts[3:5]]).update(
            verified_on=IMPORT - timedelta(days=300)
        )
        topology.bump()
        self.assertIsNotNone(history.cutoff())

        self.assertEqual(self.found(area), polygon.pk)

    def test_one_query_for_many_areas(self):
        first, _ = make_relation(3)
        second = SkiArea.objects.create(osm_id=2, name="Other")
        polygon = around(3)
        topology.bump()
        history.cutoff()

        with CaptureQueriesContext(connection) as queries:
            found = polygon_of([first.pk, second.pk])

        self.assertEqual(found, {first.pk: polygon.pk})
        self.assertEqual(len([q for q in queries if "osm_skiarea" in q["sql"]]), 1)
