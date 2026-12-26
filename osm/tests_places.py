"""Countries and regions (ADR-0015): the script that makes the file, the file, loading it, the new fields and the
places of the ski areas.

The service is never asked: its answers here are made up. Countries and areas of the places tests are boxes in resort
metres.
"""

import gzip
import importlib
import json
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from celery.signals import worker_ready
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.gis.geos import MultiPolygon, Point, Polygon
from django.core.cache import cache
from django.db import OperationalError, connection, connections
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities.models import Activity
from activities.tests.regression.resort import lonlat
from cost.tasks import recompute_activity_costs
from osm import places, tasks
from osm.boundaries import make_boundaries
from osm.boundaries.load import FILE, decode_ring, encode_ring, load_regions, outline_of
from osm.models import Region, SkiArea
from osm.tests_area_map import make_lift, make_piste, make_way

load_migration = importlib.import_module("osm.migrations.0027_load_regions")
queue_migration = importlib.import_module("osm.migrations.0028_queue_places")
names_migration = importlib.import_module("osm.migrations.0029_region_names")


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


class NameTests(SimpleTestCase):
    def test_the_file_names_regions_as_they_are_called(self):
        with gzip.open(FILE, "rt", encoding="utf-8") as lines:
            next(lines)
            rows = {row["code"]: row for row in map(json.loads, lines)}
        for code, record in rows.items():
            self.assertEqual(make_boundaries.renamed(dict(record)), record, code)
        self.assertEqual((rows["IT-BZ"]["name_de"], rows["IT-TN"]["name_en"]), ("Südtirol", "Trentino"))
        self.assertEqual((rows["CH-VS"]["name_en"], rows["FR-73"]["name_de"]), ("Valais", "Savoie"))


class NameMigrationTests(TestCase):
    def rows(self):
        return list(Region.objects.order_by("code").values_list("id", "code", "name", "name_en", "name_de", "name_fr"))

    def run_it(self):
        with CaptureQueriesContext(connection) as queries:
            names_migration.reload(apps, None)
        return [q["sql"][:60] for q in queries if q["sql"].startswith(("INSERT", "UPDATE", "DELETE"))]

    def test_old_names_become_the_new_ones_and_nothing_else_changes(self):
        load_regions()
        new = self.rows()
        Region.objects.filter(code="IT-BZ").update(name="Bolzano - Bozen", name_de="Bozen")
        Region.objects.filter(code="CH-VS").update(name_en="Valais/Wallis")
        valais = Region.objects.defer("geom").get(code="CH-VS")
        area = SkiArea.objects.create(osm_id=1, region=valais, country="FR", place_fixed=True)
        before = SkiArea.objects.values().get(pk=area.pk)

        self.assertEqual(len(self.run_it()), 2)

        self.assertEqual(self.rows(), new)  # ids too
        self.assertEqual(SkiArea.objects.values().get(pk=area.pk), before)
        self.assertEqual(self.run_it(), [])

    def test_an_empty_table_is_left_empty(self):
        Region.objects.all().delete()
        self.assertEqual(self.run_it(), [])
        self.assertFalse(Region.objects.exists())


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


def box(west, south, east, north):
    """A box in resort metres."""
    ring = [lonlat(x, y) for x, y in ((west, south), (east, south), (east, north), (west, north), (west, south))]
    return MultiPolygon(Polygon(ring), srid=4326)


def make_region(code, *extent):
    return Region.objects.create(code=code, country=code[:2], geom=box(*extent))


