import heapq
import hashlib
import itertools
import logging
import math
import time
import os
import traceback
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import timedelta, datetime
from types import SimpleNamespace
from typing import Callable, Dict, FrozenSet, List, Optional, Set, Tuple, Any
import polyline
from celery.exceptions import SoftTimeLimitExceeded
from django.utils import timezone
import pytz
import re
from activities.models import Activity, ActivitySource, Lap, LiftRide, ActivityPisteSegment, PisteRide, RideCorrection
from osm.models import (
    Node,
    Aerialway,
    LiftFilterConfig,
    SkiArea,
    Station,
    PisteSegment,
    Piste,
    WayNode,
)
from osm.geodesy import line_length_m, metric_buffer, utm_srid
from osm.same_areas import is_gone, outlines_at, polygon_of
from osm import history, topology
from core.logging_filters import describe_database_error, without_database_message
from core.models import UserProfile
from django.contrib.auth.models import User
from django.contrib.gis.db.models import PointField
from django.contrib.gis.geos import MultiLineString, MultiPoint, Point, LineString
from django.db.models import Count, Func, Prefetch, Q, QuerySet, prefetch_related_objects
from django.contrib.gis.db.models.functions import Distance
from django.db.models import Exists, OuterRef, Subquery
from django.core.cache import cache
from django.db import DatabaseError, transaction
import numpy as np
import shapely
from pyproj import Geod, Transformer
from . import summary_mail, write_access
from .utils import get_turning_points, completeness, completeness_cache
from .badges import assign_badges, ridden_lines, schedule_badge_refresh
from .utils.seasons import local_date
from .utils.track_stats import altitude_data, day_figures, day_vertical, lap_figures, vertical
from .sources import ensure_source, find_overlapping_activity, lock_user_imports
from .sport_types import SNOWBOARD, is_imported_type, plain_type, type_from_file
from .ingest.track import Track, track_to_streams
from cost.costing import compute_activity_cost
from cost.models import user_season_passes


from .strava_interface import (
    load_activity,
    load_activity_streams,
    update_activity_description,
    StravaWritePermissionError,
    DESCRIPTION_TASK_TIMEOUT,
)

# Get an instance of a logger
logger = logging.getLogger("core")

# Raise on any change to how the lift graph is built, so graphs cached by the previous code are not used.
LIFT_GRAPH_FORMAT = 5

# How our block in a Strava description ends; the old spelling is only to find blocks written before
BLOCK_END = "- tracked by Slopelog.com 🎿"
OLD_BLOCK_END = "- tracked by SlopeLog.com 🎿"

# A gone piste is not counted beside living ones of its type ridden on the same lap, if this share of it lies near
# to them: then it is the same run, drawn again. A newer one, never in the map together with it, may be farther off
REDRAWN_PISTE_METERS = 15
NEWER_PISTE_METERS = 40
# A shorter gone piste may be another run that near a newer one: only the nearer distance counts for it
NEWER_PISTE_MIN_LENGTH = 130
REDRAWN_PISTE_SHARE = 0.6

# A run has ridden a piste way if at least this share of its length, in percent, is near the run
PISTE_RIDDEN_PERCENT = 80
# A run follows a piste way if its points near the way span more than this share of the way's length
PISTE_FOLLOW_MIN_SPAN = 0.5
# Longest step between the points of a run for that comparison; recorded points can be much farther apart
PISTE_FOLLOW_STEP_METERS = 10

# One run doesn't count for the piste beside it. Its share is the part of its length this near to the run
PISTE_SHARE_METERS = 25
# Another piste takes its place only if at least this share of it is this near to that one,
BESIDE_PISTE_METERS = 50
BESIDE_PISTE_SHARE = 0.5
# that one's share is at least this, and that one is at least this many times as long
FITTING_PISTE_SHARE = 0.5
BESIDE_PISTE_LENGTH_SHARE = 0.5
# Compared are the run's points this near to the piste, where the two run side by side: the median distance to the
# other is smaller by this much, and the piste is the nearer one at fewer than this share of them
COMPARED_PISTE_METERS = 100
NEARER_PISTE_METERS = 10
NEARER_PISTE_MAX_SHARE = 0.3
MIN_COMPARED_POINTS = 3
# Step between the points on pistes and runs, evenly spaced, for these comparisons
PISTE_COMPARE_STEP_METERS = 10

# Samples of a ride that are compared with the lines of the lifts it may have been on
MAX_RIDE_SAMPLES = 30
# A lift before the first or after the last run: the samples are this near its line on average. A later recording of
# the day may begin this much farther from its first run than the earlier one stopped
EDGE_LIFT_METERS = 50
# The guessed first lift: upper ends this much farther from the run than the nearest one's can be meant just as well,
# as a recording is often started a few steps away from where the lift was left
RIVAL_LIFT_METERS = 100
# Upper ends whose distances from the run differ by no more than this are equally near: they are one station, or beside
# each other
EQUALLY_NEAR_METERS = 5
# A rival this many times as long as the nearest is taken: it is the way up from below, the other an upper section or
# a side lift
LONGER_LIFT_FACTOR = 1.5
# Lifts whose lengths differ by no more than this share and whose lower ends are this near are twins: a track that
# starts at the top can't tell them apart
TWIN_LENGTH_SHARE = 0.05
TWIN_BOTTOM_METERS = 100
# A recording that starts this near to where an earlier one of the day ended goes on from it
CONTINUED_RECORDING_METERS = 500
# Only pistes of these types can be ridden, alone or in a ";" separated list. One without a type was made by hand
RIDEABLE_PISTE_TYPES = ("downhill", "connection", "snow_park")
_RIDEABLE_PISTE_TYPE_REGEX = r"(^|;)\s*(" + "|".join(RIDEABLE_PISTE_TYPES) + r")\s*(;|$)"

# A lift that goes down on the way makes turning points where nobody can get off. A sample this near the line is on it
STRETCH_LINE_METERS = 40
# This far along the line from every station and end, and at least this much of it ridden to either side
STRETCH_CLEAR_METERS = 100
# A lift only goes one way: the samples may seem to go back this far
STRETCH_BACK_METERS = 30
# The lines near a track are looked up by the cells that it passes, with a radius that covers a cell
STRETCH_CELL_DEGREES = 0.01
STRETCH_CELL_RADIUS = 0.0072

# How well lifts fit a climb with recording gaps: the mean distance of a recorded part's samples to the nearest of their
# lines. Nearer an end of the climb the skier may be walking to or from a lift; fewer samples tell nothing
# Some recordings resume after a gap at the new altitude but still at the old position, and jump to the real one later.
# The altitude changes by this much over the gap, the position by no more than this, and then comes a single step
STALE_ALTITUDE_METERS = 50
STALE_POSITION_METERS = 50
STALE_STEP_METERS = 200
# Across a gap the recording may resume off the top of the lift ridden in it, or have stopped before the bottom: one
# end of the gap needs a station of the lift within the usual distance, the other within this
GAP_END_METERS = 500
# No lift is guessed where a funicular ends this near the first run: it is no lift for us, and may well have been taken
FUNICULAR_END_METERS = 200
# Lifts this near the track, in every recorded part, are taken as they are found. Else up to this many other ways
# between the same ends are searched, and one that is BETTER_FIT_METERS nearer replaces them
TRACK_FIT_METERS = 40
OTHER_WAYS = 3
FIT_END_METERS = 250
FIT_MIN_SAMPLES = 5
# Over this the climb as a whole is doubtful, and its parts and gaps are matched one by one
BAD_FIT_METERS = 50
# Those replace a doubtful whole only if they are this much nearer the track
BETTER_FIT_METERS = 20
# A climb that begins and ends this near the ends of its lifts counts for more than a few samples beside their lines
AT_STATION_METERS = 100
# Metres a second, for whether lifts can have been ridden while nothing was recorded
LIFT_SPEED = 7
LIFT_SPEEDS = {"cable_car": 12}

# The sphere of PostGIS' ST_DistanceSphere, so that distances computed here match those filtered in the database
_SPHERE = Geod(a=6371008.771415, b=6371008.771415)


@dataclass
class ActivityParserConfig:
    """Configuration settings for the activity parser."""

    DEFAULT_MAX_DISTANCE: int = 250
    PISTE_BUFFER_METERS: int = 50
    CACHE_TIMEOUT_SECONDS: int = 7 * 24 * 60 * 60
    MAX_SPATIAL_INDEX_ENTRIES: int = 300
    GRAPH_MAX_AREA: int = 20_000
    GRAPH_MAX_DISTANCE: int = 500
    GRAPH_MAX_WALKING_CONNECTIONS: int = 10
    CACHE_RADIUS_METERS: int = 5000
    TURNING_POINT_PROMINENCE: int = 50
    RECORDING_GAP_SECONDS: int = 300  # a longer step between two samples ends a run and splits a lift ride
    DEGREE_TO_METERS_APPROX: float = 111320.0
    MIN_LIFT_DISTANCE_METERS: int = 200
    NOTIFY_ADMIN: bool = False  # per-import performance email
    ADMIN_EMAIL: str = os.environ.get("ADMIN_EMAIL")
    FROM_EMAIL: str = os.environ.get("DEFAULT_FROM_EMAIL")


class ProfileManager:
    """Manages timing and profiling information for activity parsing operations."""

    def __init__(self, parser: "ActivityParser"):
        self.timings: Dict[str, List[float]] = defaultdict(list)
        self.call_counts: Dict[str, int] = defaultdict(int)
        self.current_operations: Dict[str, float] = {}
        self.parser = parser

    def start_operation(self, operation_name: str) -> None:
        """Start timing an operation."""
        self.current_operations[operation_name] = time.time()
        self.call_counts[operation_name] += 1
        logger.debug(f"Started operation '{operation_name}'")

    def end_operation(self, operation_name: str) -> float:
        """End timing an operation and return the duration."""
        if operation_name not in self.current_operations:
            logger.warning(f"Attempted to end operation '{operation_name}' that was never started")
            return 0.0

        start_time = self.current_operations.pop(operation_name)
        duration = time.time() - start_time
        self.timings[operation_name].append(duration)
        logger.debug(f"Ended operation '{operation_name}', duration: {duration:.4f}s")
        return duration

    def get_stats(self, operation_name: str) -> Dict[str, Any]:
        """Get statistics for a specific operation."""
        if operation_name not in self.timings or not self.timings[operation_name]:
            return {
                "total_time": 0,
                "avg_time": 0,
                "min_time": 0,
                "max_time": 0,
                "call_count": self.call_counts.get(operation_name, 0),
            }

        times = self.timings[operation_name]
        return {
            "total_time": sum(times),
            "avg_time": sum(times) / len(times),
            "min_time": min(times),
            "max_time": max(times),
            "call_count": self.call_counts[operation_name],
        }

    def get_summary(self) -> Dict[str, Dict[str, Any]]:
        """Get summary statistics for all operations."""
        return {op: self.get_stats(op) for op in self.timings.keys()}

    def log_summary(self) -> None:
        """Log a summary of all profiling data."""
        summary = self.get_summary()
        logger.info("Activity Parser Performance Summary:")
        for operation, stats in summary.items():
            logger.info(
                f"  {operation}: {stats['call_count']} calls, "
                f"total: {stats['total_time']:.4f}s, avg: {stats['avg_time']:.4f}s"
            )

    def notify_admin(self) -> None:
        """Notify admin with profiling summary via email."""
        try:
            from django.core.mail import send_mail

            activity = self.parser.activity
            summary = self.get_summary()
            message_lines = [
                f"Activity Parser Performance Summary for activity {activity.id} v{activity.version} from user {activity.user.id}:"
            ]
            for operation, stats in summary.items():
                message_lines.append(
                    f"{operation}: {stats['call_count']} calls, "
                    f"total: {stats['total_time']:.4f}s, avg: {stats['avg_time']:.4f}s"
                )
            message_lines.append(
                f"Total processing time: {activity.processing_time.total_seconds() if activity.processing_time else 'N/A'} seconds"
            )
            message = "\n".join(message_lines)
            send_mail(
                subject="Activity Parser Performance Summary",
                message=message,
                from_email=ActivityParserConfig.FROM_EMAIL,
                recipient_list=[ActivityParserConfig.ADMIN_EMAIL],
            )
        except SoftTimeLimitExceeded:
            raise
        except Exception as e:
            logger.warning(f"Failed to send email notification: {e}", exc_info=True, stack_info=True)

    def persist_stats(self) -> None:
        """Persist profiling stats to the database."""
        try:
            from activities.models import ActivityParserProfile

            activity = self.parser.activity
            summary = self.get_summary()
            for operation, stats in summary.items():
                ActivityParserProfile.objects.update_or_create(
                    activity_id=activity.id,
                    version=activity.version,
                    operation=operation,
                    defaults={
                        "call_count": stats["call_count"],
                        "total_time": stats["total_time"],
                        "avg_time": stats["avg_time"],
                        "min_time": stats["min_time"],
                        "max_time": stats["max_time"],
                    },
                )
        except SoftTimeLimitExceeded:
            raise
        except Exception as e:
            logger.warning(f"Failed to persist profiling stats: {e}", exc_info=True, stack_info=True)


def _lap_line(activity_streams: Dict[str, Any], start: int, end: int) -> Optional[LineString]:
    """Line of a lap's samples without the last 5, or None if it has fewer than 2 distinct points."""
    points: List[Tuple[float, float]] = []
    for i in range(start, end - 5):
        lat, lon = activity_streams["latlng"].data[i]
        if not points or points[-1] != (lon, lat):
            points.append((lon, lat))
    return LineString(points, srid=4326) if len(points) > 1 else None


def _dense_points(line: LineString, step: float) -> np.ndarray:
    """Points of a projected line, with more added so that none are more than ``step`` m apart."""
    dense = shapely.segmentize(shapely.LineString(line.coords), step)
    return shapely.points(shapely.get_coordinates(dense))


def _even_points(line: shapely.LineString, step: float) -> np.ndarray:
    """Points of a projected line, evenly spaced at most ``step`` m apart, both ends included."""
    return shapely.line_interpolate_point(line, np.linspace(0, line.length, math.ceil(line.length / step) + 1))


def _follow_line(lap: Lap, activity_streams=None) -> LineString:
    """
    The line through all of a lap's samples, or its stored line without streams.

    The stored line (see _lap_line) stops short of the last samples, which may be all that a run has on its last piste.
    """
    start, end = lap.start_index_stream, lap.end_index_stream
    if not activity_streams or start is None or end is None or end <= start:
        return lap.geom
    return LineString([(lon, lat) for lat, lon in activity_streams["latlng"].data[start : end + 1]], srid=4326)


def _lap_values(stream, start: int, end: int) -> List[float]:
    """A stream's values within a lap, both ends included; empty if the activity has no such stream."""
    return [value for value in stream.data[start : end + 1] if value is not None] if stream else []


def _without_stale_positions(activity_streams: Dict[str, Any], gap_seconds: int) -> Dict[str, Any]:
    """
    The streams with each stale position after a recording gap replaced by the first real one.

    A new dict with new positions if any were stale; the streams passed in are not changed. A recorded distance that
    counted the jump to the real position gets it in the gap: the samples at the old place are moved up by it.
    """
    altitude = altitude_data(activity_streams)
    if altitude is None:
        return activity_streams
    times, latlng = activity_streams["time"].data, activity_streams["latlng"].data

    def metres(a: int, b: int) -> float:
        return _SPHERE.inv(latlng[a][1], latlng[a][0], latlng[b][1], latlng[b][0])[2]

    distance_stream = activity_streams.get("distance")
    fixed, distance = None, None
    for before in range(len(times) - 1):
        after = before + 1
        if times[after] - times[before] <= gap_seconds:
            continue
        if abs(altitude[after] - altitude[before]) < STALE_ALTITUDE_METERS:
            continue
        real = after
        while real < len(latlng) and metres(before, real) <= STALE_POSITION_METERS:
            real += 1
        # Without a single step away the skier stood still, and the altitude was corrected
        if after < real < len(latlng) and metres(real - 1, real) >= STALE_STEP_METERS:
            fixed = fixed or list(latlng)
            fixed[after:real] = [latlng[real]] * (real - after)
            if distance_stream:
                recorded = distance or distance_stream.data
                jump = recorded[real] - recorded[real - 1]
                if jump >= STALE_STEP_METERS:
                    distance = list(recorded)
                    distance[after:real] = [value + jump for value in recorded[after:real]]
    if not fixed:
        return activity_streams
    streams = {**activity_streams, "latlng": SimpleNamespace(data=fixed)}
    if distance:
        streams["distance"] = SimpleNamespace(data=distance)
    return streams


def _recorded_parts(activity_streams: Dict[str, Any], start: int, end: int, gap_seconds: int) -> List[Tuple[int, int]]:
    """
    The first and last sample (both included) of each part of ``start`` to ``end`` without a recording gap.

    A gap is a step of more than ``gap_seconds`` between two samples. Without one, the span is the only part.
    """
    times = activity_streams["time"].data
    before_gaps = [i for i in range(start, end) if times[i + 1] - times[i] > gap_seconds]
    return list(zip([start] + [i + 1 for i in before_gaps], before_gaps + [end]))


def _ride_samples(activity_streams: Dict[str, Any], prev_lap: Optional[Lap], lap: Lap) -> List[Tuple[float, float]]:
    """
    Evenly spaced (lon, lat) samples from the end of a lap to the start of the next, empty if out of order.

    Without a previous lap they start with the recording.
    """
    start, end = prev_lap.end_index_stream if prev_lap else 0, lap.start_index_stream
    if start is None or end is None or end < start:
        return []
    return _span_samples(activity_streams, start, end)


def _span_samples(activity_streams: Dict[str, Any], start: int, end: int) -> List[Tuple[float, float]]:
    """Up to ``MAX_RIDE_SAMPLES`` evenly spaced (lon, lat) samples from ``start`` to ``end``, both included."""
    indices = np.linspace(start, end, min(end - start + 1, MAX_RIDE_SAMPLES)).round().astype(int)
    return [(lon, lat) for lat, lon in (activity_streams["latlng"].data[i] for i in indices)]


def _is_downhill(lap: Lap) -> bool:
    """Only these laps can ride a piste."""
    return (lap.total_descent or 0) > (lap.total_ascent or 0)


def activities_without_lap_geometry() -> QuerySet:
    """Activities whose laps all lack a geometry (parsed before laps had one): segments can't be recomputed."""
    laps = Lap.objects.filter(activity=OuterRef("pk"))
    return Activity.objects.filter(Exists(laps), ~Exists(laps.filter(geom__isnull=False)))


def _dwithin_deg(point: Point, metres: float) -> float:
    """
    A radius in degrees that holds every position within ``metres`` of a lon/lat point.

    For a ``dwithin`` prefilter, which uses the spatial index; an exact distance filter must follow it.
    """
    # A degree of longitude is shortest at the circle's latitude farthest from the equator
    far_latitude = min(abs(point.y) + metres / 111_000, 89.0)
    return 1.01 * metres / (111_000 * math.cos(math.radians(far_latitude)))


def _track_box(latlng: List[List[float]], metres: float) -> Tuple[float, float, float, float]:
    """(west, south, east, north) of a (lat, lon) track, widened by ``metres`` on every side."""
    south, north = min(lat for lat, _ in latlng), max(lat for lat, _ in latlng)
    west, east = min(lon for _, lon in latlng), max(lon for _, lon in latlng)
    lat_margin = metres / 111_000
    lon_margin = lat_margin / math.cos(math.radians(min(max(abs(south), abs(north)) + lat_margin, 89.0)))
    return west - lon_margin, south - lat_margin, east + lon_margin, north + lat_margin


def _project(geom, srid: int):
    """A lon/lat geometry in ``srid``: distances between lon/lat geometries would be in degrees."""
    geom.srid = 4326
    return geom.transform(srid, clone=True)


def _metres_between(a: Point, b: Point) -> float:
    """Metres between two lon/lat points."""
    return _SPHERE.inv(a.x, a.y, b.x, b.y)[2]


