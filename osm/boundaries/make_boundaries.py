"""Make ``regions.jsonl.gz``, the outlines of countries and regions, from OpenStreetMap (ADR-0015).

Run it by hand, only when a border has changed or regions are added. From the repository's root:

    python3 -m osm.boundaries.make_boundaries --raw /tmp/boundaries.json.gz

The answer of the query service is kept in ``--raw``: while that file exists nothing is asked again. Afterwards add a
data migration that calls ``osm.boundaries.load.load_regions``. No Django settings and no database are needed.
"""

import argparse
import gzip
import json
import math
import shutil
import sys
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

from django.contrib.gis.geos import LineString, LinearRing, MultiPolygon, Point, Polygon

from osm.boundaries.load import FILE, SCALE, encode_ring

SERVICE = "https://overpass-api.de/api/interpreter"
USER_AGENT = "Slopelog/2.0 (+https://slopelog.com)"
# Countries with their regions; every other country has a row of its own only
REGIONS_AT_LEVEL_4 = ("CH", "AT", "DE", "IT")
# France by département; South Tyrol and Trentino instead of the region that holds both
REGIONS_AT_LEVEL_6 = ("FR",)
SPLIT_REGION = "IT-32"
SPLIT_INTO = ("IT-BZ", "IT-TN")
# Where the map's tags don't name the region as it is called in a language
NAMES = {
    "CH-VS": {"name_en": "Valais"},
    "IT-36": {"name_en": "Friuli-Venezia Giulia"},
    "IT-BZ": {"name": "Südtirol - Alto Adige", "name_de": "Südtirol"},
    "IT-TN": {"name": "Trentino", "name_en": "Trentino", "name_de": "Trentino", "name_fr": "Trentin"},
}
QUERY = """
[out:json][timeout:900][maxsize:1073741824];
(
  relation["boundary"="administrative"]["admin_level"="2"];
  relation["boundary"="administrative"]["admin_level"="4"]["ISO3166-2"~"^(CH|AT|DE|IT)-"];
  relation["boundary"="administrative"]["admin_level"="6"]["ISO3166-2"~"^(FR-|IT-(BZ|TN)$)"];
)->.areas;
.areas out body;
way(r.areas);
out geom qt;
"""
TOLERANCE_M = 100
METRES_PER_DEGREE = 111_320
# A border in the map can be broken, above all a disputed one: ends this close are joined by a straight line
MAX_GAP_M = 10_000


def download(raw, user_agent):
    """Ask the service once and keep its answer, compressed, in ``raw``."""
    request = urllib.request.Request(
        SERVICE,
        data=urllib.parse.urlencode({"data": QUERY}).encode(),
        headers={"User-Agent": user_agent, "Accept-Encoding": "gzip"},
    )
    part = raw.with_name(raw.name + ".part")
    with urllib.request.urlopen(request, timeout=1200) as response:
        opened = gzip.open if response.headers.get("Content-Encoding") != "gzip" else open
        with opened(part, "wb") as out:
            shutil.copyfileobj(response, out)
    part.rename(raw)


def read(raw):
    with gzip.open(raw, "rt", encoding="utf-8") as stream:
        answer = json.load(stream)
    # A query that ran out of time or memory is answered with status 200 and what it had so far
    if "remark" in answer:
        sys.exit(f"The answer is not complete: {answer['remark']}")
    relations, ways = [], {}
    for element in answer["elements"]:
        if element["type"] == "relation":
            relations.append(element)
        elif element["type"] == "way":
            ways[element["id"]] = [(point["lon"], point["lat"]) for point in element["geometry"]]
    return answer["osm3s"]["timestamp_osm_base"], relations, ways


def code_of(tags):
    """The ISO code under which a relation becomes a row, or None if it doesn't."""
    level = tags.get("admin_level")
    if level == "2":
        code = tags.get("ISO3166-1:alpha2") or tags.get("ISO3166-1") or ""
        return code if len(code) == 2 and code.isascii() and code.isupper() else None
    code = tags.get("ISO3166-2") or ""
    country = code.partition("-")[0]
    if level == "4" and country in REGIONS_AT_LEVEL_4 and code != SPLIT_REGION:
        return code
    if level == "6" and (country in REGIONS_AT_LEVEL_6 or code in SPLIT_INTO):
        return code
    return None


def renamed(row):
    """The row with the names it goes by. A French département has its French name in every language."""
    if row["code"].startswith("FR-"):
        row.update(dict.fromkeys(("name_en", "name_de", "name_fr"), row["name"]))
    row.update(NAMES.get(row["code"], {}))
    return row