class PlacesTestCase(TestCase):
    """AA in the west with the regions AA-1 (north) and AA-2, BB in the east without any."""

    def setUp(self):
        cache.clear()
        Region.objects.all().delete()  # what the migration loaded
        self.aa = make_region("AA", -20000, -20000, 0, 20000)
        self.north = make_region("AA-1", -20000, 0, 0, 20000)
        self.south = make_region("AA-2", -20000, -20000, 0, 0)
        self.bb = make_region("BB", 0, -20000, 20000, 20000)
        self.ids = iter(range(1, 1000))

    def area(self, *extent, name="Area", **fields):
        geom = box(*extent) if extent else None
        return SkiArea.objects.create(osm_id=next(self.ids), name=name, geom=geom, **fields)

    def with_lifts(self, count, *extent, **fields):
        """An area with ``count`` chair lifts inside, 10 m apart from its west edge."""
        area = self.area(*extent, **fields)
        for index in range(count):
            x = extent[0] + 10 + index * 10
            make_lift(f"Lift {index}", [(x, extent[1] + 10), (x, extent[1] + 100)])
        return area

    def run_places(self):
        with self.captureOnCommitCallbacks(execute=True):
            return places.update_places()

    def place(self, area):
        area.refresh_from_db()
        return area.region.code if area.region else None, area.country.code or None


class PlaceTests(PlacesTestCase):
    def test_the_country_with_the_largest_share_then_its_region(self):
        in_north = self.area(-5000, 1000, -4000, 2000)
        in_bb = self.area(-400, 1000, 600, 2000)
        # 55 % in AA, half of that in each region, and 45 % in BB: more of BB than of either region
        both = self.area(-550, -500, 450, 500)
        mostly_south = self.area(-3000, -700, -2000, 300)
        self.run_places()
        self.assertEqual(self.place(in_north), ("AA-1", "AA"))
        self.assertEqual(self.place(in_bb), ("BB", "BB"))
        self.assertEqual(self.place(both)[1], "AA")
        self.assertIn(self.place(both)[0], ("AA-1", "AA-2"))
        self.assertEqual(self.place(mostly_south), ("AA-2", "AA"))

    def test_land_in_two_countries_goes_to_the_smaller(self):
        make_region("CC", 5000, -1000, 8000, 1000)  # inside BB
        inside = self.area(6000, 0, 6500, 500)
        mostly = self.area(7400, 0, 8400, 500)  # 60 % also CC
        partly = self.area(7600, 0, 8600, 500)  # 40 % also CC
        point = self.area()
        make_way_of(point, (6000, 0))
        self.run_places()
        self.assertEqual([self.place(area)[1] for area in (inside, mostly, partly, point)], ["CC", "CC", "BB", "CC"])

    def test_outside_all_outlines_the_nearest_within_1_km(self):
        near = self.area(20500, 0, 20600, 100)
        far = self.area(21200, 0, 21300, 100, country="CH")
        near_south = self.area(-20600, -5000, -20500, -4900)
        self.run_places()
        self.assertEqual(self.place(near), ("BB", "BB"))
        self.assertEqual(self.place(far), (None, None))
        self.assertEqual(self.place(near_south), ("AA-2", "AA"))

    def test_without_an_outline_a_piste_decides_else_another_way(self):
        by_piste, by_way, nothing = self.area(), self.area(), self.area(country="CH")
        make_way_of(by_piste, (-100, 100))  # in AA, and stored before the piste
        by_piste.ways.add(make_piste("Run", [(100, 100), (200, 100)]).way)
        make_way_of(by_way, (-100, 100))
        self.run_places()
        self.assertEqual(self.place(by_piste), ("BB", "BB"))
        self.assertEqual(self.place(by_way), ("AA-1", "AA"))
        self.assertEqual(self.place(nothing), (None, None))

    def test_a_fixed_place_is_left_alone(self):
        fixed = self.with_lifts(3, -5000, 1000, -4000, 2000, place_fixed=True, country="BB", region=self.bb)
        SkiArea.objects.filter(pk=fixed.pk).update(country="bb")
        self.run_places()
        self.assertEqual(SkiArea.objects.values_list("country", flat=True).get(pk=fixed.pk), "bb")
        self.assertEqual(self.place(fixed)[0], "BB")
        self.assertEqual((fixed.lift_count, fixed.counted_since), (3, date.today()))

    def test_a_place_fixed_during_the_run_is_left_alone(self):
        area = self.area(-5000, 1000, -4000, 2000)
        counted = places._counted

        def fix(*args):
            SkiArea.objects.filter(pk=area.pk).update(place_fixed=True, country="BB", region=self.bb)
            return counted(*args)

        with mock.patch.object(places, "_counted", side_effect=fix):
            self.run_places()
        self.assertEqual(self.place(area), ("BB", "BB"))

    def test_a_stored_country_is_written_in_capitals(self):
        area = self.area(100, 0, 200, 100)
        SkiArea.objects.filter(pk=area.pk).update(country="bb")
        self.run_places()
        self.assertEqual(SkiArea.objects.values_list("country", flat=True).get(pk=area.pk), "BB")

    def test_a_second_run_writes_nothing(self):
        self.with_lifts(3, -5000, 1000, -4000, 2000)
        self.area()
        self.assertEqual(self.run_places(), 1)
        before = list(SkiArea.objects.order_by("pk").values_list("modified_on", flat=True))
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.run_places(), 0)
        self.assertEqual([q["sql"] for q in queries if "UPDATE osm_skiarea" in q["sql"]], [])
        self.assertEqual(list(SkiArea.objects.order_by("pk").values_list("modified_on", flat=True)), before)

    def test_an_empty_table_is_loaded_first(self):
        Region.objects.all().delete()
        with mock.patch.object(places, "load_regions", side_effect=lambda: make_region("BB", 0, 0, 100, 100)) as load:
            area = self.area(10, 10, 20, 20)
            self.run_places()
            self.run_places()
        load.assert_called_once_with()
        self.assertEqual(self.place(area), ("BB", "BB"))

    def test_a_failed_load_changes_nothing(self):
        Region.objects.all().delete()
        area = self.area(10, 10, 20, 20, country="CH")
        with mock.patch.object(places, "load_regions", side_effect=OSError):
            with self.assertRaises(OSError):
                self.run_places()
        self.assertEqual(self.place(area), (None, "CH"))


