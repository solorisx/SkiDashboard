"""The base map behind the lines of a picture. ``FakeServer`` stands in for the tile server: nothing leaves here."""

import io
import itertools
import math
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from django.core.cache.backends.filebased import FileBasedCache
from django.test import SimpleTestCase, override_settings
from PIL import Image, ImageDraw

from activities.tests.test_log_levels import every_record
from activities.utils import day_image, map_background
from core.map_tiles import DEFAULT_TILE_URL
from osm.osm_interface import OSM_USER_AGENT

BOUNDS = (9.75, 46.85, 9.87, 46.80)
SIZE = (1080, 640)
REFERER = "https://slopelog.example/"
KEYED = {"MAP_TILE_URL": "https://{s}.tiles.example/{z}/{x}/{y}{r}.png?key={apikey}", "MAP_TILE_API_KEY": "secret-key"}


def tile(color="white", size=(256, 256), kind="PNG", draw=lambda draw: None):
    image = Image.new("RGB", size, color)
    draw(ImageDraw.Draw(image))
    buffer = io.BytesIO()
    image.save(buffer, kind)
    return buffer.getvalue()


class FakeServer:
    """``answer(path)`` returns the bytes of a tile or a response, or raises."""

    def __init__(self, answer=None):
        self.answer = answer or (lambda path: tile())
        self.connections, self.requests = [], []

    def connect(self, host, port=None, timeout=None):
        connection = mock.Mock(spec=["request", "getresponse", "close"])
        connection.request.side_effect = lambda method, path, headers: self.requests.append((host, path, headers))
        connection.getresponse.side_effect = lambda: self.respond(connection.request.call_args[0][1])
        self.connections.append((host, port, timeout))
        return connection

    def respond(self, path):
        answer = self.answer(path)
        return response(answer) if isinstance(answer, bytes) else answer


def response(data=b"", status=200):
    return mock.Mock(status=status, read1=io.BytesIO(data).read)


class OfflineTiles:
    """No tile is kept yet, no pause, and ``self.server`` answers."""

    def setUp(self):
        super().setUp()
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(map_background, "TILES", FileBasedCache(folder, {"TIMEOUT": 3600})))
        self.enterContext(mock.patch.object(map_background, "_paused_until", 0))
        self.serve()

    def serve(self, answer=None):
        self.server = FakeServer(answer)
        self.enterContext(mock.patch.object(map_background, "HTTPSConnection", self.server.connect))


