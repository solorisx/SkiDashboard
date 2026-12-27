"""The same words for a piste without name and number on every page: ``place`` and ``length`` in the answers."""

from itertools import count
from unittest.mock import patch

from django.contrib.gis.geos import LineString, Point
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import translation

from activities import piste_check
from activities.models import Lap, PisteRide
from activities.utils import day_image
from api.base import Scope
from api.days import day_figures
from osm import topology
from osm.models import Piste
from osm.tests_piste_groups import line_piste, position
from osm.tests_piste_places import make_lift

from . import test_areas
from .test_areas import AreasTestCase, at, make_covered_area, piste_groups_queued, ride

# Lanes, metres east of the area's corner, each with a piste running 800 m south from 1 000 m north
FROM, TO, NEAR, NONE, NAMED = 1000, 2000, 3000, 4500, 5500
EXPECTED = {FROM: ("from", "Sonnbahn"), TO: ("to", "Talbahn"), NEAR: ("near", "Seitenlift"), NONE: None, NAMED: None}


class PlacesInAnswers(AreasTestCase):
    def setUp(self):
        super().setUp()
        piste_groups_queued()
        # Each call goes further east: late in the whole suite that is past 180°, where nothing is near anything
        with patch.object(test_areas, "_places", count()):
            self.area = make_covered_area()
        self.area.corner = self.area.geom.extent[0] + 0.01, self.area.geom.extent[1] + 0.01
        make_lift(self.area, [(FROM - 400, 200), (FROM, 1030)], "Sonnbahn")
        make_lift(self.area, [(TO, 170), (TO + 400, 900)], "Talbahn")
        make_lift(self.area, [(NEAR + 300, 200), (NEAR + 300, 1000)], "Seitenlift")
        self.ways = {
            lane: line_piste(
                self.area, [(lane, 1000), (lane, 600)], "Egg" if lane == NAMED else None, piste_difficulty="easy"
            )
            for lane in EXPECTED
        }
        self.lower = {
            lane: line_piste(self.area, [(lane, 600), (lane, 200)], way.name) for lane, way in self.ways.items()
        }
        self.activity = self.day(at(2026, 1, 10), self.ways.values())

    def day(self, start, ways):
        activity = ride(self.user, self.area, list(ways), start)
        x, y = position(self.area, 2500, 800)
        Lap.objects.filter(activity=activity).update(
            start_position=Point(x, y, srid=4326),
            geom=LineString(position(self.area, 800, 800), position(self.area, 5800, 800), srid=4326),
        )
        return activity

    def assert_places(self, items, lanes=EXPECTED):
        """``items``: {way id: the piste as an answer has it}."""
        for lane in lanes:
            item = items[self.ways[lane].pk]
            place = EXPECTED[lane] and {"kind": EXPECTED[lane][0], "lift": EXPECTED[lane][1]}
            self.assertEqual(item.get("place"), place, lane)
            self.assertEqual(item.get("length"), None if lane == NAMED else 800, lane)

    def by_way(self, items):
        return {way: item for item in items for way in item["piste_ids"]}

    def test_the_day_and_the_runs_of_fix_this_day(self):
        data = self.get(f"/api/v1/days/{self.activity.pk}")
        self.assert_places(self.by_way(data["runs"][0]["pistes"]))
        data = self.get(f"/api/v1/days/{self.activity.pk}/rides")
        self.assert_places(self.by_way(data["runs"][0]["pistes"]))

    def test_the_text_does_not_depend_on_the_part_ridden_or_the_day(self):
        other = self.day(at(2026, 2, 1), self.lower.values())
        items = self.get(f"/api/v1/days/{other.pk}")["runs"][0]["pistes"]
        items = {way: item for item in items for way in item["piste_ids"]}
        self.assert_places({self.ways[lane].pk: items[self.lower[lane].pk] for lane in EXPECTED})

    def test_the_picker(self):
        lap = Lap.objects.get(activity=self.activity)
        found = self.get(f"/api/v1/days/{self.activity.pk}/runs/{lap.pk}/pistes")
        items = self.by_way(found)
        self.assert_places(items, [lane for lane in EXPECTED if self.ways[lane].pk in items])
        self.assertIn(self.ways[FROM].pk, items)

    def test_the_map_of_the_area(self):
        features = self.get(f"/api/v1/areas/{self.area.pk}/map")["pistes"]["features"]
        found = {feature["id"]: feature["properties"] for feature in features}
        self.assert_places(found, [FROM, TO, NEAR])
        self.assert_places({pk: {"place": None, **item} for pk, item in found.items()}, [NONE])
        for way in (self.ways[NAMED], self.lower[NAMED]):
            self.assertNotIn("place", found[way.pk])
            self.assertNotIn("length", found[way.pk])

    def test_a_name_outside_the_area_means_no_place_on_its_map(self):
        outside = line_piste(self.area, [(FROM, 200), (FROM, -2000)], None)
        Piste.objects.filter(pk=outside.pk).update(name="Egg")
        topology.bump_map()
        features = self.get(f"/api/v1/areas/{self.area.pk}/map")["pistes"]["features"]
        found = {feature["id"]: feature["properties"] for feature in features}
        self.assertEqual(found[self.ways[FROM].pk]["piste"], found[outside.pk]["piste"])
        self.assertNotIn("place", found[self.ways[FROM].pk])

    def test_most_ridden_lists_those_with_a_place(self):
        data = self.get("/api/v1/areas/most-ridden")["pistes"]
        items = {item["id"]: item for item in data["items"]}
        self.assertEqual(set(items), {self.ways[lane].pk for lane in (FROM, TO, NEAR, NAMED)})
        self.assert_places(items, [FROM, TO, NEAR, NAMED])
        self.assertTrue(data["unnamed"])

    def test_the_piste_check(self):
        self.activity.geom = LineString(position(self.area, 800, 800), position(self.area, 5800, 800), srid=4326)
        self.activity.save()
        found = piste_check.check(Scope(self.user), self.user, self.activity)["pistes"]
        self.assert_places(self.by_way(found))
        # Also of a piste that is not on the day
        PisteRide.objects.filter(piste=self.ways[FROM]).delete()
        found = piste_check.check(Scope(self.user), self.user, self.activity)["pistes"]
        self.assert_places(self.by_way(found))

    def test_the_picture_has_the_same_words(self):
        figures = day_figures(Scope(self.user), self.user, self.activity)
        rides = figures["runs"][0]["pistes"]
        texts = (
            ("en", ["Piste from Sonnbahn", "Piste to Talbahn", "Piste near Seitenlift", "Unnamed piste", "Egg"]),
            ("de", ["Piste ab Sonnbahn", "Piste bis Talbahn", "Piste bei Seitenlift", "Piste ohne Namen", "Egg"]),
            (
                "fr",
                ["Piste depuis Sonnbahn", "Piste vers Talbahn", "Piste près de Seitenlift", "Piste sans nom", "Egg"],
            ),
        )
        items = self.by_way(rides)
        for language, expected in texts:
            with translation.override(language):
                self.assertEqual([day_image._name(items[self.ways[lane].pk]) for lane in EXPECTED], expected)

    def test_at_most_two_more_queries_and_none_without_an_unnamed_piste(self):
        def reads(url):
            topology.bump_map()  # nothing kept
            with CaptureQueriesContext(connection) as captured:
                self.get(url)
            return [query["sql"] for query in captured if "ST_IsClosed(geom), COALESCE(length, 0)" in query["sql"]
                    or "WITH near AS MATERIALIZED" in query["sql"]]  # fmt: skip

        named = self.day(at(2026, 3, 1), [self.ways[NAMED]])
        lap = Lap.objects.get(activity=self.activity)
        for url in (f"/api/v1/days/{self.activity.pk}", f"/api/v1/days/{self.activity.pk}/rides"):
            self.assertEqual(len(reads(url)), 2, url)
        for url in (f"/api/v1/days/{named.pk}", f"/api/v1/days/{named.pk}/rides"):
            self.assertEqual(reads(url), [], url)
        for url in (
            f"/api/v1/areas/{self.area.pk}/map",
            "/api/v1/areas/most-ridden",
            f"/api/v1/days/{self.activity.pk}/runs/{lap.pk}/pistes",
        ):
            self.assertEqual(len(reads(url)), 2, url)
        # The list of days names no piste
        self.assertEqual(reads("/api/v1/days"), [])

    def test_the_picture_tells_two_of_one_text_apart_by_their_length(self):
        rides = [
            {"piste_ids": [pk], "name": None, "ref": None, "difficulty": "easy", "length": length, "listed": True,
             "place": {"kind": "from", "lift": lift}}
            for pk, length, lift in ((1, 2100, "Sonnbahn"), (2, 900, "Sonnbahn"), (3, 500, "Talbahn"))
        ]  # fmt: skip
        picture = day_image.Picture()
        with patch.object(picture, "text", wraps=picture.text) as written:
            day_image._lists(picture, [[(ride, 1, False) for ride in rides]], 1000, day_image._colours("UTC"))
        texts = [call.args[2] for call in written.call_args_list]
        self.assertEqual([text for text in texts if text.endswith("km")], ["2.1 km", "0.9 km"])
