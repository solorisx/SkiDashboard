"""Lifts near a point."""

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
    params["since"] = cutoff and datetime.combine(day - EXISTS_AFTER_LAST_SEEN, time.min, tzinfo=timezone.utc)
    params["on_day"] = list(on_day) if cutoff else []
    with connection.cursor() as cursor:
        cursor.execute(NEAR_SQL, params)
        return cursor.fetchall()
