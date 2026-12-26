"""Read ``regions.jsonl.gz`` and write its rows to ``Region``, one at a time (ADR-0015).

The file is one JSON object per line: a header with the licence, then a row per country or region. A ring is a flat
list of whole numbers in ten-thousandths of a degree: longitude and latitude of its first point, then of each step.
"""

import gzip
import json
from pathlib import Path

from django.contrib.gis.geos import LinearRing, MultiPolygon, Polygon
from django.db import transaction

FILE = Path(__file__).with_name("regions.jsonl.gz")
SCALE = 10_000
FIELDS = ("country", "name", "name_en", "name_de", "name_fr")


def encode_ring(coords):
    steps, before_x, before_y = [], 0, 0
    for x, y in coords:
        x, y = round(x * SCALE), round(y * SCALE)
        steps += (x - before_x, y - before_y)
        before_x, before_y = x, y
    return steps


def decode_ring(steps):
    coords, x, y = [], 0, 0
    for i in range(0, len(steps), 2):
        x += steps[i]
        y += steps[i + 1]
        coords.append((x / SCALE, y / SCALE))
    return coords


def outline_of(row):
    parts = [Polygon(*[LinearRing(decode_ring(ring)) for ring in part]) for part in row["polygons"]]
    return MultiPolygon(parts, srid=4326)


def load_regions(model=None, path=FILE):
    """Make the table hold what the file holds; rows are matched by code, and one that is the same isn't written.
    Returns how many there are.

    ``model`` is the historical model in a migration.
    """
    if model is None:
        from osm.models import Region as model
    codes = []
    with transaction.atomic(), gzip.open(path, "rt", encoding="utf-8") as lines:
        next(lines)  # the header
        for line in lines:
            row = json.loads(line)
            values = {field: row[field] for field in FIELDS}
            values["geom"] = outline_of(row)
            codes.append(row["code"])
            # Compared in the database, byte by byte: the stored outline is not read
            same = model.objects.filter(code=row["code"], **{field: row[field] for field in FIELDS})
            outline = values["geom"].hexewkb.decode()
            if same.extra(where=["ST_AsEWKB(geom) = ST_AsEWKB(%s::geometry)"], params=[outline]).exists():
                continue
            # Not update_or_create: it would read the stored outline first
            if not model.objects.filter(code=row["code"]).update(**values):
                model.objects.create(code=row["code"], **values)
        model.objects.exclude(code__in=codes).defer("geom").delete()
    return len(codes)
