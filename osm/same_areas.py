"""Ski areas without a boundary that are the same place as one with a boundary.

OSM often has both: a relation with the lifts as members and no boundary, and a polygon around them. They are stored
as two areas, and the polygon is the one that counts: it has the map and the totals.

The same place: at least MIN_LIFTS and at least half of the area's living lifts have a station in a named polygon.
Lifts of the types that are always excluded don't count; as in the parser, user preferences don't
apply. Of several polygons, the one with most of them, then the smaller one, then the lower id.

It only leads from an area without a boundary to one with a boundary, so nothing can be led back.
"""

from django.db import connection

from . import history
from .models import Aerialway, LiftFilterConfig, Node, SkiArea, Station

MIN_LIFTS = 3

# A polygon without a name in OSM is stored as "Unnamed area <osm id>"
_SQL = """
WITH lift AS (
    SELECT area_way.skiarea_id AS area_id, aerialway.id AS lift_id
    FROM {area_way} AS area_way
    JOIN {area} AS area ON area.id = area_way.skiarea_id AND area.geom IS NULL
    JOIN {aerialway} AS aerialway ON aerialway.way_id = area_way.way_id
    WHERE area_way.skiarea_id = ANY(%(areas)s)
        AND COALESCE(aerialway.aerialway, '') <> ALL(%(excluded)s)
        AND (%(gone)s::timestamptz IS NULL OR aerialway.verified_on IS NULL OR aerialway.verified_on >= %(gone)s)
), total AS (
    SELECT area_id, COUNT(*) AS lifts FROM lift GROUP BY area_id
), inside AS (
    SELECT lift.area_id, polygon.id AS polygon_id, COUNT(DISTINCT lift.lift_id) AS lifts
    FROM lift
    JOIN {lift_station} AS lift_station ON lift_station.aerialway_id = lift.lift_id
    JOIN {station} AS station ON station.id = lift_station.station_id
    JOIN {node} AS node ON node.id = station.node_id
    JOIN {area} AS polygon ON ST_Contains(polygon.geom, node.geom)
    WHERE polygon.name <> '' AND polygon.name <> 'Unnamed area ' || polygon.osm_id
    GROUP BY lift.area_id, polygon.id
)
SELECT DISTINCT ON (inside.area_id) inside.area_id, inside.polygon_id
FROM inside
JOIN total ON total.area_id = inside.area_id
JOIN {area} AS polygon ON polygon.id = inside.polygon_id
WHERE inside.lifts >= %(min_lifts)s AND inside.lifts * 2 >= total.lifts
ORDER BY inside.area_id, inside.lifts DESC, ST_Area(polygon.geom), polygon.id
"""


def polygon_of(area_ids):
    """{id of an area without a boundary: id of the polygon that is the same place}, for those of ``area_ids``."""
    if not area_ids:
        return {}
    tables = {
        "area": SkiArea,
        "area_way": SkiArea.ways.through,
        "aerialway": Aerialway,
        "lift_station": Aerialway.station_nodes.through,
        "station": Station,
        "node": Node,
    }
    sql = _SQL.format(**{key: model._meta.db_table for key, model in tables.items()})
    params = {
        "areas": list(area_ids),
        "excluded": sorted(LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES),
        "gone": history.cutoff(),
        "min_lifts": MIN_LIFTS,
    }
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return dict(cursor.fetchall())
