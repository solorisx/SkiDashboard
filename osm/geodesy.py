"""Metric helpers for WGS84 (lon/lat) geometries."""

from django.contrib.gis.geos import LineString
from pyproj import Geod

_GEOD = Geod(ellps="WGS84")

# The memory for a buffer grows with the square of the points close together, as where a skier stands still.
# A longer line is buffered in pieces of this many steps
_WHOLE_LINE_POINTS = 300
_PIECE_STEPS = 100


def line_length_m(geom) -> float | None:
    """Geodesic length in metres of a lon/lat LineString or MultiLineString, None if empty."""
    if geom is None or geom.empty:
        return None
    lines = geom if geom.geom_type == "MultiLineString" else [geom]
    return sum(_GEOD.line_length(*zip(*(point[:2] for point in line.coords))) for line in lines if not line.empty)


def utm_srid(point) -> int:
    """EPSG code of the WGS84 UTM zone (326xx north, 327xx south) containing a lon/lat point."""
    zone = min(int((point.x + 180) // 6) + 1, 60)
    return (32600 if point.y >= 0 else 32700) + zone


def metric_buffer(geom, metres: float):
    """
    A lon/lat geometry buffered by ``metres``, as lon/lat. The buffer is made in the centroid's UTM zone.

    Lines are buffered one by one and long ones in pieces that share an end point, then joined.
    """
    projected = geom.transform(utm_srid(geom.centroid), clone=True)
    buffered = None
    for part in _buffer_pieces(projected):
        piece = part.buffer(metres)
        buffered = piece if buffered is None else buffered.union(piece)
    buffered.transform(4326)
    return buffered


def _buffer_pieces(geom):
    """What to buffer on its own: each line, a long one cut. Anything else, and an empty geometry, stays whole."""
    if geom.empty or geom.geom_type not in ("LineString", "MultiLineString"):
        yield geom
        return
    for line in geom if geom.geom_type == "MultiLineString" else [geom]:
        if len(line) <= _WHOLE_LINE_POINTS:
            yield line
            continue
        coords = line.coords
        for first in range(0, len(coords) - 1, _PIECE_STEPS):
            yield LineString(coords[first : first + _PIECE_STEPS + 1], srid=line.srid)
