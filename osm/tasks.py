from billiard.exceptions import SoftTimeLimitExceeded
from celery import shared_task
from celery.signals import worker_ready
from django.conf import settings
from django.core.cache import cache
from django.db.models import Exists, Max, OuterRef
from time import monotonic
import logging

from core import status
from core.cache_lock import add_if_free
from osm.osm_downloader import load_osm
from . import area_map, import_status, network_files, piste_groups, places, topology
from .osm_parser import parse_osm_file, create_stations_from_way_endpoints
from .models import Aerialway, Piste, SkiArea, SkiAreaNetworkMember
from .same_areas import cached_polygon_of
import os

logger = logging.getLogger(__name__)


# The admin lock must not outlive a task that never ran; a run is hard-limited to just under the lock lifetime.
SEGMENT_UPDATE_LOCK_SECONDS = 2 * 3600
SEGMENT_UPDATE_TIME_LIMIT = SEGMENT_UPDATE_LOCK_SECONDS - 300
# Raised inside the task, so its ``finally`` blocks still run; the hard limit kills the worker without them
SEGMENT_UPDATE_SOFT_TIME_LIMIT = SEGMENT_UPDATE_TIME_LIMIT - 300


OSM_IMPORT_LOCK_KEY = "zz-lock:osm-import"
OSM_IMPORT_SOFT_TIME_LIMIT = import_status.SOFT_TIME_LIMIT
OSM_IMPORT_FOLLOWUPS_TIME_LIMIT = 3600

# Set once the places of the ski areas were worked out; "zz-" keys are culled last (see core/ratelimit.py)
PLACES_DONE_KEY = "zz-places:done"
FIRST_PLACES_DELAY = 600  # until all services run the new code and its migrations

WARM_UP_LOCK_KEY = "zz-lock:warm-up-maps"
WARM_UP_SECONDS = piste_groups.LOCK_SECONDS
WARM_UP_START_DELAY = 120  # until the worker of the previous release, which would drop the task, is gone
# A build of the grouping that is queued or has failed holds its lock; look again until that lock has expired
WARM_UP_RETRY_SECONDS = 60
WARM_UP_RETRIES = piste_groups.LOCK_SECONDS // WARM_UP_RETRY_SECONDS + 1
# The most areas whose lines are warmed, well within the entries of the cache; ``WARM_UP_BATCH`` of them at a time
WARM_UP_AREAS = 500
WARM_UP_BATCH = 50


def segment_update_lock_key(osm_id=None):
    return f"zz-lock:update-segments:{osm_id or 'all'}"


@shared_task(soft_time_limit=SEGMENT_UPDATE_SOFT_TIME_LIMIT, time_limit=SEGMENT_UPDATE_TIME_LIMIT)
def update_piste_segments_task(osm_id=None):
    """Regenerate piste segments, then queue one recompute of the affected activities' segment links.

    A run for all pistes builds no missing segments: only the debug maps read them, and building them all takes
    longer than the time limit.
    """
    from activities.tasks import recompute_activity_segments_task
    from .osm_segments import update_piste_segments

    started = monotonic()
    try:
        try:
            affected_ids = update_piste_segments(osm_id, build_missing=osm_id is not None)
        finally:
            _queue_warm_up()  # the last step that changes the map; ahead of the recompute in the queue
        if affected_ids:
            recompute_activity_segments_task.delay(sorted(affected_ids))
        logger.info(
            f"Updated piste segments for {osm_id or 'all pistes'}: {len(affected_ids)} activities queued "
            f"({monotonic() - started:.0f}s)"
        )
    finally:
        cache.delete(segment_update_lock_key(osm_id))


