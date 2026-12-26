"""Membership, document and cache of the area maps, on the synthetic resort of the parser regression tests."""

import gzip
import json
import math
import random
import threading
import time
from itertools import count
from unittest.mock import patch

from billiard.exceptions import SoftTimeLimitExceeded
from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon, Polygon
from django.core.cache import cache
from django.db import OperationalError, connection, connections
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities.days import _whole_pistes
from activities.utils.completeness import get_available_lifts_in_ski_area
from activities.models import ActivityPisteSegment
from activities.tests.regression.resort import build_resort, lonlat
from api.tests.support import make_activity
from osm import area_map, osm_segments, topology
from osm.models import Aerialway, Node, Piste, PisteSegment, SkiArea, Station, Way, WayNode
from osm.osm_parser import parse_osm_file
from osm.osm_segments import update_piste_segments
from osm.piste_groups import PARTS_SQL
from osm.tasks import update_piste_geometry_task, update_piste_segments_task

PEAK_LIFTS = {"Alpha Gondola", "Bravo East", "Bravo West", "Charlie T-Bar", "Delta Platter"}
_osm_ids = count(1)


def make_way(points):
    """A way through (x, y) positions, in resort metres."""
    way = Way.objects.create(osm_id=next(_osm_ids))
    nodes = []
    for sequence, (x, y) in enumerate(points):
        lon, lat = lonlat(x, y)
        node = Node.objects.create(osm_id=next(_osm_ids), geom=f"SRID=4326;POINT({lon} {lat})")
        WayNode.objects.create(way=way, node=node, sequence=sequence)
        nodes.append(node)
    return way, nodes


def make_lift(name, points, kind="chair_lift", **fields):
    """A lift with a station at its first and last point."""
    way, nodes = make_way(points)
    lift = Aerialway.objects.create(way=way, name=name, aerialway=kind, **fields)
    for node in {nodes[0], nodes[-1]}:
        lift.station_nodes.add(Station.objects.create(node=node))
    return lift


def make_piste(name, points, **fields):
    way, _ = make_way(points)
    geom = LineString([lonlat(x, y) for x, y in points], srid=4326)
    return Piste.objects.create(way=way, name=name, geom=geom, **{"piste_type": "downhill", **fields})


class ResortTestCase(TestCase):
    def setUp(self):
        cache.clear()
        build_resort()
        self.area = SkiArea.objects.get(name="Fictive Peak")

    def read(self, area=None):
        body, etag = area_map.document((area or self.area).pk)
        return json.loads(gzip.decompress(body)), etag

    def names(self, kind):
        return {feature["properties"]["name"] for feature in self.read()[0][kind]["features"]}


