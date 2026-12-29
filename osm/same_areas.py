"""Which ski area counts where several could: outlines that are gone or overlap, and areas without a boundary.

An outline (an area with a boundary) is gone if the last imports of the areas no longer held it. Everywhere the same
order applies: on the map before gone, named before unnamed, then the lowest id. Not by the number of lifts, which
can change with each import.

OSM often has a relation with the lifts as members and no boundary, and a polygon around them. They are stored as two
areas, and the polygon is the one that counts: it has the map and the totals. The same place: at least MIN_LIFTS and
at least half of the area's living lifts have a station in a named polygon. Lifts of the types that are always
excluded don't count; as in the parser, user preferences don't apply.

For the lists only (``cached_polygon_of``), an area with fewer living lifts is the same place too if all of them have
a station in a named polygon and one name contains the other, ignoring case.

A gone outline has a successor by the same rule, with the lifts that have a station inside it. Areas are only led to
outlines on the map, so nothing can be led back.
"""

from django.core.cache import cache
from django.db import connection
from django.db.models import Case, CharField, Count, Max, Q, Value, When
from django.db.models.functions import Cast, Concat

from . import history, topology
from .models import Aerialway, LiftFilterConfig, Node, SkiArea, Station

MIN_LIFTS = 3
CACHE_KEY = "zz-outlines-of-ski-areas"  # "zz-": culled last
LIFTS_KEY = "zz-lifts-of-ski-areas"

# A polygon without a name in OSM is stored as "Unnamed area <osm id>"
# The estimated cost grows with the tables, so Postgres would compile the query, which takes longer than it (as in
# ``history``). Inside a transaction the setting lasts until it ends
_SQL = """
SET LOCAL jit = off;
WITH source AS (
    SELECT area_way.skiarea_id AS area_id, aerialway.id AS lift_id
    FROM {area_way} AS area_way
    JOIN {area} AS area ON area.id = area_way.skiarea_id AND area.geom IS NULL
    JOIN {aerialway} AS aerialway ON aerialway.way_id = area_way.way_id
    WHERE area_way.skiarea_id = ANY(%(areas)s)
    UNION
    SELECT area.id, lift_station.aerialway_id
    FROM {area} AS area
    JOIN {node} AS node ON ST_Contains(area.geom, node.geom)
    JOIN {station} AS station ON station.node_id = node.id
    JOIN {lift_station} AS lift_station ON lift_station.station_id = station.id
    WHERE area.id = ANY(%(areas)s)
        AND COALESCE(area.verified_on, area.created_on) < %(outline_gone)s::timestamptz
), lift AS (
    SELECT source.area_id, aerialway.id AS lift_id
    FROM source
    JOIN {aerialway} AS aerialway ON aerialway.id = source.lift_id
    WHERE COALESCE(aerialway.aerialway, '') <> ALL(%(excluded)s)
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
        AND (%(outline_gone)s::timestamptz IS NULL
            OR COALESCE(polygon.verified_on, polygon.created_on) >= %(outline_gone)s)
    GROUP BY lift.area_id, polygon.id
)
SELECT DISTINCT ON (inside.area_id) inside.area_id, inside.polygon_id
FROM inside
JOIN total ON total.area_id = inside.area_id
JOIN {area} AS area ON area.id = inside.area_id
JOIN {area} AS polygon ON polygon.id = inside.polygon_id
WHERE (inside.lifts >= %(min_lifts)s AND inside.lifts * 2 >= total.lifts)
    OR (%(small)s AND total.lifts < %(min_lifts)s AND inside.lifts = total.lifts
        -- strpos finds an empty text everywhere
        AND area.name <> ''
        AND (strpos(lower(polygon.name), lower(area.name)) > 0 OR strpos(lower(area.name), lower(polygon.name)) > 0))
ORDER BY inside.area_id, inside.polygon_id
"""


def compute_outline_cutoff():
    """``outline_cutoff()`` read from the database."""
    outlines = SkiArea.objects.filter(geom__isnull=False)
    newest = outlines.aggregate(newest=Max("verified_on"))["newest"]
    if newest is None:
        return None
    limit = newest - history.SPREAD
    # As for lifts (``history``): the former import could stop half way and leave most rows with an older date. Those
    # stored since and not confirmed yet don't count: a file that confirms nothing must not make any outline gone
    counted = outlines.filter(Q(verified_on__isnull=False) | Q(created_on__lt=limit))
    counts = counted.aggregate(all=Count("pk"), recent=Count("pk", filter=Q(verified_on__gte=limit)))
    return limit if counts["recent"] * 2 >= counts["all"] else None


