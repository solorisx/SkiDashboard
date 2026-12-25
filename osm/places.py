"""Country and region of every ski area, its lift count and since when it counts for badges (ADR-0015).

Runs after each import that changes areas. Only changed rows are written, so a second run writes nothing. The outlines
stay in the database: nothing here loads one into the process.
"""

import logging

from django.core.cache import cache
from django.db import connection, transaction
from django.utils import timezone

from . import history, same_areas
from .area_map import LIFT_MEMBERS_SQL, covered
from .boundaries.load import load_regions
from .models import LiftFilterConfig, Node, Piste, Region, SkiArea, WayNode

logger = logging.getLogger(__name__)

LOCK_NAMESPACE = 0x504C4143  # "PLAC": one run at a time
NEAR_M = 1000  # outside all outlines, the nearest within this decides
NEAR_DEGREES = 0.1  # a box that surely holds NEAR_M, for the index
MIN_LIFTS = 3  # fewer, and the area does not count for badges
COLLECTION_SHARE = 0.9  # of a smaller area inside a larger one
COLLECTION_AREAS = 2  # this many inside make the larger one a collection
# Areas with a new country whose costs are not queued yet. The cache is a table, so this commits with the countries.
# The database cache culls by key order: "zz-" sorts after the many per-user keys, so those go first
PENDING_COSTS_KEY = "zz-places:costs"

# The outlines in small pieces: a join with whole countries takes a minute, this one a second
_PIECES_SQL = """
CREATE TEMP TABLE place_piece ON COMMIT DROP AS
    SELECT id AS region_id, code, country, code = country AS is_country, ST_Subdivide(geom) AS geom FROM {region};
CREATE INDEX ON place_piece USING gist (geom);
CREATE TEMP TABLE place_size ON COMMIT DROP AS
    SELECT country, ST_Area(geom::geography) AS size FROM {region} WHERE code = country;
ANALYZE place_piece;
"""
# What places an area: its outline; without one a point of one of its pistes, else of another of its ways
_OUTLINES_SQL = """
CREATE TEMP TABLE place_target ON COMMIT DROP AS
    SELECT id, ST_CollectionExtract(ST_MakeValid(geom), 3) AS geom FROM {area}
    WHERE geom IS NOT NULL AND id = ANY(%s);
DELETE FROM place_target WHERE ST_IsEmpty(geom);
"""
_WAYS_OF_SQL = """
    SELECT area_way.way_id FROM {area_way} AS area_way WHERE area_way.skiarea_id = area.id
    UNION SELECT area.way_id
"""
_PISTE_POINTS_SQL = """
INSERT INTO place_target (id, geom)
SELECT area.id, point.geom FROM {area} AS area
CROSS JOIN LATERAL (
    SELECT ST_PointOnSurface(piste.geom) AS geom FROM ({ways}) AS way
    JOIN {piste} AS piste ON piste.way_id = way.way_id
    WHERE piste.geom IS NOT NULL ORDER BY piste.id LIMIT 1
) AS point
WHERE area.id = ANY(%s) AND NOT EXISTS (SELECT 1 FROM place_target WHERE place_target.id = area.id)
"""
# Each point by its key: joined with the whole table of nodes, Postgres would read all of it
_WAY_POINTS_SQL = """
INSERT INTO place_target (id, geom)
SELECT area.id, point.geom FROM {area} AS area
CROSS JOIN LATERAL (
    SELECT node.node_id FROM ({ways}) AS way
    CROSS JOIN LATERAL (
        SELECT node_id FROM {way_node} WHERE way_id = way.way_id ORDER BY sequence, id LIMIT 1
    ) AS node
    ORDER BY way.way_id LIMIT 1
) AS first
CROSS JOIN LATERAL (SELECT geom FROM {node} WHERE id = first.node_id OFFSET 0) AS point
WHERE area.id = ANY(%s) AND NOT EXISTS (SELECT 1 FROM place_target WHERE place_target.id = area.id)
"""
# The country with the largest share. Land in two countries' outlines counts for the smaller one only, so it is taken
# from the larger one's share. A point has no share, and the smaller country wins
_COUNTRIES_SQL = """
CREATE TEMP TABLE place_country ON COMMIT DROP AS
WITH part AS (
    SELECT target.id, piece.country, size.size, ST_Union(ST_Intersection(target.geom, piece.geom)) AS geom
    FROM place_target AS target
    JOIN place_piece AS piece ON piece.is_country AND ST_Intersects(target.geom, piece.geom)
    JOIN place_size AS size ON size.country = piece.country
    GROUP BY target.id, piece.country, size.size
), smaller AS (
    SELECT part.id, part.country, ST_Union(other.geom) AS geom
    FROM part
    JOIN part AS other ON other.id = part.id AND (other.size, other.country) < (part.size, part.country)
    GROUP BY part.id, part.country
)
SELECT DISTINCT ON (part.id) part.id, part.country
FROM part
LEFT JOIN smaller ON smaller.id = part.id AND smaller.country = part.country
ORDER BY part.id,
    ST_Area(CASE WHEN smaller.geom IS NULL THEN part.geom ELSE ST_Difference(part.geom, smaller.geom) END) DESC,
    part.size, part.country;

INSERT INTO place_country (id, country)
SELECT DISTINCT ON (target.id) target.id, piece.country
FROM place_target AS target
JOIN place_piece AS piece ON piece.is_country AND piece.geom && ST_Expand(target.geom, %(degrees)s)
JOIN place_size AS size ON size.country = piece.country
WHERE NOT EXISTS (SELECT 1 FROM place_country WHERE place_country.id = target.id)
    AND ST_DWithin(target.geom::geography, piece.geom::geography, %(near)s)
ORDER BY target.id, ST_Distance(target.geom::geography, piece.geom::geography), size.size, piece.country;
"""
# Then the region within that country; without one there, the country's own row
_REGIONS_SQL = """
CREATE TEMP TABLE place_region ON COMMIT DROP AS
SELECT DISTINCT ON (target.id) target.id, piece.region_id
FROM place_target AS target
JOIN place_country AS country ON country.id = target.id
JOIN place_piece AS piece
    ON piece.country = country.country AND NOT piece.is_country AND ST_Intersects(target.geom, piece.geom)
GROUP BY target.id, piece.region_id, piece.code
ORDER BY target.id, SUM(ST_Area(ST_Intersection(target.geom, piece.geom))) DESC, piece.code;

INSERT INTO place_region (id, region_id)
SELECT DISTINCT ON (target.id) target.id, piece.region_id
FROM place_target AS target
JOIN place_country AS country ON country.id = target.id
JOIN place_piece AS piece ON piece.country = country.country AND NOT piece.is_country
    AND piece.geom && ST_Expand(target.geom, %(degrees)s)
WHERE NOT EXISTS (SELECT 1 FROM place_region WHERE place_region.id = target.id)
    AND ST_DWithin(target.geom::geography, piece.geom::geography, %(near)s)
ORDER BY target.id, ST_Distance(target.geom::geography, piece.geom::geography), piece.code;
"""
_PLACES_SQL = """
SELECT country.id, COALESCE(region.region_id, own.id), country.country
FROM place_country AS country
JOIN {region} AS own ON own.code = country.country
LEFT JOIN place_region AS region ON region.id = country.id
"""
_DROP_SQL = "DROP TABLE place_piece, place_size, place_target, place_country, place_region"
_COLLECTIONS_SQL = """
WITH area AS MATERIALIZED (
    SELECT id, geom, ST_Area(geom) AS size
    FROM (SELECT id, ST_CollectionExtract(ST_MakeValid(geom), 3) AS geom FROM {area} WHERE id = ANY(%(ids)s)) AS valid
)
SELECT larger.id
FROM area AS larger
JOIN area AS smaller ON smaller.size < larger.size AND smaller.geom && larger.geom
    AND ST_Area(ST_Intersection(larger.geom, smaller.geom)) >= %(share)s * smaller.size
GROUP BY larger.id
HAVING COUNT(*) >= %(areas)s
"""
# A place that staff fixed meanwhile is left alone
_WRITE_SQL = """
UPDATE {area} AS area SET
    region_id = CASE WHEN area.place_fixed THEN area.region_id ELSE new.region_id END,
    country = CASE WHEN area.place_fixed THEN area.country ELSE new.country END,
    lift_count = new.lift_count,
    counted_since = new.counted_since,
    modified_on = %s
FROM unnest(%s::bigint[], %s::bigint[], %s::text[], %s::integer[], %s::date[])
    AS new(id, region_id, country, lift_count, counted_since)
WHERE area.id = new.id
"""