@shared_task(soft_time_limit=OSM_IMPORT_SOFT_TIME_LIMIT, time_limit=import_status.TIME_LIMIT)
def parse_osm_file_task(osm_file_path, parse_options, only_if_changed=False):
    """Download and import the OSM file. Only one import runs at a time.

    A killed run cannot release the lock, so it blocks further runs until the lock expires.
    """
    if not add_if_free(OSM_IMPORT_LOCK_KEY, 1, timeout=import_status.LOCK_SECONDS):
        logger.warning("An OSM import is already running, not starting another one")
        return
    try:
        imported = _import_osm_file(osm_file_path, parse_options, only_if_changed)
    finally:
        cache.delete(OSM_IMPORT_LOCK_KEY)
    # Nodes, ways and areas change what the follow-ups work on; relations alone only the places of the ski areas
    if imported and (parse_options[0] or parse_options[1] or parse_options[3]):
        osm_import_followups_task.delay()
    elif imported and parse_options[2]:
        update_places_task.delay()
        _queue_warm_up()


def _import_osm_file(osm_file_path, parse_options, only_if_changed):
    """Run the import and record it; return False if it was skipped."""
    run = import_status.start()
    deadline = monotonic() + OSM_IMPORT_SOFT_TIME_LIMIT

    # The parser's per-item error handling can swallow the exception of the soft limit, so check it here too
    def check_time_limit():
        if monotonic() >= deadline:
            raise SoftTimeLimitExceeded()

    def progress(phase, count):
        check_time_limit()
        import_status.progress(run, phase, count)

    refusals = []
    try:
        logger.debug(f"Working directory: {os.getcwd()}")
        if not load_osm() and only_if_changed:
            import_status.finish(run, import_status.SKIPPED)
            return False
        logger.debug("Loaded OSM data")
        counts = parse_osm_file(
            osm_file_path,
            parse_options,
            progress=progress,
            refused=lambda: refusals.append("no lifts or pistes confirmed"),
        )
        check_time_limit()
    except SoftTimeLimitExceeded:
        import_status.finish(run, import_status.FAILED, reason="time limit")
        logger.error(f"Time limit reached while importing OSM file {osm_file_path}")
        raise
    except Exception as e:
        import_status.finish(run, import_status.FAILED, reason=type(e).__name__)
        logger.error(f"Error parsing OSM file {osm_file_path}: {e}")
        raise
    import_status.finish(run, import_status.DONE, counts=counts, reason=next(iter(refusals), None))
    logger.info(f"Successfully parsed OSM file: {osm_file_path}")
    return True


@shared_task
def weekly_osm_import_task():
    """Beat entry: queue a full import, which is skipped if the file is unchanged."""
    if not settings.OSM_WEEKLY_IMPORT_ENABLED:
        logger.info("The weekly OSM import is switched off")
        return
    parse_osm_file_task.delay("planet_pistes-osmium.osm", [True, True, True, True], only_if_changed=True)


@shared_task(time_limit=OSM_IMPORT_FOLLOWUPS_TIME_LIMIT)
def osm_import_followups_task():
    """After an import: fill in piste geometry and aerialway stations, move rides on redrawn lifts and days of areas
    without a boundary, queue the segment update, then bring the places of the ski areas up to date."""
    from activities.area_moves import move_days
    from activities.redrawn_lifts import move_rides

    update_piste_geometry_task()
    create_aerialway_stations_task()
    try:
        move_rides()
    except Exception:
        logger.exception("Could not move the rides on redrawn lifts")
    try:
        move_days()
    except Exception:
        logger.exception("Could not move the days of areas without a boundary")

    try:
        _queue_segment_update()
    finally:
        # Last, as it counts the lifts of each area by their stations
        try:
            update_places_task()
        except Exception:
            logger.exception("Could not update the places of the ski areas")


def _queue_segment_update():
    lock_key = segment_update_lock_key(None)
    if not cache.add(lock_key, 1, timeout=SEGMENT_UPDATE_LOCK_SECONDS):
        logger.info("Segment update is already queued or running")
        import_status.note("segments already running")
        return
    try:
        update_piste_segments_task.delay(None)
    except Exception:
        cache.delete(lock_key)
        raise