def outline_cutoff():
    """Outlines last confirmed before this time are gone; None if none is."""
    key = f"osm_outline_cutoff:{topology.map_version()}"
    return cache.get_or_set(key, lambda: (compute_outline_cutoff(),))[0]


def gone_outline_q(limit, prefix=""):
    """Filter for the areas not confirmed since ``limit``; only those with a boundary are outlines."""
    if limit is None:
        return Q(**{f"{prefix}pk__in": []})
    return Q(**{f"{prefix}verified_on__lt": limit}) | Q(
        **{f"{prefix}verified_on__isnull": True, f"{prefix}created_on__lt": limit}
    )


def outlines_at(point):
    """The outlines around ``point``, the one that counts first."""
    # A polygon without a name in OSM is stored as "Unnamed area <osm id>"
    made_up = Concat(Value("Unnamed area "), Cast("osm_id", CharField()))
    order = [Case(When(Q(name__isnull=True) | Q(name="") | Q(name=made_up), then=1), default=0), "pk"]
    limit = outline_cutoff()
    # Without a limit nothing is gone, and a Case that never matches is not valid SQL to order by
    if limit is not None:
        order.insert(0, Case(When(gone_outline_q(limit), then=1), default=0))
    return SkiArea.objects.filter(geom__isnull=False, geom__contains=point).order_by(*order)


def is_gone(area):
    """Whether ``area`` is an outline that is gone."""
    limit = outline_cutoff()
    return limit is not None and area.geom is not None and (area.verified_on or area.created_on) < limit


def polygon_of(area_ids, small=False):
    """
    {id of an area: id of the outline on the map that is the same place}, for those of ``area_ids`` that are without
    a boundary or a gone outline and have one. ``small`` also pairs areas with fewer than MIN_LIFTS lifts by name.
    """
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
        "outline_gone": outline_cutoff(),
        "min_lifts": MIN_LIFTS,
        "small": small,
    }
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        cursor.nextset()  # past the result of SET
        return dict(cursor.fetchall())


def _cached(key, area_ids, read):
    """
    ``read(area ids)``, a dict, for the areas that are in it: each is looked up once per map version; those that are
    not in it are kept too.
    """
    area_ids = set(area_ids)
    version = topology.map_version()  # before the reads: a map that changes meanwhile has another one
    entry = cache.get(key)
    known = entry[1] if entry and entry[0] == version else {}
    missing = area_ids - known.keys()
    if missing:
        found = read(missing)
        known = {**known, **{area_id: found.get(area_id) for area_id in missing}}
        cache.set(key, (version, known), None)
    return {area_id: known[area_id] for area_id in area_ids if known[area_id] is not None}


def cached_polygon_of(area_ids):
    """``polygon_of`` with ``small``, as the lists show areas."""
    return _cached(CACHE_KEY, area_ids, lambda missing: polygon_of(missing, small=True))


def _lifts_of(area_ids):
    """{id of an area without a boundary: ids of its living lifts}, for those of ``area_ids`` that have any."""
    lifts = Aerialway.objects.exclude(aerialway__in=LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES)
    found = {}
    for area_id, lift_id in (
        lifts.exclude(history.gone_q())
        .filter(way__ski_areas__in=area_ids, way__ski_areas__geom__isnull=True)
        .values_list("way__ski_areas", "pk")
    ):
        found.setdefault(area_id, set()).add(lift_id)
    return found


def without_parts(groups):
    """
    Each set of area ids less the parts of a joint area, for lists: areas without a boundary whose lifts all belong
    to another such area of the set. Of areas with the same lifts the lowest id stays.
    """
    groups = [set(group) for group in groups]
    lifts = _cached(LIFTS_KEY, set().union(*groups), _lifts_of)

    def is_part(area, others):
        own = lifts[area]
        return any(own < lifts[other] or (own == lifts[other] and other < area) for other in others)

    held = [group & lifts.keys() for group in groups]
    return [group - {area for area in flat if is_part(area, flat)} for group, flat in zip(groups, held)]