def _sql(template, **more):
    tables = {
        "area": SkiArea,
        "area_way": SkiArea.ways.through,
        "node": Node,
        "piste": Piste,
        "region": Region,
        "way_node": WayNode,
    }
    return template.format(**{key: model._meta.db_table for key, model in tables.items()}, **more)


def _places(cursor, area_ids):
    """{area id: (region id, country)} of those of ``area_ids`` that are in or near a country."""
    cursor.execute(_sql(_PIECES_SQL))
    cursor.execute(_sql(_OUTLINES_SQL), [area_ids])
    ways = _sql(_WAYS_OF_SQL)
    cursor.execute(_sql(_PISTE_POINTS_SQL, ways=ways), [area_ids])
    cursor.execute(_sql(_WAY_POINTS_SQL, ways=ways), [area_ids])
    cursor.execute("ANALYZE place_target")
    near = {"degrees": NEAR_DEGREES, "near": NEAR_M}
    cursor.execute(_COUNTRIES_SQL, near)
    cursor.execute(_REGIONS_SQL, near)
    cursor.execute(_sql(_PLACES_SQL))
    found = {area_id: (region_id, country) for area_id, region_id, country in cursor.fetchall()}
    cursor.execute(_DROP_SQL)
    return found


def _lift_counts(cursor):
    """{area id: lifts on the current map, without magic carpets and rope tows}, for the areas with an outline."""
    excluded = LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES | LiftFilterConfig.DEFAULT_EXCLUDED_LIFT_TYPES
    area_ids = list(SkiArea.objects.filter(geom__isnull=False).values_list("pk", flat=True))
    cursor.execute(
        f"SELECT area_id, COUNT(*) FROM ({LIFT_MEMBERS_SQL}) AS member(area_id, lift_id, kind) GROUP BY area_id",
        [area_ids, list(excluded), history.compute_cutoff()],
    )
    return dict(cursor.fetchall())


