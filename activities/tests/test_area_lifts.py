"""The lifts of a ski area whose lifts have no stored geometry: their way nodes are matched to the boundary."""

from django.contrib.auth.models import User
from django.contrib.gis.geos import MultiPolygon, Point, Polygon
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from activities.utils import completeness, completeness_cache
from core.models import UserProfile
from osm import history
from osm.area_map import members
from osm.models import Aerialway, Node, SkiArea, Station, Way, WayNode

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "area-lifts"}}


def square(west, south, east, north):
    return Polygon.from_bbox((west, south, east, north))


@override_settings(CACHES=LOCMEM)
class AreaLiftTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        self.area = self._area(1, MultiPolygon(square(7.0, 46.0, 8.0, 47.0)))
        self.osm_id = 0

    def _area(self, osm_id, geom):
        geom.srid = 4326
        return SkiArea.objects.create(osm_id=osm_id, name=f"Area {osm_id}", geom=geom)

    def _lift(self, *points, kind="chair_lift", sequences=None):
        self.osm_id += 1
        way = Way.objects.create(osm_id=self.osm_id)
        nodes = {}
        for sequence, point in zip(sequences or range(len(points)), points):
            if point not in nodes:
                self.osm_id += 1
                nodes[point] = Node.objects.create(osm_id=self.osm_id, geom=Point(*point, srid=4326))
            WayNode.objects.create(way=way, node=nodes[point], sequence=sequence)
        return Aerialway.objects.create(aerialway=kind, name=f"Lift {way.osm_id}", way=way)

    def _lifts(self, area=None, user=None):
        lifts = completeness.get_available_lifts_in_ski_area(
            area or self.area, user=user, include_ridden_fallback=False, raise_errors=True
        )
        return set(lifts.values_list("pk", flat=True))

    def test_every_lift_of_a_large_area_counts(self):
        inside = {self._lift((7.001, 46.1 + n / 1000), (7.1, 46.1 + n / 1000)).pk for n in range(120)}
        self._lift((7.2, 46.2), (7.3, 46.3), kind="goods")
        self._lift((7.2, 46.2), (7.3, 46.3), kind="magic_carpet")
        self._lift((9.0, 46.2), (9.1, 46.3))

        self.assertEqual(self._lifts(), inside)

    def test_user_exclusions_and_lifts_without_a_type(self):
        untyped = self._lift((7.1, 46.1), (7.2, 46.2), kind="")
        carpet = self._lift((7.1, 46.1), (7.2, 46.2), kind="magic_carpet")
        self._lift((7.1, 46.1), (7.2, 46.2))
        UserProfile.objects.create(user=self.user, excluded_lift_types=["chair_lift"])

        self.assertEqual(self._lifts(user=self.user), {untyped.pk, carpet.pk})

    def test_query_count_does_not_grow_with_the_lifts(self):
        def queries():
            with CaptureQueriesContext(connection) as context:
                self._lifts()
            return len(context)

        self._lift((7.1, 46.1), (7.2, 46.2))
        history.cutoff()  # read once, then cached: as in every request but the first after an import
        one = queries()
        for _ in range(119):
            self._lift((7.1, 46.1), (7.2, 46.2))

        self.assertEqual(queries(), one)

    def _triangle(self):
        """An area whose bounding box has a corner outside it, for nodes that only make a lift a candidate."""
        ring = [(10.0, 10.0), (11.0, 10.0), (10.0, 11.0), (10.0, 10.0)]
        return self._area(2, MultiPolygon(Polygon(ring)))

    def test_line_follows_the_node_order(self):
        area = self._triangle()
        corner, north_west, south_east = (10.9, 10.9), (9.5, 11.5), (11.5, 9.0)
        # Joined north west to south east the line crosses the area, through the corner it passes it by
        crossing = self._lift(north_west, corner, south_east, sequences=[1, 0, 2])
        passing = self._lift(corner, north_west, south_east, sequences=[1, 0, 2])

        lifts = self._lifts(area)

        self.assertIn(crossing.pk, lifts)
        self.assertNotIn(passing.pk, lifts)

    def test_one_node_way_does_not_count(self):
        self._lift((7.1, 46.1))

        self.assertEqual(self._lifts(), set())

    def test_closed_way_is_a_line(self):
        area = self._triangle()
        ring = [(9.0, 9.0), (12.0, 9.0), (10.9, 10.9), (9.0, 12.0), (9.0, 9.0)]
        around = self._lift(*ring)
        crossing = self._lift((9.5, 10.2), (10.5, 10.2), (10.5, 10.3), (9.5, 10.2))

        lifts = self._lifts(area)

        self.assertNotIn(around.pk, lifts)
        self.assertIn(crossing.pk, lifts)

    def test_two_part_boundary(self):
        area = self._area(2, MultiPolygon(square(10.0, 10.0, 11.0, 11.0), square(13.0, 10.0, 14.0, 11.0)))
        west = self._lift((10.2, 10.5), (10.4, 10.5))
        east = self._lift((13.2, 10.5), (13.4, 10.5))
        self._lift((11.5, 10.5), (12.5, 10.5))

        self.assertEqual(self._lifts(area), {west.pk, east.pk})

    def test_overlapping_boundary_parts(self):
        area = self._area(2, MultiPolygon(square(10.0, 10.0, 12.0, 12.0), square(11.0, 11.0, 13.0, 13.0)))
        # Several lifts: Postgres switches to another point-in-area test once it has seen the boundary twice
        overlap = {self._lift((11.1 + n / 10, 11.2), (11.1 + n / 10, 11.8)).pk for n in range(6)}

        self.assertEqual(self._lifts(area), overlap)

    def test_boundary_way_of_an_area_without_geometry(self):
        way = Way.objects.create(osm_id=9000)
        for sequence, point in enumerate([(7.0, 46.0), (8.0, 46.0), (8.0, 47.0), (7.0, 47.0), (7.0, 46.0)]):
            node, _ = Node.objects.get_or_create(osm_id=9001 + sequence % 4, defaults={"geom": Point(*point)})
            WayNode.objects.create(way=way, node=node, sequence=sequence)
        area = SkiArea.objects.create(osm_id=2, name="Boundary", way=way)
        lift = self._lift((7.1, 46.1), (7.2, 46.2))

        self.assertEqual(self._lifts(area), {lift.pk})

    def test_includes_every_lift_the_map_shows(self):
        lift = self._lift((7.1, 46.1), (7.2, 46.2))
        node = lift.way.nodes.first()
        lift.station_nodes.add(Station.objects.create(node=node))

        shown = set(members([self.area.pk]).lifts[self.area.pk])

        self.assertEqual(shown, {lift.pk})
        self.assertLessEqual(shown, self._lifts())

    def test_results_of_the_previous_format_are_not_served(self):
        self._lift((7.1, 46.1), (7.2, 46.2))
        stale = f"completeness_{self.user.id}_v4.{completeness_cache.user_version(self.user.id)}_{self.area.id}"
        cache.set(stale, {"total_available": 100}, 60)

        result = completeness.calculate_ski_area_completeness(self.user, self.area)

        self.assertEqual(result["total_available"], 1)


class AreaLiftJitTests(TransactionTestCase):
    """Without an outer test transaction, so the setting has to end with the lookup's own."""

    def test_jit_is_off_for_the_lookup_only(self):
        def jit():
            with connection.cursor() as cursor:
                cursor.execute("SHOW jit")
                return cursor.fetchone()[0]

        area = SkiArea.objects.create(osm_id=1, name="Area", geom=MultiPolygon(square(7.0, 46.0, 8.0, 47.0), srid=4326))
        during = []

        def watch(execute, sql, params, many, context):
            if sql == completeness.LIFTS_IN_BOUNDARY_SQL:
                during.append(jit())
            return execute(sql, params, many, context)

        before = jit()
        with connection.execute_wrapper(watch):
            completeness._find_lifts_by_constructed_geometry(area, area.geom, raise_errors=True)

        self.assertEqual((before, during, jit()), ("on", ["off"], "on"))