class LockTests(PlacesTestCase):
    def hold_the_lock(self):
        other = connections.create_connection("default")
        self.addCleanup(other.close)
        with other.cursor() as cursor:  # another run, until its connection closes
            cursor.execute("SELECT pg_advisory_lock(%s, 0)", [places.LOCK_NAMESPACE])
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '200ms'")

    def test_a_run_waits_for_the_one_before(self):
        self.hold_the_lock()
        with self.assertRaisesMessage(OperationalError, "lock timeout"):
            places.update_places()

    def test_pending_areas_are_forgotten_only_between_runs(self):
        cache.set(places.PENDING_COSTS_KEY, [1], None)
        self.hold_the_lock()
        with self.assertRaisesMessage(OperationalError, "lock timeout"):
            places._queue_pending_costs([])
        self.assertEqual(cache.get(places.PENDING_COSTS_KEY), [1])


def make_way_of(area, at):
    """A way of an area without an outline, starting ``at``."""
    way, _ = make_way([at, (at[0], at[1] + 50)])
    area.ways.add(way)
    return way


class CountedTests(PlacesTestCase):
    def counted(self, *areas):
        for area in areas:
            area.refresh_from_db()
        return [area.counted_since is not None for area in areas]

    def test_lifts_on_the_map_without_carpets_and_rope_tows(self):
        area = self.with_lifts(3, 100, 0, 1100, 1000)
        for kind in ("magic_carpet", "rope_tow", "zip_line"):
            make_lift(kind, [(600, 10), (600, 100)], kind=kind)
        long_ago = datetime(2020, 1, 1, tzinfo=timezone.utc)
        make_lift("Gone", [(700, 10), (700, 100)], verified_on=long_ago)
        for x in (800, 900, 950):
            make_lift("Living", [(x, 10), (x, 100)], verified_on=datetime.now(timezone.utc))
        two = self.with_lifts(2, 2000, 0, 3000, 1000)
        self.run_places()
        self.assertEqual(self.counted(area, two), [True, False])
        self.assertEqual((area.lift_count, two.lift_count), (6, 2))

    def test_only_covered_areas_of_the_latest_import_in_a_country(self):
        now = datetime.now(timezone.utc)
        living = self.with_lifts(3, 100, 0, 200, 200, verified_on=now)
        gone = self.with_lifts(3, 300, 0, 400, 200, verified_on=now - timedelta(days=30))
        unnamed = self.with_lifts(3, 500, 0, 600, 200, name="Unnamed area 5", verified_on=now)
        nowhere = self.with_lifts(3, 30000, 0, 30100, 200, verified_on=now)
        self.run_places()
        self.assertEqual(self.counted(living, gone, unnamed, nowhere), [True, False, False, False])
        self.assertEqual(gone.lift_count, 3)

    def test_nothing_is_gone_if_under_half_are_recent(self):
        now = datetime.now(timezone.utc)
        first = self.with_lifts(3, 100, 0, 200, 200, verified_on=now)
        old = [self.with_lifts(3, x, 0, x + 100, 200, verified_on=now - timedelta(days=30)) for x in (300, 500)]
        self.run_places()
        self.assertEqual(self.counted(first, *old), [True, True, True])

    def test_a_collection_does_not_count_and_the_areas_inside_do(self):
        west = self.with_lifts(3, 100, 0, 1100, 1000)
        east = self.with_lifts(3, 2000, 0, 3000, 1000)
        # 95 % of the eastern one lies inside
        both = self.area(0, -100, 2950, 1100)
        self.run_places()
        self.assertEqual(self.counted(west, east, both), [True, True, False])
        self.assertEqual(both.lift_count, 6)

    def test_what_is_no_collection(self):
        # Copies of one outline don't exclude each other
        inner, copy = self.with_lifts(3, 100, 0, 1100, 1000), self.area(100, 0, 1100, 1000)
        third = self.area(100, 0, 1100, 1000)
        # Around one area only
        single = self.with_lifts(3, 4000, 0, 5000, 1000)
        around_one = self.area(3900, -100, 5100, 1100)
        # Around two, of one of which only 85 % lie inside
        first, second = self.with_lifts(3, 6000, 0, 7000, 1000), self.with_lifts(3, 8000, 0, 9000, 1000)
        partial = self.area(5900, -200, 8850, 1200)
        # Around two, one of which has too few lifts to count
        enough, few = self.with_lifts(3, 10000, 0, 11000, 1000), self.with_lifts(2, 11500, 0, 12000, 1000)
        around_few = self.area(9900, -200, 12100, 1200)
        self.run_places()
        self.assertEqual(self.counted(inner, copy, third, single, around_one, first, second, partial), [True] * 8)
        self.assertEqual(self.counted(enough, few, around_few), [True, False, True])

    def test_counted_since(self):
        area = self.with_lifts(3, -5000, -100, -4000, 1000)
        self.run_places()
        self.assertEqual(self.counted(area), [True])
        earlier = date(2025, 1, 1)
        SkiArea.objects.filter(pk=area.pk).update(counted_since=earlier)
        self.run_places()
        area.refresh_from_db()
        self.assertEqual(area.counted_since, earlier)  # kept
        SkiArea.objects.filter(pk=area.pk).update(geom=box(-5000, -900, -4000, 200))  # most of it in the south
        self.run_places()
        area.refresh_from_db()
        self.assertEqual((area.region.code, area.counted_since), ("AA-2", date.today()))
        SkiArea.objects.filter(pk=area.pk).update(geom=box(100, 0, 200, 100))  # none of its lifts
        self.run_places()
        self.assertEqual(self.counted(area), [False])