@shared_task(time_limit=OSM_IMPORT_FOLLOWUPS_TIME_LIMIT, ignore_result=True)
def update_places_task(first_run=False):
    """Load the network files, then country, region, lift count and ``counted_since`` of the ski areas (``osm.places``).

    ``first_run``: only if no run has succeeded yet, as after the deploy that added these.
    """
    from core.views import COVERED_AREAS_CACHE_KEY

    if first_run and cache.get(PLACES_DONE_KEY):
        return
    started = monotonic()
    # An import may have brought an area or an outline that a file lists. A database without a map would get networks
    # without any area
    if SkiArea.objects.exists():
        status.keep_network_files(network_files.load(recalculate=True))
    places.update_places()
    # The public list groups by the countries written just now, and the map version does not tell of them
    cache.delete(COVERED_AREAS_CACHE_KEY)
    _queue_warm_up()
    cache.set(PLACES_DONE_KEY, True, None)
    logger.info(f"Updated the places of the ski areas ({monotonic() - started:.0f}s)")


@worker_ready.connect
def queue_first_places_run(**kwargs):
    """A worker of the previous release drops the task the migration queued: ask again when a worker starts."""
    try:
        if not cache.get(PLACES_DONE_KEY):
            update_places_task.apply_async(kwargs={"first_run": True}, countdown=FIRST_PLACES_DELAY)
    except Exception as exc:
        # No exception text: it can contain the broker URL
        logger.warning(f"Could not queue the places of the ski areas: {type(exc).__name__}")


@shared_task(soft_time_limit=piste_groups.LOCK_SECONDS - 60, time_limit=piste_groups.LOCK_SECONDS, ignore_result=True)
def build_piste_groups_task():
    """Group all ways into pistes and keep the grouping for this map version (``osm.piste_groups``).

    A build that fails leaves the lock, so that there is a pause before the next try.
    """
    if piste_groups.kept() is None:
        started = monotonic()
        piste_groups.build()
        logger.info(f"Grouped the pistes ({monotonic() - started:.0f}s)")
    cache.delete(piste_groups.LOCK_KEY)


def _visited_areas():
    """Ids of the covered areas that somebody's days are assigned to, latest visit first, then those only crossed."""
    from activities.models import Activity

    covered = area_map.covered()
    assigned = (
        Activity.objects.filter(ski_area__in=covered)
        .values("ski_area_id")
        .annotate(last=Max("start_time"))
        .order_by("-last")
        .values_list("ski_area_id", flat=True)
    )
    crossed = covered.filter(Exists(Activity.objects.filter(geom__intersects=OuterRef("geom"))))
    return list(dict.fromkeys([*assigned, *crossed.values_list("pk", flat=True)]))[:WARM_UP_AREAS]


def _warm_grouping():
    """Build the grouping of pistes if this map version has none; False if a build is already queued or running."""
    if piste_groups.kept() is not None:
        return True
    # With the lock, no web request queues a build of its own
    if not add_if_free(piste_groups.LOCK_KEY, 1, piste_groups.LOCK_SECONDS):
        return False
    piste_groups.build()
    cache.delete(piste_groups.LOCK_KEY)
    return True


@shared_task(soft_time_limit=WARM_UP_SECONDS - 60, time_limit=WARM_UP_SECONDS, ignore_result=True)
def warm_up_maps_task(retries=0):
    """Keep what pages would otherwise build first: the grouping of pistes, the lines of the visited areas, which
    areas have nothing to ride, the public list of the areas and the outlines of the pass members.

    Only what is missing for this map version and these formats is built, so it may be queued at any time. One run at
    a time: a run that finds another does nothing, and that one looks again if the map has changed since it began.
    """
    from core.views import _covered_areas

    while add_if_free(WARM_UP_LOCK_KEY, 1, WARM_UP_SECONDS):
        started = monotonic()
        try:
            version = topology.map_version()
            grouped = _warm_grouping()
            areas = _visited_areas()
            for start in range(0, len(areas), WARM_UP_BATCH):
                area_map.members(areas[start : start + WARM_UP_BATCH])
            _covered_areas()  # works out ``area_map.without_lines`` on the way
            # For the list of the passes: which members are shown as their outline
            cached_polygon_of(SkiAreaNetworkMember.objects.values_list("member_id", flat=True))
        finally:
            cache.delete(WARM_UP_LOCK_KEY)
        logger.info(f"Warmed up the maps of {len(areas)} areas ({monotonic() - started:.0f}s)")
        if topology.map_version() == version:
            if not grouped and retries < WARM_UP_RETRIES:
                _queue_warm_up(kwargs={"retries": retries + 1}, countdown=WARM_UP_RETRY_SECONDS)
            return


