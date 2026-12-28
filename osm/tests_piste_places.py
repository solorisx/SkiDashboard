"""What a piste without name and number is called after (``osm.piste_places``)."""

import math

from django.contrib.gis.geos import Point
from django.db import connection
from django.test.utils import CaptureQueriesContext

from osm import piste_places
from osm.models import Aerialway, Node, Piste, Station, Way, WayNode
from osm.tests_area_map import _osm_ids
from osm.tests_piste_groups import CUTOFF, GONE, Base, line_piste, position

TOP = (0, 1000)  # metres from the area's corner: the lifts of most tests end here
BOTTOM = (0, 0)


def make_lift(area, points, name="Sonnbahn", tags=("", ""), altitudes=(None, None), stations=True, **fields):
    """A lift along ``points`` in metres, with a station at each end that has a tag (or ``stations``)."""
    way = Way.objects.create(osm_id=next(_osm_ids))
    nodes = [
        Node.objects.create(osm_id=next(_osm_ids), geom=Point(*position(area, *point), srid=4326)) for point in points
    ]
    for sequence, node in enumerate(nodes):
        WayNode.objects.create(way=way, node=node, sequence=sequence)
    lift = Aerialway.objects.create(way=way, name=name, **{"aerialway": "chair_lift", **fields})
    if stations:
        for node, tag, altitude in zip((nodes[0], nodes[-1]), tags, altitudes):
            if tag is not None:
                lift.station_nodes.add(Station.objects.create(node=node, station=tag or None, altitude=altitude))
    return lift


class PlacesTestCase(Base):
    def setUp(self):
        super().setUp()
        self.area = self.make_area()

    def run_down(self, start, end, name=None, **fields):
        return line_piste(self.area, [start, end], name, **fields)

    def lift(self, points=(BOTTOM, TOP), **kwargs):
        return make_lift(self.area, points, **kwargs)

    def place(self, *ways, cutoff=None):
        """(kind, lift name) of one piste of the ways, None without an entry."""
        found = piste_places.places({1: [way.pk for way in ways]}, cutoff).get(1)
        return found and (found.kind, found.lift)


class Rule(PlacesTestCase):
    def test_from_the_lift_whose_top_is_at_the_start(self):
        self.lift()
        self.assertEqual(self.place(self.run_down((140, 1000), (900, 0))), ("from", "Sonnbahn"))

    def test_150_metres_and_no_more(self):
        self.lift()
        self.assertEqual(self.place(self.run_down((148, 1000), (900, 0))), ("from", "Sonnbahn"))
        self.assertEqual(self.place(self.run_down((153, 1000), (900, 0))), ("near", "Sonnbahn"))

    def test_to_the_lift_whose_bottom_is_at_the_end(self):
        self.lift()
        self.assertEqual(self.place(self.run_down((900, 900), (100, 0))), ("to", "Sonnbahn"))

    def test_from_goes_before_a_nearer_to(self):
        self.lift(name="Upper")
        self.lift([(2000, 0), (2000, 500)], name="Lower")
        self.assertEqual(self.place(self.run_down((120, 1000), (2001, 0))), ("from", "Upper"))

    def test_top_and_bottom_are_not_the_same(self):
        """A start at the bottom and an end at the top of a lift are only near it."""
        self.lift()
        self.assertEqual(self.place(self.run_down((10, 0), (10, 1000))), ("near", "Sonnbahn"))

    def test_near_a_lift_within_500_metres_of_start_or_end(self):
        self.lift()
        self.assertEqual(self.place(self.run_down((495, 1000), (900, 400))), ("near", "Sonnbahn"))
        self.assertEqual(self.place(self.run_down((900, 400), (495, 0))), ("near", "Sonnbahn"))
        self.assertEqual(self.place(self.run_down((505, 1000), (900, 400))), (None, None))

    def test_the_station_tags_and_altitudes_go_before_the_direction_of_the_way(self):
        start = self.run_down((10, 0), (900, 0))
        for kwargs in ({"tags": ("top", "bottom")}, {"altitudes": (2000, 1500)}):
            with self.subTest(kwargs):
                lift = self.lift(**kwargs)
                self.assertEqual(self.place(start), ("from", "Sonnbahn"))
                lift.delete()

    def test_a_lift_with_one_station_has_the_end_that_the_tag_says(self):
        for tag, expected in (("top", "from"), ("bottom", "near"), ("", "near")):
            with self.subTest(tag):
                lift = self.lift([TOP, (0, 2000)], tags=(tag, None))
                self.assertEqual(self.place(self.run_down((10, 1000), (900, 0))), (expected, "Sonnbahn"))
                lift.delete()

    def test_the_nearest_lift_and_of_two_as_near_the_older(self):
        self.lift([BOTTOM, (90, 1000)], name="Far")
        self.lift([BOTTOM, (20, 1000)], name="First")
        self.lift([BOTTOM, (20, 1000)], name="Second")
        self.assertEqual(self.place(self.run_down((0, 1000), (900, 0))), ("from", "First"))

    def test_a_junction_of_the_piste_is_neither_start_nor_end(self):
        self.lift([(0, 0), (500, 500)], name="Middle")
        upper, lower = self.run_down((900, 1000), (500, 500)), self.run_down((500, 500), (900, 0))
        self.assertEqual(self.place(upper), ("near", "Middle"))
        self.assertEqual(self.place(upper, lower), (None, None))

    def test_a_fork_starts_where_both_of_its_ways_do(self):
        self.lift([(0, 0), (500, 500)], name="Middle")
        ways = self.run_down((500, 500), (900, 0)), self.run_down((500, 500), (1200, 0))
        self.assertEqual(self.place(*ways), ("from", "Middle"))

    def test_lifts_without_a_name_excluded_or_gone_are_never_named(self):
        for name in (None, "", " ", "Unnamed aerialway 17"):
            self.lift(name=name)
        for kind in ("magic_carpet", "rope_tow", "goods", "construction", "avalanche"):
            self.lift(aerialway=kind)
        self.lift(verified_on=GONE)
        self.assertEqual(self.place(self.run_down((10, 1000), (10, 0)), cutoff=CUTOFF), (None, None))


