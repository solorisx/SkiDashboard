"""The area map and the map settings over HTTP."""

import gzip
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings

from activities.tests.regression.resort import build_resort
from api.base import accepts_gzip
from api.maps import AreaMapOut
from core import map_tiles
from osm.models import SkiArea


class MapTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("u")
        self.client.force_login(self.user)
        enabled = override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({self.user.pk}))
        enabled.enable()
        self.addCleanup(enabled.disable)


class AcceptsGzip(SimpleTestCase):
    def test_accept_encoding(self):
        cases = ((None, False), ("", False), ("gzip", True), ("br, gzip", True))
        for header, expected in cases:
            with self.subTest(header=header):
                headers = {} if header is None else {"accept-encoding": header}
                self.assertEqual(accepts_gzip(RequestFactory().get("/", headers=headers)), expected)


class AreaMap(MapTestCase):
    def setUp(self):
        super().setUp()
        build_resort()
        self.url = f"/api/v1/areas/{SkiArea.objects.get(name='Fictive Peak').pk}/map"

    def test_served_bytes_match_the_schema(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertEqual(response["Cache-Control"], "private, no-cache")
        document = AreaMapOut.model_validate_json(response.content, strict=True)
        self.assertEqual(len(document.lifts.features), 5)
        self.assertEqual(
            document.model_dump(mode="json", exclude_unset=True), response.json()
        )  # nothing outside the schema

    def test_the_same_for_two_users(self):
        first = self.client.get(self.url)
        other = User.objects.create_user("other")
        with override_settings(NEW_CLIENT_USER_IDS=frozenset({other.pk})):
            self.client.force_login(other)
            second = self.client.get(self.url)
        self.assertEqual((second.content, second["ETag"]), (first.content, first["ETag"]))
        self.assertIn(b'"osm_way":', first.content)

    def test_etag_without_gzip(self):
        first = self.client.get(self.url)
        again = self.client.get(self.url, headers={"if-none-match": first["ETag"]})
        self.assertEqual((again.status_code, again.content), (304, b""))
        self.assertEqual((again["ETag"], again["Cache-Control"]), (first["ETag"], "private, no-cache"))
        other = self.client.get(self.url, headers={"if-none-match": '"other"'})
        self.assertEqual(other.status_code, 200)

    def test_etag_with_gzip(self):
        gzipped = {"accept-encoding": "gzip"}
        first = self.client.get(self.url, headers=gzipped)
        self.assertEqual((first["Content-Encoding"], first["Vary"].count("Accept-Encoding")), ("gzip", 1))
        AreaMapOut.model_validate_json(gzip.decompress(first.content))
        again = self.client.get(self.url, headers={**gzipped, "if-none-match": first["ETag"]})
        self.assertEqual((again.status_code, again.content), (304, b""))
        # The tag of the uncompressed answer matches too
        plain = self.client.get(self.url)
        self.assertEqual(
            self.client.get(self.url, headers={**gzipped, "if-none-match": plain["ETag"]}).status_code, 304
        )

    def test_the_stored_bytes_are_served_without_recompressing(self):
        gzipped = {"accept-encoding": "gzip"}
        self.client.get(self.url)  # builds the entry
        stored = cache.get(f"areamap:{SkiArea.objects.get(name='Fictive Peak').pk}")
        broken = AssertionError("compressed or decompressed")
        with patch("gzip.compress", side_effect=broken), patch("gzip.decompress", side_effect=broken):
            full = self.client.get(self.url, headers=gzipped)
            fresh = self.client.get(self.url, headers={**gzipped, "if-none-match": full["ETag"]})
            plain_tag = self.client.get(self.url, headers={"if-none-match": stored["etag"]})
        self.assertEqual((full.status_code, full.content), (200, stored["body"]))
        self.assertEqual((full["ETag"], full["Content-Length"]), (f"W/{stored['etag']}", str(len(stored["body"]))))
        self.assertEqual((fresh.status_code, plain_tag.status_code), (304, 304))

    def test_headers_with_and_without_gzip(self):
        plain = self.client.get(self.url)
        full = self.client.get(self.url, headers={"accept-encoding": "br, gzip"})
        self.assertEqual(gzip.decompress(full.content), plain.content)
        self.assertEqual(full["ETag"], f"W/{plain['ETag']}")
        self.assertEqual(plain["Content-Length"], str(len(plain.content)))
        self.assertFalse(plain.has_header("Content-Encoding"))
        for response, encoding in ((plain, {}), (full, {"accept-encoding": "gzip"})):
            fresh = self.client.get(self.url, headers={**encoding, "if-none-match": response["ETag"]})
            for name in ("ETag", "Cache-Control", "Vary"):
                self.assertEqual(fresh[name], response[name], name)
            self.assertFalse(fresh.has_header("Content-Encoding"))
            self.assertIn("Accept-Encoding", response["Vary"])

    def test_not_covered(self):
        no_boundary = SkiArea.objects.create(osm_id=1, name="No boundary")
        for pk in (no_boundary.pk, 10**9, 10**30):
            response = self.client.get(f"/api/v1/areas/{pk}/map")
            self.assertEqual((response.status_code, response.json()["error"]["code"]), (404, "not_found"), pk)
            self.assertEqual(response["Cache-Control"], "private, no-store")

    def test_the_gate_comes_first(self):
        tag = self.client.get(self.url)["ETag"]
        with override_settings(NEW_CLIENT_ENABLED=False):
            self.assertEqual(self.client.get(self.url, headers={"if-none-match": tag}).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self.url, headers={"if-none-match": tag}).status_code, 401)


@override_settings(
    MAP_TILE_URL="https://tiles.example.test/{z}/{x}/{y}.png?key={apikey}",
    MAP_TILE_ATTRIBUTION="Example tiles",
    MAP_TILE_SUBDOMAINS="abc",
    MAP_TILE_MAX_ZOOM=17,
    MAP_TILE_API_KEY="test-key",
)
class MapConfig(MapTestCase):
    def test_follows_the_settings(self):
        response = self.client.get("/api/v1/map-config")
        self.assertEqual(
            response.json(),
            {
                "url": "https://tiles.example.test/{z}/{x}/{y}.png?key={apikey}",
                "attribution": "Example tiles",
                "subdomains": "abc",
                "max_zoom": 17,
                "apikey": "test-key",
                "referrer_policy": map_tiles.REFERRER_POLICY,
            },
        )

    @override_settings(MAP_TILE_API_KEY="")
    def test_falls_back_without_a_key(self):
        with patch.object(map_tiles, "_warned", True):
            config = self.client.get("/api/v1/map-config").json()
        self.assertEqual(config["url"], map_tiles.DEFAULT_TILE_URL)
        self.assertEqual(config["attribution"], map_tiles.DEFAULT_ATTRIBUTION)
        self.assertEqual((config["subdomains"], config["max_zoom"], config["apikey"]), ("", 19, ""))
