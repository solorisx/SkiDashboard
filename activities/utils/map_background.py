"""The base map behind the lines of a picture, in the picture's dark blue. Without it the picture is drawn all the same.

What fails is logged with the host and the type of the error only: the address of a tile can hold a key and tells where
somebody was.
"""

import hashlib
import io
import logging
import math
import queue
import threading
import time
from http.client import HTTPSConnection
from pathlib import Path
from tempfile import gettempdir
from urllib.parse import urlsplit

from django.core.cache.backends.filebased import FileBasedCache
from PIL import Image, ImageOps, ImageStat

from core.map_tiles import _tile_host, get_map_tile_config
from osm.osm_interface import OSM_USER_AGENT

from .image_basics import COLOR_BG

logger = logging.getLogger(__name__)

SECONDS = 4  # for all tiles of a picture
SOCKET_SECONDS = 2
CONNECTIONS = 2
MOST_TILES = 15
MOST_ZOOM = 17
MOST_ENLARGED = 4
MOST_DEGREES = 0.5  # from south to north: more is no ski area, and the lines would be beside the map
TILE = 256
MOST_BYTES = 150_000
CHUNK = 16_384
PAUSE = 300  # seconds without an attempt, after the server refused or couldn't be reached

COLOR_MIDDLE = "#2a3a53"
COLOR_LIGHT = "#a9b7ca"
FADE = 70  # pixels at the top and at the bottom

# Not the database cache, which also holds the rate limits
TILES = FileBasedCache(
    Path(gettempdir()) / "slopelog-tiles", {"TIMEOUT": 7 * 24 * 3600, "OPTIONS": {"MAX_ENTRIES": 1000}}
)
_paused_until = 0


class Refused(ConnectionError):
    pass


def map_background(bounds, size, referer):
    """The map of ``bounds`` (west, north, east, south) as an RGB image of ``size``, or None."""
    host = "unknown"
    try:
        config = get_map_tile_config()
        host = _tile_host(config["url"])
        frame = _frame(bounds, size, config["maxZoom"])
        tiles = frame and _tiles(*frame, config, referer)
        return tiles and _look(_crop(tiles, *frame, size))
    except Exception as e:
        logger.warning(f"No map in a picture, tiles of {host}: {type(e).__name__}")
        return None