def make_skier(name, *areas):
    user = get_user_model().objects.create_user(name, f"{name}@example.com", "pw")
    for area in areas:
        when = datetime(2026, 1, 20, 9, tzinfo=timezone.utc)
        Activity.objects.create(
            user=user,
            name="run",
            ski_area=area,
            timestamp=when,
            start_time=when,
            total_elapsed_time=timedelta(hours=5),
            total_timer_time=timedelta(hours=4),
            total_distance=1,
            total_descent=1,
            total_ascent=1,
            start_position=Point(0, 0, srid=4326),
            sport_profile_name="AlpineSki",
        )
    return user


class CostFollowUpTests(PlacesTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(recompute_activity_costs, "delay")
        self.delay = patcher.start()
        self.addCleanup(patcher.stop)

    def test_once_per_person_with_days_where_the_country_changed(self):
        first, second = self.area(100, 0, 200, 100), self.area(300, 0, 400, 100, country="AA")
        same = self.area(500, 0, 600, 100, country="BB")
        small = self.area(700, 0, 800, 100)
        SkiArea.objects.filter(pk=small.pk).update(country="bb")
        both = make_skier("both", first, second)
        make_skier("unchanged", same, small)
        self.run_places()
        self.delay.assert_called_once_with(both.pk)
        self.delay.reset_mock()
        self.run_places()
        self.delay.assert_not_called()

    def test_a_run_queues_what_a_killed_worker_left(self):
        user = make_skier("skier", self.area(100, 0, 200, 100))
        with self.captureOnCommitCallbacks():  # committed, and killed before anything was queued
            places.update_places()
        self.assertEqual(self.run_places(), 0)
        self.delay.assert_called_once_with(user.pk)
        self.delay.reset_mock()
        self.run_places()
        self.delay.assert_not_called()

    def test_a_lost_marker_loses_nothing(self):
        user = make_skier("skier", self.area(100, 0, 200, 100))
        with self.captureOnCommitCallbacks() as callbacks:
            places.update_places()
        cache.delete(places.PENDING_COSTS_KEY)
        callbacks[0]()
        self.delay.assert_called_once_with(user.pk)

    def test_a_failing_person_stops_nobody_else_and_their_areas_stay_pending(self):
        first, second = self.area(100, 0, 200, 100), self.area(300, 0, 400, 100)
        users = [make_skier("a", first), make_skier("b", second), make_skier("c", first)]
        cache.set(places.PENDING_COSTS_KEY, [first.pk, second.pk], None)
        self.delay.side_effect = OSError("broker down")
        depth, seen = len(connection.atomic_blocks), []

        def calculate(user_id):
            seen.append((user_id, len(connection.atomic_blocks)))
            if user_id == users[1].pk:
                raise ValueError("a bad day")

        with mock.patch("cost.tasks.recompute_activity_costs.run", side_effect=calculate):
            with self.assertLogs("osm.places", "ERROR"):
                places._queue_pending_costs([])
        self.assertEqual(seen, [(user.pk, depth) for user in users])  # outside a transaction of its own
        self.assertEqual(cache.get(places.PENDING_COSTS_KEY), [second.pk])

    def test_only_after_the_commit(self):
        make_skier("skier", self.area(100, 0, 200, 100))
        with self.captureOnCommitCallbacks() as callbacks:
            places.update_places()
        self.delay.assert_not_called()
        self.assertEqual(len(callbacks), 1)

    def test_without_a_broker_the_costs_are_recomputed_at_once(self):
        user = make_skier("skier", self.area(100, 0, 200, 100))
        self.delay.side_effect = OSError("broker down")
        with mock.patch("cost.tasks.recompute_activity_costs.run") as run, self.assertLogs("osm.places", "WARNING"):
            self.run_places()
        run.assert_called_once_with(user.pk)


class FirstRunTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_the_migration_queues_a_first_run_for_stored_areas(self):
        with mock.patch.object(queue_migration.current_app, "send_task") as send:
            with self.captureOnCommitCallbacks(execute=True):
                queue_migration.forward(apps, None)
            send.assert_not_called()
            SkiArea.objects.create(osm_id=1)
            with self.captureOnCommitCallbacks(execute=True):
                queue_migration.forward(apps, None)
        send.assert_called_once_with("osm.tasks.update_places_task", kwargs={"first_run": True}, countdown=600)
        self.assertEqual(tasks.update_places_task.name, "osm.tasks.update_places_task")

    def test_a_broker_outage_does_not_fail_the_migration(self):
        with mock.patch.object(queue_migration.current_app, "send_task", side_effect=OSError):
            with self.assertLogs("core", "WARNING"):
                queue_migration.queue_first_run()

    def test_a_starting_worker_asks_until_a_run_has_succeeded(self):
        with mock.patch.object(tasks.update_places_task, "apply_async") as queue:
            worker_ready.send(sender=None)
            queue.assert_called_once_with(kwargs={"first_run": True}, countdown=600)
            with mock.patch.object(places, "update_places", side_effect=OSError):
                with self.assertRaises(OSError):
                    tasks.update_places_task(first_run=True)
            worker_ready.send(sender=None)
            self.assertEqual(queue.call_count, 2)
            with mock.patch.object(places, "update_places") as run:
                tasks.update_places_task(first_run=True)
                tasks.update_places_task(first_run=True)  # done: not again
                run.assert_called_once_with()
                tasks.update_places_task()  # after an import: every time
                self.assertEqual(run.call_count, 2)
            worker_ready.send(sender=None)
            self.assertEqual(queue.call_count, 2)


class AdminPlaceTests(PlacesTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(recompute_activity_costs, "delay")
        self.delay = patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(get_user_model().objects.create_superuser("staff", "staff@example.com", "pw"))

    def save(self, area, **changes):
        url = reverse("admin:osm_skiarea_change", args=[area.id])
        form = self.client.get(url).context["adminform"].form
        data = {name: form[name].value() for name in form.fields}
        data = {name: value for name, value in data.items() if value not in (None, False)}
        for name in ("daypass_price", "seasonpass_price"):
            data.setdefault(f"{name}_0", "")
            data.setdefault(f"{name}_1", "CHF")
            data.pop(name, None)
        if area.geom:
            data["geom"] = area.geom.geojson
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url, {**data, **changes})
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["errors"])
        area.refresh_from_db()

    def test_kosovo_has_its_name_on_the_public_list(self):
        cache.clear()
        self.with_lifts(1, 10, 10, 200, 200, name="Brezovica", country="XK")  # the list leaves out empty areas
        response = self.client.get(reverse("coverage"))
        self.assertEqual([name for name, _ in response.context["countries"]], ["Kosovo"])

    def test_an_area_in_kosovo_can_be_saved(self):
        area = self.area(country="XK")
        self.save(area, url="https://example.com")
        self.assertEqual(area.country.code, "XK")

    def test_a_region_changed_by_staff_counts_from_today(self):
        area = self.area(region=self.north, country="CH", counted_since=date(2025, 1, 1))
        self.save(area, region=self.north.pk)
        self.assertEqual(area.counted_since, date(2025, 1, 1))
        self.save(area, region=self.south.pk, place_fixed="on")
        self.assertEqual(area.counted_since, date.today())

    def test_a_country_changed_by_staff_counts_from_today_too(self):
        area = self.area(region=self.north, country="CH", counted_since=date(2025, 1, 1))
        self.save(area, country="AT", place_fixed="on")
        self.assertEqual(area.counted_since, date.today())

    def test_a_country_changed_by_staff_recalculates_the_costs_once_per_person(self):
        area = self.area(country="CH")
        skier = make_skier("skier", area, area)
        self.save(area, url="https://example.com")
        self.delay.assert_not_called()
        self.save(area, country="AT", place_fixed="on")
        self.delay.assert_called_once_with(skier.pk)
        self.delay.reset_mock()
        self.save(area, country="AT")
        self.delay.assert_not_called()
        self.save(area, country="")
        self.delay.assert_called_once_with(skier.pk)
