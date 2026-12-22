"""Metric helpers for WGS84 (lon/lat) geometries."""

from pyproj import Geod

_GEOD = Geod(ellps="WGS84")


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
    """A lon/lat geometry buffered by ``metres``, as lon/lat. The buffer is made in the centroid's UTM zone."""
    projected = geom.transform(utm_srid(geom.centroid), clone=True)
    buffered = projected.buffer(metres)
    buffered.transform(4326)
    return buffered
