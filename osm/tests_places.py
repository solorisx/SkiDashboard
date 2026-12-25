"""Countries and regions (ADR-0015): the script that makes the file, the file, loading it and the new fields.

The service is never asked: its answers here are made up.
"""

import gzip
import importlib
import json
import tempfile
from pathlib import Path
from unittest import mock

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point, Polygon
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from osm.boundaries import make_boundaries
from osm.boundaries.load import FILE, decode_ring, encode_ring, load_regions, outline_of
from osm.models import Region, SkiArea

load_migration = importlib.import_module("osm.migrations.0027_load_regions")


def square(west, south, size=1.0):
    east, north = west + size, south + size
    return [(west, south), (east, south), (east, north), (west, north), (west, south)]


def row(code, *rings, name=None):
    name = name or code
    return {
        "code": code,
        "country": code[:2],
        "name": name,
        "name_en": name,
        "name_de": name,
        "name_fr": name,
        "polygons": [[encode_ring(ring)] for ring in rings],
    }


class TempDirMixin:
    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def file(self, *rows):
        path = self.directory / "regions.jsonl.gz"
        with gzip.open(path, "wt", encoding="utf-8") as out:
            out.writelines(json.dumps(record) + "\n" for record in [{"date": "2026-01-01"}, *rows])
        return path


class EncodingTests(SimpleTestCase):
    def test_round_trip(self):
        ring = [(7.0001, 46.5), (-0.5, 46.5), (-0.5, -33.0009), (7.0001, 46.5)]
        steps = encode_ring(ring)
        self.assertEqual(decode_ring(steps), ring)
        self.assertEqual(steps[:4], [70001, 465000, -75001, 0])


class LoadTests(TempDirMixin, TestCase):
    def setUp(self):
        super().setUp()
        Region.objects.all().delete()  # what the migration loaded

    def test_rows_are_written_and_a_second_load_keeps_them(self):
        path = self.file(row("AA", square(0, 0)), row("AA-1", square(0, 0, 0.5), square(0.5, 0.5, 0.5)))
        self.assertEqual(load_regions(path=path), 2)
        ids = dict(Region.objects.values_list("code", "id"))
        region = Region.objects.get(code="AA-1")
        self.assertEqual((region.country, region.name_fr, len(region.geom)), ("AA", "AA-1", 2))
        self.assertEqual(region.geom.srid, 4326)
        self.assertEqual(load_regions(path=path), 2)
        self.assertEqual(dict(Region.objects.values_list("code", "id")), ids)

    def test_a_newer_file_changes_rows_by_code_and_removes_the_others(self):
        load_regions(path=self.file(row("AA", square(0, 0)), row("BB", square(2, 0))))
        area = SkiArea.objects.create(osm_id=1, region=Region.objects.get(code="BB"))
        kept = Region.objects.get(code="AA").id
        load_regions(path=self.file(row("AA", square(0, 0, 2), name="New")))
        self.assertEqual(list(Region.objects.values_list("id", "name")), [(kept, "New")])
        self.assertEqual(Region.objects.get().geom.extent, (0, 0, 2, 2))
        area.refresh_from_db()
        self.assertIsNone(area.region_id)

    def test_outlines_are_not_read_while_loading(self):
        path = self.file(row("AA", square(0, 0)))
        load_regions(path=path)
        with CaptureQueriesContext(connection) as queries:
            load_regions(path=path)
        reads = [q["sql"] for q in queries if q["sql"].startswith("SELECT") and '"geom"' in q["sql"]]
        self.assertEqual(reads, [])

    def test_a_broken_file_changes_nothing(self):
        load_regions(path=self.file(row("AA", square(0, 0))))
        broken = self.file(row("BB", square(2, 0)), {"code": "CC"})
        with self.assertRaises(KeyError):
            load_regions(path=broken)
        self.assertEqual(list(Region.objects.values_list("code", flat=True)), ["AA"])

    def test_the_migration_loads_and_a_failure_does_not_stop_it(self):
        with mock.patch("osm.boundaries.load.gzip.open", side_effect=OSError("unreadable")):
            with self.assertLogs("core", "ERROR") as logs:
                load_migration.load(apps, None)
        self.assertIn("The regions were not loaded", logs.output[0])
        self.assertFalse(Region.objects.exists())
        # The connection still works, as the rest of the deployment needs it to
        load_migration.load(apps, None)
        self.assertTrue(Region.objects.filter(code="CH-VS").exists())