class MapTests(OfflineTiles, SimpleTestCase):
    def map(self, bounds=BOUNDS, size=SIZE):
        return map_background.map_background(bounds, size, REFERER)

    @mock.patch.object(map_background, "_look", lambda image: image)  # a mark near the edge would be faded
    def test_a_point_is_where_the_lines_have_it(self):
        for name, west, south, wide, high in (
            ("Alps", 9.75, 46.8, 0.12, 0.05),
            ("the whole height at 60° north", 10.0, 60.0, 0.6, 0.4),
            ("across 180°", 179.95, 66.0, 0.14, 0.05),
            ("across 180° in the south", 179.9, -44.0, 0.3, 0.2),
        ):
            corners = [(west, south), (west + wide, south + high)]
            for across, up, box in itertools.product((0, 0.5, 1), (0, 0.5, 1), ((0, 0, 1080, 466), (0, 0, 1080, 1138))):
                point = west + across * wide, south + up * high
                with self.subTest(name, across=across, up=up, box=box):
                    map_background.TILES.clear()
                    self.serve(self.marked(point))
                    drawn = day_image._Map(box, [corners])
                    images = []
                    self.assertTrue(drawn.underlay(lambda *args: images.append(self.map(*args)) or images[0]))
                    left, top, right, bottom = images[0].convert("L").point(lambda grey: 255 * (grey < 128)).getbbox()
                    off = math.dist(((left + right) / 2, (top + bottom) / 2), drawn.at(point))
                    self.assertLess(off, 3)

    def marked(self, point):
        """Tiles that are white but for a disc on ``point``."""

        def answer(path):
            zoom, x, y = map(int, path.removesuffix(".png").strip("/").split("/"))
            count = 2**zoom
            self.assertTrue(0 <= x < count and 0 <= y < count, path)
            lat = math.radians(point[1])
            right = (point[0] + 180) / 360 % 1 * count
            down = (1 - math.log(math.tan(lat) + 1 / math.cos(lat)) / math.pi) / 2 * count
            at = (right - x) * 2048, (down - y) * 2048
            if max(map(abs, at)) > 4096:
                return tile()
            # Drawn large and reduced: Pillow rounds to whole pixels
            image = Image.new("RGB", (2048, 2048), "white")
            ImageDraw.Draw(image).circle(at, 64, fill="black")
            buffer = io.BytesIO()
            image.reduce(8).save(buffer, "PNG")
            return buffer.getvalue()

        return answer

    def test_few_tiles_over_two_connections_and_none_for_the_same_map(self):
        for size in ((1080, 460), (1080, 640), (1080, 1140)):
            for zoomed in (1, 1.3, 1.7, 2.1):
                with self.subTest(size=size, zoomed=zoomed):
                    map_background.TILES.clear()
                    self.serve()
                    west, north, east, south = BOUNDS
                    bounds = west, north, west + (east - west) * zoomed, south
                    self.assertEqual(self.map(bounds, size).size, size)
                    self.assertTrue(1 <= len(self.server.requests) <= 15)
                    self.assertEqual(len(set(path for _, path, _ in self.server.requests)), len(self.server.requests))
                    self.assertEqual(len(self.server.connections), 2)
                    self.serve()
                    self.assertIsNotNone(self.map(bounds, size))
                    self.assertEqual(self.server.connections, [])

    def test_the_request(self):
        self.assertIsNotNone(self.map())

        for host, _, headers in self.server.requests:
            self.assertEqual(host, "tile.openstreetmap.org")
            self.assertEqual(headers, {"User-Agent": OSM_USER_AGENT, "Referer": REFERER})
        self.assertEqual({timeout for *_, timeout in self.server.connections}, {2})

    @override_settings(**KEYED, MAP_TILE_SUBDOMAINS="bc", MAP_TILE_MAX_ZOOM=12)
    def test_the_parts_of_the_address(self):
        with mock.patch.object(map_background.TILES, "set") as kept:
            self.assertIsNotNone(self.map())

        for host, path, _ in self.server.requests:
            self.assertEqual(host, "b.tiles.example")
            self.assertRegex(path, r"^/12/\d+/\d+\.png\?key=secret-key$")
        for call in kept.call_args_list:
            self.assertNotIn("secret-key", call.args[0])
        with override_settings(MAP_TILE_SUBDOMAINS=""):
            self.serve()
            self.map()
        self.assertEqual(self.server.requests[0][0], "a.tiles.example")

    def test_another_service_has_its_own_tiles(self):
        self.map()
        with override_settings(MAP_TILE_URL="https://other.example/{z}/{x}/{y}.png"):
            self.serve()
            self.map()
        self.assertTrue(self.server.requests)

    def test_tiles_of_each_kind_and_of_512_pixels(self):
        for kind, size in itertools.product(("PNG", "JPEG", "WEBP"), ((256, 256), (512, 512))):
            with self.subTest(kind, size=size):
                map_background.TILES.clear()
                self.serve(lambda path: tile(size=size, kind=kind))
                self.assertEqual(self.map().size, SIZE)

    def test_no_map_and_no_request_where_it_is_not_sharp_or_too_large(self):
        west, north, east, south = BOUNDS
        for name, bounds, settings in (
            ("some ten metres", (9.75, 46.80005, 9.7502, 46.8), {}),
            ("a service with a low zoom", BOUNDS, {"MAP_TILE_MAX_ZOOM": 9}),
            ("more than half a degree", (west, south + 0.51, east + 1, south), {}),
        ):
            with self.subTest(name), override_settings(**settings), every_record() as records:
                self.assertIsNone(self.map(bounds))
                self.assertEqual(self.server.connections, [])
                self.assertEqual(records, [])

    def assert_no_map(self, error, host):
        """None soon, one warning with the host and ``error``, and nothing else in any line, at DEBUG too."""
        start = time.monotonic()
        with every_record() as records:
            self.assertIsNone(self.map())
        self.assertLess(time.monotonic() - start, 2)
        [record] = [record for record in records if record.name.startswith("activities")]
        self.assertEqual(record.getMessage(), f"No map in a picture, tiles of {host}: {error}")
        self.assertEqual((record.levelname, record.exc_info), ("WARNING", None))
        for record in records:
            for private in ("secret", quote("secret-key"), "/12/", "/13/", "/14/", "46.8", "9.75", ".png"):
                self.assertNotIn(private, record.getMessage())

    def raising(self, error):
        return mock.Mock(side_effect=error)

    @override_settings(**KEYED)
    def test_what_fails_gives_no_map(self):
        url = "https://a.tiles.example/13/4317/2885.png?key=secret-key"
        broken = tile()[:-40]
        for name, answer, error, pause in (
            ("403", lambda path: response(status=403), "Refused", True),
            ("429", lambda path: response(status=429), "Refused", True),
            ("404", lambda path: response(status=404), "ValueError", False),
            ("a redirect", lambda path: response(status=302), "ValueError", False),
            ("no connection", self.raising(ConnectionResetError(url)), "ConnectionResetError", True),
            ("no address", self.raising(OSError(url)), "OSError", True),
            ("slow", self.raising(TimeoutError(url)), "TimeoutError", True),
            ("too large", lambda path: tile() + bytes(150_000), "ValueError", False),
            ("broken", lambda path: broken, "OSError", True),
            ("no picture", lambda path: b"<html>", "UnidentifiedImageError", True),
            ("another kind", lambda path: tile(kind="GIF"), "UnidentifiedImageError", True),
            ("another size", lambda path: tile(size=(4096, 4096)), "ValueError", False),
        ):
            with self.subTest(name):
                map_background.TILES.clear()
                map_background._paused_until = 0
                self.serve(answer)
                self.assert_no_map(error, "s.tiles.example")
                self.assertLessEqual(len(self.server.requests), 15)
                self.serve()
                if pause:
                    with every_record() as records:
                        self.assertIsNone(self.map())
                    self.assertEqual((self.server.connections, records), ([], []))
                    with mock.patch("time.monotonic", return_value=time.monotonic() + 301):
                        self.assertIsNotNone(self.map())
                else:
                    self.assertIsNotNone(self.map())

    def test_addresses_that_are_not_used(self):
        for url, error, host in (
            ("http://tiles.example/{z}/{x}/{y}.png?key={apikey}", "ValueError", "tiles.example"),
            ("https://[tiles.example/{z}/{x}/{y}.png?key={apikey}", "ValueError", "unknown"),
            ("https://tiles.example:port/{z}/{x}/{y}.png?key={apikey}", "ValueError", "tiles.example"),
            ("tiles/{z}/{x}/{y}.png?key={apikey}", "ValueError", "unknown"),
        ):
            with self.subTest(url), override_settings(MAP_TILE_URL=url, MAP_TILE_API_KEY="secret-key"):
                self.assert_no_map(error, host)
                self.assertEqual(self.server.requests, [])

    def test_a_server_that_does_not_end_is_left_at_the_deadline(self):
        self.assertLessEqual(map_background.SECONDS, 4)
        end = threading.Event()
        self.addCleanup(end.set)

        def drip(size):
            time.sleep(0.02)
            return b"x"

        for name, answer in (
            ("no answer", lambda path: end.wait() and response()),
            ("a byte at a time", lambda path: mock.Mock(status=200, read1=drip)),
        ):
            with self.subTest(name), mock.patch.object(map_background, "SECONDS", 0.3):
                self.serve(answer)
                self.assert_no_map("TimeoutError", "tile.openstreetmap.org")
                self.assertEqual(len(self.server.requests), 2)
                self.serve()
                self.assertIsNone(self.map())
                self.assertEqual(self.server.connections, [])
                map_background._paused_until = 0

    def test_what_arrived_before_the_deadline_is_kept(self):
        self.map()
        paths = {path for _, path, _ in self.server.requests}
        map_background.TILES.clear()
        end = threading.Event()
        self.serve(lambda path: tile() if len(self.server.requests) <= 4 else end.wait() and tile())
        with mock.patch.object(map_background, "SECONDS", 0.5):
            self.assertIsNone(self.map())
        end.set()
        map_background._paused_until = 0
        for thread in threading.enumerate():
            if thread.name.endswith("(_fetch)"):
                thread.join(5)
        kept = len(list(Path(map_background.TILES._dir).glob("*.djcache")))
        self.serve()
        self.assertIsNotNone(self.map())

        self.assertTrue(2 <= kept <= 4, kept)
        self.assertEqual(kept + len(self.server.requests), len(paths))

    def test_dark_blue_whatever_the_colours_of_the_tiles(self):
        def roads(color):
            return lambda draw: [draw.line((0, at, 255, at), fill=color, width=4) for at in range(20, 256, 40)]

        for name, color, line in (("light", "#f2efe9", "#666666"), ("dark", "#222222", "#cccccc")):
            with self.subTest(name):
                map_background.TILES.clear()
                self.serve(lambda path: tile(color, draw=roads(line)))
                image = self.map().crop((0, 100, 1080, 540))
                ground, *_ = sorted(image.getcolors(1 << 20), reverse=True)
                for ours, theirs in zip(ground[1], day_image.hex_to_rgb(day_image.COLOR_BG)):
                    self.assertAlmostEqual(ours, theirs, delta=10)
                self.assertGreater(image.convert("L").getextrema()[1], 150)

    def test_tiles_of_one_colour_stay_darker_than_the_lines(self):
        for color in ("white", "black", "#808080", "#6d6d6d"):
            with self.subTest(color):
                map_background.TILES.clear()
                self.serve(lambda path: tile(color))
                self.assertLess(self.map().convert("L").getextrema()[1], 80)

    def test_the_map_fades_into_the_picture(self):
        self.serve(lambda path: tile("#6d6d6d"))
        image = self.map()
        background = day_image.hex_to_rgb(day_image.COLOR_BG)
        self.assertEqual([image.getpixel((500, y)) for y in (0, 639)], [background, background])
        self.assertNotEqual(image.getpixel((500, 320)), background)

    def test_the_default_address_is_https(self):
        self.assertTrue(DEFAULT_TILE_URL.startswith("https://"))
