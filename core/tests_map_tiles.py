import logging
import os
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

import core.map_tiles as map_tiles
from core.map_tiles import DEFAULT_ATTRIBUTION, DEFAULT_TILE_URL, get_map_tile_config
from core.tests import make_activity
from osm.models import SkiArea

BASE_DIR = Path(settings.BASE_DIR)
CUSTOM_URL = "https://tiles.example.test/{z}/{x}/{y}.png"
LEAFLET_JS_SRI = 'integrity="sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo="'


class MapTileConfigTests(SimpleTestCase):
    def setUp(self):
        map_tiles._warned = False

    @override_settings(
        MAP_TILE_URL=CUSTOM_URL,
        MAP_TILE_ATTRIBUTION="attr",
        MAP_TILE_SUBDOMAINS="abcd",
        MAP_TILE_MAX_ZOOM=20,
        MAP_TILE_API_KEY="",
    )
    def test_returns_configured_values(self):
        cfg = get_map_tile_config()
        self.assertEqual(cfg["url"], CUSTOM_URL)
        self.assertEqual(cfg["attribution"], "attr")
        self.assertEqual(cfg["subdomains"], "abcd")
        self.assertEqual(cfg["maxZoom"], 20)
        self.assertEqual(cfg["referrerPolicy"], "strict-origin-when-cross-origin")

    @override_settings(MAP_TILE_URL="https://keyed.example.test/{z}/{x}/{y}.png?key={apikey}", MAP_TILE_API_KEY="")
    def test_empty_key_falls_back_to_default_and_warns_once(self):
        with self.assertLogs("core.map_tiles", level=logging.WARNING) as logs:
            cfg = get_map_tile_config()
            get_map_tile_config()
        self.assertEqual(len(logs.records), 1)
        self.assertIn("keyed.example.test", logs.output[0])
        self.assertNotIn("{z}", logs.output[0])
        self.assertEqual(cfg["url"], DEFAULT_TILE_URL)
        self.assertEqual(cfg["attribution"], DEFAULT_ATTRIBUTION)
        self.assertEqual(cfg["subdomains"], "")

    def test_bad_max_zoom_env_falls_back(self):
        from core.settings import _int_env

        with mock.patch.dict(os.environ, {"MAP_TILE_MAX_ZOOM": "abc"}):
            self.assertEqual(_int_env("MAP_TILE_MAX_ZOOM", 19), 19)
        with mock.patch.dict(os.environ, {"MAP_TILE_MAX_ZOOM": "18"}):
            self.assertEqual(_int_env("MAP_TILE_MAX_ZOOM", 19), 18)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(_int_env("MAP_TILE_MAX_ZOOM", 19), 19)


class MapTilePageTests(TestCase):
    @override_settings(MAP_TILE_URL=CUSTOM_URL)
    def test_activity_map_page_has_config(self):
        staff = User.objects.create_user("staff", "staff@example.com", "pw", is_staff=True)
        activity = make_activity(staff)
        self.client.force_login(staff)
        response = self.client.get(reverse("activity_map_view", args=[activity.pk]))
        self.assertContains(response, 'id="map-tile-config"')
        self.assertContains(response, CUSTOM_URL)
        self.assertNotContains(response, "cartocdn")

    @override_settings(MAP_TILE_URL=CUSTOM_URL)
    def test_standalone_page_pins_leaflet_and_has_config(self):
        square = Polygon(((7, 46), (7.1, 46), (7.1, 46.1), (7, 46.1), (7, 46)))
        SkiArea.objects.create(osm_id=424242, name="Test", geom=MultiPolygon(square))
        staff = User.objects.create_user("staff-map", "staff-map@example.com", "pw", is_staff=True)
        self.client.force_login(staff)
        response = self.client.get(reverse("segment_map", args=[424242]))
        self.assertContains(response, 'id="map-tile-config"')
        self.assertContains(response, CUSTOM_URL)
        self.assertContains(response, "leaflet@1.9.4")
        self.assertContains(response, LEAFLET_JS_SRI)
        self.assertNotContains(response, "unpkg.com/leaflet/dist")

    @override_settings(
        MAP_TILE_URL="https://keyed.example.test/{z}/{x}/{y}.png?key={apikey}",
        MAP_TILE_API_KEY="k-secret-test",
        MAP_TILE_ATTRIBUTION="<b>a&b</b>",
    )
    def test_key_only_in_json_script_and_escaped(self):
        response = self.client.get(reverse("terms_of_service"))
        html = response.content.decode()
        self.assertEqual(html.count("k-secret-test"), 1)
        start = html.index('id="map-tile-config"')
        self.assertLess(start, html.index("k-secret-test"))
        self.assertLess(html.index("k-secret-test"), html.index("</script>", start))
        self.assertIn("\\u003Cb\\u003Ea\\u0026b\\u003C/b\\u003E", html)


class MapTileSourceTests(SimpleTestCase):
    def test_js_passes_referrer_policy(self):
        js = (BASE_DIR / "static/js/map-tiles.js").read_text()
        self.assertIn("referrerPolicy: cfg.referrerPolicy", js)

    def test_no_hardcoded_tile_urls_outside_helper(self):
        allowed = (BASE_DIR / "static/js/map-tiles.js").resolve()
        needles = ("cartocdn", "tile.openstreetmap.org", "L.tileLayer(")
        offenders = []
        for top in ("core", "activities", "osm", "static/js"):
            for pattern in ("*.html", "*.js"):
                for path in (BASE_DIR / top).rglob(pattern):
                    if path.resolve() == allowed:
                        continue
                    text = path.read_text(errors="ignore")
                    if any(n in text for n in needles):
                        offenders.append(str(path))
        self.assertEqual(offenders, [])