class FieldTests(TestCase):
    def test_the_previous_release_can_insert_an_area(self):
        """It names none of the new columns."""
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO osm_skiarea (osm_id, tags, daypass_price_currency, seasonpass_price_currency,"
                " created_on, modified_on) VALUES (7, '{}', 'CHF', 'CHF', now(), now())"
            )
        area = SkiArea.objects.get(osm_id=7)
        self.assertEqual(
            (area.region_id, area.place_fixed, area.lift_count, area.counted_since), (None, False, 0, None)
        )

    def test_staff_can_fix_the_place_of_an_area_without_ways(self):
        area = SkiArea.objects.create(osm_id=1, name="Area")  # no ways, empty tags
        region, _ = Region.objects.update_or_create(
            code="CH-VS", defaults={"country": "CH", "geom": outline_of(row("CH-VS", square(7, 46)))}
        )
        self.client.force_login(get_user_model().objects.create_superuser("staff", "staff@example.com", "pw"))
        url = reverse("admin:osm_skiarea_change", args=[area.id])
        form = self.client.get(url).context["adminform"].form
        # None is an input: way and ways would each offer every way of the map
        self.assertFalse({"way", "ways", "tags"} & set(form.fields))
        response = self.client.post(
            url,
            {
                "osm_id": 1,
                "name": "Area",
                "country": "CH",
                "region": region.id,
                "place_fixed": "on",
                "daypass_price_1": "CHF",
                "seasonpass_price_1": "CHF",
            },
        )
        self.assertRedirects(response, reverse("admin:osm_skiarea_changelist"))
        area.refresh_from_db()
        self.assertEqual((area.region_id, area.place_fixed, str(area.country)), (region.id, True, "CH"))

    def test_the_admin_form_of_an_area_reads_no_outline(self):
        area = SkiArea.objects.create(osm_id=1, name="Area")
        Region.objects.update_or_create(
            code="CH-VS",
            defaults={"country": "CH", "geom": outline_of(row("CH-VS", square(7, 46)))},
        )
        self.client.force_login(get_user_model().objects.create_superuser("staff", "staff@example.com", "pw"))
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("admin:osm_skiarea_change", args=[area.id]))
        self.assertContains(response, "CH-VS ")
        self.assertContains(response, "place_fixed")
        self.assertNotContains(response, 'name="lift_count"')
        self.assertEqual([q["sql"] for q in queries if '"osm_region"."geom"' in q["sql"]], [])