def simplify(line, tolerance_m=TOLERANCE_M):
    """Douglas-Peucker of one OSM way, its ends kept: neighbours share the way, so they share what is left of it."""
    if len(line) < 3:
        return line
    # Degrees of longitude are shorter than those of latitude
    shrink = max(math.cos(math.radians(sum(y for _, y in line) / len(line))), 0.01)
    scaled = [(x * shrink, y) for x, y in line]
    original = dict(zip(scaled, line))
    kept = LineString(scaled).simplify(tolerance_m / METRES_PER_DEGREE).coords
    return [original[point] for point in kept]


def metres(a, b):
    return math.hypot((a[0] - b[0]) * math.cos(math.radians(a[1])), a[1] - b[1]) * METRES_PER_DEGREE


def gaps(lines):
    """Straight lines that join loose ends, the closest first, none longer than MAX_GAP_M."""
    degree = defaultdict(int)
    for line in lines:
        degree[line[0]] += 1
        degree[line[-1]] += 1
    loose = sorted(point for point, count in degree.items() if count % 2)
    pairs = sorted((metres(a, b), a, b) for i, a in enumerate(loose) for b in loose[i + 1 :])
    joined, added = set(), []
    for length, a, b in pairs:
        if length <= MAX_GAP_M and a not in joined and b not in joined:
            joined |= {a, b}
            added.append([a, b])
    return added


def rings(lines):
    """Join lines end to end into rings. Returns the rings and the number of lines that close none."""
    ends = defaultdict(list)
    for index, line in enumerate(lines):
        ends[line[0]].append(index)
        ends[line[-1]].append(index)
    used, closed, left_over = set(), [], 0
    for index, line in enumerate(lines):
        if index in used:
            continue
        used.add(index)
        path = list(line)
        taken = 1
        at = {path[0]: 0}
        position = 0
        while True:
            # A node the path has been at before closes a ring: cut it off, so that no ring touches itself
            while position < len(path) - 1:
                position += 1
                seen = at.get(path[position])
                if seen is None:
                    at[path[position]] = position
                    continue
                closed.append(path[seen : position + 1])
                for point in path[seen + 1 : position]:
                    at.pop(point, None)
                del path[seen + 1 : position + 1]
                position = seen
            if len(path) == 1:
                break
            following = next((i for i in ends[path[-1]] if i not in used), None)
            if following is None:
                left_over += taken
                break
            used.add(following)
            taken += 1
            line = lines[following]
            path += line[1:] if line[0] == path[-1] else line[-2::-1]
    return closed, left_over


def snapped(ring):
    """The ring on the grid of the file, without points that fall on the one before."""
    points = []
    for x, y in ring:
        point = (round(x * SCALE), round(y * SCALE))
        if not points or point != points[-1]:
            points.append(point)
    return [(x / SCALE, y / SCALE) for x, y in points]


def unwrapped(ring):
    """A ring across the 180th meridian as one that runs on beyond it, so that it doesn't go round the world."""
    points, shift = [ring[0]], 0
    for (x, y), (before, _) in zip(ring[1:], ring):
        if x - before > 180:
            shift -= 360
        elif before - x > 180:
            shift += 360
        points.append((x + shift, y))
    return points


def polygon_parts(geom):
    if geom.empty:
        return []
    if geom.geom_type == "Polygon":
        return [geom]
    if geom.geom_type in ("MultiPolygon", "GeometryCollection"):
        return [part for member in geom for part in polygon_parts(member)]
    return []


def cut_at_180(geom):
    """The parts of a geometry, those beyond the 180th meridian moved to the other side."""
    west, _, east, _ = geom.extent
    if west >= -180 and east <= 180:
        return polygon_parts(geom)
    parts = []
    for shift in (-360, 0, 360):
        window = Polygon.from_bbox((-180 + shift, -90, 180 + shift, 90))
        for part in polygon_parts(geom.intersection(window)):
            parts.append(Polygon(*[LinearRing([(x - shift, y) for x, y in ring.coords]) for ring in part]))
    return parts


def on_grid(parts):
    """Valid polygons whose points are all on the grid of the file.

    Crossing ways and rounding can leave a ring that crosses or touches itself. Where that is mended new points arise
    between those of the grid, and rounding them can cross again: so until both hold.
    """
    for _ in range(20):
        snapped_parts = []
        for part in parts:
            shell, *inner = [snapped(ring.coords) for ring in part]
            if len(set(shell)) >= 3 and Polygon(shell).area:
                inner = [LinearRing(ring) for ring in inner if len(set(ring)) >= 3 and Polygon(ring).area]
                snapped_parts.append(Polygon(LinearRing(shell), *inner))
        if not snapped_parts or MultiPolygon(snapped_parts).valid:
            return snapped_parts
        mended = [p for part in snapped_parts for p in polygon_parts(part if part.valid else part.make_valid())]
        parts = polygon_parts(MultiPolygon(mended).unary_union)
    raise ValueError("The outline stays invalid on the grid")


