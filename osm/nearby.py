"""Lifts near a point."""

from django.db import connection

from .models import LiftFilterConfig

NEAR_M = 10_000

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
    GROUP BY lift.id
    HAVING min(ST_Distance(node.geom::geography, here.geom::geography)) <= %(metres)s
    ORDER BY metres, lift.id
"""


def lifts_near(point):
    """[(id, name, type, metres)] of the lifts with a station within ``NEAR_M`` of the point, nearest first.

    Never the types that are no lifts; those that a user leaves out are included.
    """
    excluded = list(LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES)
    with connection.cursor() as cursor:
        cursor.execute(NEAR_SQL, {"lon": point.x, "lat": point.y, "metres": NEAR_M, "excluded": excluded})
        return cursor.fetchall()