class Membership(ResortTestCase):
    def test_document(self):
        document, _ = self.read()
        self.assertEqual((document["id"], document["name"]), (self.area.pk, "Fictive Peak"))
        self.assertIn("OpenStreetMap", document["attribution"])
        self.assertIn("ODbL", document["attribution"])
        self.assertEqual(document["boundary"]["type"], "MultiPolygon")
        # Echo Chair has no station, Foxtrot Chair is in the other area
        self.assertEqual(self.names("lifts"), PEAK_LIFTS)
        self.assertNotIn("Foxtrot Run", self.names("pistes"))
        self.assertEqual(len(document["pistes"]["features"]), 9)
        gondola = next(f for f in document["lifts"]["features"] if f["properties"]["name"] == "Alpha Gondola")
        self.assertEqual(gondola["id"], Aerialway.objects.get(name="Alpha Gondola").pk)
        way = Aerialway.objects.get(name="Alpha Gondola").way.osm_id
        self.assertEqual(gondola["properties"], {"name": "Alpha Gondola", "type": "gondola", "osm_way": way})

    def test_lift_types(self):
        for name, kind in (("carpet", "magic_carpet"), ("tow", "rope_tow"), ("zip", "zip_line"), ("goods", "goods")):
            make_lift(name, [(100, 100), (100, 300)], kind)
        self.assertEqual(self.names("lifts"), PEAK_LIFTS | {"carpet", "tow"})

    def test_a_mast_is_no_lift(self):
        total = get_available_lifts_in_ski_area(self.area).count()
        mast = make_lift("mast", [(100, 100), (100, 300)], "pylon")
        self.assertEqual(self.names("lifts"), PEAK_LIFTS)
        lifts = get_available_lifts_in_ski_area(self.area)
        self.assertEqual((lifts.count(), lifts.filter(pk=mast.pk).exists()), (total, False))

    def test_one_station_inside_is_enough(self):
        make_lift("in and out", [(2900, 100), (3500, 100)])
        make_lift("outside", [(3500, 100), (3600, 100)])
        self.assertEqual(self.names("lifts"), PEAK_LIFTS | {"in and out"})

    def test_pistes(self):
        line = [(100, 100), (100, 500)]
        make_piste("freeride", line, piste_difficulty="freeride")
        make_piste("backcountry", line, piste_grooming="backcountry")
        make_piste("nordic", line, piste_type="nordic")
        make_piste("link", line, piste_type="connection", ref="7", piste_difficulty="easy")
        make_piste("short", [(100, 100), (100, 150)])
        make_piste("crossing", [(2900, 100), (3500, 100)])
        make_piste("outside", [(3500, 100), (3600, 100)])

        features = {f["properties"]["name"]: f["properties"] for f in self.read()[0]["pistes"]["features"]}
        self.assertLessEqual({"link", "short", "crossing"}, set(features))
        self.assertFalse({"freeride", "backcountry", "nordic", "outside"} & set(features))
        link = Piste.objects.get(name="link").pk
        self.assertEqual(
            features["link"],
            {
                "name": "link",
                "ref": "7",
                "difficulty": "easy",
                "counted": False,
                "piste": link,
                "piste_difficulty": "easy",
                "osm_way": Piste.objects.get(pk=link).way.osm_id,
            },
        )
        self.assertFalse(features["short"]["counted"])
        self.assertTrue(features["crossing"]["counted"])

    def test_the_ways_of_a_piste_in_two_grades_keep_theirs_and_name_the_pistes(self):
        make_piste("twice", [(100, 100), (100, 500)], piste_difficulty="easy")
        make_piste("twice", [(100, 500), (100, 700)], piste_difficulty="advanced")
        found = [f["properties"] for f in self.read()[0]["pistes"]["features"] if f["properties"]["name"] == "twice"]
        self.assertEqual(sorted(x["difficulty"] for x in found), ["advanced", "easy"])
        self.assertEqual(
            {(x["piste_difficulty"], x["piste"]) for x in found}, {("easy", min(x["piste"] for x in found))}
        )

    def test_every_piste_has_its_whole_piste(self):
        upper = make_piste("cut", [(100, 100), (100, 500)])
        lower = make_piste("cut", [(100, 500), (100, 900)])
        document = self.read()[0]
        pistes = {f["id"]: f["properties"]["piste"] for f in document["pistes"]["features"]}
        self.assertEqual((pistes[upper.pk], pistes[lower.pk]), (upper.pk, upper.pk))
        self.assertEqual(len(pistes), len(document["pistes"]["features"]))

    def test_placeholder_lift_name_is_null(self):
        make_lift("Unnamed aerialway 123", [(100, 100), (100, 300)])
        make_lift("", [(200, 100), (200, 300)])
        self.assertEqual(self.names("lifts"), PEAK_LIFTS | {None})
        self.assertEqual(sum(f["properties"]["name"] is None for f in self.read()[0]["lifts"]["features"]), 2)

    def test_members_of_many_areas_in_two_queries(self):
        far = SkiArea.objects.get(name="Fictive Far")
        with CaptureQueriesContext(connection) as queries:
            found = area_map.members([self.area.pk, far.pk], cutoff=None)  # already read
        self.assertEqual(sum("FROM osm_skiarea area" in query["sql"] for query in queries), 2)
        self.assertEqual(list(found.lifts[far.pk].values()), ["chair_lift"])
        self.assertEqual(len(found.lifts[self.area.pk]), 5)
        self.assertEqual(list(found.pistes[far.pk].values()), [True])

    def test_more_than_100_lifts(self):
        for number in range(105):
            make_lift(f"extra {number}", [(10 + number * 20, 2900), (10 + number * 20, 2950)])
        self.assertEqual(len(self.read()[0]["lifts"]["features"]), 110)

    def test_lines(self):
        lon, lat = lonlat(50, 50)
        end = lonlat(70, 500)
        make_lift("stored line", [(100, 100), (100, 300)], geom=LineString((lon, lat), end, srid=4326))
        make_lift("one node", [(200, 200)])
        lines = {f["properties"]["name"]: f["geometry"]["coordinates"] for f in self.read()[0]["lifts"]["features"]}
        self.assertEqual(lines["stored line"], [[round(v, 5) for v in point] for point in ((lon, lat), end)])
        self.assertNotIn("one node", lines)

    def test_simplified_lines_keep_both_ends(self):
        # The towers in between are within 1 m of a straight line
        points = [(100, 100), (101, 200), (100, 300), (101, 400), (100, 500)]
        make_lift("straight", points)
        make_piste("straight", points)
        document, _ = self.read()
        ends = [[round(v, 5) for v in lonlat(*points[i])] for i in (0, -1)]
        for kind in ("lifts", "pistes"):
            line = next(f for f in document[kind]["features"] if f["properties"]["name"] == "straight")
            self.assertEqual(line["geometry"]["coordinates"], ends, kind)

    def test_way_ids_are_those_of_openstreetmap(self):
        line = [(100, 100), (100, 500)]
        lift, piste = make_lift("with way", line), make_piste("with way", line)
        bare = make_lift("no way", line, geom=LineString(*(lonlat(*p) for p in line), srid=4326))
        station = list(lift.station_nodes.all())
        bare.station_nodes.set(station)
        way, bare.way = bare.way, None
        bare.save()
        way.delete()
        # Ours and OSM's must differ for the test to tell them apart
        Way.objects.filter(pk=lift.way_id).update(osm_id=900_000_001)
        Way.objects.filter(pk=piste.way_id).update(osm_id=900_000_002)
        document = self.read()[0]
        found = {
            (kind, f["properties"]["name"]): f["properties"]["osm_way"]
            for kind in ("lifts", "pistes")
            for f in document[kind]["features"]
        }
        self.assertEqual(found["lifts", "with way"], 900_000_001)
        self.assertEqual(found["pistes", "with way"], 900_000_002)
        self.assertIsNone(found["lifts", "no way"])
        lifts, pistes = area_map.lines([lift.pk, bare.pk], [piste.pk])
        self.assertEqual([sorted(row) for row in lifts], [["coordinates", "id"]] * 2)
        self.assertEqual([sorted(row) for row in pistes], [["coordinates", "difficulty", "id"]])
        self.assertEqual([row["id"] for row in lifts + pistes], [lift.pk, bare.pk, piste.pk])
        self.assertTrue(all(len(row["coordinates"]) == 2 for row in lifts + pistes))

    def test_uncovered(self):
        square = MultiPolygon(Polygon.from_bbox((0, 0, 1, 1)), srid=4326)
        areas = [
            SkiArea.objects.create(osm_id=1, name="No boundary"),
            SkiArea.objects.create(osm_id=2, name="", geom=square),
            SkiArea.objects.create(osm_id=3, name=None, geom=square),
            SkiArea.objects.create(osm_id=4, name="Unnamed area 4", geom=square),
        ]
        for pk in [area.pk for area in areas] + [0, -1, 10**9, 10**30]:
            self.assertIsNone(area_map.document(pk), pk)