def outline(shells, holes):
    """The valid polygons of one row, from closed rings on the grid."""
    shells = [Polygon(unwrapped(ring)) for ring in shells]
    # Simplified ways can cross each other; only a valid polygon tells what is inside
    solid = [shell if shell.valid else shell.make_valid() for shell in shells]
    cut = [[] for _ in shells]
    for ring in holes:
        ring = unwrapped(ring)
        area = Polygon(ring)
        area = area if area.valid else area.make_valid()
        inside = area.point_on_surface
        # The smallest shell around it that is larger: there are islands in lakes, and the point may be on one
        around = [
            i
            for i, shell in enumerate(solid)
            if shell.area > area.area
            and any(shell.contains(Point(inside.x + shift, inside.y)) for shift in (-360, 0, 360))
        ]
        if around:
            cut[min(around, key=lambda i: solid[i].area)].append(ring)
    parts = []
    for shell, inner in zip(shells, cut):
        polygon = Polygon(shell[0], *[LinearRing(ring) for ring in inner])
        if not polygon.valid:
            polygon = polygon.make_valid()
        parts += cut_at_180(polygon)
    return on_grid(parts)


def rows(relations, ways, problems):
    """One row per code. What didn't become part of one is added to ``problems``."""
    simple = {}
    seen = set()
    for relation in sorted(relations, key=lambda r: r["id"]):
        tags = relation.get("tags", {})
        code = code_of(tags)
        if code is None:
            continue
        if code in seen:
            problems.append(f"{code}: a second relation ({relation['id']}) left out")
            continue
        members = [m for m in relation["members"] if m["type"] == "way" and m["ref"] in ways]
        found = {}
        for role in ("outer", "inner"):
            ids = [m["ref"] for m in members if (m["role"] == "inner") == (role == "inner")]
            ids = [i for i in dict.fromkeys(ids) if len(ways[i]) > 1]
            for i in ids:
                if i not in simple:
                    simple[i] = simplify(ways[i])
            lines = [simple[i] for i in ids]
            for line in gaps(lines):
                problems.append(f"{code}: closed a gap of {metres(*line):.0f} m at {line[0]}")
                lines.append(line)
            closed, left_over = rings(lines)
            if left_over:
                problems.append(f"{code}: {left_over} {role} ways close no ring")
            found[role] = []
            for ring in closed:
                ring = snapped(ring)
                # An islet smaller than the tolerance is left without an area
                if len(set(ring)) >= 3 and Polygon(ring).area:
                    found[role].append(ring)
        parts = outline(found["outer"], found["inner"])
        if not parts:
            problems.append(f"{code}: no outline")
            continue
        seen.add(code)
        name = tags.get("name") or tags.get("name:en") or code
        row = {"code": code, "country": code[:2], "name": name}
        row.update({f"name_{language}": tags.get(f"name:{language}") or name for language in ("en", "de", "fr")})
        row["polygons"] = [[encode_ring(ring.coords) for ring in part] for part in parts]
        yield renamed(row)


def write(path, date, found):
    header = {
        "attribution": "© OpenStreetMap contributors",
        "licence": "https://opendatacommons.org/licenses/odbl/1-0/",
        "date": date,
        "modified": "simplified",
        "tolerance_m": TOLERANCE_M,
    }
    records = [header, *sorted(found, key=lambda row: row["code"])]  # all of them before the old file goes
    # mtime=0 and no file name: the same data gives the same bytes
    with open(path, "wb") as target, gzip.GzipFile(filename="", mode="wb", fileobj=target, mtime=0) as out:
        for record in records:
            out.write((json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
    return len(records) - 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--raw", type=Path, required=True, help="where the service's answer is kept")
    parser.add_argument("--out", type=Path, default=FILE)
    parser.add_argument("--user-agent", default=USER_AGENT)
    parser.add_argument("--download-only", action="store_true")
    options = parser.parse_args(argv)
    if not options.raw.exists():
        download(options.raw, options.user_agent)
    if options.download_only:
        return
    date, relations, ways = read(options.raw)
    problems = []
    count = write(options.out, date, rows(relations, ways, problems))
    for line in problems:
        print(line, file=sys.stderr)
    print(f"{count} rows, {options.out.stat().st_size} bytes, data of {date}")


if __name__ == "__main__":
    main()