def _queue_warm_up(**options):
    try:
        warm_up_maps_task.apply_async(**options)
    except Exception as exc:
        # Pages then build what they need. No exception text: it can contain the broker URL
        logger.warning(f"Could not queue the warm-up of the maps: {type(exc).__name__}")


@worker_ready.connect
def queue_warm_up_after_start(**kwargs):
    """After a deploy that changed a format, or a lost cache, without a manual step."""
    _queue_warm_up(countdown=WARM_UP_START_DELAY)


@shared_task
def update_piste_geometry_task(ski_area_id=None):
    """
    Update geometry for pistes that don't have it.

    Args:
        ski_area_id: Optional ski area ID to filter pistes. If None, updates all pistes.

    Returns:
        dict: Summary of the update process
    """
    logger.info(f"Starting piste geometry update task (ski_area_id={ski_area_id})")

    # Query pistes without geometry
    pistes_query = Piste.objects.filter(geom__isnull=True)

    if ski_area_id:
        # Filter by ski area if provided
        pistes_query = pistes_query.filter(way__ski_areas=ski_area_id)

    pistes_to_update = list(pistes_query.select_related("way"))
    total_pistes = len(pistes_to_update)

    logger.info(f"Found {total_pistes} pistes without geometry")

    updated_count = 0
    failed_count = 0
    skipped_count = 0
    unchanged = False

    try:
        for piste in pistes_to_update:
            try:
                geom = piste.update_geometry()
                if geom:
                    updated_count += 1
                    logger.debug(f"Updated geometry for piste {piste.id} ({piste.name or 'unnamed'})")
                else:
                    skipped_count += 1
                    logger.warning(f"Skipped piste {piste.id} - insufficient nodes")
            except Exception as e:
                failed_count += 1
                logger.error(f"Failed to update geometry for piste {piste.id}: {e}")
        unchanged = not (updated_count or failed_count)
    finally:
        # A new version for nothing would throw away all that is kept for this one
        if not unchanged:
            topology.bump_map()

    summary = {"total": total_pistes, "updated": updated_count, "skipped": skipped_count, "failed": failed_count}

    logger.info(f"Piste geometry update completed: {summary}")
    return summary


@shared_task
def create_aerialway_stations_task():
    """
    Create endpoint stations for every aerialway that currently has no station nodes.

    For each qualifying aerialway the first and last nodes of its associated way
    are promoted to Station objects (bottom and top respectively) using
    create_stations_from_way_endpoints().

    Returns:
        dict: Summary containing 'total', 'created', and 'failed' counts.
    """
    from django.utils import timezone

    logger.info("Starting create_aerialway_stations_task")

    aerialways = Aerialway.objects.filter(station_nodes__isnull=True).select_related("way").distinct()
    total = aerialways.count()
    logger.info(f"Found {total} aerialways without station nodes")

    created_count = 0
    failed_count = 0
    verification_time = timezone.now()
    unchanged = False

    try:
        for aerialway in aerialways:
            try:
                stations = create_stations_from_way_endpoints(aerialway, aerialway.way, verification_time)
                if stations:
                    created_count += 1
            except Exception as e:
                failed_count += 1
                logger.error(f"Failed to create stations for aerialway {aerialway.id} (way {aerialway.way_id}): {e}")
        unchanged = not (created_count or failed_count)
    finally:
        if not unchanged:
            topology.bump()

    summary = {"total": total, "created": created_count, "failed": failed_count}
    logger.info(f"create_aerialway_stations_task completed: {summary}")
    return summary