class WholePistes(TestCase):
    """Invented areas of their own; ``north`` and ``east`` are metres from the area's south-west corner."""

    def make_area(self, latitude=46.0, longitude=7.0):
        square = MultiPolygon(Polygon.from_bbox((longitude, latitude, longitude + 0.2, latitude + 0.2)), srid=4326)
        area = SkiArea.objects.create(osm_id=next(_osm_ids), name="Alp", geom=square)
        area.corner = (longitude + 0.01, latitude + 0.01)
        return area

    def piste(self, area, south, north, name="Run", east=0, **fields):
        """A way running north from ``south`` to ``north`` metres."""
        lon, lat = area.corner
        lon += east / (111_320 * math.cos(math.radians(lat)))
        line = LineString((lon, lat + south / 111_200), (lon, lat + north / 111_200), srid=4326)
        way = Way.objects.create(osm_id=next(_osm_ids))
        fields = {"piste_type": "downhill", "piste_difficulty": "easy", "length": north - south, **fields}
        return Piste.objects.create(way=way, name=name, geom=line, **fields)

    def groups(self, area):
        """The pistes of the area as sets of way ids."""
        found = area_map.whole_pistes([area.pk])[area.pk]
        groups = {}
        for way, piste in found.items():
            groups.setdefault(piste, set()).add(way)
        for piste, ways in groups.items():
            self.assertEqual(piste, min(ways))
        return sorted(groups.values(), key=min)

    def test_gap_of_two_kilometres_at_any_latitude(self):
        for latitude in (0.0, 46.0, 69.0):
            with self.subTest(latitude=latitude):
                area = self.make_area(latitude, longitude=7.0 + latitude / 100)
                a, b = self.piste(area, 0, 200), self.piste(area, 2100, 2300)  # 1.9 km apart
                c, d = self.piste(area, 0, 200, "Far"), self.piste(area, 2300, 2500, "Far")  # 2.1 km
                self.assertEqual(self.groups(area), [{a.pk, b.pk}, {c.pk}, {d.pk}])

    def test_gap_eastwards_at_high_latitude(self):
        area = self.make_area(69.0)
        a, b = self.piste(area, 0, 200), self.piste(area, 0, 200, east=1900)
        c, d = self.piste(area, 0, 200, "Far"), self.piste(area, 0, 200, "Far", east=2100)
        self.assertEqual(self.groups(area), [{a.pk, b.pk}, {c.pk}, {d.pk}])

    def test_chain(self):
        area = self.make_area()
        ends = [self.piste(area, 0, 100), self.piste(area, 3600, 3700)]
        middle = self.piste(area, 1800, 1900)
        self.assertEqual(self.groups(area), [{p.pk for p in [*ends, middle]}])

    def test_what_stays_apart(self):
        area = self.make_area()
        ways = [
            self.piste(area, 0, 200),
            self.piste(area, 206, 400, piste_difficulty="advanced"),  # another grade, 6 m off
            self.piste(area, 400, 600, "Other"),
            self.piste(area, 610, 800, None),
            self.piste(area, 810, 1000, None),
            self.piste(area, 1010, 1200, ""),
        ]
        self.assertEqual(self.groups(area), [{way.pk} for way in ways])

    def test_another_grade_does_not_bridge(self):
        area = self.make_area()
        a, b = self.piste(area, 0, 100), self.piste(area, 3600, 3700)
        middle = self.piste(area, 1800, 1900, piste_difficulty="advanced")
        self.assertEqual(self.groups(area), [{a.pk}, {b.pk}, {middle.pk}])

    def test_one_name_in_two_grades_is_one_piste_if_the_parts_touch(self):
        for name, south, grade, joined in (
            ("Long Run", 204, "advanced", True),
            ("Long Run", 206, "advanced", False),
            ("Long Run", 204, None, True),
            ("4", 204, "advanced", False),
            ("A 12b", 204, "advanced", False),
            ("10-12", 204, "advanced", False),
            ("Run 4", 204, "advanced", True),
        ):
            with self.subTest(name=name, south=south, grade=grade):
                Piste.objects.all().delete()
                area = self.make_area()
                upper = self.piste(area, 0, 200, name)
                lower = self.piste(area, south, 400, name, piste_difficulty=grade)
                expected = [{upper.pk, lower.pk}] if joined else [{upper.pk}, {lower.pk}]
                self.assertEqual(self.groups(area), expected)
                found = _whole_pistes([upper.pk, lower.pk])
                self.assertEqual(found[upper.pk] == found[lower.pk], joined)
                # One way leads to the other also when the day page asks for it alone
                for way in (upper, lower):
                    self.assertEqual(len(_whole_pistes([way.pk])), 2 if joined else 1)

    def test_an_unlabelled_way_that_touches_one_piste_of_two_grades_belongs_to_it(self):
        area = self.make_area()
        ways = [
            self.piste(area, 0, 200),
            self.piste(area, 200, 400, piste_difficulty="advanced"),
            self.piste(area, 400, 500, None, piste_difficulty="advanced"),
        ]
        self.assertEqual(self.groups(area), [{way.pk for way in ways}])
        self.assertEqual(len(set(_whole_pistes([way.pk for way in ways]).values())), 1)

    def test_the_grade_shown_is_the_longest_ways_of_two_the_harder(self):
        for ways, shown in (
            (((300, "easy"), (200, "expert")), "easy"),
            (((200, "easy"), (300, "intermediate")), "intermediate"),
            (((200, "intermediate"), (200, "easy")), "intermediate"),
            (((200, "easy"), (200, "advanced")), "advanced"),
            (((200, None), (200, "novice")), "novice"),
            (((200, "odd"), (200, "novice")), "novice"),
            (((None, "expert"), (100, "easy")), "easy"),
            (((300, None), (200, "easy")), None),
            (((200, "Advanced"), (200, "easy")), "Advanced"),
        ):
            with self.subTest(ways=ways):
                self.assertEqual(area_map.shown_grade(ways), shown)

    def test_ref_stands_in_for_the_name_and_no_grade_is_one_grade(self):
        area = self.make_area()
        a = self.piste(area, 0, 200, None, ref="7", piste_difficulty=None)
        b = self.piste(area, 200, 400, "", ref="7", piste_difficulty="")
        self.assertEqual(self.groups(area), [{a.pk, b.pk}])

    def test_bridges_that_are_not_on_the_map_of_the_area(self):
        for number, (bridge, joined) in enumerate(
            (
                ({"piste_type": "nordic"}, False),
                ({"piste_grooming": "backcountry"}, True),
                ({"east": -800}, True),  # outside the boundary
            )
        ):
            with self.subTest(bridge=bridge):
                area = self.make_area(longitude=7.0 + number / 2)
                a, b = self.piste(area, 0, 100), self.piste(area, 3600, 3700)
                self.piste(area, 1800, 1900, **bridge)
                found = [group for group in self.groups(area) if group & {a.pk, b.pk}]
                self.assertEqual(found, [{a.pk, b.pk}] if joined else [{a.pk}, {b.pk}])

    def test_a_piste_in_two_areas(self):
        west, east = self.make_area(longitude=7.0), self.make_area(longitude=7.2)
        first = self.piste(west, 1100, 1300, east=13_700)  # just west of the border
        shared = self.piste(west, 0, 200)
        shared.geom = LineString((7.19, 46.02), (7.21, 46.02), srid=4326)
        shared.save()
        other = self.piste(east, 1100, 1300)
        found = area_map.whole_pistes([west.pk, east.pk, 0], cutoff=None)
        self.assertEqual(found[0], {})
        self.assertEqual(found[west.pk], {first.pk: first.pk, shared.pk: first.pk})
        self.assertEqual(found[east.pk], {shared.pk: shared.pk, other.pk: shared.pk})

    def test_unusable_geometry(self):
        area = self.make_area()
        kept = self.piste(area, 0, 200)
        without = self.piste(area, 0, 200)
        Piste.objects.filter(pk=without.pk).update(geom=None)
        point = self.piste(area, 200, 400)
        Piste.objects.filter(pk=point.pk).update(geom=LineString(area.corner, area.corner, srid=4326))
        no_boundary = SkiArea.objects.create(osm_id=next(_osm_ids), name="Plain")
        found = area_map.whole_pistes([area.pk, no_boundary.pk])
        # A line of one place is not valid, and PostGIS then says by turns that it is in the area and that it isn't:
        # it depends on whether the area's geometry is prepared when the row is read. It never joins another piste
        self.assertEqual(found[area.pk].pop(point.pk, kept.pk), kept.pk)
        self.assertEqual(found, {area.pk: {kept.pk: kept.pk}, no_boundary.pk: {}})

    def test_empty_line_is_left_out(self):
        # An EMPTY line in the spatial index has been seen to make an index scan miss another row. The import and
        # Piste.update_geometry never write one, so the test pins the plan to the sequential scan.
        area = self.make_area()
        empty = self.piste(area, 0, 200)
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL enable_indexscan = off")
            cursor.execute("SET LOCAL enable_indexonlyscan = off")
            cursor.execute("SET LOCAL enable_bitmapscan = off")
            cursor.execute(
                "UPDATE osm_piste SET geom = ST_GeomFromText('LINESTRING EMPTY', 4326) WHERE id = %s", [empty.pk]
            )
        found = area_map.whole_pistes([area.pk])
        self.assertEqual(found, {area.pk: {}})

    def test_an_unlabelled_end_and_middle_belong_to_their_piste(self):
        area = self.make_area()
        end = [
            self.piste(area, 0, 300, "Red", ref="4"),
            self.piste(area, 300, 375, None),
            self.piste(area, 375, 450, ""),
        ]
        # 4 m away is touching
        middle = [self.piste(area, 0, 200, "Blue", east=1000), self.piste(area, 204, 300, " ", east=1000)]
        middle.append(self.piste(area, 300, 500, "Blue", east=1000))
        older = self.piste(area, 0, 200, None, east=2000)  # a lower id than the piste it joins
        later = [older, self.piste(area, 200, 400, "Old", east=2000)]
        self.assertEqual(self.groups(area), [{way.pk for way in ways} for ways in (end, middle, later)])

    def test_unlabelled_ways_that_stay_their_own(self):
        area = self.make_area()
        between = [self.piste(area, 0, 200, "A"), self.piste(area, 200, 300, None), self.piste(area, 300, 500, "B")]
        other_grade = [
            self.piste(area, 0, 200, "C", east=1000),
            self.piste(area, 200, 300, None, east=1000, piste_difficulty="advanced"),
        ]
        away = [self.piste(area, 0, 200, "D", east=2000), self.piste(area, 206, 300, None, east=2000)]
        alone = [self.piste(area, 0, 200, None, east=3000), self.piste(area, 200, 300, None, east=3000)]
        single = [{way.pk} for way in (*between, *other_grade, *away)]
        self.assertEqual(self.groups(area), [*single, {way.pk for way in alone}])

    def test_the_walk_from_one_piste_stops_at_the_next(self):
        area = self.make_area()
        named, bare = [], []
        for number in range(10):
            named.append(self.piste(area, number * 300, number * 300 + 200, f"Run {number}"))
            bare.append(self.piste(area, number * 300 + 200, number * 300 + 300, None))
        rows = []

        def watch(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if sql == PARTS_SQL:
                rows.extend(context["cursor"].cursor.fetchall())
                context["cursor"].cursor.scroll(0, mode="absolute")
            return result

        with connection.execute_wrapper(watch):
            found = _whole_pistes([named[0].pk])
        self.assertEqual({b for _, b, *_ in rows}, {named[0].pk, bare[0].pk, named[1].pk})
        # Between two pistes: its own. The neighbour only decided that, so none of its parts is in the result
        self.assertEqual(found, {named[0].pk: named[0].pk, bare[0].pk: bare[0].pk})

    def test_any_one_way_leads_to_its_whole_piste_and_only_that(self):
        area = self.make_area()
        ways = [
            self.piste(area, 0, 200, "A"),
            self.piste(area, 200, 300, None),
            self.piste(area, 300, 400, None),
            self.piste(area, 400, 600, "A"),
            self.piste(area, 600, 700, None),
            self.piste(area, 700, 900, "B"),
            self.piste(area, 900, 1000, None),
        ]
        a, lone, b = [way.pk for way in ways[:4]], [ways[4].pk], [way.pk for way in ways[5:]]
        for way in ways:
            with self.subTest(way=way.pk):
                found = _whole_pistes([way.pk])
                self.assertEqual(
                    {other for other, piste in found.items() if piste == found[way.pk]},
                    set(next(group for group in (a, lone, b) if way.pk in group)),
                )

    def joined(self, longitude, ways):
        """Whether ``ways``, as (south, north, name, ref, fields) in one column of their own area, are one piste."""
        area = self.make_area(longitude=longitude)
        made = [self.piste(area, south, north, name, ref=ref, **more) for south, north, name, ref, more in ways]
        groups = self.groups(area)
        of_these = [group for group in groups if group & {way.pk for way in made}]
        return len(of_these) == 1

    def test_one_number_and_two_names_are_one_piste_if_they_touch(self):
        upper, lower = (0, 200, "Upper Glade", "5", {}), (200, 400, "Lower Glade", "5", {})
        cases = {
            "touching": ([upper, lower], True),
            "6 m apart": ([upper, (206, 400, "Lower Glade", "5", {})], False),
            "another grade": ([upper, (200, 400, "Lower Glade", "5", {"piste_difficulty": "advanced"})], False),
            "three names in a row": ([upper, lower, (400, 600, "Glade End", "5", {})], True),
            "letters before the digit": ([(0, 200, "One", "B3", {}), (200, 400, "Two", "b 3", {})], False),
            "B3": ([(0, 200, "One", "B3", {}), (200, 400, "Two", "B3", {})], True),
            "S 06": ([(0, 200, "One", "S 06", {}), (200, 400, "Two", "S 06", {})], False),
            "a fun park": ([(0, 200, "Glade", "5", {}), (200, 400, "Glade Fun Park", "5", {})], False),
            "a timed track": ([(0, 200, "Glade", "5", {}), (200, 400, "Speed Check", "5", {})], False),
            "a link": ([(0, 200, "Glade", "5", {}), (200, 400, "Link to Glade", "5", {})], True),
            # Far from the two that touch, but of the same piste by its name
            "a second number": ([upper, lower, (1000, 1200, "Lower Glade", "6", {})], False),
        }
        for number, (name, (ways, expected)) in enumerate(cases.items()):
            with self.subTest(name):
                self.assertEqual(self.joined(7.0 + number / 2, ways), expected)

    def test_unlabelled_groups_see_the_pistes_joined_by_number(self):
        area = self.make_area()
        ways = [
            self.piste(area, 0, 200, "Upper", ref="5"),
            self.piste(area, 200, 300, None),
            self.piste(area, 300, 500, "Lower", ref="5"),
            self.piste(area, 500, 600, None),
            self.piste(area, 200, 500, "Upper", ref="5"),
        ]
        self.assertEqual(self.groups(area), [{way.pk for way in ways}])

    def test_same_groups_as_the_day_page(self):
        area = self.make_area()
        for south, north, name, fields in (
            (0, 200, "Run", {}),
            (2100, 2300, "Run", {}),
            (4200, 4400, "Run", {}),  # chained over the middle one
            (6500, 6700, "Run", {}),  # too far
            (0, 200, "Run", {"piste_difficulty": "advanced"}),
            (0, 200, "Far", {}),
            (2300, 2500, "Far", {}),
            (0, 200, None, {"ref": "3"}),
            (300, 500, None, {"ref": "3", "piste_type": "connection"}),
            # Unlabelled ways: two that join, one between two pistes, one too far away, one only off the map
            (0, 200, "Red", {"east": 3000}),
            (204, 300, None, {"east": 3000}),
            (300, 400, None, {"east": 3000}),
            (0, 200, "One", {"east": 4000}),
            (200, 300, None, {"east": 4000}),
            (300, 500, "Two", {"east": 4000}),
            (0, 200, "Three", {"east": 5000}),
            (206, 300, None, {"east": 5000}),
            (0, 200, "Four", {"east": 6000}),
            (200, 300, None, {"east": 6000}),
            (300, 500, "Tour", {"east": 6000, "piste_grooming": "backcountry"}),
            # One number: two names that touch, a third further up the row, a fun park, and a piste with a second number
            (0, 200, "Upper", {"east": 7000, "ref": "5"}),
            (200, 400, "Lower", {"east": 7000, "ref": "5"}),
            (400, 600, "Last", {"east": 7000, "ref": "5"}),
            (600, 800, "Funpark", {"east": 7000, "ref": "5"}),
            (0, 200, "Left", {"east": 8000, "ref": "8"}),
            (200, 400, "Right", {"east": 8000, "ref": "8"}),
            (2000, 2200, "Right", {"east": 8000, "ref": "9"}),
        ):
            self.piste(area, south, north, name, **fields)
        ids = set(Piste.objects.values_list("pk", flat=True))
        off_map = set(Piste.objects.filter(piste_grooming="backcountry").values_list("pk", flat=True))
        days = {}
        for way, piste in _whole_pistes(ids).items():
            days.setdefault(piste, set()).add(way)
        self.assertEqual(self.groups(area), sorted((ways for ways in days.values() if ways - off_map), key=min))
        self.assertEqual(len(days), 17)

    def test_a_ref_only_part_joins_a_named_one_within_50_metres(self):
        for latitude in (0.0, 46.0, 69.0):
            with self.subTest(latitude=latitude):
                area = self.make_area(latitude, longitude=7.0 + latitude / 100)
                named = self.piste(area, 0, 200, "Run", ref="7")
                near = self.piste(area, 240, 400, None, ref="7")
                other = self.piste(area, 5000, 5200, "Far", ref="8")
                far = self.piste(area, 5260, 5400, None, ref="8")
                self.assertEqual(self.groups(area), [{named.pk, near.pk}, {other.pk}, {far.pk}])

    def test_the_lowest_way_id_is_the_piste_when_the_ref_only_part_is_older(self):
        area = self.make_area()
        bare = self.piste(area, 0, 200, None, ref="7")
        a, b = self.piste(area, 200, 400, ref="7"), self.piste(area, 400, 600, ref="7")
        self.assertEqual(self.groups(area), [{bare.pk, a.pk, b.pk}])

    def test_only_a_part_with_just_the_same_ref_joins_at_50_metres(self):
        area = self.make_area()
        ways = [
            self.piste(area, 0, 200, "Run"),  # no ref of its own
            self.piste(area, 200, 400, None, ref="7"),
            self.piste(area, 1000, 1200, "One", ref="1"),
            self.piste(area, 1210, 1400, "Two", ref="1"),
            self.piste(area, 2000, 2200, "Red", ref="2"),
            self.piste(area, 2200, 2400, None, ref="2", piste_difficulty="advanced"),
        ]
        self.assertEqual(self.groups(area), [{way.pk} for way in ways])

    def test_a_ref_only_part_can_join_two_names(self):
        area = self.make_area()
        ways = [
            self.piste(area, 0, 200, "One", ref="1"),
            self.piste(area, 200, 400, None, ref="1"),
            self.piste(area, 400, 600, "Two", ref="1"),
        ]
        self.assertEqual(self.groups(area), [{way.pk for way in ways}])

    def test_case_and_spaces_do_not_matter(self):
        area = self.make_area()
        names = [self.piste(area, 0, 100, name) for name in ("Blue Run", "blue run", "BlueRun")]
        refs = [
            self.piste(area, 5000, 5100, None, ref="7a", piste_difficulty="Easy"),
            self.piste(area, 5100, 5200, "  ", ref="7 A"),
        ]
        spaces = [self.piste(area, 9000, 9100, " "), self.piste(area, 9110, 9200, " ")]
        self.assertEqual(
            self.groups(area), [{p.pk for p in names}, {p.pk for p in refs}, {spaces[0].pk}, {spaces[1].pk}]
        )

    def test_same_groups_as_the_day_page_on_random_ways(self):
        ways_in = {}
        for seed in range(6):
            rng = random.Random(seed)
            area = self.make_area(latitude=(46.0, 69.0)[seed % 2], longitude=7.0 + seed / 4)
            north, ids = 0, set()
            for _ in range(14):
                length = rng.choice((100, 300))
                way = self.piste(
                    area,
                    north,
                    north + length,
                    rng.choice((None, None, " ", "Run", "run", "Far", "Far Funpark", "4")),
                    ref=rng.choice((None, "7", "7", "7 a", "7A")),
                    piste_difficulty=rng.choice(("easy", "easy", "Easy", "advanced", None)),
                    piste_type=rng.choice(("downhill", "connection")),
                )
                ids.add(way.pk)
                north += length + rng.choice((0, 2, 4, 6, 40, 40, 60, 60, 1900, 2100))
            self.assertEqual(set(area_map.whole_pistes([area.pk])[area.pk]), ids, "all ways inside the area")
            ways_in[area] = ids
        areas = [area.pk for area in ways_in]
        together = area_map.whole_pistes(areas)
        for seed, (area, ids) in enumerate(ways_in.items()):
            with self.subTest(seed=seed):
                days = {}
                for way, piste in _whole_pistes(ids).items():
                    days.setdefault(piste, set()).add(way)
                self.assertEqual(self.groups(area), sorted(days.values(), key=min))
                self.assertEqual({way: piste for piste, ways in days.items() for way in ways}, together[area.pk])
                for way in ids:
                    found = _whole_pistes([way])
                    alone = {other for other, piste in found.items() if piste == found[way]}
                    self.assertEqual(alone, days[together[area.pk][way]])
        # The ways exercise all three distances
        for name in ("SAME_PISTE_M", "SAME_REF_M", "TOUCH_M"):
            with patch(f"osm.area_map.{name}", 0):
                self.assertNotEqual(area_map.whole_pistes(areas), together, name)


class Caching(ResortTestCase):
    def rebuilds(self, change):
        """Whether the area's document is built again after ``change``."""
        self.read()
        change()
        with patch("osm.area_map._build", wraps=area_map._build) as build:
            self.read()
        return build.called

    def test_cached_until_the_map_changes(self):
        self.assertFalse(self.rebuilds(lambda: None))
        self.assertTrue(self.rebuilds(topology.bump_map))
        self.assertTrue(self.rebuilds(topology.bump))
        with patch("osm.area_map.FORMAT", 0):
            with patch("osm.area_map._build", wraps=area_map._build) as build:
                self.read()
        self.assertTrue(build.called)

    def test_entries_of_older_formats_are_rebuilt(self):
        key = f"areamap:{self.area.pk}"
        for old in (2, 3):  # 3: without the OSM way ids
            with self.subTest(format=old):
                self.assertTrue(self.rebuilds(lambda: cache.set(key, {**cache.get(key), "format": old})))

    def test_broken_entries_are_rebuilt(self):
        self.read()
        key = f"areamap:{self.area.pk}"
        good = cache.get(key)
        without_body = {name: value for name, value in good.items() if name != "body"}
        for entry in ("x", {}, without_body, {**good, "body": None}, {**good, "etag": None}):
            with self.subTest(entry=str(entry)[:80]):
                self.assertTrue(self.rebuilds(lambda: cache.set(key, entry)))

    def test_no_lock_for_an_id_without_a_document(self):
        uncovered = SkiArea.objects.create(osm_id=next(_osm_ids), name="No boundary")
        for pk in (uncovered.pk, 0, 10**9, 10**30):
            with CaptureQueriesContext(connection) as queries:
                self.assertIsNone(area_map.document(pk), pk)
            self.assertFalse([q for q in queries.captured_queries if "advisory" in q["sql"]], pk)

    @patch("activities.tasks.recompute_activity_segments_task")
    def test_a_segment_run_stopped_by_the_soft_limit_queues_what_it_has(self, recompute):
        before = topology.map_version()
        with patch("osm.osm_segments._update_one_piste", side_effect=[{2, 1}, SoftTimeLimitExceeded()]) as one:
            with self.assertLogs("core", "ERROR") as logs:
                update_piste_segments_task()
        self.assertEqual(one.call_count, 2)
        recompute.delay.assert_called_once_with([1, 2])
        self.assertEqual(len(logs.records), 1)
        self.assertIn("2 affected activities", logs.output[0])
        self.assertNotEqual(topology.map_version(), before)

    def test_the_soft_limit_comes_before_the_hard_one(self):
        task = update_piste_segments_task
        self.assertEqual(task.soft_time_limit, task.time_limit - 300)

    def test_a_geometry_run_that_raises_changes_the_map_version(self):
        class Killed(BaseException):
            """Past the per-piste handler."""

        Piste.objects.update(geom=None)
        before = topology.map_version()
        with patch("osm.models.Piste.update_geometry", side_effect=Killed):
            with self.assertRaises(Killed):
                update_piste_geometry_task()
        self.assertNotEqual(topology.map_version(), before)

    def test_etag_follows_the_content(self):
        _, etag = self.read()
        topology.bump_map()
        self.assertEqual(self.read()[1], etag)
        Aerialway.objects.filter(name="Bravo East").update(name="Bravo")
        self.assertEqual(self.read()[1], etag)  # still cached
        topology.bump_map()
        self.assertNotEqual(self.read()[1], etag)

    def test_import_rebuilds_and_only_nodes_or_ways_change_topology(self):
        def parse(scope):
            with patch("osm.osm_parser._run_pass", return_value=0):
                parse_osm_file("unused.pbf", scope)

        for scope, topology_changes in (
            ((True, False, False, False), True),
            ((False, True, False, False), True),
            ((False, False, True, False), False),
            ((False, False, False, True), False),
        ):
            with self.subTest(scope=scope):
                before = topology.version()
                self.assertTrue(self.rebuilds(lambda: parse(scope)))
                self.assertEqual(topology.version() != before, topology_changes)

    def test_piste_tasks_rebuild(self):
        for task in (update_piste_geometry_task, update_piste_segments):
            with self.subTest(task=task.__name__):
                Piste.objects.update(geom=None)  # something for the geometry task to do
                before = topology.version()
                self.assertTrue(self.rebuilds(task))
                self.assertEqual(topology.version(), before)

    def test_admin_edits_rebuild(self):
        self.client.force_login(User.objects.create_superuser("admin", "admin@example.test", "pw"))
        way, nodes = make_way([(10, 10), (20, 20)])
        spare_way, boundary_way = (Way.objects.create(osm_id=next(_osm_ids)) for _ in range(2))
        areas = [SkiArea.objects.create(osm_id=next(_osm_ids), name=name) for name in ("one", "two")]
        tags = {"tags": '{"a": "b"}'}
        objects = {
            Node: (
                [nodes[0], Node.objects.create(osm_id=next(_osm_ids), geom="SRID=4326;POINT(1 1)")],
                {"osm_id": nodes[0].osm_id, "geom": "SRID=4326;POINT(2 2)", **tags},
            ),
            Way: ([way, spare_way], {"osm_id": way.osm_id, **tags}),
            Piste: (
                list(Piste.objects.order_by("pk")[:2]),
                {"way": Piste.objects.order_by("pk")[0].way_id, "name": "edited"},
            ),
            SkiArea: (
                areas,
                {
                    "osm_id": areas[0].osm_id,
                    "name": "edited",
                    "ways": [boundary_way.pk],
                    "way": boundary_way.pk,
                    "country": "CH",
                    **tags,
                }
                | {
                    f"{price}_{i}": v
                    for price in ("daypass_price", "seasonpass_price")
                    for i, v in ((0, ""), (1, "CHF"))
                },
            ),
        }
        for model, ((first, second), form_data) in objects.items():
            name = f"admin:osm_{model._meta.model_name}"

            def save():
                response = self.client.post(reverse(f"{name}_change", args=[first.pk]), form_data)
                self.assertEqual(
                    response.status_code,
                    302,
                    response.status_code == 200 and response.context["adminform"].form.errors,
                )

            def delete():
                response = self.client.post(reverse(f"{name}_delete", args=[first.pk]), {"post": "yes"})
                self.assertEqual(response.status_code, 302)

            def bulk_delete():
                data = {"action": "delete_selected", "_selected_action": [second.pk], "post": "yes"}
                self.assertEqual(self.client.post(reverse(f"{name}_changelist"), data).status_code, 302)

            for change in (save, delete, bulk_delete):
                with self.subTest(model=model.__name__, change=change.__name__):
                    before = topology.version()
                    self.assertTrue(self.rebuilds(change))
                    # Ways and nodes are lift topology too
                    self.assertEqual(topology.version() != before, model in (Node, Way))

    def test_query_count_does_not_grow_with_the_lifts(self):
        def queries():
            cache.clear()
            topology.map_version()
            with CaptureQueriesContext(connection) as cold:
                self.read()
            with CaptureQueriesContext(connection) as warm:
                self.read()
            return len(cold), len(warm)

        Aerialway.objects.exclude(name="Alpha Gondola").delete()
        one = queries()
        for number in range(19):
            make_lift(f"extra {number}", [(10 + number * 20, 2900), (10 + number * 20, 2950)])
        self.assertEqual(queries(), one)
        self.assertEqual(len(self.read()[0]["lifts"]["features"]), 20)


class StoppedSegmentRun(TestCase):
    def test_the_next_run_does_not_report_the_updated_pistes_again(self):
        user = User.objects.create_user("u")
        activity_of = {}
        for number in range(2):
            y = 100 + 500 * number
            way, _ = make_way([(100, y), (100, y + 200)])
            stored = LineString(lonlat(100, y), lonlat(100, y + 100), srid=4326)  # shorter than the way
            piste = Piste.objects.create(way=way, piste_type="downhill", geom=stored)
            segment = PisteSegment.objects.create(geom=stored)
            segment.piste.add(piste)
            activity = make_activity(user)
            ActivityPisteSegment.objects.create(activity=activity, piste_segment=segment)
            activity_of[piste.pk] = activity.pk

        real, done = osm_segments._update_one_piste, []

        def stop_at_the_second(piste, *args):
            if done:
                raise SoftTimeLimitExceeded()
            done.append(piste.pk)
            return real(piste, *args)

        with patch("osm.osm_segments._update_one_piste", stop_at_the_second):
            with self.assertLogs("core", "ERROR"):
                first = update_piste_segments()
        self.assertEqual(first, {activity_of.pop(done[0])})
        self.assertEqual(update_piste_segments(), set(activity_of.values()))


class BuildLock(TransactionTestCase):
    """One builder per area. Committed data and real connections: every thread has its own."""

    def setUp(self):
        cache.clear()
        build_resort()
        self.area = SkiArea.objects.get(name="Fictive Peak")
        topology.map_version()

    def other_connection(self):
        """A second connection with an open transaction."""
        other = connections.create_connection("default")
        self.addCleanup(other.close)
        other.set_autocommit(False)
        return other

    def take_lock(self, other):
        """Whether ``other`` got the build lock of the area."""
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", [area_map.BUILD_LOCK_NAMESPACE, self.area.pk])
            return cursor.fetchone()[0]

    def lock_timeout_after_document(self):
        area_map.document(self.area.pk)
        with connection.cursor() as cursor:
            cursor.execute("SHOW lock_timeout")
            return cursor.fetchone()[0]

    def test_the_lock_timeout_ends_with_the_build(self):
        with patch("osm.area_map._build", wraps=area_map._build) as build:
            self.assertEqual(self.lock_timeout_after_document(), "0")
        self.assertTrue(build.called)

    def test_the_lock_timeout_ends_after_a_timeout(self):
        holder = self.other_connection()
        self.assertTrue(self.take_lock(holder))
        with patch("osm.area_map.LOCK_TIMEOUT", "100ms"):
            with patch("osm.area_map._store", wraps=area_map._store) as store:
                self.assertEqual(self.lock_timeout_after_document(), "0")
        self.assertEqual(store.call_count, 1)

    def reader(self, results):
        def run():
            try:
                results.append(area_map.document(self.area.pk))
            except Exception as error:
                results.append(error)
            finally:
                connection.close()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread

    def wait_for_a_waiter(self):
        deadline = time.monotonic() + 10
        with connection.cursor() as cursor:
            while time.monotonic() < deadline:
                cursor.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
                if cursor.fetchone()[0]:
                    return
                time.sleep(0.02)
        self.fail("No reader waits for the lock")

    def test_a_reader_that_waited_does_not_build(self):
        building, go_on = threading.Event(), threading.Event()
        real_build, calls, results = area_map._build, [], []

        def slow_build(*args):
            calls.append(args)
            building.set()
            go_on.wait(10)
            return real_build(*args)

        with patch("osm.area_map._build", slow_build):
            first = self.reader(results)
            self.assertTrue(building.wait(10))
            second = self.reader(results)
            try:
                self.wait_for_a_waiter()
            finally:
                go_on.set()
                first.join(10)
                second.join(10)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], results[1])

    def test_builds_without_the_lock_after_the_timeout(self):
        holder = self.other_connection()
        self.assertTrue(self.take_lock(holder))
        results = []
        with patch("osm.area_map.LOCK_TIMEOUT", "300ms"):
            started = time.monotonic()
            thread = self.reader(results)
            thread.join(10)
            waited = time.monotonic() - started
            blocked = thread.is_alive()
            holder.rollback()
            thread.join(10)
        self.assertFalse(blocked, "the reader waited for the holder")
        self.assertGreaterEqual(waited, 0.3)
        body, _ = results[0]
        self.assertEqual(json.loads(gzip.decompress(body))["id"], self.area.pk)
        self.assertEqual(cache.get(f"areamap:{self.area.pk}")["body"], body)

    def test_the_lock_ends_with_a_failed_build(self):
        with patch("osm.area_map._build", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                area_map.document(self.area.pk)
        self.assertTrue(self.take_lock(self.other_connection()))

    def test_the_lock_ends_with_a_stored_document(self):
        area_map.document(self.area.pk)
        self.assertTrue(self.take_lock(self.other_connection()))

    def test_other_database_errors_are_not_retried(self):
        with patch("osm.area_map._build", side_effect=OperationalError("gone")) as build:
            with self.assertRaises(OperationalError):
                area_map.document(self.area.pk)
        self.assertEqual(build.call_count, 1)


class Limit(ResortTestCase):
    def setUp(self):
        super().setUp()
        # Bends of about 8 m: kept at 5 m precision, dropped at 10 m
        make_piste("zigzag", [(100 + 8 * (i % 2), 100 + 40 * i) for i in range(40)])
        self.fine = len(area_map._build(self.area.pk, self.area.name, area_map.LINE_TOLERANCE))
        self.coarse = len(area_map._build(self.area.pk, self.area.name, area_map.COARSE_LINE_TOLERANCE))
        self.assertLess(self.coarse, self.fine)

    def test_rebuilt_coarser(self):
        with patch("osm.area_map.MAX_BYTES", self.coarse), self.assertNoLogs("osm.area_map", "WARNING"):
            self.assertEqual(len(gzip.decompress(area_map.document(self.area.pk)[0])), self.coarse)

    def test_still_too_large_is_served_with_a_warning(self):
        with patch("osm.area_map.MAX_BYTES", 10), self.assertLogs("osm.area_map", "WARNING") as logs:
            self.assertEqual(len(gzip.decompress(area_map.document(self.area.pk)[0])), self.coarse)
        self.assertIn(f"ski area {self.area.pk} ", logs.output[0])
