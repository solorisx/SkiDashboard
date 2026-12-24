"""Lifts near a point, and pistes near a run."""

from datetime import datetime, time, timedelta, timezone

from django.db import connection

from . import history
from .models import LiftFilterConfig

NEAR_M = 10_000
# A lift that is gone from OSM still existed on the days up to this long after it was last seen
EXISTS_AFTER_LAST_SEEN = timedelta(days=180)

# A lift is where its stations are, as in osm.area_map: OSM imports leave Aerialway.geom empty. The degree box only
# narrows the search through the spatial index; geography measures.
NEAR_SQL = """
    SELECT lift.id, lift.name, lift.aerialway, min(ST_Distance(node.geom::geography, here.geom::geography)) AS metres
    FROM (SELECT ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326) AS geom) here
    JOIN osm_node node ON node.geom && ST_Expand(
        here.geom,
        %(metres)s / (100000 * GREATEST(cos(radians(ST_Y(here.geom))), 0.1)),
        %(metres)s / 100000.0
    )
    JOIN osm_station station ON station.node_id = node.id
    JOIN osm_aerialway_station_nodes link ON link.station_id = station.id
    JOIN osm_aerialway lift ON lift.id = link.aerialway_id
    WHERE NOT lift.aerialway = ANY(%(excluded)s)
        AND (
            (lift.verified_on < %(cutoff)s::timestamptz) IS NOT TRUE
            OR lift.verified_on >= %(since)s::timestamptz
            OR lift.id = ANY(%(on_day)s::bigint[])
        )
    GROUP BY lift.id
    HAVING min(ST_Distance(node.geom::geography, here.geom::geography)) <= %(metres)s
    ORDER BY metres, lift.id
"""


def expired_before(day):
    """Gone lifts and pistes last seen before this time did not exist on ``day``, a local date."""
    return datetime.combine(day - EXISTS_AFTER_LAST_SEEN, time.min, tzinfo=timezone.utc)


def lifts_near(point, day, on_day=()):
    """[(id, name, type, metres)] of the lifts with a station within ``NEAR_M`` of the point, nearest first.

    Never the types that are no lifts; those that a user leaves out are included.
    Of the lifts that are gone from OSM (``osm.history``) only those that still existed on ``day``, a local date, and
    those in ``on_day``, the ids of the lifts already ridden on it. ``on_day`` is not read if no lift is gone.
    """
    excluded = list(LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES)
    params = {"lon": point.x, "lat": point.y, "metres": NEAR_M, "excluded": excluded}
    cutoff = history.cutoff()
    params["cutoff"] = cutoff
    params["since"] = cutoff and expired_before(day)
    params["on_day"] = list(on_day) if cutoff else []
    with connection.cursor() as cursor:
        cursor.execute(NEAR_SQL, params)
        return cursor.fetchall()


PISTE_NEAR_M = 500
# For a run without a line
PISTE_NEAR_START_M = 2000

# A way is near if any of it is. ``metres`` is how far its start, middle or end is from the run at the most, so that
# a piste that only crosses the run comes after one that it follows
PISTES_NEAR_SQL = """
    SELECT piste.id, GREATEST(
        ST_Distance(ST_StartPoint(piste.geom)::geography, run.geom::geography),
        ST_Distance(ST_LineInterpolatePoint(piste.geom, 0.5)::geography, run.geom::geography),
        ST_Distance(ST_EndPoint(piste.geom)::geography, run.geom::geography)
    )
    FROM (SELECT ST_GeomFromEWKT(%(run)s) AS geom) run
    JOIN osm_piste piste ON piste.geom && ST_Expand(
        run.geom,
        %(metres)s / (100000 * GREATEST(cos(radians(ST_Y(ST_PointN(ST_Points(run.geom), 1)))), 0.1)),
        %(metres)s / 100000.0
    )
    WHERE piste.piste_type = 'downhill'
        AND ST_DWithin(piste.geom::geography, run.geom::geography, %(metres)s)
        AND (
            (piste.verified_on < %(cutoff)s::timestamptz) IS NOT TRUE
            OR piste.verified_on >= %(since)s::timestamptz
            OR piste.id = ANY(%(on_day)s::bigint[])
        )
"""

# The order in which ways are met along the run; without a line, by the distance from its start
ALONG_SQL = """
    SELECT piste.id
    FROM (SELECT ST_GeomFromEWKT(%(run)s) AS geom) run
    JOIN osm_piste piste ON piste.id = ANY(%(ids)s::bigint[])
    ORDER BY
        CASE WHEN GeometryType(run.geom) = 'LINESTRING'
            THEN ST_LineLocatePoint(run.geom, ST_LineInterpolatePoint(piste.geom, 0.5))
            ELSE ST_Distance(ST_LineInterpolatePoint(piste.geom, 0.5)::geography, run.geom::geography)
        END,
        piste.id
"""


def pistes_near(line, start, day, on_day=()):
    """{id: metres} of the downhill ways within ``PISTE_NEAR_M`` of the run's ``line``; without one, within
    ``PISTE_NEAR_START_M`` of its ``start``. ``day`` and ``on_day`` as for ``lifts_near``.
    """
    cutoff = history.cutoff()
    params = {
        "run": (line or start).ewkt,
        "metres": PISTE_NEAR_M if line else PISTE_NEAR_START_M,
        "cutoff": cutoff,
        "since": cutoff and expired_before(day),
        "on_day": list(on_day) if cutoff else [],
    }
    with connection.cursor() as cursor:
        cursor.execute(PISTES_NEAR_SQL, params)
        return dict(cursor.fetchall())


def along(line, start, piste_ids):
    """The ways in the order of the run."""
    with connection.cursor() as cursor:
        cursor.execute(ALONG_SQL, {"run": (line or start).ewkt, "ids": list(piste_ids)})
        return [row[0] for row in cursor.fetchall()]
