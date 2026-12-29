"""An area without a boundary is the same place as a named polygon around enough of its lifts. Invented rows."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.gis.geos import MultiPolygon, Point, Polygon
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from activities.tests.regression.resort import lonlat
from osm import history, same_areas, tasks, topology
from osm.models import Aerialway, SkiArea, SkiAreaNetwork, SkiAreaNetworkMember
from osm.same_areas import cached_polygon_of, outline_cutoff, outlines_at, polygon_of, without_parts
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


LONG_AGO = IMPORT - timedelta(days=300)


def seen(area, when):
    """Set when the import last confirmed an outline."""
    SkiArea.objects.filter(pk=area.pk).update(verified_on=when)
    topology.bump_map()
    return area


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

    def test_the_lowest_id_wins_not_the_most_lifts_or_the_smaller(self):
        area, _ = make_relation(10)
        fewer = around(5, osm_id=100)
        around(10, osm_id=101)
        self.assertEqual(self.found(area), fewer.pk)

        fewer.delete()
        SkiArea.objects.filter(osm_id=101).delete()
        larger = make_polygon(102, -500, 2000, south=-500)
        around(10, osm_id=103)
        self.assertEqual(self.found(area), larger.pk)

    def test_an_area_without_a_boundary_is_not_led_to_a_gone_outline(self):
        area, _ = make_relation(10)
        seen(around(10), LONG_AGO)
        living = seen(around(5, osm_id=101), IMPORT)
        self.assertEqual(self.found(area), living.pk)

        seen(living, LONG_AGO)
        seen(make_polygon(102, 3000, 4000), IMPORT)
        seen(make_polygon(103, 5000, 6000), IMPORT)
        self.assertIsNone(self.found(area))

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
        outline_cutoff()

        with CaptureQueriesContext(connection) as queries:
            found = polygon_of([first.pk, second.pk])

        self.assertEqual(found, {first.pk: polygon.pk})
        self.assertEqual(len([q for q in queries if "osm_skiarea" in q["sql"]]), 1)


class SmallPlaceTests(TestCase):
    """One or two lifts: the same place only for the lists, and only if the names match."""

    def setUp(self):
        cache.clear()

    def found(self, lifts, inside, name="Fictive Peak Resort", own="Fictive Peak"):
        """What ``polygon_of`` and ``cached_polygon_of`` answer: whether the polygon is the same place."""
        SkiArea.objects.all().delete()
        Aerialway.objects.all().delete()
        area, _ = make_relation(lifts)
        SkiArea.objects.filter(pk=area.pk).update(name=own)
        polygon = around(inside, name=name)
        topology.bump_map()
        answers = polygon_of([area.pk]), cached_polygon_of([area.pk])
        for answer in answers:
            self.assertIn(answer, ({}, {area.pk: polygon.pk}))
        return tuple(bool(answer) for answer in answers)

    def test_all_lifts_inside_and_one_name_in_the_other(self):
        names = [("Fictive Peak", "Fictive Peak"), ("Skilift Fictive Peak", "Fictive Peak"), ("Peak", "Fictive Peak")]
        names += [("FICTIVE PEAK RESORT", "fictive peak")]
        for lifts in (1, 2):
            for name, own in names:
                with self.subTest(lifts=lifts, name=name, own=own):
                    self.assertEqual(self.found(lifts, lifts, name, own), (False, True))

    def test_another_name_or_none_or_a_lift_outside(self):
        cases = [(1, 1, "Arosa", "Fictive Peak"), (2, 2, "Fictive Peak", ""), (2, 2, "Fictive Peak", None)]
        cases += [(1, 1, "", "Fictive Peak"), (2, 1, "Fictive Peak", "Fictive Peak")]
        for case in cases:
            with self.subTest(case):
                self.assertEqual(self.found(*case), (False, False))

    def test_from_three_lifts_the_name_does_not_matter_and_half_is_enough(self):
        for lifts, inside, same in ((3, 3, True), (6, 3, True), (3, 2, False), (7, 3, False)):
            with self.subTest(lifts=lifts, inside=inside):
                self.assertEqual(self.found(lifts, inside, name="Arosa"), (same, same))


class CachedPolygonTests(TestCase):
    def setUp(self):
        cache.clear()
        self.relation, _ = make_relation(3)
        self.polygon = around(3)
        self.other = SkiArea.objects.create(osm_id=2, name="Other")
        topology.bump()

    def asked(self, area_ids):
        """What ``cached_polygon_of`` answers, and the areas it has to look up."""
        with patch.object(same_areas, "polygon_of", side_effect=polygon_of) as looked_up:
            found = cached_polygon_of(area_ids)
        return found, [set(call.args[0]) for call in looked_up.call_args_list]

    def test_only_areas_not_asked_before_are_looked_up(self):
        relation, other = self.relation.pk, self.other.pk
        self.assertEqual(self.asked([other]), ({}, [{other}]))
        self.assertEqual(self.asked([other]), ({}, []))
        self.assertEqual(self.asked([relation, other]), ({relation: self.polygon.pk}, [{relation}]))
        self.assertEqual(self.asked(iter([relation])), ({relation: self.polygon.pk}, []))

    def test_a_new_map_is_looked_up_again(self):
        cached_polygon_of([self.relation.pk])
        self.polygon.delete()
        topology.bump_map()

        self.assertEqual(self.asked([self.relation.pk]), ({}, [{self.relation.pk}]))

    def test_the_warm_up_asks_for_all_members(self):
        network = SkiAreaNetwork.objects.create(name="Fictive Card")
        for area in (self.relation, self.other):
            SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area)

        with patch.object(tasks, "_warm_grouping", return_value=True):
            tasks.warm_up_maps_task()

        self.assertEqual(self.asked([self.relation.pk, self.other.pk]), ({self.relation.pk: self.polygon.pk}, []))


class JointAreaTests(TestCase):
    """Four lifts; "west" and "east" have two of them each, "all" has the four."""

    def setUp(self):
        cache.clear()
        self.all, lifts = make_relation(4)
        self.lifts = lifts
        self.west, self.east = self.relation(2, lifts[:2]), self.relation(3, lifts[2:])
        topology.bump()

    def relation(self, osm_id, lifts):
        area = SkiArea.objects.create(osm_id=osm_id, name=f"Area {osm_id}")
        area.ways.add(*[lift.way for lift in lifts])
        return area.pk

    def test_only_the_joint_area_stays(self):
        self.assertEqual(without_parts([{self.west, self.all.pk, self.east}]), [{self.all.pk}])

    def test_each_set_by_itself(self):
        groups = [{self.west, self.east}, {self.west, self.all.pk}, set()]
        self.assertEqual(without_parts(groups), [{self.west, self.east}, {self.all.pk}, set()])

    def test_of_the_same_lifts_the_lowest_id_stays(self):
        again = self.relation(4, self.lifts)
        self.assertEqual(without_parts([{self.west, again, self.all.pk}]), [{self.all.pk}])

    def test_a_lift_of_its_own_keeps_an_area(self):
        partly = self.relation(4, [self.lifts[0], make_lift("Own", [(900, 0), (900, 1000)], verified_on=IMPORT)])
        self.assertEqual(without_parts([{partly, self.all.pk}]), [{partly, self.all.pk}])

    def test_a_lift_that_is_gone_or_excluded_does_not_keep_one(self):
        for index, fields in enumerate(({"verified_on": LONG_AGO}, {"verified_on": IMPORT, "kind": "goods"})):
            with self.subTest(**fields):
                other = make_lift("Other", [(900, 0), (900, 1000)], **fields)
                partly = self.relation(10 + index, [self.lifts[0], other])
                topology.bump()
                self.assertEqual(without_parts([{partly, self.all.pk}]), [{self.all.pk}])

    def test_outlines_and_areas_without_lifts_stay(self):
        outline = around(4)
        outline.ways.add(self.lifts[0].way)
        empty = self.relation(4, [])
        group = {outline.pk, empty, self.all.pk}
        self.assertEqual(without_parts([group]), [group])

    def test_all_sets_are_looked_up_at_once_and_again_for_a_new_map(self):
        groups = [{self.west, self.all.pk}, {self.east}]
        with patch.object(same_areas, "_lifts_of", side_effect=same_areas._lifts_of) as looked_up:
            without_parts(groups)
            without_parts(groups)
            looked_up.assert_called_once_with({self.west, self.all.pk, self.east})
            topology.bump_map()
            without_parts(groups)
            self.assertEqual(looked_up.call_count, 2)


class GoneOutlineTests(TestCase):
    """A gone outline leads to an outline on the map by the lifts with a station inside it."""

    def setUp(self):
        cache.clear()
        area, self.lifts = make_relation(10)
        area.delete()
        self.gone = seen(around(10), LONG_AGO)

    def living(self, count, osm_id=101, **fields):
        return seen(around(count, osm_id=osm_id, **fields), IMPORT)

    def found(self):
        topology.bump()
        return polygon_of([self.gone.pk]).get(self.gone.pk)

    def test_at_least_three_and_half_of_its_lifts(self):
        fewer = self.living(4)
        self.assertIsNone(self.found())

        fewer.delete()
        half = self.living(5)
        self.assertEqual(self.found(), half.pk)

    def test_it_does_not_lead_to_a_gone_outline(self):
        other = seen(around(10, osm_id=101), LONG_AGO)
        seen(make_polygon(102, 3000, 4000), IMPORT)
        seen(make_polygon(103, 5000, 6000), IMPORT)
        topology.bump()

        self.assertEqual(polygon_of([self.gone.pk, other.pk]), {})

    def test_an_outline_on_the_map_leads_nowhere(self):
        first, second = self.living(10), self.living(10, osm_id=102)
        topology.bump()

        self.assertEqual(polygon_of([first.pk, second.pk]), {})

    def test_the_lifts_inside_count_not_the_members_of_its_relation(self):
        half = self.living(5)
        elsewhere = SkiArea.objects.create(osm_id=50, name="Elsewhere")
        for index in range(20):
            lift = make_lift(f"Far {index}", [(5000 + index * 100, 0), (5000 + index * 100, 1000)], verified_on=IMPORT)
            elsewhere.ways.add(lift.way)
            self.gone.ways.add(lift.way)

        self.assertEqual(self.found(), half.pk)


class OutlineOrderTests(TestCase):
    def setUp(self):
        cache.clear()

    def around_start(self):
        return outlines_at(Point(*lonlat(0, 0), srid=4326))

    def test_named_before_unnamed_then_the_lowest_id(self):
        seen(around(3, osm_id=100, name="Unnamed area 100"), IMPORT)
        seen(around(3, osm_id=101, name=None), IMPORT)
        seen(around(3, osm_id=102, name=""), IMPORT)
        named = seen(around(3, osm_id=103), IMPORT)
        seen(around(3, osm_id=104), IMPORT)

        self.assertEqual(self.around_start().first(), named)

    def test_on_the_map_comes_before_named(self):
        seen(around(3, osm_id=100), LONG_AGO)
        unnamed = seen(around(3, osm_id=101, name=None), IMPORT)

        self.assertEqual(self.around_start().first(), unnamed)

    def test_nothing_is_gone_if_fewer_than_half_are_recent(self):
        seen(around(3, osm_id=100), LONG_AGO)
        seen(around(3, osm_id=101), LONG_AGO)
        seen(around(3, osm_id=102), IMPORT)
        self.assertIsNone(outline_cutoff())

        seen(around(3, osm_id=103), IMPORT)
        self.assertEqual(outline_cutoff(), IMPORT - history.SPREAD)

    def test_outlines_just_stored_and_not_confirmed_do_not_count_for_the_half(self):
        seen(around(3, osm_id=100), LONG_AGO)
        seen(around(3, osm_id=101), IMPORT)
        for osm_id in range(102, 106):
            around(3, osm_id=osm_id)
        topology.bump_map()

        self.assertEqual(outline_cutoff(), IMPORT - history.SPREAD)

    def test_an_outline_never_dated_counts_from_when_it_was_stored(self):
        old = around(3, osm_id=100)
        dated = seen(around(3, osm_id=101), IMPORT)
        SkiArea.objects.filter(pk=old.pk).update(created_on=LONG_AGO)
        topology.bump_map()

        self.assertEqual(list(self.around_start()), [dated, old])

    def test_the_limit_is_read_again_after_an_areas_import(self):
        first = seen(around(3, osm_id=100), IMPORT)
        self.assertEqual(outline_cutoff(), IMPORT - history.SPREAD)

        SkiArea.objects.filter(pk=first.pk).update(verified_on=IMPORT + timedelta(days=7))
        topology.bump_map()

        self.assertEqual(outline_cutoff(), IMPORT + timedelta(days=7) - history.SPREAD)