def _leg_samples(ride: List[Tuple[float, float]], start: Station, end: Station) -> List[Tuple[float, float]]:
    """The part of a ride between its samples nearest to two stations."""
    srid = utm_srid(start.node.geom)
    samples = _project(MultiPoint([Point(sample) for sample in ride]), srid)
    stations = _project(MultiPoint(start.node.geom, end.node.geom), srid)
    first, last = sorted(min(range(len(ride)), key=lambda i: samples[i].distance(station)) for station in stations)
    return ride[first : last + 1]


def _leg_uphill(station_a: Station, station_b: Station) -> bool:
    """
    Whether a ride on a lift from one of its stations to another goes up.

    The station tags decide. If they conflict, as a station shared by two lifts has the tag of only one of them, or
    give no direction, the altitudes do. Uphill if those are unknown or equal.
    """
    up = station_a.station == "bottom" or station_b.station == "top"
    down = station_a.station == "top" or station_b.station == "bottom"
    if up != down:
        return up
    a, b = station_a.altitude, station_b.altitude
    return a is None or b is None or b >= a


def _stations_along_lifts(aerialways: QuerySet) -> Dict[int, List[Station]]:
    """
    Each lift's stations by lift id, in the order the lift passes them.

    They are ordered along the line through the way's nodes, without one by altitude (unknown last), then by id.
    ``aerialways`` need their ``station_nodes`` and the stations' nodes prefetched.
    """
    stations_by_lift = {lift.id: sorted(lift.station_nodes.all(), key=lambda s: s.id) for lift in aerialways}

    # The order of two stations does not matter. The nodes are not prefetched: the lifts are cached with the graph
    way_ids = [lift.way_id for lift in aerialways if lift.way_id and len(stations_by_lift[lift.id]) > 2]
    lines = defaultdict(list)
    if way_ids:
        way_nodes = WayNode.objects.filter(way_id__in=way_ids).order_by("way_id", "sequence", "id")
        for way_id, geom in way_nodes.values_list("way_id", "node__geom"):
            lines[way_id].append(geom.coords)

    for lift in aerialways:
        stations = stations_by_lift[lift.id]
        if len(stations) <= 2:
            continue
        coords = lines.get(lift.way_id, [])
        if len(coords) > 1:
            srid = utm_srid(stations[0].node.geom)
            line = _project(LineString(coords), srid)
            stations.sort(key=lambda s: line.project(_project(s.node.geom, srid)))
        else:
            stations.sort(key=lambda s: (s.altitude is None, s.altitude or 0))
    return stations_by_lift


def _far_ends(aerialways: QuerySet) -> Dict[int, Station]:
    """
    A second station, for the graph only, by lift id for each lift that has one: at the farther end of its line.

    It is not saved and must never reach a query. Its id is the negative lift id, so no stored station has it. Lifts
    without a line of at least 2 nodes get none. ``aerialways`` need their ``station_nodes`` and the stations' nodes
    prefetched.
    """
    one_station = {
        lift: lift.station_nodes.all()[0] for lift in aerialways if lift.way_id and len(lift.station_nodes.all()) == 1
    }
    if not one_station:
        return {}
    lines = defaultdict(list)
    way_nodes = WayNode.objects.filter(way_id__in=[lift.way_id for lift in one_station])
    for way_id, geom in way_nodes.order_by("way_id", "sequence", "id").values_list("way_id", "node__geom"):
        lines[way_id].append(geom)

    lifts_at = Counter(station.pk for lift in aerialways for station in lift.station_nodes.all())
    far_ends = {}
    for lift, station in one_station.items():
        line = lines[lift.way_id]
        if len(line) < 2:
            continue
        end = max((line[0], line[-1]), key=lambda point: _metres_between(point, station.node.geom))
        # A shared station's tag may be another lift's. The same tag at both ends leaves the direction to the altitudes,
        # and without those it is up
        tag = station.station if lifts_at[station.pk] > 1 else ""
        far_ends[lift.id] = Station(id=-lift.id, node=Node(geom=end), station=tag)
    return far_ends


def _stretch_around(
    at: int, direction: int, positions: np.ndarray, on_line: np.ndarray, gaps: Set[int]
) -> Optional[Tuple[float, int, int]]:
    """
    The samples around ``at`` that stay on a line and move along it one way, as (metres, first, last).

    ``positions`` are the samples' metres along the line, ``direction`` 1 or -1 the way they move along it, and
    ``gaps`` the samples before a recording gap, which ends the stretch. None without enough line to either side.
    """
    along = direction * positions
    ends = []
    for step in (1, -1):
        extreme = at
        index = at + step
        while 0 <= index < len(along) and on_line[index] and min(index, index - step) not in gaps:
            if step * (along[index] - along[extreme]) < -STRETCH_BACK_METERS:
                break
            if step * (along[index] - along[extreme]) > 0:
                extreme = index  # where the samples first got this far: waiting at a station is not part of the ride
            index += step
        ends.append(extreme)
    last, first = ends
    if min(along[last] - along[at], along[at] - along[first]) < STRETCH_CLEAR_METERS:
        return None
    return float(along[last] - along[first]), first, last


def _without_stretches(first: int, last: int, stretches: List[Tuple[int, int]]) -> List[Tuple[int, int]]:
    """What remains of the samples ``first`` to ``last`` without the ``stretches``, which are sorted and apart."""
    pieces = []
    for start, end in stretches:
        if end <= first or start >= last:
            continue
        if start > first:
            pieces.append((first, start))
        first = end
    if first < last:
        pieces.append((first, last))
    return pieces


def _pick_lift(
    candidates: List[Tuple[Aerialway, Station, Station]],
    start: Point,
    end: Point,
    ride: Optional[List[Tuple[float, float]]] = None,
) -> Tuple[Aerialway, Station, Station]:
    """
    The (lift, station near start, station near end) whose line the ride follows most closely.

    Without at least 2 ride samples, the one whose stations are nearest to start and end. Ties go to the lowest id.
    """
    if len(candidates) == 1:
        return candidates[0]

    srid = utm_srid(start)

    if ride and len(ride) >= 2:
        scores = _line_distances(candidates, ride, srid)
    else:
        ends = _project(MultiPoint(Point(start.coords), Point(end.coords)), srid)
        scores = []
        for _, start_station, end_station in candidates:
            stations = _project(MultiPoint(start_station.node.geom, end_station.node.geom), srid)
            scores.append(sum(a.distance(b) for a, b in zip(ends, stations)))

    # Rounded to mm, so that floating-point noise does not break ties
    return min(zip(scores, candidates), key=lambda scored: (round(scored[0], 3), scored[1][0].id))[1]


def _recording_order(activity: Activity) -> Tuple[datetime, timedelta, int]:
    """The order of a day's recordings, whatever order they are imported in. The id only tells duplicates apart."""
    return activity.start_time, activity.total_elapsed_time, activity.pk


def _lift_lines(candidates: List[Tuple[Aerialway, Station, Station]]) -> List[List[Point]]:
    """
    The positions along each candidate's line, as lon/lat points.

    A lift without a line goes straight from one of the two stations to the other.
    """
    # Not Way.constructed_geom: it costs 2 queries per lift, and is a polygon for a closed way
    prefetch_related_objects(
        [lift for lift, _, _ in candidates],
        Prefetch("way__waynode_set", WayNode.objects.select_related("node").order_by("sequence", "id")),
    )
    lines = []
    for lift, start_station, end_station in candidates:
        nodes = [way_node.node for way_node in lift.way.waynode_set.all()] if lift.way else []
        if len(nodes) < 2:
            nodes = [start_station.node, end_station.node]
        lines.append([node.geom for node in nodes])
    return lines


def _line_distances(
    candidates: List[Tuple[Aerialway, Station, Station]], ride: List[Tuple[float, float]], srid: int
) -> List[float]:
    """
    Each candidate's mean distance in metres from the (lon, lat) samples of a ride to the lift's line.

    A lift without a line is measured from the straight line between the two stations.
    """
    samples = _project(MultiPoint([Point(sample) for sample in ride]), srid)
    distances = []
    for points in _lift_lines(candidates):
        line = _project(LineString([point.coords for point in points]), srid)
        distances.append(sum(line.distance(sample) for sample in samples) / len(samples))
    return distances