class FileTests(TestCase):
    """The file in the repository, loaded."""

    @classmethod
    def setUpTestData(cls):
        # The migration has loaded it, unless a test that empties the database ran in a kept one
        if not Region.objects.exists():
            load_regions()

    # A point in the middle of a place, away from a border unless the name says so
    PLACES = {
        "Ischgl": (10.2917, 47.0122, "AT-7"),
        "Samnaun": (10.3601, 46.9422, "CH-GR"),
        "Zermatt": (7.7491, 46.0207, "CH-VS"),
        "Cervinia": (7.6318, 45.9349, "IT-23"),
        "La Rosiere": (6.8490, 45.6277, "FR-73"),
        "Montgenevre": (6.7226, 44.9308, "FR-05"),
        "Nassfeld": (13.2775, 46.5595, "AT-2"),
        "Bolzano": (11.3548, 46.4983, "IT-BZ"),
        "Trento": (11.1211, 46.0664, "IT-TN"),
        "Garmisch": (11.0958, 47.4921, "DE-BY"),
    }

    def codes_at(self, lon, lat):
        return list(Region.objects.filter(geom__intersects=Point(lon, lat)).values_list("code", flat=True))

    def test_size_and_licence(self):
        self.assertLess(FILE.stat().st_size, 5_000_000)
        with gzip.open(FILE, "rt", encoding="utf-8") as lines:
            header = json.loads(next(lines))
        self.assertEqual(header["attribution"], "© OpenStreetMap contributors")
        self.assertIn("odbl", header["licence"])
        self.assertEqual(header["modified"], "simplified")
        self.assertRegex(header["date"], r"^20\d\d-")
        note = FILE.with_name("README.md").read_text()
        for needed in ("© OpenStreetMap contributors", "https://opendatacommons.org/licenses/odbl/1-0/", "simplified"):
            self.assertIn(needed, note)

    def test_the_regions_of_the_five_countries(self):
        codes = set(Region.objects.values_list("code", flat=True))
        count = {country: sum(code.startswith(f"{country}-") for code in codes) for country in ("CH", "AT", "DE", "IT")}
        self.assertEqual(count, {"CH": 26, "AT": 9, "DE": 16, "IT": 21})
        self.assertNotIn("IT-32", codes)
        self.assertLessEqual({"FR-05", "FR-73", "FR-74", "FR-2A", "IT-BZ", "IT-TN", "XK", "US", "JP", "LI"}, codes)
        self.assertGreaterEqual(sum(code.startswith("FR-") for code in codes), 96)
        # Every region has its country's row, and no other country has regions
        regions = {code for code in codes if "-" in code}
        self.assertEqual({code[:2] for code in regions}, {"CH", "AT", "DE", "IT", "FR"})
        self.assertLessEqual({code[:2] for code in regions}, codes)

    def test_places(self):
        for place, (lon, lat, code) in self.PLACES.items():
            with self.subTest(place):
                self.assertEqual(sorted(self.codes_at(lon, lat)), sorted([code, code[:2]]))
        self.assertEqual(self.codes_at(21.1655, 42.6629).count("XK"), 1)  # Pristina
        self.assertEqual(self.codes_at(-30.0, 40.0), [])  # the open sea

    def test_names(self):
        grisons = Region.objects.defer("geom").get(code="CH-GR")
        self.assertEqual(
            (grisons.name, grisons.name_en, grisons.name_de, grisons.name_fr),
            ("Graubünden/Grischun/Grigioni", "Grisons", "Graubünden", "Grisons"),
        )
        austria = Region.objects.defer("geom").get(code="AT")
        self.assertEqual(
            (austria.name, austria.name_en, austria.name_de, austria.name_fr),
            ("Österreich", "Austria", "Österreich", "Autriche"),
        )

    def test_neighbours_neither_overlap_nor_leave_gaps(self):
        with connection.cursor() as cursor:
            # km² near 46° north
            area = "ST_Area(%s) * 111.32 * 111.32 * cos(radians(46.5))"
            cursor.execute(
                f"SELECT COALESCE(sum({area % 'ST_Intersection(a.geom, b.geom)'}), 0) FROM osm_region a"
                " JOIN osm_region b ON a.code < b.code AND ST_Intersects(a.geom, b.geom)"
                " WHERE a.code = ANY(%(codes)s) AND b.code = ANY(%(codes)s)",
                {"codes": ["CH", "AT", "IT", "LI"]},
            )
            self.assertLess(cursor.fetchone()[0], 1)
            # The cantons fill Switzerland. Lakes may belong to no canton in the map, hence not to the square metre
            cursor.execute(
                f"SELECT {area % 'ST_SymDifference(c.geom, ST_Union(r.geom))'} FROM osm_region c"
                " JOIN osm_region r ON r.country = 'CH' AND r.code != 'CH' WHERE c.code = 'CH' GROUP BY c.geom"
            )
            self.assertLess(cursor.fetchone()[0], 1)

    def test_every_outline_is_valid(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT code FROM osm_region WHERE NOT ST_IsValid(geom) OR ST_IsEmpty(geom)")
            self.assertEqual(cursor.fetchall(), [])


class SimplifyTests(SimpleTestCase):
    def test_the_ends_stay_and_what_is_within_100_m_goes(self):
        line = [(7.0, 46.0), (7.001, 46.0002), (7.002, 46.0), (7.003, 46.01), (7.004, 46.0)]
        self.assertEqual(make_boundaries.simplify(line), [line[0], line[2], line[3], line[4]])

    def test_longitude_is_measured_in_metres(self):
        # 0.0015 degrees east of the straight line are about 167 m at the equator, but 75 m at 63.3° north
        def bent(lat):
            return [(7.0, lat), (7.0015, lat + 0.01), (7.0, lat + 0.02)]

        self.assertEqual(len(make_boundaries.simplify(bent(0))), 3)
        self.assertEqual(len(make_boundaries.simplify(bent(63.3))), 2)

    def test_a_ring_in_one_way_stays_a_ring(self):
        ring = square(7, 46, 0.01)
        self.assertEqual(make_boundaries.simplify(ring), ring)


class RingTests(SimpleTestCase):
    def test_lines_join_in_any_order_and_direction(self):
        a, b, c, d = (0, 0), (1, 0), (1, 1), (0, 1)
        closed, left_over = make_boundaries.rings([[a, b], [c, b], [d, a], [c, d]])
        self.assertEqual(left_over, 0)
        self.assertEqual(len(closed), 1)
        self.assertEqual(set(closed[0]), {a, b, c, d})
        self.assertEqual(closed[0][0], closed[0][-1])

    def test_rings_that_touch_in_a_node_are_two(self):
        first, second = square(0, 0), square(1, 1)
        closed, left_over = make_boundaries.rings([first[:3], second, first[2:]])
        self.assertEqual((len(closed), left_over), (2, 0))

    def test_a_line_that_closes_nothing_is_counted(self):
        self.assertEqual(make_boundaries.rings([[(0, 0), (1, 0)]]), ([], 1))

    def test_small_gaps_are_closed(self):
        # 0.05 degrees of latitude are about 5.6 km, 0.2 about 22 km
        lines = [[(0, 0), (1, 0)], [(1, 0.05), (1, 1), (0, 1), (0, 0)]]
        added = make_boundaries.gaps(lines)
        self.assertEqual(added, [[(1, 0), (1, 0.05)]])
        self.assertEqual(make_boundaries.rings(lines + added)[1], 0)
        self.assertEqual(make_boundaries.gaps([[(0, 0), (1, 0)], [(1, 0.2), (0, 0)]]), [])

    def test_a_ring_across_the_180th_meridian_is_cut(self):
        ring = [(179, 0), (-179, 0), (-179, 1), (179, 1), (179, 0)]
        parts = make_boundaries.outline([ring], [])
        self.assertEqual(sorted(part.extent for part in parts), [(-180, 0, -179, 1), (179, 0, 180, 1)])

    def test_a_ring_that_crosses_itself_is_mended_on_the_grid(self):
        # The crossing, (0.00015, 0.00015), is between two points of the grid
        parts = make_boundaries.outline([[(0, 0), (0.0003, 0.0003), (0.0003, 0), (0, 0.0003), (0, 0)]], [])
        self.assertTrue(parts)
        for part in parts:
            self.assertTrue(part.valid)
            for x, y in part[0].coords:
                self.assertEqual((round(x, 4), round(y, 4)), (x, y))

    def test_a_hole_goes_to_the_smallest_larger_shell_around_it(self):
        # A lake with an island that has a pond: the middle of the lake is on the island
        parts = make_boundaries.outline([square(0, 0, 10), square(4, 4, 2)], [square(3, 3, 4), square(4.5, 4.5, 0.5)])
        self.assertEqual(sorted((part.extent, len(part)) for part in parts), [((0, 0, 10, 10), 2), ((4, 4, 6, 6), 2)])


class CodeTests(SimpleTestCase):
    def test_which_relations_become_rows(self):
        for tags, code in (
            ({"admin_level": "2", "ISO3166-1:alpha2": "CH"}, "CH"),
            ({"admin_level": "2", "ISO3166-1": "XK"}, "XK"),
            ({"admin_level": "2"}, None),
            ({"admin_level": "4", "ISO3166-2": "CH-VS"}, "CH-VS"),
            ({"admin_level": "4", "ISO3166-2": "IT-32"}, None),
            ({"admin_level": "6", "ISO3166-2": "IT-BZ"}, "IT-BZ"),
            ({"admin_level": "6", "ISO3166-2": "IT-TO"}, None),
            ({"admin_level": "6", "ISO3166-2": "FR-74"}, "FR-74"),
            ({"admin_level": "4", "ISO3166-2": "FR-ARA"}, None),
            ({"admin_level": "4", "ISO3166-2": "US-CO"}, None),
        ):
            with self.subTest(tags=tags):
                self.assertEqual(make_boundaries.code_of(tags), code)


def relation(osm_id, tags, outer, inner=()):
    members = [{"type": "way", "ref": ref, "role": "outer"} for ref in outer]
    members += [{"type": "way", "ref": ref, "role": "inner"} for ref in inner]
    return {"type": "relation", "id": osm_id, "tags": {"admin_level": "2", **tags}, "members": members}


def way(osm_id, *points):
    return {"type": "way", "id": osm_id, "geometry": [{"lon": x, "lat": y} for x, y in points]}


class ScriptTests(TempDirMixin, SimpleTestCase):
    """Two square countries with a zigzag as their common border."""

    # The second point is about 30 m off the straight line from the first to the third
    BORDER = [(8.0, 46.0), (8.0254, 46.2), (8.05, 46.4), (7.95, 46.6), (8.0, 47.0)]

    def answer(self, **extra):
        return {
            "osm3s": {"timestamp_osm_base": "2026-01-01T00:00:00Z"},
            "elements": [
                relation(1, {"ISO3166-1:alpha2": "AA", "name": "Aaland", "name:de": "Aland"}, [10, 11]),
                relation(2, {"ISO3166-1:alpha2": "BB", "name": "Bee"}, [10, 12]),
                relation(3, {"name": "Without a code"}, [10]),
                way(10, *self.BORDER),
                way(11, (8.0, 47.0), (7.0, 47.0), (7.0, 46.0), (8.0, 46.0)),
                way(12, (8.0, 47.0), (9.0, 47.0), (9.0, 46.0), (8.0, 46.0)),
            ],
            **extra,
        }

    def make(self, answer):
        raw, out = self.directory / "raw.json.gz", self.directory / "out.jsonl.gz"
        with gzip.open(raw, "wt", encoding="utf-8") as stream:
            json.dump(answer, stream)
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("asked again")):
            make_boundaries.main(["--raw", str(raw), "--out", str(out)])
        with gzip.open(out, "rt", encoding="utf-8") as lines:
            return [json.loads(line) for line in lines], out

    def test_neighbours_keep_one_common_border(self):
        (header, first, second), _ = self.make(self.answer())
        self.assertEqual((header["date"], header["tolerance_m"]), ("2026-01-01T00:00:00Z", 100))
        self.assertEqual(
            (first["code"], first["name"], first["name_de"], first["name_fr"]), ("AA", "Aaland", "Aland", "Aaland")
        )
        a, b = outline_of(first), outline_of(second)
        self.assertEqual(a.intersection(b).area, 0)
        self.assertAlmostEqual(a.union(b).area, Polygon(square(7, 46, 1)).area + 1.0, places=9)
        self.assertEqual(a.union(b).num_geom if a.union(b).geom_type == "MultiPolygon" else 1, 1)
        # The point 30 m off the line is gone from both, the ones kilometres off are in both
        for outline in (a, b):
            points = set(outline[0][0].coords)
            self.assertNotIn(self.BORDER[1], points)
            self.assertLessEqual(set(self.BORDER[2:4]), points)

    def test_a_border_broken_in_the_map_still_gives_a_row(self):
        answer = self.answer()
        # Way 11 stops about 1 km before it meets way 10
        answer["elements"][4] = way(11, (8.0, 47.0), (7.0, 47.0), (7.0, 46.0), (7.987, 46.0))
        (_, first, _), _ = self.make(answer)
        self.assertEqual(first["code"], "AA")
        self.assertAlmostEqual(outline_of(first).area, 1.0, delta=0.05)

    def test_a_failed_build_keeps_the_old_file(self):
        _, out = self.make(self.answer())
        before = out.read_bytes()
        with mock.patch.object(make_boundaries, "outline", side_effect=ValueError("no")):
            with self.assertRaises(ValueError):
                self.make(self.answer())
        self.assertEqual(out.read_bytes(), before)

    def test_the_same_answer_gives_the_same_file(self):
        _, out = self.make(self.answer())
        first = out.read_bytes()
        self.make(self.answer())
        self.assertEqual(out.read_bytes(), first)

    def test_an_incomplete_answer_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "timed out"):
            self.make(self.answer(remark="runtime error: Query timed out"))

    def test_the_service_is_asked_once_with_a_user_agent(self):
        raw = self.directory / "raw.json.gz"
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.headers = {"Content-Encoding": "gzip"}
        response.read.side_effect = [gzip.compress(b"{}"), b""]
        with mock.patch("urllib.request.urlopen", return_value=response) as urlopen:
            make_boundaries.main(["--raw", str(raw), "--download-only"])
            make_boundaries.main(["--raw", str(raw), "--download-only"])
        urlopen.assert_called_once()
        self.assertEqual(urlopen.call_args.args[0].get_header("User-agent"), make_boundaries.USER_AGENT)
        self.assertEqual(gzip.decompress(raw.read_bytes()), b"{}")
