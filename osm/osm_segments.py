import logging
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from itertools import islice

from billiard.exceptions import SoftTimeLimitExceeded
from django.contrib.gis.geos import LineString
from django.db import connection, transaction
from django.db.models import Exists, OuterRef, Value
from django.db.models.functions import Coalesce

from activities.models import Activity
from . import topology
from .models import Node, Piste, WayNode

logger = logging.getLogger("core")

# Degrees (about 1 cm): smaller differences are coordinate round-trip noise, not an edit.
GEOMETRY_TOLERANCE = 1e-7


# Ids in one lookup of nodes: for a much longer list Postgres reads their whole table instead of the index
NODE_LOOKUP_SIZE = 10_000


def lookup_nodes(field, ids, *columns):
    """The values of these columns of the nodes whose ``field`` is one of the ids."""
    ids = list(ids)
    for start in range(0, len(ids), NODE_LOOKUP_SIZE):
        chunk = ids[start : start + NODE_LOOKUP_SIZE]
        yield from Node.objects.filter(**{f"{field}__in": chunk}).values_list(*columns)


@contextmanager
def no_parallel_workers():
    """For a query over a whole table: a parallel plan puts its hash table in shared memory, of which a container
    has little. The setting ends with the transaction."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL max_parallel_workers_per_gather = 0")
        yield


def way_points(way_ids):
    """{way id: [(node id, (lon, lat)), ...]} of these ways, in way order; ways without nodes are left out.

    The nodes are read by their id, not joined: for a join with this many way nodes, Postgres may read the whole
    table of nodes, once for every batch.
    """
    rows = list(WayNode.objects.filter(way__in=way_ids).order_by("sequence").values_list("way_id", "node_id"))
    nodes = lookup_nodes("id", {node_id for _, node_id in rows}, "id", "geom")
    coords = {node_id: geom.coords for node_id, geom in nodes}
    points = {}
    for way_id, node_id in rows:
        points.setdefault(way_id, []).append((node_id, coords[node_id]))
    return points


def mark_outdated_pistes(pistes):
    """Mark the downhill pistes whose stored line no longer matches their way's nodes; return how many are newly marked.

    Clearing geom_updated_on makes is_geom_outdated() true, so update_piste_segments() rebuilds them.
    """
    outdated_ids = []
    # Only downhill pistes are ever updated, so marking others would never be cleared
    downhill = pistes.filter(piste_type="downhill").only("id", "way_id", "geom").iterator(chunk_size=1000)
    while batch := list(islice(downhill, 1000)):
        points = way_points([piste.way_id for piste in batch])
        for piste in batch:
            if len(points.get(piste.way_id, [])) < 2:
                continue  # no line can be built, so there is nothing to update to
            line = LineString([point for _, point in points[piste.way_id]], srid=4326)
            if piste.geom is None or not piste.geom.equals_exact(line, GEOMETRY_TOLERANCE):
                outdated_ids.append(piste.id)
    # update() rather than save(): leave every other field as it is
    return Piste.objects.filter(id__in=outdated_ids, geom_updated_on__isnull=False).update(geom_updated_on=None)


def _only_outdated(pistes):
    """The pistes of the query that Piste.is_geom_outdated() would call outdated; keep the two rules the same.

    A way node counts if it was modified after geom_updated_on, or at any time if that is empty.
    """
    since = Coalesce(OuterRef("geom_updated_on"), Value(datetime.min.replace(tzinfo=timezone.utc)))
    return pistes.filter(Exists(WayNode.objects.filter(way=OuterRef("way"), node__modified_on__gt=since)))


def _update_one_piste(piste, force, build_missing):
    """Update one piste; return the ids of activities whose segment links are stale."""
    affected_ids = set()
    if piste.piste_type != "downhill":
        logger.debug(f"Skipping piste {piste.id} - {piste.way.osm_id} with type {piste.piste_type}")
        return affected_ids
    if not piste.segments.all():
        logger.debug(f"No segments for piste {piste.id}")
        if piste.is_geom_outdated():
            piste.update_geometry()  # the map shows this line, and segments are cut from it
        if build_missing:
            piste.generate_segments(regenerate=True)
            logger.debug(f"Generated segments for piste {piste.id} - {piste.way.osm_id} - {piste.name}")
    else:
        if force or piste.is_geom_outdated():
            logger.debug(f"Geom for piste {piste.id} is outdated")
            old_geom = piste.geom
            new_geom = piste.update_geometry()
            if force or old_geom != new_geom:
                activity_ids = list(
                    Activity.objects.filter(piste_segments__piste_segment__piste=piste)
                    .order_by()
                    .values_list("id", flat=True)
                    .distinct()
                )
                logger.debug(f"Affected activities: {len(activity_ids)}")
                piste.generate_segments(regenerate=True)
                affected_ids.update(activity_ids)
                logger.info(f"Updated geometry and segments for piste {piste.id}")
            else:
                logger.debug(f"Geometry for piste {piste.id} is the same")
    return affected_ids


def update_piste_segments(osm_id=None, force=False, build_missing=True):
    """Regenerate piste segments; return the set of activity ids whose segment links are now stale.

    Without build_missing, a piste that has no segments only gets its line refreshed, and without force only
    outdated pistes are read.

    Callers recompute those links from stored geometry (calc_ridden_segments); nothing is reprocessed here.
    """
    affected_ids = set()
    if osm_id:
        pistes = Piste.objects.filter(way__osm_id=osm_id)
    else:
        pistes = Piste.objects.filter(piste_type="downhill")
    try:
        if not build_missing and not force:
            # Nothing else would be done to the other pistes, and most runs find none that is outdated. The ids are
            # read first: for the server-side cursor of iterator() Postgres picks a plan that reads far more
            outdated = _only_outdated(pistes.filter(piste_type="downhill"))
            with no_parallel_workers():
                outdated_ids = list(outdated.values_list("id", flat=True))
            pistes = Piste.objects.filter(id__in=outdated_ids)
        # Closed here, also when the run ends early, so the cursor does not stay open until garbage collection
        with closing(pistes.iterator(chunk_size=1000)) as rows:
            for piste in rows:
                try:
                    # Atomic inside try: a failure rolls back this piste's changes before it is logged.
                    with transaction.atomic():
                        piste_affected_ids = _update_one_piste(piste, force, build_missing)
                    affected_ids |= piste_affected_ids
                except SoftTimeLimitExceeded:
                    raise  # ends the run; it is not this piste's failure
                except Exception:
                    logger.exception(f"Segment update failed for piste {piste.id}")
    except SoftTimeLimitExceeded:
        # The pistes done so far are up to date and won't report these activities again, so the caller must get them
        logger.error(f"Time limit reached in the segment update, {len(affected_ids)} affected activities found so far")
    finally:
        topology.bump_map()  # piste lines may have changed, also in a run that ends early
    return affected_ids