class ActivityParser:
    """Main class for parsing Strava activities with profiling and caching capabilities."""

    def __init__(self, config: Optional[ActivityParserConfig] = None):

        self.activity = None
        self.timezone = None
        self.config = config or ActivityParserConfig()
        self.profiler = ProfileManager(self)
        self._cached_ski_areas: Dict[str, SkiArea] = {}
        self._cached_stations: Dict[str, List[Station]] = {}
        self._cached_graphs: Dict[str, Dict[str, Any]] = {}
        # What the map held on the day that is being parsed, see _set_history
        self._absent_lifts: frozenset = frozenset()
        self._gone_limit: Optional[datetime] = None
        self._gone_pistes_expired_before: Optional[datetime] = None
        # Other recordings of the day whose rides the parsed one changed, see _drop_rides_of_other_recordings
        self._changed_days: List[Activity] = []
        # Lines of lifts by id, for the fit of a climb: loaded once per day
        self._cached_lines: Dict[int, List[Point]] = {}
        # Rides by (first, last) sample while the way with recording gaps that they belong to is matched
        self._cached_parts: Dict[Tuple[int, int], Optional[List[Tuple[Aerialway, bool]]]] = {}
        self._cached_gaps: Dict[Tuple[int, int], Optional[List[Tuple[Aerialway, bool]]]] = {}

    def _set_history(self, activity: Activity, activity_streams: Dict[str, Any]) -> None:
        """Leave out the lifts and pistes that did not exist on the activity's day."""
        limit = history.cutoff()
        absent, expired = frozenset(), None
        if limit is not None:
            day = local_date(activity)
            box = _track_box(activity_streams["latlng"].data, self.config.GRAPH_MAX_AREA)
            absent = history.absent_lifts(day, box, limit)
            expired = min(limit, history.expired_before(day))
        self._use_history(absent, limit, expired)

    def _use_history(
        self, absent: frozenset = frozenset(), limit: Optional[datetime] = None, expired: Optional[datetime] = None
    ) -> None:
        """Without arguments: all lifts and pistes."""
        if absent != self._absent_lifts:
            self._cached_stations.clear()
            self._cached_graphs.clear()
        self._absent_lifts, self._gone_limit, self._gone_pistes_expired_before = absent, limit, expired

    def _ridable_lifts(self) -> QuerySet:
        """
        All lifts of the day except the types that never carry skiers. User preferences do not apply to parsing.
        """
        lifts = Aerialway.objects.exclude(aerialway__in=LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES)
        return lifts.exclude(pk__in=self._absent_lifts) if self._absent_lifts else lifts

    def _stations(self) -> QuerySet:
        """All stations except those that only have lifts which did not exist on the day."""
        stations = Station.objects.all()
        if not self._absent_lifts:
            return stations
        links = Aerialway.station_nodes.through.objects.filter(station=OuterRef("pk"))
        return stations.exclude(
            Exists(links.filter(aerialway__in=self._absent_lifts))
            & ~Exists(links.exclude(aerialway__in=self._absent_lifts))
        )

    def _make_timezone_aware(self, dt: datetime, tz_string: Optional[str]) -> datetime:
        """Convert naive datetime to timezone-aware using Strava timezone string."""
        logger.debug(f"_make_timezone_aware called with dt={dt}, tz_string={tz_string}")
        logger.debug(f"Input datetime is_aware: {timezone.is_aware(dt)}, tzinfo: {dt.tzinfo}")

        if not tz_string:
            logger.warning(f"No timezone string provided, using UTC for datetime {dt}")
            self.timezone = pytz.UTC
            result = pytz.UTC.localize(dt)
            logger.debug(f"Result after UTC localize: {result}, is_aware: {timezone.is_aware(result)}")
            return result

        # Extract timezone name from Strava format like "(GMT+01:00) Europe/Zurich"
        # Look for the part after ") " which should be the timezone name
        match = re.search(r"\)\s+(.+)$", tz_string)
        if match:
            tz_name = match.group(1)
            logger.debug(f"Extracted timezone name from regex: '{tz_name}'")
        else:
            # Fallback: use the original string
            tz_name = tz_string
            logger.debug(f"Using original string as timezone name: '{tz_name}'")

        try:
            tz = pytz.timezone(tz_name)
            self.timezone = tz
            result = tz.localize(dt)
            logger.debug(f"Successfully localized to {tz_name}: {result}, tzinfo: {result.tzinfo}")
            return result
        except pytz.UnknownTimeZoneError:
            logger.warning(f"Unknown timezone '{tz_name}' from Strava timezone '{tz_string}', using UTC")
            self.timezone = pytz.UTC
            result = pytz.UTC.localize(dt)
            logger.debug(f"Fallback to UTC: {result}")
            return result

    def apply_exceptions(self, aerialway: Aerialway) -> Aerialway:

        # replace Parsennhüttenbahn with Totalp - next to each other
        if aerialway.way and aerialway.way.osm_id == 29258980:
            replacement = Aerialway.objects.filter(way__osm_id=20011874).exclude(pk__in=self._absent_lifts).first()
            if replacement:
                return replacement
            logger.warning("The replacement for a lift is not imported, keeping the lift")

        return aerialway

    def get_osm_url(self, point: Point) -> str:
        """Generate OSM URL for a given point."""
        return f"https://www.openstreetmap.org/?mlat={point.y}&mlon={point.x}#map=17/{point.y}/{point.x}"

    def get_ski_area(self, point: Point) -> Optional[SkiArea]:
        """
        Finds the ski area containing the given point; of several, the first of ``same_areas.outlines_at``.

        :param point: A GeoDjango Point object (longitude, latitude)
        :return: SkiArea object or None if no match found
        """
        self.profiler.start_operation("get_ski_area")

        # Check cache first
        cache_key = f"{point.x:.6f}_{point.y:.6f}"
        if cache_key in self._cached_ski_areas:
            self.profiler.end_operation("get_ski_area")
            return self._cached_ski_areas[cache_key]

        # Find the ski area that directly contains the point
        ski_area = outlines_at(point).first()

        # Cache the result
        self._cached_ski_areas[cache_key] = ski_area

        self.profiler.end_operation("get_ski_area")
        return ski_area

    def get_closest_aerialways(
        self,
        point: Point,
        in_ski_area: bool = False,
        max_distance: int = 250,
        bottom_only: bool = False,
        top_only: bool = False,
        use_nodes: bool = False,
    ) -> List[Aerialway]:
        """
        The aerialways within ``max_distance`` metres of a point, nearest first, then by id.

        The distance is to their nearest station or, with ``use_nodes``, to the nearest node of their line.
        """
        if bottom_only and top_only:
            raise ValueError("Cannot filter for bottom and top stations at the same time")

        logger.debug(
            f"Finding closest aerialways to {point} (in_ski_area={in_ski_area}, "
            f"max_distance={max_distance}, bottom_only={bottom_only}, "
            f"top_only={top_only}, use_nodes={use_nodes})"
        )
        logger.debug(f"OSM URL: {self.get_osm_url(point)}")

        self.profiler.start_operation("get_closest_aerialways")
        point.srid = 4326

        aerialways = self._ridable_lifts()

        if in_ski_area:
            aerialways = aerialways.filter(way__ski_areas__isnull=False)

        if use_nodes:
            # Only lifts with a line node around the point, found by the spatial index: the distance is costly for all
            near = Node.objects.filter(geom__dwithin=(point, _dwithin_deg(point, max_distance)))
            aerialways = aerialways.filter(way_id__in=WayNode.objects.filter(node__in=near).values("way_id"))
            aerialways = self._with_node_distance(aerialways, point)
        else:
            # Filtered before annotating, so that both use the same join
            aerialways = aerialways.filter(
                station_nodes__node__geom__dwithin=(point, _dwithin_deg(point, max_distance))
            ).annotate(distance=Distance("station_nodes__node__geom", point))

        closest_aerialways = aerialways.filter(distance__lte=max_distance).order_by("distance", "id")

        # Not read here: the caller reads it, and only once
        self.profiler.end_operation("get_closest_aerialways")
        return closest_aerialways

    @staticmethod
    def _with_node_distance(aerialways: QuerySet, point: Point, name: str = "distance") -> QuerySet:
        """Annotate aerialways with ``name``, the metres from a point to the nearest node of their line."""
        nearest_node_distance = (
            Node.objects.filter(waynode__way__aerialway=OuterRef("pk"))
            .annotate(distance=Distance("geom", point))
            .order_by("distance")
            .values("distance")[:1]
        )
        return aerialways.annotate(**{name: Subquery(nearest_node_distance)})

    def get_closest_stations(
        self, point: Point, max_distance: int = 250, bottom_only: bool = False, top_only: bool = False
    ) -> List[Station]:
        """Find the closest stations to a given point."""

        self.profiler.start_operation("get_closest_stations")
        point.srid = 4326

        # Check cache first
        cache_key = f"stations_{point.x:.6f}_{point.y:.6f}_{max_distance}_{bottom_only}_{top_only}"
        if cache_key in self._cached_stations:
            self.profiler.end_operation("get_closest_stations")
            return list(self._cached_stations[cache_key])

        stations = self._stations()

        if bottom_only and top_only:
            raise ValueError("Cannot filter for bottom and top stations at the same time")

        if bottom_only:
            stations = stations.filter(station="bottom")

        if top_only:
            stations = stations.filter(station="top")

        stations = stations.filter(node__geom__dwithin=(point, _dwithin_deg(point, max_distance)))
        stations = stations.annotate(distance=Distance("node__geom", point))

        closest_stations = stations.filter(distance__lte=max_distance).order_by("distance", "id")

        duration = self.profiler.end_operation("get_closest_stations")

        result_list = list(closest_stations)
        self._cached_stations[cache_key] = list(result_list)

        if result_list:
            logger.debug(f"Found closest stations: {result_list} (took {duration:.4f} seconds)")
        else:
            logger.debug(f"No closest stations found (took {duration:.4f} seconds)")

        return result_list

    def get_closest_aerialway(
        self,
        point: Point,
        in_ski_area: bool = False,
        max_distance: int = 250,
        bottom_only: bool = False,
        top_only: bool = False,
        use_nodes: bool = False,
    ) -> Optional[Aerialway]:
        """Get the closest single aerialway to a given point."""
        closest_aerialways = self.get_closest_aerialways(
            point, in_ski_area, max_distance, bottom_only, top_only, use_nodes
        )
        return closest_aerialways[0] if closest_aerialways else None

    def find_direct_lift(
        self,
        start: Point,
        end: Point,
        ride: Optional[List[Tuple[float, float]]] = None,
        without: FrozenSet[int] = frozenset(),
    ) -> Tuple[Optional[Aerialway], bool]:
        """
        Finds a direct lift (Aerialway) connecting two points, and whether it was ridden uphill.

        If several lifts do, ``ride``, (lon, lat) samples between the points, decides; see ``_pick_lift``.
        ``without`` are ids of lifts to leave out.
        """
        logger.debug(f"Finding direct lift between {start} and {end}")
        logger.debug(f"Start OSM URL Lift: {self.get_osm_url(start)}")
        logger.debug(f"End OSM URL Lift: {self.get_osm_url(end)}")

        self.profiler.start_operation("find_direct_lift")

        start_stations = self.get_closest_stations(start)
        end_stations = self.get_closest_stations(end)

        logger.debug(f"Lift Start stations: {start_stations}")
        logger.debug(f"Lift End stations: {end_stations}")

        # Get aerialways that have a start station
        aerialways_with_start = self._ridable_lifts().filter(station_nodes__in=start_stations).distinct()

        # Get aerialways that have an end station
        end_station_ids = [station.id for station in end_stations]
        direct_lifts = (
            aerialways_with_start.filter(
                Exists(Station.objects.filter(aerialways=OuterRef("pk"), id__in=end_station_ids))
            )
            .select_related("way")
            .prefetch_related(Prefetch("station_nodes", Station.objects.select_related("node")))
        )

        candidates = []
        for lift in direct_lifts:
            if lift.id in without:
                continue
            # The lift's own station nearest to each end: the lists are sorted by distance
            own_stations = {station.id: station for station in lift.station_nodes.all()}
            start_station, end_station = (
                next(own_stations[station.id] for station in stations if station.id in own_stations)
                for stations in (start_stations, end_stations)
            )
            if start_station.id == end_station.id:
                continue  # the ends are beside one of its stations: nothing says that it was ridden
            candidates.append((lift, start_station, end_station))

        direct_lift = None
        uphill = True
        if candidates:
            direct_lift, start_station, end_station = _pick_lift(candidates, start, end, ride)
            uphill = _leg_uphill(start_station, end_station)

        self.profiler.end_operation("find_direct_lift")
        logger.debug(f"Direct lift: {direct_lift}, uphill: {uphill}")
        return direct_lift, uphill

    def _find_nearby_cached_graph(
        self,
        start_point: Point,
        max_area: int,
        max_distance: int,
        max_walking_connections: int,
        cache_radius: int,
        version: str,
    ) -> Optional[Dict[str, Any]]:
        """Find cached graph for nearby points within cache_radius"""
        # Get spatial cache index
        spatial_index_key = f"spatial_cache_index_{version}_{max_area}_{max_distance}_{max_walking_connections}"
        spatial_index = cache.get(spatial_index_key, [])

        for entry in spatial_index:
            cached_point = Point(entry["x"], entry["y"])
            distance = start_point.distance(cached_point) * self.config.DEGREE_TO_METERS_APPROX

            if distance <= cache_radius:
                # Try to get the cached graph
                cached_data = cache.get(entry["cache_key"])
                if cached_data and isinstance(cached_data, dict) and "graph" in cached_data:
                    return {
                        "graph": cached_data["graph"],
                        "key": entry["cache_key"],
                        "center": Point(entry["x"], entry["y"]),
                        "cache_point": f"{entry['x']:.6f}, {entry['y']:.6f}",
                        "distance": distance,
                    }

        return None

    def _find_held_graph(self, start_point: Point, params: Tuple[int, int, int]) -> Optional[Dict]:
        """A graph this parser already holds for a point within CACHE_RADIUS_METERS, measured as in the cache index."""
        for held in self._cached_graphs.values():
            distance = start_point.distance(held["center"]) * self.config.DEGREE_TO_METERS_APPROX
            if held["params"] == params and distance <= self.config.CACHE_RADIUS_METERS:
                return held["graph"]
        return None

    def _store_spatial_cache_entry(
        self, point: Point, cache_key: str, max_area: int, max_distance: int, max_walking_connections: int, version: str
    ) -> None:
        """Store cache entry in spatial index for nearby lookups"""
        spatial_index_key = f"spatial_cache_index_{version}_{max_area}_{max_distance}_{max_walking_connections}"
        spatial_index = cache.get(spatial_index_key, [])

        # Add new entry
        new_entry = {"x": point.x, "y": point.y, "cache_key": cache_key, "created_at": time.time()}

        # Remove old entries (keep only last entries to prevent memory bloat)
        # Only filter by time if CACHE_TIMEOUT_SECONDS is set
        if self.config.CACHE_TIMEOUT_SECONDS is not None:
            spatial_index = [
                entry
                for entry in spatial_index
                if time.time() - entry.get("created_at", 0) < self.config.CACHE_TIMEOUT_SECONDS
            ]
        spatial_index.append(new_entry)

        if len(spatial_index) > self.config.MAX_SPATIAL_INDEX_ENTRIES:
            # Keep only the most recent entries
            spatial_index = sorted(spatial_index, key=lambda x: x.get("created_at", 0))[
                -self.config.MAX_SPATIAL_INDEX_ENTRIES :
            ]

        # Store back in cache
        cache.set(spatial_index_key, spatial_index, self.config.CACHE_TIMEOUT_SECONDS)

    def build_lift_graph(
        self,
        start: Point,
        max_area: Optional[int] = None,
        max_distance: Optional[int] = None,
        max_walking_connections: Optional[int] = None,
    ) -> Dict[Station, List[Tuple[float, Station, Optional[Aerialway]]]]:
        """
        Builds a graph of aerialways and walking connections within the specified area of the start position.

        Edge weights are metres. A parser keeps the graphs it used and does not check them for topology changes:
        it serves a single import.
        """

        # Use config defaults if not specified
        max_area = max_area or self.config.GRAPH_MAX_AREA
        max_distance = max_distance or self.config.GRAPH_MAX_DISTANCE
        max_walking_connections = max_walking_connections or self.config.GRAPH_MAX_WALKING_CONNECTIONS

        self.profiler.start_operation("build_lift_graph")

        params = (max_area, max_distance, max_walking_connections)
        held_graph = self._find_held_graph(start, params)
        if held_graph is not None:
            self.profiler.end_operation("build_lift_graph")
            return held_graph

        # Read once: a graph built while an import finishes is stored under the old version
        version = f"{LIFT_GRAPH_FORMAT}.{topology.version()}"
        if self._absent_lifts:
            # Days without the same lifts share their graphs
            ids = ",".join(map(str, sorted(self._absent_lifts)))
            version += f".{hashlib.md5(ids.encode()).hexdigest()}"

        # Try to find cached graph for nearby points
        cached_result = self._find_nearby_cached_graph(
            start, max_area, max_distance, max_walking_connections, self.config.CACHE_RADIUS_METERS, version
        )
        if cached_result:
            logger.info(f"Retrieved nearby cached lift graph for {start} (cache point: {cached_result['cache_point']})")
            self._cached_graphs[cached_result["key"]] = {
                "graph": cached_result["graph"],
                "center": cached_result["center"],
                "params": params,
            }
            self.profiler.end_operation("build_lift_graph")
            return cached_result["graph"]

        # Create cache key for this exact location
        cache_data = f"{version}_{start.x:.6f}_{start.y:.6f}_{max_area}_{max_distance}_{max_walking_connections}"
        cache_key = f"lift_graph_{hashlib.md5(cache_data.encode()).hexdigest()}"

        logger.info("Building lift graph")

        graph = {}

        # **Filter stations within specified area of start**
        logger.info(f"Filtering stations within {max_area}m of start position")
        # Loaded once, in id order: whether a station gets walking connections depends on those added before
        nearby_stations = list(
            self._stations()
            .select_related("node")
            .filter(node__geom__dwithin=(start, _dwithin_deg(start, max_area)))
            .annotate(distance=Distance("node__geom", start))
            .filter(distance__lte=max_area)
            .order_by("id")
        )

        # **Filter aerialways whose stations are within the area**
        logger.info(f"Filtering aerialways with stations within {max_area}m of start position")
        nearby_aerialways = (
            self._ridable_lifts()
            .filter(station_nodes__in=nearby_stations)
            .distinct()
            .prefetch_related(Prefetch("station_nodes", Station.objects.select_related("node")))
        )

        # **Add direct lift connections**
        logger.info("Number of nearby aerialways: %s", len(nearby_aerialways))
        logger.info("Number of nearby stations: %s", len(nearby_stations))
        logger.info("Adding direct lift connections")
        stations_by_lift = _stations_along_lifts(nearby_aerialways)
        far_ends = _far_ends(nearby_aerialways)
        for lift_id, far_end in far_ends.items():
            stations_by_lift[lift_id].append(far_end)
        # After the stored ones, so that these get their walking connections as before
        nearby_stations += sorted(far_ends.values(), key=lambda station: station.id)
        for aerialway in nearby_aerialways:
            stations = stations_by_lift[aerialway.id]
            for station_a, station_b in zip(stations, stations[1:]):
                a, b = station_a.node.geom, station_b.node.geom
                distance = _SPHERE.inv(a.x, a.y, b.x, b.y)[2]
                graph.setdefault(station_a, []).append((distance, station_b, aerialway))
                graph.setdefault(station_b, []).append((distance, station_a, aerialway))

        # **Add walking connections within max_distance (limited to prevent O(n²) scaling)**
        logger.info("Adding walking connections")
        longitudes = np.array([station.node.geom.x for station in nearby_stations])
        latitudes = np.array([station.node.geom.y for station in nearby_stations])
        for i, station in enumerate(nearby_stations):
            # Skip stations that already have many lift connections
            # Not counting far ends, here and below: they must not take any walk from the stored stations
            existing_connections = sum(1 for _, neighbor, _ in graph.get(station, []) if neighbor.pk > 0)
            if existing_connections >= 3:  # Already well-connected via lifts
                continue

            distances = _SPHERE.inv(
                np.full_like(longitudes, longitudes[i]), np.full_like(latitudes, latitudes[i]), longitudes, latitudes
            )[2]
            # Limit to the closest connections to prevent O(n²) scaling; equally far ones by id
            walkable = sorted(
                (float(distances[j]), nearby_stations[j].id, nearby_stations[j])
                for j in np.flatnonzero(distances <= max_distance)
                if j != i
            )

            if station.pk > 0:  # the far ends, which come last, add their own walks
                walkable = [walk for walk in walkable if walk[1] > 0]
            for distance, _, nearby_station in walkable[:max_walking_connections]:
                graph.setdefault(station, []).append((distance, nearby_station, None))
                graph.setdefault(nearby_station, []).append((distance, station, None))  # Add both directions

        duration = self.profiler.end_operation("build_lift_graph")
        logger.info(f"Built lift graph in {duration:.4f} seconds")

        # Cache the graph with metadata
        cache_data = {
            "graph": graph,
            "center_point": {"x": start.x, "y": start.y},
            "max_area": max_area,
            "max_distance": max_distance,
            "max_walking_connections": max_walking_connections,
            "created_at": time.time(),
        }
        cache.set(cache_key, cache_data, self.config.CACHE_TIMEOUT_SECONDS)

        self._cached_graphs[cache_key] = {"graph": graph, "center": Point(start.x, start.y), "params": params}

        # Also store in a spatial index for nearby lookups
        self._store_spatial_cache_entry(start, cache_key, max_area, max_distance, max_walking_connections, version)

        logger.info(f"Cached lift graph for {start}")

        return graph

    def dijkstra(
        self,
        start_nodes: List[Station],
        end_nodes: List[Station],
        graph: Dict[Station, List[Tuple[float, Station, Optional[Aerialway]]]],
        without: FrozenSet[int] = frozenset(),
        start_costs: Optional[Dict[Station, float]] = None,
    ) -> List[Station]:
        """
        Finds the shortest path between any start node and any end node, not over the lifts ``without``.

        A start node in ``start_costs`` begins with that cost, in metres, instead of 0.
        """
        logger.info("Running Dijkstra's algorithm")
        self.profiler.start_operation("dijkstra")

        # Equal costs are taken in the order pushed: the counter keeps stations and paths from being compared
        pushed = itertools.count()
        costs = start_costs or {}
        queue = [(costs.get(start_node, 0), next(pushed), start_node, []) for start_node in start_nodes]
        heapq.heapify(queue)
        visited = set()
        path = None

        while queue:
            dist, _, current, path = heapq.heappop(queue)
            if current in visited:
                continue
            visited.add(current)
            path = path + [current]

            if current in end_nodes:
                duration = self.profiler.end_operation("dijkstra")
                logger.info(f"Found path in {duration:.4f} seconds")
                return path  # Return path if any destination is reached

            for weight, neighbor, aerialway in graph.get(current, []):
                if neighbor not in visited and not (aerialway and aerialway.id in without):
                    heapq.heappush(queue, (dist + weight, next(pushed), neighbor, path))

        duration = self.profiler.end_operation("dijkstra")
        logger.debug("No path found in %s seconds", duration)
        return []  # No path found

    def get_aerialways(
        self,
        start: Optional[Point] = None,
        end: Optional[Point] = None,
        start_activity: Optional[Point] = None,
        ride: Optional[List[Tuple[float, float]]] = None,
        without: FrozenSet[int] = frozenset(),
        contradicted: Optional[Callable[[Aerialway], bool]] = None,
    ) -> List[Tuple[Aerialway, bool]]:
        """
        Find aerialways connecting two points or the closest aerialway to a single point.

        ``ride``, (lon, lat) samples between the points, decides between parallel lifts. ``without`` are ids of lifts to
        leave out of the way between two points; such a search does without the fallback for missing stations.
        ``contradicted`` says whether the recording speaks against a lift that would be added in front.
        """

        self.profiler.start_operation("get_aerialways")

        uphill = True
        if start is None or end is None:
            if start is None and end is not None:
                aerialway = self.get_closest_aerialway(end)
            elif end is None and start is not None:
                aerialway = self.get_closest_aerialway(start)
            else:
                aerialway = None

            self.profiler.end_operation("get_aerialways")
            if aerialway:
                return [(aerialway, uphill)]
            else:
                return []

        direct_lift, uphill = self.find_direct_lift(start, end, ride=ride, without=without)
        if direct_lift:
            self.profiler.end_operation("get_aerialways")
            return [(direct_lift, uphill)]

        # Find all nearby stations for start and end
        max_distance = self.config.DEFAULT_MAX_DISTANCE
        start_stations = self.get_closest_stations(start, max_distance=max_distance)
        end_stations = self.get_closest_stations(end, max_distance=max_distance)

        if (not start_stations or not end_stations) and not without:
            logger.debug("No valid stations found, trying to find aerialway without stations")
            lift = self._find_aerialway_fallback(start, end, start_stations, end_stations)
            if lift:
                self.profiler.end_operation("get_aerialways")
                return [(lift, uphill)]

        if start_activity:
            graph = self.build_lift_graph(start_activity)
            logger.debug("graph built from activity start point")
        else:
            graph = self.build_lift_graph(start)
            logger.debug("graph built from start point")

        def path_in(graph: Dict[Station, List], way_to_start: bool = False) -> List[Station]:
            # The far ends of one-station lifts count as stations too, after the stored ones
            start_ends, end_ends = (
                stations + [s for s in self._far_ends_near(graph, point) if -s.pk not in without]
                for stations, point in ((start_stations, start), (end_stations, end))
            )
            if not (start_ends and end_ends):
                return []
            costs = None
            if way_to_start:
                # The graph's stations have their nodes loaded, the ones in start_stations don't
                costs = {s: _metres_between(s.node.geom, start) for s in graph if s in start_ends}
            return self.dijkstra(start_ends, end_ends, graph, without, costs)

        # Get the shortest station path from multiple start and end stations
        station_path = path_in(graph)
        if not station_path and start_activity:
            # try again with start point if path not found on graph centered on activity start
            logger.debug("No path found, trying again with graph centered on start point")
            graph = self.build_lift_graph(start)
            station_path = path_in(graph)

        # The shortest path takes no account of how near it starts and ends
        made_up = {station for station in graph if station.pk < 0}
        if station_path and start_stations and end_stations and made_up & set(station_path):
            station_path = self._prefer_stored_stations(
                graph, station_path, start, end, start_stations, end_stations, without
            )

        logger.debug(f"Station path: {station_path}")

        for station in station_path:
            try:
                logger.debug(station.get_osm_url())
            except SoftTimeLimitExceeded:
                raise
            except Exception as e:
                logger.debug(f"Could not get OSM URL for station {station}: {e}")

        def rides_along(station_path: List[Station]) -> List[Tuple[Aerialway, bool]]:
            # Extract aerialways from station path, as [lift, first station, last station].
            # Riding on through a mid-station is one ride, and its ends decide the direction
            stretches = []

            for i in range(len(station_path) - 1):
                station_a, station_b = station_path[i], station_path[i + 1]

                logger.debug(f"Connection: {station_a} -> {station_b}")
                logger.debug(graph[station_a])

                lifts = {
                    lift.id: lift
                    for _, neighbor, lift in graph[station_a]
                    if neighbor == station_b and lift and lift.id not in without
                }
                candidates = [(lift, station_a, station_b) for lift in lifts.values()]
                connection = None
                if candidates:
                    # The rest of the ride was on other lifts and says nothing about this leg
                    leg = _leg_samples(ride, station_a, station_b) if ride and len(candidates) > 1 else ride
                    connection = _pick_lift(candidates, station_a.node.geom, station_b.node.geom, leg)[0]

                logger.debug(connection if connection else "No connection found")

                if connection:
                    if stretches and stretches[-1][0] == connection:
                        stretches[-1][2] = station_b
                    else:
                        stretches.append([connection, station_a, station_b])

            return [(lift, _leg_uphill(first, last)) for lift, first, last in stretches]

        aerialway_path = rides_along(station_path)

        # Every start station costs nothing above, so a walk from a neighbour's station can take the place of a short
        # first lift. Count the way to the start too, and take that result only if it adds lifts in front
        if aerialway_path:
            longer = rides_along(path_in(graph, way_to_start=True))
            if len(longer) > len(aerialway_path) and longer[-len(aerialway_path) :] == aerialway_path:
                added = longer[: -len(aerialway_path)]
                if all(uphill and not (contradicted and contradicted(lift)) for lift, uphill in added):
                    aerialway_path = longer

        # Not for a path without a lift: its ends are beside one station, or it is a walk
        if not station_path and start_stations and end_stations and not without:
            lift = self._find_aerialway_fallback(start, end, start_stations, end_stations)
            if lift:
                aerialway_path = [(lift, True)]
        logger.debug(f"Aerialway path: {aerialway_path}")
        self.profiler.end_operation("get_aerialways")
        return aerialway_path

    def _prefer_stored_stations(
        self,
        graph: Dict[Station, List],
        path: List[Station],
        start: Point,
        end: Point,
        start_stations: List[Station],
        end_stations: List[Station],
        without: FrozenSet[int],
    ) -> List[Station]:
        """
        Instead of a ``path`` over a made-up far end, the path over stored stations only.

        If that rides as many lifts, is not much longer and is about as near to the ride's two ends, or nearer: a lift
        with both stations known beats a neighbour of which one end is only taken from its line.
        """
        stored = {
            station: [edge for edge in edges if edge[1].pk > 0] for station, edges in graph.items() if station.pk > 0
        }
        other = self.dijkstra(start_stations, end_stations, stored, without)

        def lifts_and_metres(stations):
            lifts, metres = set(), 0.0
            for a, b in zip(stations, stations[1:]):
                edges = [
                    (distance, lift)
                    for distance, neighbor, lift in graph[a]
                    if neighbor == b and not (lift and lift.id in without)
                ]
                lifts.update(lift.id for _, lift in edges if lift)
                metres += min(distance for distance, _ in edges)
            return len(lifts), metres

        (lifts, metres), (other_lifts, other_metres) = lifts_and_metres(path), lifts_and_metres(other)
        if not other_lifts or other_lifts < lifts or other_metres > metres + self.config.DEFAULT_MAX_DISTANCE:
            return path

        def away(stations):
            return _metres_between(stations[0].node.geom, start) + _metres_between(stations[-1].node.geom, end)

        return other if away(other) <= away(path) + EDGE_LIFT_METERS else path

    def _far_ends_near(self, graph: Dict[Station, List], point: Point) -> List[Station]:
        """The stations made up by ``_far_ends`` in a graph that are near ``point``, nearest first."""
        near = sorted(
            (_metres_between(station.node.geom, point), station.pk, station) for station in graph if station.pk < 0
        )
        return [station for distance, _, station in near if distance <= self.config.DEFAULT_MAX_DISTANCE]

    def _find_aerialway_fallback(
        self, start: Point, end: Point, start_stations: List[Station], end_stations: List[Station]
    ) -> Optional[Aerialway]:
        """Fallback method to find aerialways when no direct stations are found."""
        lift = None

        # A lift with a station near one end must also have a node near the other end
        for stations, other_end in ((start_stations, end), (end_stations, start)):
            if stations and not lift:
                aerialways = self._ridable_lifts().filter(station_nodes__in=stations)
                lift = (
                    self._with_node_distance(aerialways, other_end)
                    .filter(distance__lte=self.config.DEFAULT_MAX_DISTANCE)
                    .order_by("distance", "id")
                    .first()
                )

        # An end without a station: a lift whose line passes there and also reaches the other end.
        # Closer, as all nodes count, including towers.
        # Not at an end with stations: their lifts were rejected above for being too far from the other end
        for stations, point, other_end in ((start_stations, start, end), (end_stations, end, start)):
            if not stations and not lift:
                logger.debug("No valid stations found, trying to find aerialway with all nodes")
                aerialways = self.get_closest_aerialways(point, max_distance=100, use_nodes=True)
                lift = (
                    self._with_node_distance(aerialways, other_end, name="other_distance")
                    .filter(other_distance__lte=self.config.DEFAULT_MAX_DISTANCE)
                    .first()
                )

        logger.debug(lift)
        return lift

    def split_activity(self, activity: Activity, activity_streams: Dict[str, Any]) -> None:
        """
        Splits a single activity into multiple laps based on the activity streams.

        A lap runs from a peak to the next turning point. If it contains recording gaps, each part
        between them is a lap of its own if it descends far enough.
        """
        self.profiler.start_operation("split_activity")

        lap_data = []

        altitude = altitude_data(activity_streams)
        prominence = self.config.TURNING_POINT_PROMINENCE
        turning_points = get_turning_points(altitude, prominence=prominence) if altitude is not None else []
        # The first and last sample are never turning points: add them where a run starts or ends the recording
        if turning_points:
            index, direction = turning_points[0]
            if direction == "valley" and altitude[0] - altitude[index] >= prominence:
                turning_points.insert(0, (0, "peak"))
            index, direction = turning_points[-1]
            if direction == "peak" and altitude[index] - altitude[-1] >= prominence:
                turning_points.append((len(altitude) - 1, "valley"))
        # A recording of one single descent has neither peak nor valley
        elif altitude is not None and len(altitude) and altitude[0] - altitude[-1] >= prominence:
            turning_points = [(0, "peak"), (len(altitude) - 1, "valley")]

        stretches = self._lift_stretches(activity_streams, [index for index, _ in turning_points])
        speed_stream = activity_streams.get("velocity_smooth")
        heart_rate_stream = activity_streams.get("heartrate")
        logger.debug(f"Number of turning points: {len(turning_points)}")
        for i, (index, direction) in enumerate(turning_points):
            logger.debug(f"Turning point {i+1}: {index}, {direction}")
            logger.debug(
                f"OSM URL: {self.get_osm_url(Point(activity_streams['latlng'].data[index][1], activity_streams['latlng'].data[index][0]))}"
            )
            if direction == "peak":
                next = (
                    turning_points[i + 1][0]
                    if i + 1 < len(turning_points)
                    else len(activity_streams["altitude"].data) - 1
                )
                parts = _recorded_parts(activity_streams, index, next, self.config.RECORDING_GAP_SECONDS)
                pieces = [piece for part in parts for piece in _without_stretches(*part, stretches)]
                for first, last in pieces:
                    # Beside a gap or a lift the skier may be anywhere, or standing: only a descent is a run
                    if pieces != [(index, next)] and (last == first or altitude[first] - altitude[last] < prominence):
                        continue
                    seconds = activity_streams["time"].data[last] - activity_streams["time"].data[first]
                    speeds = _lap_values(speed_stream, first, last)
                    heart_rates = _lap_values(heart_rate_stream, first, last)
                    lap_data.append(
                        {
                            "timestamp": activity.start_time + timedelta(seconds=activity_streams["time"].data[first]),
                            "start_time": activity.start_time + timedelta(seconds=activity_streams["time"].data[first]),
                            "end_time": activity.start_time + timedelta(seconds=activity_streams["time"].data[last]),
                            "start_position": Point(
                                activity_streams["latlng"].data[first][1], activity_streams["latlng"].data[first][0]
                            ),
                            "end_position": Point(
                                activity_streams["latlng"].data[last][1], activity_streams["latlng"].data[last][0]
                            ),
                            "total_elapsed_time": timedelta(seconds=seconds),
                            "total_timer_time": timedelta(seconds=seconds),
                            **lap_figures(activity_streams, first, last),
                            "max_speed": max(speeds) if speeds else None,
                            "avg_heart_rate": round(sum(heart_rates) / len(heart_rates)) if heart_rates else None,
                            "max_heart_rate": max(heart_rates) if heart_rates else None,
                            "start_index_stream": first,
                            "end_index_stream": last,
                        }
                    )

        spans = [(lap["start_index_stream"], lap["end_index_stream"]) for lap in lap_data]
        for key, value in day_figures(activity_streams, spans).items():
            setattr(activity, key, value)
        activity.save()

        for i, lap_data_item in enumerate(lap_data):
            lap_instance, created = Lap.objects.update_or_create(
                lap_index=i + 1, activity=activity, defaults=lap_data_item
            )
            lap_instance.geom = _lap_line(
                activity_streams, lap_instance.start_index_stream, lap_instance.end_index_stream
            )
            lap_instance.save()

        self.profiler.end_operation("split_activity")

    def _lift_stretches(self, activity_streams: Dict[str, Any], turning_points: List[int]) -> List[Tuple[int, int]]:
        """
        The first and last samples of the rides on lifts over turning points in their middle, sorted and apart.

        Such a turning point is none: you can't get off there. Recognised by the samples moving up the lift's line, while
        a run below it goes back along the line. A ride down by lift is not looked for. No stretch goes over a turning
        point where one got off for another lift: by its station, along its line, away from the own stations.
        """
        latlng = activity_streams["latlng"].data
        turning_points = [index for index in turning_points if 0 < index < len(latlng) - 1]
        if not turning_points:
            return []
        lines = self._lift_lines_near(latlng)
        if not lines:
            return []

        srid = utm_srid(Point(latlng[0][1], latlng[0][0], srid=4326))
        # All at once: a day has thousands of samples
        lats, lons = np.array(latlng).T
        samples = shapely.points(*Transformer.from_crs(4326, srid, always_xy=True).transform(lons, lats))
        times = activity_streams["time"].data
        gaps = {i for i in range(len(times) - 1) if times[i + 1] - times[i] > self.config.RECORDING_GAP_SECONDS}

        projected = []
        lifts_at = Counter(point.coords for _, stations in lines for point, _ in stations)
        for points, stations in lines:
            line = shapely.LineString(_project(LineString([point.coords for point in points]), srid).coords)
            marks, uphill = [0.0, line.length], set()
            points_of_stations = []
            for point, tag in stations:
                points_of_stations.append(shapely.Point(_project(point.clone(), srid).coords))
                marks.append(line.project(points_of_stations[-1]))
                # The tag of the only station of a lift that it shares may be the other lift's
                if tag in ("bottom", "top") and (len(stations) > 1 or lifts_at[point.coords] == 1):
                    uphill.add(1 if (marks[-1] < line.length / 2) == (tag == "bottom") else -1)
            # Without stations that tell, either way along the line
            directions = tuple(uphill) if len(uphill) == 1 else (1, -1)
            projected.append((line, np.array(marks), directions, points_of_stations))
        tree = shapely.STRtree([line for line, _, _, _ in projected])

        measured = {}

        def along(number: int) -> Tuple[np.ndarray, np.ndarray]:
            """Each sample's metres along a line, and whether it is on it."""
            if number not in measured:
                line = projected[number][0]
                measured[number] = (
                    shapely.line_locate_point(line, samples),
                    shapely.distance(line, samples) <= STRETCH_LINE_METERS,
                )
            return measured[number]

        def follows(number: int, turn: int) -> bool:
            """Whether the samples follow a line for a while before or after a turning point."""
            positions, on_line = along(number)
            for step in (1, -1):
                index = turn
                while 0 <= index < len(positions) and on_line[index]:
                    if abs(positions[index] - positions[turn]) >= STRETCH_CLEAR_METERS:
                        return True
                    index += step
            return False

        # The lifts that have a station by each turning point
        lifts_by_turn = {
            turn: [
                number
                for number, (_, _, _, stations) in enumerate(projected)
                if stations and shapely.distance(samples[turn], stations).min() < STRETCH_CLEAR_METERS
            ]
            for turn in turning_points
        }

        def got_off(number: int, first: int, last: int) -> bool:
            """Whether one left the lift ``number`` between two samples, for another one."""
            positions, _ = along(number)
            marks = projected[number][1]
            return any(
                np.min(np.abs(marks - positions[turn])) >= STRETCH_CLEAR_METERS
                and any(other != number and follows(other, turn) for other in lifts_by_turn[turn])
                for turn in turning_points
                if first < turn < last
            )

        found = []
        for at in turning_points:
            best = None
            for number in tree.query(samples[at], predicate="dwithin", distance=STRETCH_LINE_METERS):
                _, marks, directions, _ = projected[number]
                positions, on_line = along(number)
                if np.min(np.abs(marks - positions[at])) < STRETCH_CLEAR_METERS:
                    continue
                for direction in directions:
                    stretch = _stretch_around(at, direction, positions, on_line, gaps)
                    if stretch and got_off(number, *stretch[1:]):
                        continue
                    if stretch and (best is None or stretch[0] > best[0]):
                        best = stretch
            if best:
                found.append(best[1:])

        stretches = []
        for first, last in sorted(found):
            if stretches and first <= stretches[-1][1]:
                stretches[-1] = stretches[-1][0], max(last, stretches[-1][1])
            else:
                stretches.append((first, last))
        return stretches

    def _lift_lines_near(self, latlng: List[List[float]]) -> List[Tuple[List[Point], List[Tuple[Point, str]]]]:
        """
        The (line, stations with their tags) of the day's lifts with a line node in or around the cells that a track passes.

        In 3 queries. Positions are lon/lat points.
        """
        size = STRETCH_CELL_DEGREES
        cells = {(math.floor(lon / size), math.floor(lat / size)) for lat, lon in latlng}
        centres = MultiPoint([Point((x + 0.5) * size, (y + 0.5) * size) for x, y in cells], srid=4326)
        ways = dict(
            self._ridable_lifts()
            .filter(way__waynode__node__geom__dwithin=(centres, STRETCH_CELL_RADIUS))
            .values_list("pk", "way_id")
            .distinct()
        )
        if not ways:
            return []
        lines = defaultdict(list)
        way_nodes = WayNode.objects.filter(way_id__in=ways.values()).order_by("way_id", "sequence", "id")
        for way_id, geom in way_nodes.values_list("way_id", "node__geom"):
            lines[way_id].append(geom)
        stations = defaultdict(list)
        links = Aerialway.station_nodes.through.objects.filter(aerialway_id__in=ways)
        for lift_id, geom, tag in links.values_list("aerialway_id", "station__node__geom", "station__station"):
            stations[lift_id].append((geom, tag))
        return [(lines[way_id], stations[lift_id]) for lift_id, way_id in ways.items() if len(lines[way_id]) > 1]

    def assign_cost(self, activity: Activity) -> None:
        """Assign cost to an activity based on ski area pricing."""
        self.profiler.start_operation("assign_cost")

        if not activity.ski_area:
            logger.warning(f"No ski area found for activity, no cost assigned: {activity.id}")
            self.profiler.end_operation("assign_cost")
            return

        activity.cost, activity.value = compute_activity_cost(activity, user_season_passes(activity.user))
        activity.save()
        logger.info(f"Assigned cost {activity.cost} to activity {activity.id}")
        self.profiler.end_operation("assign_cost")

    def calc_vertical_lap(self, lap: Lap, altitude_stream: Optional[List[float]], update: bool = True) -> None:
        """
        Calculate the total ascent and descent for a lap.
        """
        self.profiler.start_operation("calc_vertical_lap")
        samples = (
            altitude_stream[lap.start_index_stream : lap.end_index_stream + 1] if altitude_stream is not None else None
        )
        lap.total_ascent, lap.total_descent = vertical(samples)
        if update:
            lap.save()
        self.profiler.end_operation("calc_vertical_lap")

    def calc_vertical_activity(
        self, activity: Activity, altitude_stream: Optional[List[float]], update: bool = True
    ) -> None:
        """
        Calculate the ascent (whole track) and descent (inside the laps) for an activity.
        """
        self.profiler.start_operation("calc_vertical_activity")
        laps = list(activity.laps.all())
        if update:
            for lap in laps:
                self.calc_vertical_lap(lap, altitude_stream, update=True)
        spans = [(lap.start_index_stream, lap.end_index_stream) for lap in laps]
        activity.total_ascent, activity.total_descent = day_vertical(altitude_stream, spans)
        if update:
            activity.save()
        self.profiler.end_operation("calc_vertical_activity")

    def calc_line_geom(self, activity: Activity, latlng_stream: Optional[List[List[float]]] = None) -> None:
        """Calculate and save the geometry for an activity."""
        self.profiler.start_operation("calc_line_geom")

        if latlng_stream:
            logger.debug(f"latlng stream: {latlng_stream[0:50]}")
            swapped_coords = [(lon, lat) for lat, lon in latlng_stream]
            activity.geom = LineString(swapped_coords)
            activity.save()
            self.profiler.end_operation("calc_line_geom")
            return

        if activity.polyline:
            coords = polyline.decode(activity.polyline)
        elif activity.summary_polyline:
            coords = polyline.decode(activity.summary_polyline)
        else:
            logger.info(f"No polyline found for activity: {activity.id}")
            self.profiler.end_operation("calc_line_geom")
            return

        # Swap lat/lon to lon/lat
        swapped_coords = [(lon, lat) for lat, lon in coords]

        # Save as LineString with correct coordinate order
        activity.geom = LineString(swapped_coords, srid=4326)
        activity.save()

        logger.info(f"Saved geometry for activity {activity.id} with {len(swapped_coords)} points")
        self.profiler.end_operation("calc_line_geom")

    def calc_ridden_segments(self, activity: Activity) -> None:
        """Calculate piste segments ridden during the downhill laps of an activity."""
        self.profiler.start_operation("calc_ridden_segments")
        logger.info(f"Calculating segments for activity: {activity.strava_id}")

        laps = list(activity.laps.all())
        if laps and not any(lap.geom for lap in laps):
            logger.warning(f"Keeping segments of activity {activity.id}: its laps have no geometry")
            self.profiler.end_operation("calc_ridden_segments")
            return

        lines = [lap.geom for lap in laps if lap.geom and _is_downhill(lap)]
        segments = PisteSegment.objects.none()
        if lines:
            buffered_geom = metric_buffer(MultiLineString(lines, srid=4326), self.config.PISTE_BUFFER_METERS)
            segments = PisteSegment.objects.filter(geom__coveredby=buffered_geom)

        for segment in segments:
            logger.debug(f"Found segment: {segment}")

        logger.info(f"Found {segments.count()} segments for activity: {activity.strava_id}")

        # Delete old segment assignments to avoid duplicates
        ActivityPisteSegment.objects.filter(activity=activity).delete()

        # Create new ActivityPisteSegment relationships
        activity_piste_segments = [
            ActivityPisteSegment(activity=activity, piste_segment=segment) for segment in segments
        ]
        ActivityPisteSegment.objects.bulk_create(activity_piste_segments)

        # TODO: create warning if created segments are significantly shorter or longer than activity distance

        duration = self.profiler.end_operation("calc_ridden_segments")
        logger.info(f"Found {segments.count()} segments for activity: {activity.strava_id}")
        logger.info(f"Calculated segments for activity: {activity.strava_id} in {duration:.4f} seconds")

    @transaction.atomic
    def sync_strava_activity(
        self,
        user: User,
        activity_id: str,
        update: bool = False,
        force: bool = False,
        *,
        write_back: bool = True,
        prefetched: Optional[tuple] = None,
        notify: Optional[bool] = None,
    ) -> Optional[Activity]:
        """Import or (``update``) reprocess a Strava activity.

        An update leaves a manually corrected activity unchanged unless ``force`` is set. ``write_back=False`` does
        not update the description on Strava. ``notify`` controls the summary email; by default only a new activity
        gets one. ``prefetched`` is the (detail, streams) already loaded from Strava;
        with it no Strava data is loaded here.
        """
        start_time = time.time()
        logger.info(f"Starting to parse Strava activity: {activity_id} for user: {user.id}, update: {update}")

        try:
            # Held to the end of the transaction, so the checks below see every earlier import of this user
            lock_user_imports(user.id)

            # A Strava id belongs to one activity: never read or change another user's
            if Activity.objects.filter(strava_id=activity_id).exclude(user=user).exists():
                logger.warning(f"Strava activity {activity_id} belongs to another user: not imported.")
                return None

            exists = Activity.objects.filter(strava_id=activity_id).exists()
            logger.debug(f"Activity {activity_id} exists: {exists}")

            if not update and exists:
                logger.info(f"Strava activity {activity_id} already exists in the database.")
                return Activity.objects.get(strava_id=activity_id)

            current = None
            if update and not force:
                # Row lock, so the flag cannot change before this import commits
                current = Activity.objects.select_for_update().filter(strava_id=activity_id).first()
                if current is not None and current.manually_modified:
                    logger.info(f"Keeping manually modified activity {current.id}: not updated.")
                    return current

            attached = (
                ActivitySource.objects.filter(
                    user=user,
                    provider=ActivitySource.Provider.STRAVA,
                    external_id=str(activity_id),
                )
                # Attached: the id is not the holding activity's own, whether that came from a file or from Strava
                .exclude(activity__strava_id=activity_id)
                .select_related("activity")
                .first()
            )
            if attached is not None:
                ensure_source(attached.activity, attached.provider, attached.external_id)
                logger.info(f"Strava activity {activity_id} is attached to activity {attached.activity_id}.")
                return attached.activity

            # Load Strava data
            activity = prefetched[0] if prefetched else load_activity(user, activity_id)
            if not activity:
                logger.warning(f"Strava activity {activity_id} not found", exc_info=True, stack_info=True)
                raise ValueError(f"Strava activity {activity_id} not found")

            if not is_imported_type(activity.type):
                logger.warning(f"Strava activity {activity_id} is not a ski or snowboard activity.")
                return None

            if not exists:
                end_time = activity.start_date + timedelta(seconds=activity.elapsed_time)
                match = find_overlapping_activity(user, activity.start_date, end_time, ActivitySource.Provider.STRAVA)
                if match is not None:
                    ensure_source(match, ActivitySource.Provider.STRAVA.value, str(activity_id), canonical=False)
                    logger.info(f"Attached Strava activity {activity_id} to activity {match.id}.")
                    return match

            activity_streams = prefetched[1] if prefetched else load_activity_streams(user, activity_id)
            activity_streams = _without_stale_positions(activity_streams, self.config.RECORDING_GAP_SECONDS)

            # Process the activity using the new structured approach
            activity_instance, was_created = self._process_strava_activity(
                activity, activity_streams, user, activity_id, update and exists, stored=current, force=force
            )

            # Finalize processing
            self._finalize_activity_processing(
                activity_instance,
                activity_streams,
                was_created=was_created if notify is None else notify,
                write_back=write_back,
            )

            # Update processing metadata
            activity_instance.processing_time = timedelta(seconds=time.time() - start_time)
            activity_instance.processed_on = timezone.now()
            activity_instance.save(update_fields=completeness_cache.BOOKKEEPING_FIELDS)

            logger.info(f"Finished parsing Strava activity: {activity_id} in {time.time() - start_time:.4f} seconds")
            return activity_instance

        except DatabaseError as e:
            logger.warning(f"Error parsing Strava activity {activity_id}: {describe_database_error(e)}")
            raise without_database_message(e) from None
        except Exception as e:
            logger.warning(f"Error parsing Strava activity {activity_id}: {str(e)}", exc_info=True, stack_info=True)
            raise

    def _find_ski_area(self, start_point: Point, reference: str) -> Optional[SkiArea]:
        """Ski area at the start point, else the one related to the nearest lift; the outline in its place, if any."""
        start_lift = self.get_closest_aerialway(start_point, in_ski_area=True, max_distance=2000)
        ski_area = self.get_ski_area(start_point)

        if not ski_area and start_lift:
            logger.info(f"No ski area found for activity: {reference}, searching relations")
            ski_area = SkiArea.objects.filter(ways=start_lift.way).first()
            logger.debug(f"Found ski area from relation: {ski_area}")
        # An outline on the map has nothing in its place, so the query is not made for it
        replaceable = ski_area and (ski_area.geom is None or is_gone(ski_area))
        polygon_id = polygon_of([ski_area.pk]).get(ski_area.pk) if replaceable else None
        if polygon_id:
            ski_area = SkiArea.objects.get(pk=polygon_id)
        return ski_area

    def _ski_area_of_day(
        self, stored: Optional[Activity], force: bool, start_point: Point, reference: str
    ) -> Optional[SkiArea]:
        """The area of a day parsed again stays, unless it has none or the parse is forced."""
        if stored is not None and stored.ski_area_id and not force:
            return stored.ski_area
        return self._find_ski_area(start_point, reference)

    @transaction.atomic
    def process_track(
        self,
        user: User,
        track: Track,
        activity: Optional[Activity] = None,
        final: bool = True,
        force: bool = False,
        notify: Optional[bool] = None,
    ) -> Activity:
        """Build (or, with ``activity``, reprocess) an Activity from a Track. No Strava calls.

        ``final=False`` (live recording) skips badges and the summary email. ``notify`` controls the email on a
        final run; by default it is sent only if this call created the activity.
        """
        start_time = time.time()
        if not track.external_id:
            raise ValueError("Track has no external_id")
        streams = _without_stale_positions(track_to_streams(track), self.config.RECORDING_GAP_SECONDS)

        created = activity is None
        if not created:
            if activity.user_id != user.id:
                raise ValueError("Activity does not belong to this user")
            # Lock the row so concurrent reprocessing can't interleave lap deletion and creation
            activity = Activity.objects.select_for_update().get(pk=activity.pk)
            if activity.manually_modified and not force:
                return activity

        # The ski area is looked up among all lifts, also if this parser has parsed another day
        self._use_history()
        fields = self._activity_fields_from_track(user, track, streams, activity, force)
        if created:
            local_start = fields["start_time"].astimezone(self._resolve_timezone(fields["timezone"]) or pytz.UTC)
            sport = "Snowboard" if fields["type"] == SNOWBOARD else "Ski"
            name = track.name or f"{sport} day {local_start.date().isoformat()}"
            activity = Activity.objects.create(
                user=user, name=name[: Activity._meta.get_field("name").max_length], **fields
            )
        else:
            activity._ridden_before = ridden_lines(activity.pk)  # for the badges, in _finalize_activity_processing
            activity.laps.all().delete()
            activity.version += 1
            # Any manual corrections were on the laps that are replaced
            activity.manually_modified = False
            activity.strava_description_updated = False
            for key, value in fields.items():
                setattr(activity, key, value)
            activity.save()
        ensure_source(activity, track.provider, track.external_id, canonical=True)
        self.activity = activity
        self._set_history(activity, streams)

        self.split_activity(activity, streams)
        self._process_lift_rides(activity, streams)
        self._finalize_activity_processing(
            activity, streams, was_created=created if notify is None else notify, final=final, write_back=False
        )

        activity.processing_time = timedelta(seconds=time.time() - start_time)
        activity.processed_on = timezone.now()
        activity.save(update_fields=completeness_cache.BOOKKEEPING_FIELDS)
        return activity

    @staticmethod
    def _resolve_timezone(name: Optional[str]):
        """pytz timezone for an IANA name, or None if empty or unknown."""
        try:
            return pytz.timezone(name) if name else None
        except pytz.UnknownTimeZoneError:
            return None

    def _activity_fields_from_track(
        self,
        user: User,
        track: Track,
        streams: Dict[str, Any],
        activity: Optional[Activity] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """Activity field values (everything but user and name) derived from a track."""
        timezone_name = track.timezone if self._resolve_timezone(track.timezone) else None
        # On reprocess, keep what the activity already has rather than guessing again
        if not timezone_name and activity and self._resolve_timezone(activity.timezone):
            timezone_name = activity.timezone
        if not timezone_name:
            latest = (
                Activity.objects.filter(user=user, timezone__isnull=False)
                .exclude(timezone="")
                .order_by("-timestamp")
                .first()
            )
            timezone_name = latest.timezone if latest else None

        start_time = track.start_time.astimezone(pytz.UTC)
        lat, lon = streams["latlng"].data[0]
        start_point = Point(lon, lat, srid=4326)
        speeds = [p.speed for p in track.points if p.speed is not None]
        heart_rates = [p.heart_rate for p in track.points if p.heart_rate is not None]
        average = round(sum(heart_rates) / len(heart_rates)) if heart_rates else None
        highest = max(heart_rates) if heart_rates else None
        device_name = track.device.get("creator")

        return {
            "type": plain_type(activity.type) if activity else type_from_file(track.sport_type),
            "start_time": start_time,
            "timestamp": start_time,
            "timezone": timezone_name,
            "summary_polyline": None,
            "polyline": None,
            "total_elapsed_time": track.duration,
            "total_timer_time": track.duration,
            # Whole track; split_activity narrows the figures to the laps
            **day_figures(streams, []),
            "max_speed": max(speeds) if speeds else None,
            "avg_heart_rate": average if track.avg_heart_rate is None else track.avg_heart_rate,
            "max_heart_rate": highest if track.max_heart_rate is None else track.max_heart_rate,
            "start_position": start_point,
            "ski_area": self._ski_area_of_day(activity, force, start_point, f"{track.provider}:{track.external_id}"),
            "device_name": str(device_name)[:255] if device_name else None,
        }

    def _process_strava_activity(
        self,
        activity,
        activity_streams,
        user: User,
        activity_id: str,
        update: bool,
        *,
        stored: Optional[Activity] = None,
        force: bool = False,
    ) -> Tuple[Activity, bool]:
        """Process the core Strava activity data and create/update the Activity instance.

        Returns:
            Tuple[Activity, bool]: (activity_instance, was_created)
        """
        self.profiler.start_operation("process_strava_activity")

        # Extract start point and find ski area
        lat, lon = activity_streams["latlng"].data[0]
        start_point = Point(lon, lat)

        self._use_history()
        if update and stored is None and not force:
            # A caller that holds no row yet (compare_parse)
            stored = Activity.objects.select_for_update().filter(user=user, strava_id=activity_id).first()
        ski_area = self._ski_area_of_day(stored, force, start_point, activity_id)

        # Create activity data structure
        logger.debug("Raw Strava activity data:")
        logger.debug(f"  activity.start_date_local: {activity.start_date_local}")
        logger.debug(
            f"  activity.start_date (UTC): {activity.start_date if hasattr(activity, 'start_date') else 'N/A'}"
        )
        logger.debug(f"  activity.timezone: {activity.timezone}")

        activity_data = {
            "name": activity.name,
            "type": plain_type(activity.type),
            "start_time": self._make_timezone_aware(activity.start_date_local, activity.timezone),
            "timestamp": self._make_timezone_aware(activity.start_date_local, activity.timezone),
            "timezone": str(self.timezone) if self.timezone else None,
            "summary_polyline": activity.map.summary_polyline,
            "polyline": None,
            "total_elapsed_time": timedelta(seconds=activity.elapsed_time),
            "total_timer_time": timedelta(seconds=activity.moving_time),
            # Computed as for uploads, not from the Strava summary; split_activity narrows them to the laps
            **day_figures(activity_streams, []),
            "max_speed": activity.max_speed,
            "total_calories": activity.calories,
            "avg_heart_rate": activity.average_heartrate,
            "max_heart_rate": activity.max_heartrate,
            "user": user,
            "start_position": start_point,
            "ski_area": ski_area,
            "device_name": activity.device_name,
        }

        # Create or update activity; an update keeps the stored name, which the user may have changed
        activity_instance, created = Activity.objects.update_or_create(
            strava_id=activity_id,
            # A row another user created since the check above fails the insert instead of moving
            user=user,
            defaults={field: value for field, value in activity_data.items() if field != "name"},
            create_defaults=activity_data,
        )
        ensure_source(activity_instance, "strava", str(activity_id), canonical=True)
        self.activity = activity_instance
        self._set_history(activity_instance, activity_streams)
        logger.info(f'{"Created" if created else "Updated"} Activity: {activity_instance.id}')
        logger.debug("Saved activity times:")
        logger.debug(f"  start_time: {activity_instance.start_time}, tzinfo: {activity_instance.start_time.tzinfo}")
        logger.debug(f"  timestamp: {activity_instance.timestamp}, tzinfo: {activity_instance.timestamp.tzinfo}")

        # Handle updates
        if not created:
            activity_instance.version += 1
            activity_instance._ridden_before = ridden_lines(activity_instance.pk)  # for the badges, when finalized
            activity_instance.laps.all().delete()
            # Any manual corrections were on the laps that are replaced
            activity_instance.manually_modified = False
            activity_instance.strava_description_updated = False
            logger.info(f"Deleted existing laps for Activity: {activity_instance.id}")

        # Laps come from elevation, as for uploads; device laps (distance, manual) don't follow runs
        self.split_activity(activity_instance, activity_streams)

        # Process lift rides
        self._process_lift_rides(activity_instance, activity_streams)

        self.profiler.end_operation("process_strava_activity")
        return activity_instance, created

    def _process_lift_rides(self, activity_instance: Activity, activity_streams) -> None:
        """Process and create lift ride instances for each lap, and for the way after the last one."""
        self.profiler.start_operation("process_lift_rides")
        self._changed_days = []
        self._cached_lines = {}

        for lap in activity_instance.laps.all():
            logger.debug(f"Processing Lap: {lap.lap_index}")
            logger.debug(f"Start Position (Lap): {self.get_osm_url(lap.start_position)} at {lap.start_time}")
            logger.debug(f"End Position (Lap): {self.get_osm_url(lap.end_position)} at {lap.end_time}")

            # Determine lift start and end positions
            lift_end_pos = lap.start_position
            prev_lap = Lap.objects.filter(activity=activity_instance, lap_index=lap.lap_index - 1).first()

            parts = _recorded_parts(
                activity_streams,
                prev_lap.end_index_stream if prev_lap else 0,
                lap.start_index_stream,
                self.config.RECORDING_GAP_SECONDS,
            )
            if len(parts) > 1 and self._process_ride_parts(activity_instance, activity_streams, lap, parts):
                continue

            if prev_lap:
                lift_start_pos = prev_lap.end_position
                lift_start_time = prev_lap.end_time
                logger.debug(
                    f"Distance to previous lap end: {lift_start_pos.distance(lap.start_position) * self.config.DEGREE_TO_METERS_APPROX:.2f} meters"
                )
                if (
                    lift_start_pos.distance(lap.start_position) * self.config.DEGREE_TO_METERS_APPROX
                    < self.config.MIN_LIFT_DISTANCE_METERS
                ):
                    logger.debug(
                        "Lift start and end positions are too close, skipping lift ride detection for this lap"
                    )
                    continue
            else:
                # The first lift is on the track before the first lap, unless the recording starts with a run
                altitude = activity_streams["altitude"].data[: lap.start_index_stream + 1]
                if altitude[-1] - min(altitude) < self.config.TURNING_POINT_PROMINENCE:
                    logger.debug("The recording starts with a run")
                    # No gap before the run: the parts beside one that is no climb are matched above
                    lift_rides = self._lift_before_first_run(activity_instance, activity_streams, lap)
                    self._create_lift_rides(lap, lift_rides or [], activity_instance.start_time)
                    continue
                lat, lon = activity_streams["latlng"].data[0]
                lift_start_pos = Point(lon, lat, srid=4326)
                lift_start_time = activity_instance.start_time

            ride = _ride_samples(activity_streams, prev_lap, lap)

            # Find aerialways connecting the positions
            lift_rides = self._aerialways_by_track(
                activity_streams,
                prev_lap.end_index_stream if prev_lap else 0,
                lap.start_index_stream,
                lift_start_pos,
                lift_end_pos,
                start_activity=activity_instance.start_position,
                ride=ride,
            )
            if not lift_rides and not prev_lap and len(parts) == 1:
                lift_rides = self._lift_before_first_run(activity_instance, activity_streams, lap)
                # None: a guess that was refused, which the track's start mustn't bring back
                if lift_rides == []:
                    # The track may start away from the lift, at a car park for example: the lift nearest to its top
                    track = activity_streams["latlng"].data[: lap.start_index_stream + 1]
                    lift_rides = [
                        (lift, uphill)
                        for lift, uphill in self.get_aerialways(None, lift_end_pos)
                        if self._passed_far_end(lift, lift_end_pos, track)
                    ]

            self._create_lift_rides(lap, lift_rides or [], lift_start_time)

        last_lap = activity_instance.laps.order_by("lap_index").last()
        if last_lap:
            self._process_lift_after_last_run(activity_instance, activity_streams, last_lap)
        self._drop_rides_of_other_recordings(activity_instance, activity_streams)

        self.profiler.end_operation("process_lift_rides")

    def _process_lift_after_last_run(
        self, activity_instance: Activity, activity_streams: Dict[str, Any], lap: Lap
    ) -> None:
        """
        Create the rides from the end of the last lap to the end of the recording, if it climbs there.

        They belong to that lap, with its end as their time.
        """
        first, last = lap.end_index_stream, len(activity_streams["time"].data) - 1
        altitude = activity_streams["altitude"].data[first : last + 1]
        if altitude[-1] - min(altitude) < self.config.TURNING_POINT_PROMINENCE:
            return
        parts = _recorded_parts(activity_streams, first, last, self.config.RECORDING_GAP_SECONDS)
        if len(parts) > 1 and self._process_ride_parts(activity_instance, activity_streams, lap, parts):
            return
        lift_rides = self._match_ride_part(activity_instance, activity_streams, first, last)
        if not lift_rides and len(parts) == 1:
            lift_rides = self._lift_at_end(activity_streams, lap)
        self._create_lift_rides(lap, lift_rides or [], lap.end_time)

    def _lift_before_first_run(
        self, activity_instance: Activity, activity_streams: Dict[str, Any], lap: Lap
    ) -> Optional[List[Tuple[Aerialway, bool]]]:
        """
        The lift that brought the skier to the first run, where matching the ends of the way to it finds none.

        It ends at the start of the run. If part of the ride is recorded, it is the one along the samples. Otherwise it
        is guessed. None if there is a guess but a funicular ends there.
        """
        lat, lon = activity_streams["latlng"].data[0]
        first_sample = Point(lon, lat, srid=4326)
        lifts = self._lifts_ending_near(lap.start_position, top=True)
        if _metres_between(first_sample, lap.start_position) > self.config.DEFAULT_MAX_DISTANCE:
            return self._lift_along(lifts, _span_samples(activity_streams, 0, lap.start_index_stream))
        lift = self._guess_first_lift(lifts, self._has_earlier_recording(activity_instance))
        if not lift:
            return []
        if self._funicular_ends_near(lap.start_position):
            return None
        return [(lift, True)]

    def _funicular_ends_near(self, point: Point) -> bool:
        """
        Whether a funicular ends within ``FUNICULAR_END_METERS`` of a point, in one query.

        Its line may be drawn in pieces: a node that two of them share, a joint or a passing loop, is no end. A way whose
        nodes all belong to another one is left over from merging pieces, and is ignored.
        """
        nearby = Node.objects.filter(geom__dwithin=(point, _dwithin_deg(point, FUNICULAR_END_METERS)))
        ways = WayNode.objects.filter(node__in=nearby, way__tags__railway="funicular").values("way_id")
        lines, ways_at = defaultdict(list), defaultdict(set)
        way_nodes = WayNode.objects.filter(way_id__in=ways).order_by("way_id", "sequence", "id")
        for way_id, node_id, position in way_nodes.values_list("way_id", "node_id", "node__geom"):
            lines[way_id].append((node_id, position))
            ways_at[node_id].add(way_id)
        node_sets = {way_id: {node_id for node_id, _ in line} for way_id, line in lines.items()}
        for way_id, nodes in node_sets.items():
            if any(nodes < other for other in node_sets.values()):
                del lines[way_id]
                for node_id in nodes:
                    ways_at[node_id].discard(way_id)
        return any(
            len(ways_at[node_id]) == 1 and _metres_between(position, point) <= FUNICULAR_END_METERS
            for line in lines.values()
            # A closed line has no ends
            if len(line) > 1 and line[0][0] != line[-1][0]
            for node_id, position in (line[0], line[-1])
        )

    def _guess_first_lift(
        self, lifts: List[Tuple[float, Aerialway, Station, Station]], later_recording: bool
    ) -> Optional[Aerialway]:
        """
        Which of the lifts from ``_lifts_ending_near`` was taken, if nothing of the ride is recorded.

        The nearest one, or a much longer one that ends about as near. Of equally near ones the longest counts as the
        nearest. Of twins the one that was in the map first. In a later recording of a day the nearest one: the skier is
        up there already, not coming from the valley.
        Beginners' lifts are never guessed.
        """
        lifts = [entry for entry in lifts if entry[1].aerialway not in LiftFilterConfig.DEFAULT_EXCLUDED_LIFT_TYPES]
        if not lifts:
            return None
        rivals = [entry for entry in lifts if entry[0] <= lifts[0][0] + RIVAL_LIFT_METERS]
        if len(rivals) == 1:
            return lifts[0][1]

        lines = _lift_lines([(lift, end, other) for _, lift, end, other in rivals])
        lengths = [line_length_m(LineString([point.coords for point in points])) for points in lines]
        equally_near = [i for i, entry in enumerate(rivals) if entry[0] <= rivals[0][0] + EQUALLY_NEAR_METERS]
        nearest = max(equally_near, key=lambda i: lengths[i])
        if later_recording:
            return rivals[nearest][1]
        chosen = max(range(len(rivals)), key=lambda i: lengths[i])
        if lengths[chosen] < LONGER_LIFT_FACTOR * lengths[nearest]:
            chosen = nearest
        bottom = rivals[chosen][3].node.geom
        twins = [
            (entry, length)
            for entry, length in zip(rivals, lengths)
            if abs(length - lengths[chosen]) <= TWIN_LENGTH_SHARE * lengths[chosen]
            and _metres_between(entry[3].node.geom, bottom) <= TWIN_BOTTOM_METERS
        ]
        # Stored on one day: the nearer one, of equally near ones the longer one
        return min(
            twins,
            key=lambda twin: (
                twin[0][1].created_on.date(),
                max(0, twin[0][0] - rivals[0][0] - EQUALLY_NEAR_METERS),
                -twin[1],
            ),
        )[0][1]

    def _has_earlier_recording(self, activity_instance: Activity) -> bool:
        """Whether the user's day has a recording that comes before this one, see _recording_order."""
        began = activity_instance.start_time
        others = (
            Activity.objects.filter(
                user_id=activity_instance.user_id, start_time__range=(began - timedelta(days=2), began)
            )
            .exclude(pk=activity_instance.pk)
            .select_related("user__userprofile")
            .only("start_time", "total_elapsed_time", "timezone", "user", "user__userprofile__timezone")
        )
        day = local_date(activity_instance)
        order = _recording_order(activity_instance)
        return any(local_date(other) == day for other in others if _recording_order(other) < order)

    def _lift_at_end(self, activity_streams: Dict[str, Any], lap: Lap) -> List[Tuple[Aerialway, bool]]:
        """The lift that starts at the end of the last run and that the samples after it follow, if any."""
        last = len(activity_streams["time"].data) - 1
        lat, lon = activity_streams["latlng"].data[last]
        # Without a recorded part of the ride nothing is guessed
        if _metres_between(Point(lon, lat), lap.end_position) <= self.config.DEFAULT_MAX_DISTANCE:
            return []
        lifts = self._lifts_ending_near(lap.end_position, top=False)
        return self._lift_along(lifts, _span_samples(activity_streams, lap.end_index_stream, last))

    def _lifts_ending_near(self, point: Point, top: bool) -> List[Tuple[float, Aerialway, Station, Station]]:
        """
        The lifts whose upper (``top``) or else lower end is a station within 250 m of ``point``.

        As (metres to that station, lift, that station, the station at the other end), nearest first, then by lift id.
        """
        stations = {station.id: station for station in self.get_closest_stations(point)}
        if not stations:
            return []
        lifts = (
            self._ridable_lifts()
            .filter(station_nodes__in=list(stations))
            .distinct()
            .select_related("way")
            .prefetch_related(Prefetch("station_nodes", Station.objects.select_related("node")))
        )
        stations_by_lift = _stations_along_lifts(lifts)
        wanted, unwanted = ("top", "bottom") if top else ("bottom", "top")
        found = []
        for lift in lifts:
            ordered = stations_by_lift[lift.id]
            for end, other in ((ordered[0], ordered[-1]), (ordered[-1], ordered[0])):
                if end.id not in stations or end.station == unwanted:
                    continue
                # Without the tag the direction between the ends decides, which takes two of them
                if end.station != wanted and (
                    end == other or not _leg_uphill(*((other, end) if top else (end, other)))
                ):
                    continue
                found.append((stations[end.id].distance.m, lift, end, other))
                break
        return sorted(found, key=lambda entry: (round(entry[0], 3), entry[1].id))

    def _lift_along(
        self, lifts: List[Tuple[float, Aerialway, Station, Station]], ride: List[Tuple[float, float]]
    ) -> List[Tuple[Aerialway, bool]]:
        """Of the lifts from ``_lifts_ending_near``, the one whose line the samples are nearest to, within 50 m."""
        if not lifts:
            return []
        srid = utm_srid(lifts[0][2].node.geom)
        distances = _line_distances([(lift, end, other) for _, lift, end, other in lifts], ride, srid)
        distance, _, lift = min((round(d, 3), entry[1].id, entry[1]) for d, entry in zip(distances, lifts))
        return [(lift, True)] if distance <= EDGE_LIFT_METERS else []

    def _drop_rides_of_other_recordings(self, activity_instance: Activity, activity_streams: Dict[str, Any]) -> None:
        """
        Count a ride once if a recording was stopped during or after it and another one of the day began on it.

        The earlier recording holds it after its last run, the later one as the ride it starts on. It stays on the
        earlier one, which recorded the way up if the later one only guessed it. Else whichever of the two is parsed
        second leaves it out. So the order of the imports and parsing one of them again do not matter. A later recording
        that was parsed before this one existed also guessed its first lift as if it were the day's first one.
        """
        laps = list(activity_instance.laps.order_by("lap_index"))
        began = activity_instance.start_time
        ended = began + activity_instance.total_elapsed_time
        first_ride = LiftRide.objects.filter(lap=laps[0], timestamp=began).order_by("id").first() if laps else None
        last_ride = self._ride_after_last_run(laps[-1]) if laps else None
        first_point, last_point = (
            Point(lon, lat, srid=4326) for lat, lon in (activity_streams["latlng"].data[i] for i in (0, -1))
        )
        others = (
            Activity.objects.filter(
                user_id=activity_instance.user_id,
                geom__isnull=False,
                start_time__range=(began - timedelta(days=2), ended + timedelta(days=2)),
            )
            .exclude(pk=activity_instance.pk)
            .select_related("user__userprofile")
            .only("start_time", "total_elapsed_time", "timezone", "user", "user__userprofile__timezone")
            # The database reads the ends of the track: the track itself is not loaded
            .annotate(
                first_point=Func("geom", function="ST_StartPoint", output_field=PointField()),
                last_point=Func("geom", function="ST_EndPoint", output_field=PointField()),
            )
        )
        day = local_date(activity_instance)
        for other in others:
            if local_date(other) != day:
                continue
            if first_ride and other.start_time + other.total_elapsed_time <= began:
                lap = other.laps.order_by("lap_index").last()
                held = lap and self._ride_after_last_run(lap)
                if held and self._is_same_ride(first_ride, held, other.last_point, first_point, laps[0].start_position):
                    first_ride.delete()
                    first_ride = None
            if last_ride and other.start_time >= ended:
                lap = other.laps.order_by("lap_index").first()
                held = lap and LiftRide.objects.filter(lap=lap, timestamp=other.start_time).order_by("id").first()
                if held and self._is_same_ride(last_ride, held, last_point, other.first_point, lap.start_position):
                    # Starting at its first run, the later one has nothing of the ride: it guessed it
                    guessed = _metres_between(other.first_point, lap.start_position) <= self.config.DEFAULT_MAX_DISTANCE
                    if not (guessed and self._drop_guessed_ride(other, held)):
                        last_ride.delete()
                        last_ride = None
            if _recording_order(other) > _recording_order(activity_instance):
                self._guess_again(other, other.first_point)

    def _guess_again(self, other: Activity, first_point: Point) -> None:
        """
        Guess the first lift of a later recording of the day anew, now that an earlier one is there.

        Only a ride that is the guess of a day's first recording is changed, to the one of a later recording.
        """
        lap = other.laps.order_by("lap_index").first()
        if not lap or _metres_between(first_point, lap.start_position) > self.config.DEFAULT_MAX_DISTANCE:
            return
        ride = LiftRide.objects.filter(lap=lap, timestamp=other.start_time).order_by("id").first()
        if not ride:
            return
        lifts = self._lifts_ending_near(lap.start_position, top=True)
        as_first = self._guess_first_lift(lifts, later_recording=False)
        if not as_first or self.apply_exceptions(as_first).pk != ride.aerialway_id:
            return
        as_later = self.apply_exceptions(self._guess_first_lift(lifts, later_recording=True))
        if as_later.pk == ride.aerialway_id:
            return
        day = self._lock_uncorrected_day(other)
        if day is None:
            return
        ride.aerialway = as_later
        ride.save(update_fields=["aerialway"])
        self._changed_days.append(day)

    @staticmethod
    def _lock_uncorrected_day(activity: Activity) -> Optional[Activity]:
        """Another recording of the day to change, None if it was corrected by hand or something else is changing it."""
        # Not waiting for the lock: two parses of the day's recordings could wait for each other
        return (
            Activity.objects.select_for_update(skip_locked=True, no_key=True)
            .filter(pk=activity.pk, manually_modified=False)
            .first()
        )

    def _drop_guessed_ride(self, other: Activity, ride: LiftRide) -> bool:
        """
        Delete the guessed first ride of another recording of the user, to be finished by _finish_changed_days.

        False, with nothing changed, for a day that was corrected by hand or that something else is changing.
        """
        day = self._lock_uncorrected_day(other)
        if day is None or not LiftRide.objects.filter(pk=ride.pk).delete()[0]:
            return False
        self._changed_days.append(day)
        return True

    def _finish_changed_days(self, activity_instance: Activity) -> None:
        """Bring the lift count and badges of the days whose rides changed up to date."""
        for day in self._changed_days:
            day.user = activity_instance.user
            day.version += 1
            day.set_num_lift_rides()
            assign_badges(day)
            schedule_badge_refresh(day.user_id, day.start_time, day.timezone, [day.ski_area_id], day.geom)
        self._changed_days = []

    @staticmethod
    def _ride_after_last_run(lap: Lap) -> Optional[LiftRide]:
        """
        The latest ride from the end of a recording's last lap on, if any.

        Without the lifts that the user added for after the recording's end: the recording does not hold them. One of an
        added lap for a time up to that end counts like any other ride.
        """
        if lap.end_time is None:
            return None
        ended = lap.activity.start_time + lap.activity.total_elapsed_time
        added = RideCorrection.objects.filter(activity=lap.activity_id, kind=RideCorrection.Kind.LIFT_ADD)
        rides = LiftRide.objects.filter(lap=lap, timestamp__gte=lap.end_time)
        rides = rides.exclude(timestamp__gt=ended, pk__in=added.values("ride_id"))
        return rides.order_by("-timestamp", "-id").first()

    def _is_same_ride(self, ride: LiftRide, held: LiftRide, stopped: Point, resumed: Point, run_start: Point) -> bool:
        """
        Whether two recordings hold one ride: the earlier stopped at ``stopped``, the later began at ``resumed``.

        The later one must begin near that point and no farther from its first run, at ``run_start``: starting farther
        down, the lift was ridden again. The lifts must be one, or both end where that run starts.
        """
        if _metres_between(stopped, resumed) > CONTINUED_RECORDING_METERS:
            return False
        if _metres_between(resumed, run_start) > _metres_between(stopped, run_start) + EDGE_LIFT_METERS:
            return False
        if ride.aerialway_id == held.aerialway_id:
            return True
        ending_there = {
            self.apply_exceptions(lift).pk for _, lift, _, _ in self._lifts_ending_near(run_start, top=True)
        }
        return {ride.aerialway_id, held.aerialway_id} <= ending_there

    def _passed_far_end(self, lift: Aerialway, position: Point, track: List[List[float]]) -> bool:
        """
        Whether a (lat, lon) ``track`` starts on a lift's line, or passes its end that is farther from ``position``.

        False for a lift without a line. Without this, a climb on foot to a top station would count as a ride.
        """
        if not lift.way_id:
            return False
        way_nodes = WayNode.objects.filter(way_id=lift.way_id).order_by("sequence", "id")
        nodes = list(way_nodes.values_list("node__geom", flat=True))
        if len(nodes) < 2:
            return False
        srid = utm_srid(position)
        position = _project(position.clone(), srid)
        samples = _project(MultiPoint([Point(lon, lat) for lat, lon in track]), srid)
        line = _project(LineString([node.coords for node in nodes]), srid)
        if line.distance(samples[0]) <= self.config.DEFAULT_MAX_DISTANCE:
            return True
        far_end = max((_project(node, srid) for node in (nodes[0], nodes[-1])), key=position.distance)
        return samples.distance(far_end) <= self.config.DEFAULT_MAX_DISTANCE

    def _process_ride_parts(
        self, activity_instance: Activity, activity_streams: Dict[str, Any], lap: Lap, parts: List[Tuple[int, int]]
    ) -> bool:
        """
        Create the rides of a way to or from a run that recording gaps separate into ``parts``, climb by climb.

        A lift that goes on after a gap is one ride. False if the way climbs but no climb matches a lift: it has to be
        matched as a whole.
        """
        times, altitude = activity_streams["time"].data, activity_streams["altitude"].data
        found, doubted = [], False
        self._cached_parts = {}
        self._cached_gaps = {}
        climbs = self._climbs(altitude, parts)
        for stretches in climbs:
            matches = self._match_climb(activity_instance, activity_streams, stretches)
            if matches is None:
                matches, doubted = self._match_parts(activity_instance, activity_streams, stretches), True
            found += matches
        if not any(rides for _, _, _, rides in found):
            if doubted:
                # A doubted lift must not come back by matching the way as a whole, unless every part is a climb
                return any(self._match_stretch(activity_instance, activity_streams, *p) is None for p in parts)
            if len(climbs) == 1:
                return True  # the way as a whole has been searched
            way = altitude[parts[0][0] : parts[-1][1] + 1]
            return way[-1] - min(way) < self.config.TURNING_POINT_PROMINENCE

        previous_rides, previous_last = None, None
        for first, last, start, rides in found:
            resumed = False
            if previous_rides and rides and previous_rides[-1] == rides[0]:
                climb = altitude[first] - altitude[previous_last]
                against = -climb if rides[0][1] else climb
                # Far enough back, the lift was ridden again
                resumed = against < self.config.TURNING_POINT_PROMINENCE
            start_time = activity_instance.start_time + timedelta(seconds=times[start])
            self._create_lift_rides(lap, rides or [], start_time, resumed=resumed)
            if rides is not None:  # a stop does not end the ride
                previous_rides, previous_last = rides, last
        return True

    def _climbs(self, altitude: List[float], parts: List[Tuple[int, int]]) -> List[List[Tuple[int, int]]]:
        """
        Cut a way where the recording resumes well below the highest point reached: from there a lift was ridden again.

        Each climb is its recorded parts and the gaps between them, in order, as first and last samples.
        """
        prominence = self.config.TURNING_POINT_PROMINENCE
        climbs = [[parts[0]]]
        highest = max(altitude[parts[0][0] : parts[0][1] + 1])
        for (_, stopped), (first, last) in zip(parts, parts[1:]):
            if altitude[first] <= highest - prominence:
                climbs.append([])
                highest = altitude[first]
            else:
                climbs[-1].append((stopped, first))
            climbs[-1].append((first, last))
            highest = max(highest, max(altitude[first : last + 1]))
        return climbs

    def _match_climb(
        self, activity_instance: Activity, activity_streams: Dict[str, Any], stretches: List[Tuple[int, int]]
    ) -> Optional[List[Tuple[int, int, int, Optional[List[Tuple[Aerialway, bool]]]]]]:
        """
        The lifts of one climb from ``_climbs``, as (first sample, last sample, sample the ride starts at, rides).

        The climb as a whole if each recorded part, judged by itself, is near its lifts. Otherwise the parts and gaps by
        themselves, if they are much nearer a part that is not. If only the first or last parts are not, their lifts
        plus the whole. Also the parts if the whole begins or ends away from the climb's ends, as walking between
        stations can be shorter than a lift that was ridden. Rides are as from ``_match_ride_part``.

        With too few samples to tell, the whole if the climb begins and ends at its stations and no recorded part finds
        another lift. Otherwise None: the parts are matched as by ``_match_parts``.
        """
        altitude = activity_streams["altitude"].data
        first, last = stretches[0][0], stretches[-1][1]
        # The ride starts with the first part or gap that climbs: what precedes it is a stop or a walk
        start = next((a for a, b in stretches if self._climbing(altitude, a, b)), first)
        whole = self._match_stretch(activity_instance, activity_streams, first, last)
        as_whole = [(first, last, start, whole)]
        if len(stretches) == 1:
            return as_whole
        if not whole:
            return self._match_pieces(activity_instance, activity_streams, stretches) or as_whole
        if not self._had_time_for(activity_streams, first, last, whole):
            return self._match_pieces(activity_instance, activity_streams, stretches)
        if not self._reaches_ends(activity_streams, first, last, whole):
            by_parts = self._match_parts(activity_instance, activity_streams, stretches)
            if any(rides for _, _, _, rides in by_parts):
                return by_parts

        # The parts that have samples to be judged by, as (first, last, samples), and those far from the whole
        judged = [
            (a, b, samples)
            for a, b in stretches[::2]
            if (samples := self._part_samples(activity_streams, first, last, a, b))
        ]
        distances = [self._mean_distance(samples, whole) for _, _, samples in judged]
        bad = [distance > BAD_FIT_METERS for distance in distances]
        if not any(bad):
            return as_whole
        few = sum(len(samples) for _, _, samples in judged) < FIT_MIN_SAMPLES
        # However well the ends fit, a sample far from the lifts was not taken on them
        near = all(distance <= self.config.DEFAULT_MAX_DISTANCE for distance in distances)
        if few and near and self._at_stations(activity_streams, first, last, whole):
            found = (self._match_stretch(activity_instance, activity_streams, a, b) or [] for a, b in stretches[::2])
            if {lift.pk for rides in found for lift, _ in rides} <= {lift.pk for lift, _ in whole}:
                return as_whole

        pieces = self._match_pieces(activity_instance, activity_streams, stretches)
        lifts = [ride for _, _, _, rides in pieces for ride in rides]
        if pieces and any(
            self._mean_distance(samples, lifts) <= distance - BETTER_FIT_METERS
            for (_, _, samples), distance, is_bad in zip(judged, distances, bad)
            if is_bad
        ):
            good = [index for index, is_bad in enumerate(bad) if not is_bad]
            if not good or good != list(range(good[0], good[-1] + 1)):
                return pieces
            # Only parts before or after the good ones are far off: the whole is right about the rest
            before, after = (
                [
                    (a, b, a, rides)
                    for a, b, _ in ends
                    if (rides := self._match_stretch(activity_instance, activity_streams, a, b))
                ]
                for ends in (judged[: good[0]], judged[good[-1] + 1 :])
            )
            begins = before[-1][1] if before else first
            ends = after[0][0] if after else last
            return before + [(begins, ends, begins if before else start, whole)] + after
        if few:
            return None
        return as_whole

    def _at_stations(
        self, activity_streams: Dict[str, Any], first: int, last: int, rides: List[Tuple[Aerialway, bool]]
    ) -> bool:
        """Whether the climb begins at an end of its first lift and ends at an end of its last."""
        return all(
            any(
                _metres_between(Point(lon, lat, srid=4326), line_end) <= AT_STATION_METERS
                for line_end in (self._line_of(lift)[0], self._line_of(lift)[-1])
            )
            for (lat, lon), (lift, _) in zip(
                (activity_streams["latlng"].data[i] for i in (first, last)), (rides[0], rides[-1])
            )
        )

    def _climbing(self, altitude: List[float], first: int, last: int) -> bool:
        return altitude[last] - min(altitude[first : last + 1]) >= self.config.TURNING_POINT_PROMINENCE

    def _match_pieces(
        self, activity_instance: Activity, activity_streams: Dict[str, Any], stretches: List[Tuple[int, int]]
    ) -> List[Tuple[int, int, int, List[Tuple[Aerialway, bool]]]]:
        """The recorded parts and gaps of a climb that find lifts, each by itself, as from ``_match_climb``."""
        # Recorded parts and the gaps between them take turns
        matches = [
            (self._match_gap if index % 2 else self._match_stretch)(activity_instance, activity_streams, a, b)
            for index, (a, b) in enumerate(stretches)
        ]
        pieces = []
        for index, ((a, b), rides) in enumerate(zip(stretches, matches)):
            # A gap beside a recorded climb: any way through the graph would do, so only one that can have been ridden
            beside_a_climb = index % 2 and (matches[index - 1] is not None or matches[index + 1] is not None)
            if rides and beside_a_climb:
                if not all(uphill for _, uphill in rides) or not self._had_time_for(activity_streams, a, b, rides):
                    continue
            if rides:
                pieces.append((a, b, a, rides))
        return pieces

    def _had_time_for(
        self, activity_streams: Dict[str, Any], first: int, last: int, rides: List[Tuple[Aerialway, bool]]
    ) -> bool:
        """Whether these lifts could be ridden between the samples ``first`` and ``last``. One always could."""
        if len(rides) == 1:
            return True
        lifts = [lift for lift, _ in rides]
        start, end = (
            Point(lon, lat, srid=4326) for lat, lon in (activity_streams["latlng"].data[i] for i in (first, last))
        )
        srid = utm_srid(start)
        lines = [_project(LineString([point.coords for point in self._line_of(lift)]), srid) for lift in lifts]
        # The first lift only has to be ridden from where the gap begins, the last one only to where it ends
        metres = [line.length for line in lines]
        for index, neighbour, point in ((0, 1, start), (-1, -2, end)):
            coords = lines[index].coords
            near = min((Point(coords[i], srid=srid) for i in (0, -1)), key=lines[neighbour].distance)
            metres[index] = min(metres[index], _project(point, srid).distance(near))
        seconds = sum(m / LIFT_SPEEDS.get(lift.aerialway, LIFT_SPEED) for m, lift in zip(metres, lifts))
        times = activity_streams["time"].data
        return seconds <= times[last] - times[first]

    def _part_samples(self, activity_streams: Dict[str, Any], first: int, last: int, a: int, b: int) -> List[Point]:
        """
        The samples that the recorded part ``a`` to ``b`` of the climb ``first`` to ``last`` is judged by.

        A part that climbs counts from its lowest sample on. Of others only the samples away from the climb's ends
        count, as the skier may be walking there.
        """
        altitude = activity_streams["altitude"].data
        climbs = self._climbing(altitude, a, b)
        if climbs:
            a += min(range(b - a + 1), key=lambda i: altitude[a + i])
        samples = [Point(sample, srid=4326) for sample in _span_samples(activity_streams, a, b)]
        if climbs:
            return samples
        ends = [Point(lon, lat, srid=4326) for lat, lon in (activity_streams["latlng"].data[i] for i in (first, last))]
        return [s for s in samples if all(_metres_between(s, end) > FIT_END_METERS for end in ends)]

    def _mean_distance(self, samples: List[Point], rides: List[Tuple[Aerialway, bool]]) -> float:
        """The mean distance in metres of samples to the nearest line of these lifts."""
        srid = utm_srid(samples[0])
        lines = [
            _project(LineString([point.coords for point in self._line_of(lift)]), srid)
            for lift in {lift.pk: lift for lift, _ in rides}.values()
        ]
        samples = _project(MultiPoint(samples), srid)
        return sum(min(line.distance(sample) for line in lines) for sample in samples) / len(samples)

    def _match_stretch(
        self, activity_instance: Activity, activity_streams: Dict[str, Any], first: int, last: int
    ) -> Optional[List[Tuple[Aerialway, bool]]]:
        """``_match_ride_part``, once for each stretch of a way."""
        if (first, last) not in self._cached_parts:
            self._cached_parts[first, last] = self._match_ride_part(activity_instance, activity_streams, first, last)
        return self._cached_parts[first, last]

    def _match_gap(
        self, activity_instance: Activity, activity_streams: Dict[str, Any], first: int, last: int
    ) -> Optional[List[Tuple[Aerialway, bool]]]:
        """
        ``_match_stretch`` for the gap from ``first`` to ``last``, and where that finds nothing and the gap climbs, the
        one lift whose ends are only roughly those of the gap.
        """
        rides = self._match_stretch(activity_instance, activity_streams, first, last)
        if rides or not self._climbing(activity_streams["altitude"].data, first, last):
            return rides
        if (first, last) not in self._cached_gaps:
            lift = self._lift_off_end(activity_streams, first, last)
            self._cached_gaps[first, last] = [(lift, True)] if lift else rides
        return self._cached_gaps[first, last]

    def _lift_off_end(self, activity_streams: Dict[str, Any], first: int, last: int) -> Optional[Aerialway]:
        """
        The only lift that goes up from a station near the sample ``first`` to one near ``last``, or None.

        One of the two stations within the usual distance, the other within ``GAP_END_METERS``. Where the altitudes of
        both are known, the samples have to climb at least half the lift's height and at most that plus the usual
        smallest climb. Of several lifts between the same two stations one is picked, of others none.
        """
        start, end = (
            Point(lon, lat, srid=4326) for lat, lon in (activity_streams["latlng"].data[i] for i in (first, last))
        )
        starts, ends = (self.get_closest_stations(point, max_distance=GAP_END_METERS) for point in (start, end))
        near = self.config.DEFAULT_MAX_DISTANCE
        if not starts or not ends or (starts[0].distance.m > near and ends[0].distance.m > near):
            return None
        altitude = activity_streams["altitude"].data
        climb = altitude[last] - altitude[first]
        lifts = (
            self._ridable_lifts()
            .filter(station_nodes__in=starts)
            .distinct()
            .prefetch_related(Prefetch("station_nodes", Station.objects.select_related("node")))
        )
        candidates = []
        for lift in lifts:
            own = {station.id for station in lift.station_nodes.all()}
            # The lift's own station nearest to each end: the lists are sorted by distance
            bottom = next((station for station in starts if station.id in own), None)
            top = next((station for station in ends if station.id in own), None)
            if bottom is None or top is None or bottom.id == top.id:
                continue
            if min(bottom.distance.m, top.distance.m) > near or not _leg_uphill(bottom, top):
                continue
            if bottom.altitude is not None and top.altitude is not None:
                height = abs(top.altitude - bottom.altitude)
                if not height / 2 <= climb <= height + self.config.TURNING_POINT_PROMINENCE:
                    continue
            candidates.append((lift, bottom, top))
        if len({(bottom.id, top.id) for _, bottom, top in candidates}) != 1:
            return None
        return _pick_lift(candidates, start, end, ride=_span_samples(activity_streams, first, last))[0]

    def _reaches_ends(
        self, activity_streams: Dict[str, Any], first: int, last: int, rides: List[Tuple[Aerialway, bool]]
    ) -> bool:
        """Whether the first lift's line passes near the sample ``first``, and the last one's near ``last``."""
        for index, (lift, _) in ((first, rides[0]), (last, rides[-1])):
            lat, lon = activity_streams["latlng"].data[index]
            end = Point(lon, lat, srid=4326)
            srid = utm_srid(end)
            line = _project(LineString([point.coords for point in self._line_of(lift)]), srid)
            if line.distance(_project(end, srid)) > self.config.DEFAULT_MAX_DISTANCE:
                return False
        return True

    def _match_parts(
        self, activity_instance: Activity, activity_streams: Dict[str, Any], stretches: List[Tuple[int, int]]
    ) -> List[Tuple[int, int, int, Optional[List[Tuple[Aerialway, bool]]]]]:
        """
        The lifts of one climb by its recorded parts, each on its own, as from ``_match_climb``.

        The way across a gap is only matched where neither part beside it is a climb.
        """
        matches = [(a, b, a, self._match_stretch(activity_instance, activity_streams, a, b)) for a, b in stretches[::2]]
        found = matches[:1]
        for before, after in zip(matches, matches[1:]):
            if before[3] is None and after[3] is None:
                a, b = before[1], after[0]
                # Without a lift the gap is like a stop, so it does not end a ride
                found.append((a, b, a, self._match_gap(activity_instance, activity_streams, a, b) or None))
            found.append(after)
        return found

    def _line_of(self, lift: Aerialway) -> List[Point]:
        """The positions along a lift's line, without one those of its stations."""
        if lift.pk not in self._cached_lines:
            way_nodes = WayNode.objects.filter(way_id=lift.way_id).order_by("sequence", "id")
            points = list(way_nodes.values_list("node__geom", flat=True)) if lift.way_id else []
            if len(points) < 2:
                points = [station.node.geom for station in lift.station_nodes.select_related("node").order_by("id")]
            self._cached_lines[lift.pk] = points
        return self._cached_lines[lift.pk]

    def _aerialways_by_track(
        self,
        activity_streams: Dict[str, Any],
        first: int,
        last: int,
        start: Point,
        end: Point,
        **kwargs,
    ) -> List[Tuple[Aerialway, bool]]:
        """
        ``get_aerialways`` for the samples ``first`` to ``last``, where the track may tell another way between the ends.

        If the lifts found are far from a recorded part, the one farthest from the track is left out and the search
        repeated. The way that fits best wins, if it is much better, rides no lift down that the first one doesn't, and
        could be ridden in the time.
        """
        kwargs["contradicted"] = lambda lift: self._track_contradicts(activity_streams, first, last, lift)
        found = self.get_aerialways(start, end, **kwargs)
        parts = [
            samples
            for a, b in _recorded_parts(activity_streams, first, last, self.config.RECORDING_GAP_SECONDS)
            if (samples := self._part_samples(activity_streams, first, last, a, b))
            # A stop says nothing about the way taken: a part counts if it climbs or gets somewhere
            and (
                self._climbing(activity_streams["altitude"].data, a, b)
                or any(_metres_between(samples[0], sample) > TRACK_FIT_METERS for sample in samples)
            )
        ]
        if not found or sum(map(len, parts)) < FIT_MIN_SAMPLES:
            return found

        def fit(rides: List[Tuple[Aerialway, bool]]) -> float:
            return max(self._mean_distance(samples, rides) for samples in parts)

        first_fit = fit(found)
        if first_fit <= TRACK_FIT_METERS:
            return found
        ridden_down = not all(uphill for _, uphill in found)
        best, best_fit = found, None
        left_out, current = set(), found
        for _ in range(OTHER_WAYS):
            left_out.add(self._farthest_lift(parts, current).id)
            current = self.get_aerialways(start, end, without=frozenset(left_out), **kwargs)
            if not current:
                break
            current_fit = fit(current)
            if (
                current_fit <= first_fit - BETTER_FIT_METERS
                and (best_fit is None or current_fit < best_fit)
                and (ridden_down or all(uphill for _, uphill in current))
                and self._had_time_for(activity_streams, first, last, current)
            ):
                best, best_fit = current, current_fit
        return best

    def _farthest_lift(self, parts: List[List[Point]], rides: List[Tuple[Aerialway, bool]]) -> Aerialway:
        """The one of these lifts whose line, at five places along it, is farthest from the recorded parts."""
        srid = utm_srid(parts[0][0])
        tracks = [_project(LineString(samples) if len(samples) > 1 else MultiPoint(samples), srid) for samples in parts]

        def away(lift: Aerialway) -> float:
            line = _project(LineString([point.coords for point in self._line_of(lift)]), srid)
            places = [line.interpolate(line.length * share) for share in (0.2, 0.35, 0.5, 0.65, 0.8)]
            return sum(min(track.distance(place) for track in tracks) for place in places) / len(places)

        return max((lift for lift, _ in rides), key=away)

    def _track_contradicts(self, activity_streams: Dict[str, Any], first: int, last: int, lift: Aerialway) -> bool:
        """
        Whether the samples ``first`` to ``last`` were recorded away from a lift.

        Judged at five places along its line. A recording gap counts as a straight line between its two samples, and a
        place nearer to one than to a recorded part says nothing.
        """
        latlng = activity_streams["latlng"].data
        srid = utm_srid(Point(latlng[first][1], latlng[first][0]))

        def track(indices):
            points = [Point(latlng[i][1], latlng[i][0]) for i in indices]
            return _project(LineString(points) if len(points) > 1 else points[0], srid)

        parts = _recorded_parts(activity_streams, first, last, self.config.RECORDING_GAP_SECONDS)
        recorded = [track(range(a, b + 1)) for a, b in parts]
        gaps = [track((stopped, resumed)) for (_, stopped), (resumed, _) in zip(parts, parts[1:])]
        line = _project(LineString([point.coords for point in self._line_of(lift)]), srid)
        distances = []
        for share in (0.2, 0.35, 0.5, 0.65, 0.8):
            place = line.interpolate(line.length * share)
            distance = min(part.distance(place) for part in recorded)
            if all(distance <= gap.distance(place) for gap in gaps):
                distances.append(distance)
        return bool(distances) and sum(distances) / len(distances) > TRACK_FIT_METERS

    def _match_ride_part(
        self, activity_instance: Activity, activity_streams: Dict[str, Any], first: int, last: int
    ) -> Optional[List[Tuple[Aerialway, bool]]]:
        """The lifts ridden from sample ``first`` to ``last``, or None if this part can't be a lift ride."""
        if last == first:
            return None
        altitude = activity_streams["altitude"].data[first : last + 1]
        if altitude[-1] - min(altitude) < self.config.TURNING_POINT_PROMINENCE:
            return None
        start, end = (
            Point(lon, lat, srid=4326) for lat, lon in (activity_streams["latlng"].data[i] for i in (first, last))
        )
        if start.distance(end) * self.config.DEGREE_TO_METERS_APPROX < self.config.MIN_LIFT_DISTANCE_METERS:
            return None
        return self._aerialways_by_track(
            activity_streams,
            first,
            last,
            start,
            end,
            start_activity=activity_instance.start_position,
            ride=_span_samples(activity_streams, first, last),
        )

    def _create_lift_rides(
        self, lap: Lap, lift_rides: List[Tuple[Aerialway, bool]], lift_start_time: datetime, resumed: bool = False
    ) -> None:
        """
        Create the rides on these lifts, one after the other from ``lift_start_time``.

        With ``resumed`` the first one continues a ride that exists already, and is not created again.
        """
        for index, (lift_ride, uphill) in enumerate(lift_rides):
            logger.debug(f"Found lift ride: {lift_ride.name if lift_ride else 'unnamed'}")
            logger.debug(f"Uphill: {uphill}")

            # Apply any lift exceptions/corrections
            lift_ride = self.apply_exceptions(lift_ride)

            # Create the lift ride
            if index > 0 or not resumed:
                LiftRide.objects.update_or_create(
                    lap=lap, aerialway=lift_ride, uphill=uphill, timestamp=lift_start_time
                )
                logger.info(
                    f"Created LiftRide for Lap: {lap.lap_index} with lift {lift_ride.name if lift_ride else 'unnamed'}"
                )

            # Advance timestamp for next potential lift ride
            lift_start_time = lift_start_time + timedelta(minutes=lift_ride.aerialway_duration or 1)

    def _calculate_piste_coverage(self, piste: Piste, buffered_lap_geom, note: Optional[dict] = None) -> float:
        """
        Calculate what percentage of a piste is covered by the lap track.
        Handles both line-based and area-based pistes differently.

        Args:
            piste: The piste to check coverage for
            buffered_lap_geom: Buffered lap geometry in a metric projection, in which coverage is measured
            note: Gets the ``covered`` geometry in that projection, and whether the way is ``closed``

        Returns:
            Coverage percentage (0-100)
        """
        if not piste.geom or piste.geom.empty:
            return 0.0

        try:
            piste_geom = piste.geom.transform(buffered_lap_geom.srid, clone=True)

            # Get intersection of piste with buffered lap track
            intersection = piste_geom.intersection(buffered_lap_geom)

            if not intersection or intersection.empty:
                return 0.0

            # Determine if piste is area or line based on way nodes
            is_area = piste.is_area()
            if note is not None:
                note.update(covered=intersection, closed=is_area)

            if is_area:
                # For area pistes (closed ways), use area coverage
                # The buffered track intersection with the piste area
                covered_area = intersection.area if hasattr(intersection, "area") else 0
                total_area = piste_geom.area

                if total_area <= 0:
                    return 0.0

                coverage_pct = (covered_area / total_area) * 100
                logger.debug(
                    f"Piste {piste.id} is area-based (closed way): covered={covered_area:.0f} m², total={total_area:.0f} m²"
                )

            else:
                # For line pistes (open ways), use length coverage
                covered_length = intersection.length if hasattr(intersection, "length") else 0
                total_length = piste_geom.length

                if total_length <= 0:
                    return 0.0

                coverage_pct = (covered_length / total_length) * 100
                logger.debug(
                    f"Piste {piste.id} is line-based (open way): covered={covered_length:.0f} m, total={total_length:.0f} m"
                )

            return min(coverage_pct, 100.0)  # Cap at 100%

        except SoftTimeLimitExceeded:
            raise
        except Exception as e:
            logger.warning(f"Error calculating coverage for piste {piste.id}: {e}")
            return 0.0

    def _span_along(self, piste: Piste, lap_points: np.ndarray, srid: int) -> float:
        """
        How much of a piste a run goes along: little if it only goes across.

        Args:
            piste: The piste to check
            lap_points: The lap's points from ``_dense_points``, in the projection ``srid``
            srid: A metric projection

        Returns:
            The share of the piste's length that the points within PISTE_BUFFER_METERS of it, projected onto it, span
        """
        try:
            line = shapely.LineString(piste.geom.transform(srid, clone=True).coords)
            shapely.prepare(line)
            near = lap_points[shapely.dwithin(lap_points, line, self.config.PISTE_BUFFER_METERS)]
            if not near.size:
                return 0.0
            return float(np.ptp(shapely.line_locate_point(line, near, normalized=True)))
        except SoftTimeLimitExceeded:
            raise
        except Exception as e:
            logger.warning(f"Error checking whether piste {piste.id} was followed: {e}")
            return 0.0

    def _process_piste_rides(self, activity_instance: Activity, activity_streams=None) -> None:
        """
        Process and create piste ride instances based on their coverage.

        A piste is considered "ridden" if PISTE_RIDDEN_PERCENT or more of its length lies within
        PISTE_BUFFER_METERS of a downhill lap's GPS track and the lap also follows it
        (see _span_along): crossing a short piste covers it, but is no ride. Processing is
        done lap by lap to avoid counting pistes during lift rides (gaps between laps).

        Args:
            activity_instance: The activity to process
            activity_streams: Activity stream data. With it a ride is timed by the lap's first
                sample near the piste; without it rides count up from the lap's start.
        """
        self.profiler.start_operation("process_piste_rides")

        # Delete existing PisteRides for reprocessing
        lap_ids = activity_instance.laps.values_list("id", flat=True)
        PisteRide.objects.filter(lap_id__in=lap_ids).delete()

        piste_rides_to_create = []

        # Process each lap separately
        laps = list(activity_instance.laps.all().order_by("lap_index"))
        logger.info(f"Processing {len(laps)} laps for activity {activity_instance.id}")

        for lap in laps:
            logger.debug(f"Processing lap {lap.lap_index} for activity {activity_instance.id}")

            if not _is_downhill(lap):
                continue

            if not lap.geom:
                logger.info(f"Lap {lap.lap_index} has no geometry, skipping piste ride processing")
                continue

            ridden, kept = self._pistes_of_run(lap, lap.geom, _follow_line(lap, activity_streams))
            # Create PisteRides for this lap, in the order they were ridden. Timed first: without streams a ride's
            # time depends on its place among all of them
            rides = self._timed_piste_rides(lap, ridden, activity_streams)
            piste_rides_to_create += [ride for ride in rides if ride.piste in kept]

        # Bulk create all piste rides
        if piste_rides_to_create:
            PisteRide.objects.bulk_create(piste_rides_to_create)
            logger.info(
                f"Created {len(piste_rides_to_create)} PisteRides across {len(laps)} laps for activity {activity_instance.id}"
            )
        else:
            logger.info(f"No pistes met the {PISTE_RIDDEN_PERCENT}% threshold for activity {activity_instance.id}")

        self.profiler.end_operation("process_piste_rides")

    def _rideable_pistes(self, pistes: QuerySet) -> QuerySet:
        """Those of a type, grade and grooming that can be ridden."""
        return (
            pistes.filter(
                Q(piste_type__isnull=True) | Q(piste_type="") | Q(piste_type__iregex=_RIDEABLE_PISTE_TYPE_REGEX)
            )
            .exclude(piste_difficulty="freeride")
            .exclude(piste_grooming="backcountry")
        )

    def _pistes_of_day(self, pistes: QuerySet) -> QuerySet:
        """Those that existed on the day of ``_set_history``."""
        if not self._gone_pistes_expired_before:
            return pistes
        return pistes.exclude(verified_on__lt=self._gone_pistes_expired_before)

    def _pistes_of_run(
        self, lap: Lap, covered: LineString, followed: LineString, trace: Optional[dict] = None
    ) -> Tuple[List[Piste], List[Piste]]:
        """
        The pistes of one run by the rules of _process_piste_rides.

        Args:
            lap: The run, for the log
            covered: The line that a piste's length has to be near to
            followed: The line that the run has to follow a piste with
            trace: Gets what the rules went by: ``near``, the projected area in which a piste is covered, and ``ways``,
                {piste id: note} of the pistes there. A note has the ``share`` and ``covered`` part of its length,
                whether it is ``closed``, the share it was followed ``along`` once enough was covered, and, if a rule
                dropped it, the ``reason``: "area", "share", "crossed", "redrawn" or "beside", for the last two with
                the piste ``instead`` and the figures of the comparison. The log then has no names

        Returns:
            The pistes ridden, and those of them that stay when the ones only beside the run are left out
        """
        # Buffer the lap geometry, and project it to measure coverage in metres
        buffered_lap_geom = metric_buffer(covered, self.config.PISTE_BUFFER_METERS)
        srid = utm_srid(covered.centroid)
        projected_lap_geom = buffered_lap_geom.transform(srid, clone=True)
        run_line = followed.transform(srid, clone=True)
        lap_points = _dense_points(run_line, PISTE_FOLLOW_STEP_METERS)

        # Find intersecting pistes for this lap
        intersecting_pistes = Piste.objects.filter(geom__intersects=buffered_lap_geom, geom__isnull=False)
        intersecting_pistes = self._pistes_of_day(self._rideable_pistes(intersecting_pistes)).select_related("way")

        logger.debug(f"Lap {lap.lap_index}: Found {intersecting_pistes.count()} intersecting pistes")

        notes = None
        if trace is not None:
            notes = {}
            trace.update(near=projected_lap_geom, ways=notes)

        # Calculate coverage for each piste
        lap_ridden_pistes = []
        for piste in intersecting_pistes:
            note = None if notes is None else notes.setdefault(piste.pk, {})
            coverage_pct = self._calculate_piste_coverage(piste, projected_lap_geom, note)
            if note is not None:
                note["share"] = coverage_pct / 100

            named = piste.name or piste.ref if trace is None else None
            piste_name = named or f"unnamed_{piste.id}"
            logger.debug(f"Lap {lap.lap_index} - Piste {piste.id} '{piste_name}': {coverage_pct:.1f}% coverage")

            if coverage_pct >= PISTE_RIDDEN_PERCENT:
                along = self._span_along(piste, lap_points, srid)
                if note is not None:
                    note["along"] = along
                if not along > PISTE_FOLLOW_MIN_SPAN:
                    if note is not None:
                        note["reason"] = "crossed"
                    logger.debug(f"Lap {lap.lap_index} - Piste '{piste_name}' was only crossed")
                    continue
                lap_ridden_pistes.append(piste)
                logger.info(f"Lap {lap.lap_index} - Piste '{piste_name}' qualified with {coverage_pct:.1f}% coverage")
            elif note is not None:
                note["reason"] = "area" if note.get("closed") else "share"

        lap_ridden_pistes = self._without_redrawn_pistes(lap_ridden_pistes, srid, notes)

        kept = self._without_pistes_beside(lap_ridden_pistes, run_line, srid, notes)
        logger.debug(f"Lap {lap.lap_index}: {len(kept)} unique pistes qualified")
        return lap_ridden_pistes, kept

    def _without_redrawn_pistes(self, pistes: List[Piste], srid: int, notes: Optional[dict] = None) -> List[Piste]:
        """
        The pistes of one lap without the gone ones that the living ones among them have taken the place of.

        Args:
            pistes: The pistes ridden on the lap
            srid: A metric projection
            notes: As the ``ways`` of ``_pistes_of_run``
        """
        limit = self._gone_limit
        if limit is None:
            return pistes
        gone = {piste.pk for piste in pistes if piste.verified_on and piste.verified_on < limit}
        if not gone:
            return pistes

        def line(piste):
            return shapely.LineString(piste.geom.transform(srid, clone=True).coords)

        def redrawn(piste):
            living = [p for p in pistes if p.pk not in gone and p.piste_type == piste.piste_type]
            if piste.pk not in gone or not living:
                return False
            old = line(piste)
            long = old.length > NEWER_PISTE_MIN_LENGTH
            widths = [
                NEWER_PISTE_METERS if long and history.is_newer(p, piste) else REDRAWN_PISTE_METERS for p in living
            ]
            near = shapely.buffer([line(p) for p in living], widths)
            overlap = old.intersection(shapely.union_all(near)).length / old.length
            if overlap < REDRAWN_PISTE_SHARE:
                return False
            if notes is not None:
                nearest = living[int(np.argmax(shapely.length(shapely.intersection(old, near))))]
                notes[piste.pk].update(reason="redrawn", instead=nearest.pk, overlap=overlap)
            return True

        return [piste for piste in pistes if not redrawn(piste)]

    def _without_pistes_beside(
        self, pistes: List[Piste], run_line: LineString, srid: int, notes: Optional[dict] = None
    ) -> List[Piste]:
        """
        The pistes of one lap without those that only lie beside the one the run was on.

        A piste goes if its share is under half and another one fits: that one's share is at least half, it runs
        beside the piste, is not much shorter and is clearly nearer to the run where the two are side by side. Areas
        are left alone. A piste that takes another's place never goes itself, so a lap keeps at least one.

        Args:
            pistes: The pistes ridden on the lap
            run_line: The run's track in the projection ``srid``
            srid: A metric projection
            notes: As the ``ways`` of ``_pistes_of_run``
        """
        if len(pistes) < 2:
            return pistes
        lines = {p.pk: shapely.LineString(p.geom.transform(srid, clone=True).coords) for p in pistes}
        lines = {pk: line for pk, line in lines.items() if line.length > 0 and not line.is_closed}
        run = shapely.LineString(run_line.coords)
        shapely.prepare(run)
        on_piste = {pk: _even_points(line, PISTE_COMPARE_STEP_METERS) for pk, line in lines.items()}
        shares = {pk: shapely.dwithin(points, run, PISTE_SHARE_METERS).mean() for pk, points in on_piste.items()}
        doubtful = [pk for pk, share in shares.items() if share < FITTING_PISTE_SHARE]
        if not doubtful:
            return pistes
        run_points = _even_points(run, PISTE_COMPARE_STEP_METERS)

        def takes_the_place_of(other, pk):
            piste, beside = lines[pk], lines[other]
            if shares[other] < FITTING_PISTE_SHARE:
                return False
            overlap = shapely.dwithin(on_piste[pk], beside, BESIDE_PISTE_METERS).mean()
            if overlap < BESIDE_PISTE_SHARE:
                return False
            if beside.length < BESIDE_PISTE_LENGTH_SHARE * piste.length:
                return False
            points = run_points[shapely.dwithin(run_points, piste, COMPARED_PISTE_METERS)]
            # Side by side: beyond neither end of the piste, and the other near to that part of it
            positions = shapely.line_locate_point(piste, points)
            inside = (positions > 0) & (positions < piste.length)
            points, positions = points[inside], positions[inside]
            points = points[
                shapely.dwithin(shapely.line_interpolate_point(piste, positions), beside, BESIDE_PISTE_METERS)
            ]
            if len(points) < MIN_COMPARED_POINTS:
                return False
            to_piste, to_other = shapely.distance(points, piste), shapely.distance(points, beside)
            metres, its_metres = np.median(to_piste), np.median(to_other)
            if metres - its_metres < NEARER_PISTE_METERS or (to_piste < to_other).mean() >= NEARER_PISTE_MAX_SHARE:
                return False
            if notes is not None:
                notes[pk].update(reason="beside", instead=other, overlap=float(overlap))
                notes[pk].update(fitting=float(shares[pk]), its_fitting=float(shares[other]))
                notes[pk].update(metres=float(metres), its_metres=float(its_metres))
            return True

        dropped = {pk for pk in doubtful if any(takes_the_place_of(other, pk) for other in lines if other != pk)}
        return [piste for piste in pistes if piste.pk not in dropped]

    def _timed_piste_rides(self, lap: Lap, pistes: List[Piste], activity_streams=None) -> List[PisteRide]:
        """Unsaved PisteRides for a lap, sorted by timestamp. See _process_piste_rides for the timestamps."""
        start, end = lap.start_index_stream, lap.end_index_stream
        if not pistes or not activity_streams or start is None or end is None:
            return [
                PisteRide(lap=lap, piste=piste, timestamp=lap.start_time + timedelta(seconds=index))
                for index, piste in enumerate(pistes)
            ]

        times = activity_streams["time"].data
        points = [Point(lon, lat, srid=4326) for lat, lon in activity_streams["latlng"].data[start : end + 1]]
        rides = []
        for piste in pistes:
            near_piste = metric_buffer(piste.geom, self.config.PISTE_BUFFER_METERS).prepared
            first = next((index for index, point in enumerate(points) if near_piste.intersects(point)), 0)
            timestamp = lap.start_time + timedelta(seconds=times[start + first] - times[start])
            rides.append(PisteRide(lap=lap, piste=piste, timestamp=timestamp))
        return sorted(rides, key=lambda ride: (ride.timestamp, ride.piste_id))

    def _calculate_completeness(self, activity_instance: Activity) -> None:
        """Calculate and update completeness scores for activity, ski area, and pistes."""

        self.profiler.start_operation("calculate_completeness")

        self.profiler.start_operation("calculate_activity_completeness")
        completeness.calculate_activity_completeness(activity_instance)
        self.profiler.end_operation("calculate_activity_completeness")

        self.profiler.start_operation("calculate_activity_piste_completeness")
        completeness.calculate_activity_piste_completeness(activity_instance)
        self.profiler.end_operation("calculate_activity_piste_completeness")

        if activity_instance.ski_area:
            self.profiler.start_operation("calculate_ski_area_completeness")
            completeness.calculate_ski_area_completeness(
                user=activity_instance.user, ski_area=activity_instance.ski_area, force_calc=True
            )
            self.profiler.end_operation("calculate_ski_area_completeness")

            self.profiler.start_operation("calculate_ski_area_piste_completeness")
            completeness.calculate_ski_area_piste_completeness(
                user=activity_instance.user, ski_area=activity_instance.ski_area, force_calc=True
            )
            self.profiler.end_operation("calculate_ski_area_piste_completeness")

            from .utils.seasons import get_season_for_activity

            self.profiler.start_operation("calculate_ski_area_completeness")
            season_tuple = get_season_for_activity(activity_instance)
            season = f"{season_tuple[0]}-{season_tuple[1]}"
            completeness.calculate_ski_area_completeness(
                user=activity_instance.user, ski_area=activity_instance.ski_area, season=season, force_calc=True
            )
            self.profiler.end_operation("calculate_ski_area_completeness")

        self.profiler.end_operation("calculate_completeness")

    def generate_strava_description(self, activity_instance: Activity, existing_description: str = "") -> str:
        """
        Generate a description for the Strava activity with lift ride information.
        Uses a regex-matchable pattern to identify and replace our generated content while preserving user content.

        Pattern: 🎿 3x Tiefenbachbahn, 2x Schwarze Schneid, 1x Mutkogl - tracked by Slopelog.com 🎿
        """
        self.profiler.start_operation("generate_strava_description")

        # Get all lift rides for this activity, grouped by aerialway
        lift_rides = (
            LiftRide.objects.filter(lap__activity=activity_instance, uphill=True)
            .select_related("aerialway")
            .order_by("timestamp")
        )

        if not lift_rides.exists():
            self.profiler.end_operation("generate_strava_description")
            return existing_description

        # Count rides per lift
        from collections import Counter

        lift_counts = Counter()
        for ride in lift_rides:
            lift_counts[ride.aerialway] += 1

        # Build the lift list in the format "3x Tiefenbachbahn, 2x Schwarze Schneid, 1x Mutkogl"
        lift_parts = []
        for aerialway, count in lift_counts.most_common():
            lift_parts.append(f"{count}x {aerialway.name}")

        lifts_string = ", ".join(lift_parts)

        # Create the marked content
        marked_content = f"🎿 {lifts_string} {BLOCK_END}"

        # Remove any existing Slopelog content from the description using regex
        import re

        # No other ski emoji inside the block, so that a user's own line above it is not taken for its start
        pattern = rf"🎿[^🎿]*(?:{re.escape(BLOCK_END)}|{re.escape(OLD_BLOCK_END)})"
        cleaned_description = re.sub(pattern, "", existing_description).strip()

        # Combine: user content + our content
        if cleaned_description:
            final_description = f"{marked_content}\n\n{cleaned_description}"
        else:
            final_description = marked_content

        self.profiler.end_operation("generate_strava_description")
        logger.info(f"Generated Strava description for activity {activity_instance.id}")
        return final_description

    def update_strava_description(
        self, activity_instance: Activity, timeout: Tuple[int, int] = DESCRIPTION_TASK_TIMEOUT
    ) -> bool:
        """
        Update the Strava activity description with lift ride information.
        Only updates if user has opted in for Strava write access.

        Returns False without opt-in or profile, and True once Strava holds the text, also if it already did.
        Errors of Strava are let through: the caller decides whether to try again.
        """
        self.profiler.start_operation("update_strava_description")

        try:
            # Check if user has opted in for Strava write access
            profile = UserProfile.objects.get(user=activity_instance.user)
            if not profile.opt_in_strava_write:
                logger.debug(f"User {activity_instance.user_id} has not opted in for Strava write access")
                return False

            # Load the current activity from Strava to get existing description
            strava_activity = load_activity(activity_instance.user, activity_instance.strava_id, timeout=timeout)
            existing_description = strava_activity.description or ""

            # Generate new description
            new_description = self.generate_strava_description(activity_instance, existing_description)

            # An earlier try may have saved it although its answer got lost
            if new_description == existing_description:
                return True

            # An old spelling alone is not worth a write: it goes when the rides change. Both sides, as the user's
            # own text may hold it too
            if existing_description.replace(OLD_BLOCK_END, BLOCK_END) == new_description.replace(
                OLD_BLOCK_END, BLOCK_END
            ):
                return True

            return update_activity_description(
                activity_instance.user, activity_instance.strava_id, new_description, timeout=timeout
            )

        except StravaWritePermissionError:
            # Token lacks activity:write — reset user to read-only and propagate
            # Not if it was switched off while the write was in flight: then nothing was lost
            writing = UserProfile.objects.filter(pk=profile.pk, opt_in_strava_write=True)
            if writing.update(opt_in_strava_write=False):
                write_access.lost(activity_instance.user_id)
            logger.warning(
                f"Reset opt_in_strava_write=False for user {activity_instance.user_id}: "
                "Strava token is missing activity:write_permission"
            )
            raise
        except UserProfile.DoesNotExist:
            logger.warning(f"No profile found for user {activity_instance.user_id}")
            return False
        finally:
            self.profiler.end_operation("update_strava_description")

    def send_activity_summary_email(self, activity_instance: Activity) -> bool:
        """
        Send activity summary email to user if they have opted in.
        Only sends if user has opt_in_summary_email = True in their profile.

        Returns:
            bool: True if email was sent successfully, False otherwise
        """
        self.profiler.start_operation("send_activity_summary_email")

        try:
            # Check if user has opted in for summary emails
            profile = UserProfile.objects.get(user=activity_instance.user)
            if not profile.opt_in_summary_email:
                logger.debug(f"User {activity_instance.user_id} has not opted in for summary emails")
                self.profiler.end_operation("send_activity_summary_email")
                return False

            # Check if user has an email address
            if not activity_instance.user.email:
                logger.warning(f"User {activity_instance.user_id} has no email address")
                self.profiler.end_operation("send_activity_summary_email")
                return False

            # Send email
            from django.conf import settings

            from_email = getattr(settings, "DEFAULT_FROM_EMAIL", None)
            if not from_email:
                logger.error("DEFAULT_FROM_EMAIL is not set in settings. Cannot send activity summary.")
                self.profiler.end_operation("send_activity_summary_email")
                return False

            email = summary_mail.build(activity_instance, from_email)
            email.send(fail_silently=False)

            logger.info(
                f"Activity summary email sent to user {activity_instance.user_id} for activity {activity_instance.id}"
            )
            self.profiler.end_operation("send_activity_summary_email")
            return True

        except UserProfile.DoesNotExist:
            logger.warning(f"No profile found for user {activity_instance.user_id}")
            self.profiler.end_operation("send_activity_summary_email")
            return False
        except SoftTimeLimitExceeded:
            raise
        except Exception as e:
            # Type and frames only: a mail error's text can quote the address or the unsubscribe link
            logger.error(
                f"Error sending activity summary email for activity {activity_instance.id}: {type(e).__name__}\n"
                + "".join(traceback.format_tb(e.__traceback__))
            )
            self.profiler.end_operation("send_activity_summary_email")
            return False

    def _finalize_activity_processing(
        self,
        activity_instance: Activity,
        activity_streams: Dict,
        was_created: bool = False,
        *,
        final: bool = True,
        write_back: bool = True,
    ) -> None:
        """Finalize activity processing with calculations and badges.

        Args:
            activity_instance: The activity to finalize
            activity_streams: Activity stream data
            was_created: True if this is a newly created activity (not a reprocessing)
            final: False while the track is still incomplete; skips badges, write-back and email
            write_back: Whether to update the Strava description
        """
        self.profiler.start_operation("finalize_activity_processing")

        # Calculate vertical metrics
        self.calc_vertical_activity(activity_instance, altitude_data(activity_streams), update=True)

        # Calculate geometry
        self.calc_line_geom(activity_instance, activity_streams["latlng"].data)

        # Calculate ridden segments
        self.calc_ridden_segments(activity_instance)

        # Process piste rides
        self._process_piste_rides(activity_instance, activity_streams)

        # Assign cost
        self.assign_cost(activity_instance)

        # Update activity statistics
        activity_instance.num_laps = activity_instance.laps.count()
        activity_instance.num_lift_rides = activity_instance.laps.aggregate(total_lift_rides=Count("lift_rides"))[
            "total_lift_rides"
        ]
        activity_instance.processed_on = timezone.now()
        activity_instance.save()

        # After this day's figures are stored, which badges of the others compare with
        self._finish_changed_days(activity_instance)

        self._calculate_completeness(activity_instance)

        if final:
            # Assign badges
            assign_badges(activity_instance)
            area_ids = {activity_instance.ski_area_id, getattr(activity_instance, "_loaded_ski_area_id", None)}
            current = (activity_instance.start_time, activity_instance.timezone)
            loaded = (
                getattr(activity_instance, "_loaded_start_time", current[0]),
                getattr(activity_instance, "_loaded_timezone", current[1]),
            )
            # A reprocessing can move the activity to another local day, which changes both
            for start_time, timezone_name in {current, loaded}:
                line = activity_instance.geom
                ridden = getattr(activity_instance, "_ridden_before", None)
                schedule_badge_refresh(
                    activity_instance.user_id, start_time, timezone_name, area_ids, line, not was_created, ridden
                )
            logger.info(f"Assigned badges to activity {activity_instance.id}")

        # Both run after the commit: they see the stored activity, don't hold the import lock, and a rolled back
        # import sends nothing. robust: a failing broker must not turn a committed import into an error.
        if final and write_back:
            self._queue_after_commit("update_strava_description_task", activity_instance.id)

        # Activity summary email, if the user has opted in (only on initial creation)
        if final and was_created:
            self._queue_after_commit("send_activity_summary_email_task", activity_instance.id)
        else:
            logger.debug(f"Skipping activity summary email for activity {activity_instance.id}")

        self.profiler.end_operation("finalize_activity_processing")

    @staticmethod
    def _queue_after_commit(task_name: str, activity_id: int) -> None:
        """Queue the task of that name in ``activities.tasks`` for the activity, once the transaction commits."""

        def queue():
            from activities import tasks  # imports this module

            getattr(tasks, task_name).delay(activity_id)

        transaction.on_commit(queue, robust=True)

    def get_performance_summary(self) -> Dict[str, Any]:
        """Get a summary of all profiling data."""
        return self.profiler.get_summary()

    def log_performance_summary(self, notify_admin: bool = True) -> None:
        """Log a summary of all profiling data; ``notify_admin=False`` skips the admin email."""
        self.profiler.log_summary()
        if self.activity is None:
            # Nothing was imported (e.g. not a ski or snowboard activity): no profile to store or report
            return
        self.profiler.persist_stats()
        if notify_admin and self.config.NOTIFY_ADMIN:
            transaction.on_commit(self.profiler.notify_admin, robust=True)


# Minimal compatibility functions for existing application code
@transaction.atomic
def sync_strava_activity(
    user: User,
    activity_id: str,
    update: bool = False,
    force: bool = False,
    prefetched: Optional[tuple] = None,
    *,
    write_back: bool = True,
    notify: Optional[bool] = None,
) -> Optional[Activity]:
    """Sync a single Strava activity - compatibility function for existing application code."""
    own = Activity.objects.filter(strava_id=activity_id, user=user)
    if own.exists() and not update:
        logger.info(f"Strava activity {activity_id} already exists in the database.")
        return own.get()
    parser = ActivityParser()
    result = parser.sync_strava_activity(
        user, activity_id, update, force=force, write_back=write_back, prefetched=prefetched, notify=notify
    )
    # Log performance summary for the main operation
    parser.log_performance_summary()
    return result


@transaction.atomic
def process_track(
    user: User,
    track: Track,
    activity: Optional[Activity] = None,
    final: bool = True,
    force: bool = False,
    notify: Optional[bool] = None,
    *,
    notify_admin: bool = True,
) -> Activity:
    """Build or reprocess an activity from a Track; see ``ActivityParser.process_track``.

    ``notify_admin=False`` skips the admin's performance email, which a run that is not ``final`` never sends.
    """
    parser = ActivityParser()
    result = parser.process_track(user, track, activity=activity, final=final, force=force, notify=notify)
    parser.log_performance_summary(notify_admin=final and notify_admin)
    return result


@transaction.atomic
def calc_ridden_segments(activity: Activity) -> None:
    """Calculate ridden segments - compatibility function for existing application code."""
    parser = ActivityParser()
    parser.calc_ridden_segments(activity)