def _world(lon, lat, zoom):
    """Where a point is on the whole map of a zoom, in tiles."""
    count = 2**zoom
    return (lon + 180) / 360 * count, (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * count


def _frame(bounds, size, max_zoom):
    """(zoom, (left, top, right, bottom) in tiles) in the highest zoom with few enough tiles; None if not sharp."""
    west, north, east, south = bounds
    if north - south > MOST_DEGREES:
        return None
    for zoom in range(min(MOST_ZOOM, max_zoom), -1, -1):
        box = *_world(west, north, zoom), *_world(east, south, zoom)
        if len(_places(box)) <= MOST_TILES:
            return (zoom, box) if size[0] <= (box[2] - box[0]) * TILE * MOST_ENLARGED else None


def _places(box):
    left, top, right, bottom = map(math.floor, box)
    return [(x, y) for x in range(left, right + 1) for y in range(top, bottom + 1)]


def _tiles(zoom, box, config, referer):
    """{place: tile}, or None while no attempt is made."""
    url = config["url"].replace("{s}", config["subdomains"][:1] or "a").replace("{r}", "")
    source = hashlib.sha256(url.encode()).hexdigest()  # before the key is in it
    url = urlsplit(url.replace("{apikey}", config["apikey"]).replace("{z}", str(zoom)))
    if url.scheme != "https":
        raise ValueError
    path = f"{url.path}?{url.query}" if url.query else url.path
    tiles, missing = {}, []
    for x, y in _places(box):
        column = x % 2**zoom  # the frame can reach across 180°
        name = f"{source}-{zoom}-{column}-{y}"
        if data := TILES.get(name):
            tiles[x, y] = _tile(data)
        else:
            missing.append(((x, y), name, path.replace("{x}", str(column)).replace("{y}", str(y))))
    if not missing:
        return tiles
    if time.monotonic() < _paused_until:
        return None

    deadline = time.monotonic() + SECONDS
    found = queue.SimpleQueue()
    headers = {"User-Agent": OSM_USER_AGENT, "Referer": referer}
    for part in range(CONNECTIONS):
        connection = HTTPSConnection(url.hostname, url.port, timeout=SOCKET_SECONDS)
        # A daemon: neither the picture nor the end of the process waits for a server that doesn't answer
        args = connection, missing[part::CONNECTIONS], headers, deadline, found
        threading.Thread(target=_fetch, args=args, daemon=True).start()
    for _ in missing:
        try:
            place, tile = found.get(timeout=max(0, deadline - time.monotonic()))
        except queue.Empty:
            raise TimeoutError
        if place is None:
            raise tile
        tiles[place] = tile
    return tiles


def _fetch(connection, missing, headers, deadline, found):
    """Put (place, tile) for each of ``missing`` into ``found``, or (None, error) and stop."""
    try:
        for place, name, path in missing:
            data = _get(connection, path, headers, deadline)
            tile = _tile(data)
            TILES.set(name, data)
            found.put((place, tile))
    except BaseException as e:  # not only Exception: the network guard of the tests has to reach the test
        found.put((None, e))
    finally:
        connection.close()


def _get(connection, path, headers, deadline):
    global _paused_until
    try:
        if time.monotonic() < _paused_until:
            raise Refused  # the other thread just was
        _check_time(deadline)
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        if response.status in (403, 429):
            raise Refused
        if response.status != 200:
            raise ValueError
        data = b""
        while chunk := response.read1(CHUNK):  # read() would wait for the whole chunk
            data += chunk
            if len(data) > MOST_BYTES:
                raise ValueError
            _check_time(deadline)
        return data
    except TimeoutError:
        raise
    except OSError:
        _paused_until = time.monotonic() + PAUSE
        raise


def _check_time(deadline):
    if time.monotonic() > deadline:
        raise TimeoutError


def _tile(data):
    image = Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "WEBP"))
    if image.size not in ((TILE, TILE), (2 * TILE, 2 * TILE)):  # known before the pixels are read
        raise ValueError
    return image.convert("RGB")


def _crop(tiles, zoom, box, size):
    left, top = min(tiles)
    right, bottom = max(tiles)
    side = tiles[left, top].width
    whole = Image.new("RGB", ((right - left + 1) * side, (bottom - top + 1) * side))
    for (x, y), tile in tiles.items():
        whole.paste(tile, ((x - left) * side, (y - top) * side))
    # As the picture's map is linear. Within half a degree the two differ by less than 2 pixels, also at 60° north
    box = [(at - start) * side for at, start in zip(box, (left, top, left, top))]
    return whole.resize(size, Image.Resampling.LANCZOS, box=box)


def _look(image):
    """Dark blue, whatever colours the tiles have, and faded out at the top and at the bottom."""
    grey = ImageOps.grayscale(image)
    if ImageStat.Stat(grey).mean[0] >= 110:
        grey = ImageOps.invert(grey)
    grey = ImageOps.autocontrast(grey, cutoff=(1, 0.2))
    image = ImageOps.colorize(grey, black=COLOR_BG, mid=COLOR_MIDDLE, white=COLOR_LIGHT, midpoint=120)
    mask = Image.new("L", (1, image.height), 255)
    for y in range(FADE):
        mask.paste(255 * y // FADE, (0, y, 1, y + 1))
        mask.paste(255 * y // FADE, (0, image.height - 1 - y, 1, image.height - y))
    return Image.composite(image, Image.new("RGB", image.size, COLOR_BG), mask.resize(image.size))