def _counted(cursor, lift_counts):
    """The ids of the areas that count: covered, on the map, with enough lifts and not a collection of others."""
    limit = same_areas.compute_outline_cutoff()
    ids = [
        area_id
        for area_id in covered().exclude(same_areas.gone_outline_q(limit)).values_list("pk", flat=True)
        if lift_counts.get(area_id, 0) >= MIN_LIFTS
    ]
    cursor.execute(_sql(_COLLECTIONS_SQL), {"ids": ids, "share": COLLECTION_SHARE, "areas": COLLECTION_AREAS})
    return set(ids) - {row[0] for row in cursor.fetchall()}


def recompute_costs(area_ids):
    """Once for every person with days in one of the areas; return the areas where that worked for all of them."""
    from activities.models import Activity
    from cost.tasks import recompute_activity_costs

    days = set(Activity.objects.filter(ski_area_id__in=area_ids).values_list("user_id", "ski_area_id"))
    users = sorted({user_id for user_id, _ in days})
    logger.info(f"The country of {len(area_ids)} ski areas changed: recomputing the costs of {len(users)} people")
    failed = set()
    for user_id in users:
        try:
            recompute_activity_costs.delay(user_id)
            continue
        except Exception:
            # The new countries are stored, so no later run would do this: without a broker, do it here
            logger.warning("Could not queue the costs, recomputing them now")
        # Not inside the handler above: the traceback would show the broker's error, which can contain its URL
        try:
            recompute_activity_costs(user_id)
        except Exception:
            logger.exception(f"Could not recompute the costs of user {user_id}")
            failed.add(user_id)
    return set(area_ids) - {area_id for user_id, area_id in days if user_id in failed}


def _lock(cursor):
    """Until the transaction ends: one at a time."""
    cursor.execute("SELECT pg_advisory_xact_lock(%s, 0)", [LOCK_NAMESPACE])


def _queue_pending_costs(area_ids):
    """Costs of this run's areas and of those still pending; the ones that failed stay pending.

    ``area_ids`` too, as the cache can lose or refuse the key. Calculated outside a transaction: each person's costs
    are kept, and no days stay locked.
    """
    handled = recompute_costs(sorted({*area_ids, *cache.get(PENDING_COSTS_KEY, [])}))
    # Under the lock, so that no run adds areas between reading and writing
    with transaction.atomic(), connection.cursor() as cursor:
        _lock(cursor)
        left = set(cache.get(PENDING_COSTS_KEY, [])) - handled
        if left:
            cache.set(PENDING_COSTS_KEY, sorted(left), None)
        else:
            cache.delete(PENDING_COSTS_KEY)


def update_places():
    """Bring country, region, lift count and ``counted_since`` of all areas up to date; return how many changed."""
    if not Region.objects.exists():
        load_regions()  # the load of the migration failed
    with transaction.atomic(), connection.cursor() as cursor:
        _lock(cursor)
        cursor.execute("SET LOCAL jit = off")
        areas = list(
            SkiArea.objects.values_list("pk", "region_id", "country", "place_fixed", "lift_count", "counted_since")
        )
        places = _places(cursor, [row[0] for row in areas if not row[3]])
        lift_counts = _lift_counts(cursor)
        counted = _counted(cursor, lift_counts)

        today = timezone.now().date()
        changed, new_country = [], []
        for area_id, region_id, country, fixed, lift_count, since in areas:
            country = str(country) if country else None
            new_region, new = (region_id, country) if fixed else places.get(area_id, (None, None))
            new_since = None
            if area_id in counted and new_region is not None:
                new_since = since if since and new_region == region_id else today
            row = (area_id, new_region, new, lift_counts.get(area_id, 0), new_since)
            if row != (area_id, region_id, country, lift_count, since):
                changed.append(row)
                # Capitals alone change no price
                if (new or "").upper() != (country or "").upper():
                    new_country.append(area_id)
        if changed:
            cursor.execute(_sql(_WRITE_SQL), [timezone.now(), *map(list, zip(*changed))])
        # Also those of an earlier run whose worker died before it could queue them
        pending = set(cache.get(PENDING_COSTS_KEY, []))
        if new_country:
            pending.update(new_country)
            cache.set(PENDING_COSTS_KEY, sorted(pending), None)
        if pending:
            transaction.on_commit(lambda: _queue_pending_costs(new_country))
    logger.info(f"Places of the ski areas: {len(changed)} of {len(areas)} changed, {len(counted)} count for badges")
    return len(changed)