class Pistes(PlacesTestCase):
    def test_a_name_or_number_on_any_way_means_no_entry(self):
        self.lift()
        unnamed = self.run_down((10, 1000), (10, 500))
        for fields in ({"name": "Egg"}, {"ref": "4"}):
            with self.subTest(fields):
                other = self.run_down((10, 500), (10, 0))
                Piste.objects.filter(pk=other.pk).update(**fields)
                self.assertIsNone(self.place(unnamed, other))
        blank = self.run_down((10, 500), (10, 0), name=" ")
        self.assertEqual(self.place(unnamed, blank), ("from", "Sonnbahn"))

    def test_gone_ways_count_for_nothing(self):
        self.lift()
        way, old = self.run_down((900, 500), (900, 0)), self.run_down((10, 1000), (900, 500), verified_on=GONE)
        found = piste_places.places({1: [way.pk, old.pk]}, CUTOFF)[1]
        self.assertEqual((found.kind, found.length), (None, 500))
        self.assertEqual(piste_places.places({1: [old.pk]}, CUTOFF), {})

    def test_the_length_is_that_of_all_ways_without_outlines(self):
        upper, lower = self.run_down((900, 1000), (900, 400)), self.run_down((900, 400), (900, 0))
        ring = line_piste(self.area, [(2000, 0), (2100, 0), (2100, 100), (2000, 0)])
        found = piste_places.places({1: [upper.pk, lower.pk, ring.pk], 2: [ring.pk]}, None)
        self.assertEqual((found[1].length, found[2].length), (1000, None))

    def test_two_queries_and_none_for_nothing(self):
        self.lift()
        ways = [self.run_down((east, 1000), (east, 0)) for east in (10, 600, 1200)]
        for pistes, queries in (({}, 0), ({way.pk: [way.pk] for way in ways}, 2)):
            with CaptureQueriesContext(connection) as captured:
                piste_places.places(pistes, CUTOFF)
            # Each with the transaction around it and its setting
            self.assertEqual(len([query for query in captured if "osm_" in query["sql"]]), queries)

    def test_of_ways_takes_all_ways_of_the_wanted_pistes(self):
        self.lift()
        upper, lower = self.run_down((10, 1000), (900, 500)), self.run_down((900, 500), (900, 0))
        found = piste_places.of_ways({upper.pk: 1, lower.pk: 1}, {1}, None)
        upper_m = math.dist((10, 1000), (900, 500))
        self.assertEqual((found[1].kind, found[1].length), ("from", round(upper_m + 500)))
