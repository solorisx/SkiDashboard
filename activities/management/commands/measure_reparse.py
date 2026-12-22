"""Measure what one full re-parse of a ski day costs. Nothing is saved: the whole run is rolled back."""

import gc
import math
import random
import resource
import statistics
import sys
import time
import uuid
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.test import override_settings

from activities.activity_parser import ActivityParserConfig, process_track
from activities.ingest.track import Track, TrackPoint
from activities.models import Activity
from activities.reprocess import load_stored_track
from activities.strava_cache import cache_path, load_payload
from core.management.commands.compare_parse import _isolated
from osm.models import Aerialway, Node, Station, Way, WayNode

CUT_HOURS = (2, 4, 6, 8)
DAY_HOURS = 8  # length of the synthetic day
WARM_RUNS = 3
# Assumptions about the size of the real database, not measurements
DEFAULT_FAR_LIFTS = 20_000
DEFAULT_NEAR_LIFTS = 150
NEAR_RING_M = (8_000, 19_000)  # around the resort: inside the parser's 20 km graph area, clear of its pistes
FAR_EAST_M = (100_000, 600_000)
FILLER_LENGTH_M = 800
BATCH = 2_000
COLUMNS = (
    "hours",
    "points",
    "laps",
    "wall s cold",
    "wall s warm",
    "CPU s cold",
    "CPU s warm",
    "DB s cold",
    "DB s warm",
    "queries cold",
    "queries warm",
    "RSS MB before",
    "peak RSS MB",
)


def memory_mb(field):
    """``VmRSS`` (now) or ``VmHWM`` (peak since the last reset) of this process; its lifetime peak without /proc."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith(f"{field}:"):
                return int(line.split()[1]) / 1024
    except OSError:
        pass
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024 * 1024 if sys.platform == "darwin" else 1024)


def reset_peak_rss():
    """Start the peak again from the current memory, so that it leaves out building the data. Linux only."""
    gc.collect()
    try:
        Path("/proc/self/clear_refs").write_text("5")
    except OSError:
        return False
    return True


def synthetic_day():
    """``DAY_HOURS`` at one sample per second: the regression days' legs, repeated and joined by recording gaps."""
    from activities.tests.regression import resort, tracks

    join = tracks.gap(ActivityParserConfig.RECORDING_GAP_SECONDS + 1)
    cycle = [leg for legs in tracks.DAYS.values() for leg in [*legs, join]]
    end = DAY_HOURS * 3600
    rng = random.Random(1)
    points = []
    with patch.object(tracks, "SAMPLE_SECONDS", 1):
        cycle_seconds = max(sample[0] for sample in tracks._samples(cycle)) + join[1]
        for seconds, x, y, altitude in tracks._samples(cycle * (int(end // cycle_seconds) + 1)):
            if seconds >= end:
                break
            lon, lat = resort.lonlat(
                x + rng.gauss(0, tracks.HORIZONTAL_SIGMA), y + rng.gauss(0, tracks.HORIZONTAL_SIGMA)
            )
            points.append(
                TrackPoint(
                    time=tracks.START + timedelta(seconds=seconds),
                    lat=lat,
                    lon=lon,
                    altitude=round(altitude + rng.gauss(0, tracks.ALTITUDE_SIGMA), 1),
                )
            )
    return Track(provider="file", external_id="measure", points=points, timezone="Europe/Zurich")


def add_filler_lifts(far, near):
    """Lifts nobody rides, each with a way of two nodes and two stations, to give the database a realistic size."""
    from activities.tests.regression import resort

    rng = random.Random(2)
    starts = []
    for _ in range(near):
        radius, angle = rng.uniform(*NEAR_RING_M), rng.uniform(0, 2 * math.pi)
        starts.append((1500 + radius * math.cos(angle), 1500 + radius * math.sin(angle)))
    starts += [(rng.uniform(*FAR_EAST_M), rng.uniform(-200_000, 200_000)) for _ in range(far)]

    # Real OSM ids are positive, so negative ones cannot collide
    ways = Way.objects.bulk_create([Way(osm_id=-(i + 1)) for i in range(len(starts))], batch_size=BATCH)
    nodes = Node.objects.bulk_create(
        [
            Node(osm_id=-(2 * i + end + 1), geom=Point(resort.lonlat(x, y + end * FILLER_LENGTH_M), srid=4326))
            for i, (x, y) in enumerate(starts)
            for end in (0, 1)
        ],
        batch_size=BATCH,
    )
    WayNode.objects.bulk_create(
        [WayNode(way=ways[i // 2], node=node, sequence=i % 2) for i, node in enumerate(nodes)], batch_size=BATCH
    )
    stations = Station.objects.bulk_create(
        [
            Station(node=node, station=("bottom", "top")[i % 2], altitude=1500 + 400 * (i % 2))
            for i, node in enumerate(nodes)
        ],
        batch_size=BATCH,
    )
    lifts = Aerialway.objects.bulk_create(
        [
            Aerialway(way=way, aerialway="chair_lift", bottom_station=stations[2 * i], top_station=stations[2 * i + 1])
            for i, way in enumerate(ways)
        ],
        batch_size=BATCH,
    )
    through = Aerialway.station_nodes.through
    through.objects.bulk_create(
        [through(aerialway=lifts[i // 2], station=station) for i, station in enumerate(stations)], batch_size=BATCH
    )


def real_day(activity_id, strava_cache):
    """The activity's user and track, from the Strava cache if it is there, else from the stored file."""
    activity = Activity.objects.select_related("user").get(pk=activity_id)
    cached = cache_path(strava_cache, activity.strava_id) if strava_cache and activity.strava_id else None
    if cached is not None and cached.exists():
        detail, streams, _ = load_payload(cached)
        if detail.id != int(activity.strava_id):
            raise CommandError("The cached file belongs to another activity")
        return activity.user, _track_from_streams(activity, detail, streams)
    track, reason = load_stored_track(activity, canonical_only=False)
    if track is None:
        raise CommandError(f"No track to measure: {reason}")
    track.timezone = track.timezone or activity.timezone
    return activity.user, track


def _track_from_streams(activity, detail, streams):
    def values(name):
        stream = streams.get(name)
        return stream.data if stream else None

    times, latlng, altitude = values("time"), values("latlng"), values("altitude")
    optional = {"distance": values("distance"), "speed": values("velocity_smooth"), "heart_rate": values("heartrate")}
    points = [
        TrackPoint(
            time=detail.start_date + timedelta(seconds=seconds),
            lat=latlng[i][0],
            lon=latlng[i][1],
            altitude=altitude[i],
            **{field: data[i] for field, data in optional.items() if data},
        )
        for i, seconds in enumerate(times)
    ]
    return Track(provider="file", external_id="measure", points=points, timezone=activity.timezone)


def cut_tracks(track):
    """``(hours, track)`` per cut, ascending. A day shorter than a cut stops at its full length."""
    full = track.duration.total_seconds()
    for hours in CUT_HOURS:
        seconds = min(hours * 3600, full)
        limit = track.start_time + timedelta(seconds=seconds)
        yield seconds / 3600, Track(
            provider="file",
            # Its own id, so that it never clashes with the activity it was cut from
            external_id=f"measure-{uuid.uuid4().hex}",
            points=[p for p in track.points if p.time <= limit],
            timezone=track.timezone,
        )
        if seconds >= full:
            return


def timed(function):
    """Run ``function`` and return its wall, Python CPU and database seconds and its number of queries."""
    figures = {"db": 0.0, "queries": 0}

    def count(execute, sql, params, many, context):
        started = time.perf_counter()
        try:
            return execute(sql, params, many, context)
        finally:
            figures["db"] += time.perf_counter() - started
            figures["queries"] += 1

    wall, cpu = time.perf_counter(), time.process_time()
    with connection.execute_wrapper(count):
        function()
    figures.update(wall=time.perf_counter() - wall, cpu=time.process_time() - cpu)
    return figures


def measure(user, track):
    """One cold and ``WARM_RUNS`` warm re-parses of ``track``; the warm figures are medians."""
    activity = process_track(user, track, final=False, notify=False)

    def reparse():
        process_track(user, track, activity=activity, final=False, notify=False)

    reset = reset_peak_rss()
    memory = {"before": memory_mb("VmRSS")}
    cache.clear()
    cold = timed(reparse)
    runs = [timed(reparse) for _ in range(WARM_RUNS)]
    warm = {key: statistics.median(run[key] for run in runs) for key in cold}
    memory.update(peak=memory_mb("VmHWM"), reset=reset)
    return activity.laps.count(), cold, warm, memory


class Command(BaseCommand):
    help = (
        "Measure the cost of one full re-parse (final=False) of a ski day cut at 2, 4, 6 and 8 hours. Nothing is "
        "saved: everything runs in one transaction that is rolled back. It holds locks while it runs, so it refuses "
        "to run on a cloud deployment. Without --activity it parses a synthetic day on a fictional resort, with "
        "filler lifts: python3 manage.py measure_reparse. On a real day, from a local copy of the database: "
        "python3 manage.py measure_reparse --activity ID [--strava-cache DIR]. The output is a table without "
        "personal data. Cold is the first re-parse after clearing the Django cache (PostgreSQL and the operating "
        "system stay warm), warm the median of the next three. Between two runs, run VACUUM ANALYZE or use a fresh "
        "database: table statistics and dead rows survive the rollback."
    )

    def add_arguments(self, parser):
        parser.add_argument("--activity", type=int, help="Measure the track of this stored activity")
        parser.add_argument("--strava-cache", help="With --activity: directory written by fetch_strava_tracks")
        parser.add_argument(
            "--lifts", type=int, default=DEFAULT_FAR_LIFTS, help="Synthetic only: filler lifts far away"
        )
        parser.add_argument(
            "--near", type=int, default=DEFAULT_NEAR_LIFTS, help="Synthetic only: filler lifts within 20 km"
        )

    def handle(self, *args, **options):
        if settings.ON_CLOUD:
            raise CommandError("Not on a cloud deployment: the run holds locks for minutes")
        if options["strava_cache"] and not Path(options["strava_cache"]).is_dir():
            raise CommandError("--strava-cache is not a directory")
        if options["lifts"] < 0 or options["near"] < 0:
            raise CommandError("--lifts and --near cannot be negative")
        try:
            with override_settings(DEBUG=False), _isolated(), transaction.atomic():
                try:
                    self.run(options)
                finally:
                    transaction.set_rollback(True)
        except CommandError:
            raise
        except Exception as exc:
            # The type only: messages can quote coordinates, names or addresses
            raise CommandError(type(exc).__name__) from None

    def run(self, options):
        if options["activity"] is None:
            from activities.tests.regression.resort import build_resort

            build_resort()
            add_filler_lifts(options["lifts"], options["near"])
            with connection.cursor() as cursor:
                cursor.execute("ANALYZE")
            user = get_user_model().objects.create_user(f"measure-{uuid.uuid4().hex}")
            track = synthetic_day()
            self.stdout.write(
                f"Synthetic day, 1 sample/s. Assumed database size: {options['lifts']} filler lifts far away, "
                f"{options['near']} within 20 km."
            )
        else:
            user, track = real_day(options["activity"], options["strava_cache"])
            self.stdout.write("Real track.")
        self.stdout.write(f"Lifts in the database: {Aerialway.objects.count()}, stations: {Station.objects.count()}.")
        self.stdout.write(f"RSS before the first cut: {memory_mb('VmRSS'):.0f} MB")
        self.stdout.write(
            "Cold clears only the Django cache, not PostgreSQL's or the system's. RSS is taken before and the peak "
            "over the cold and warm re-parses of each cut."
        )
        self.stdout.write(f"| {' | '.join(COLUMNS)} |")
        self.stdout.write(f"|{'---|' * len(COLUMNS)}")
        for hours, cut in cut_tracks(track):
            laps, cold, warm, memory = measure(user, cut)
            cells = [f"{hours:.2g}", str(len(cut)), str(laps)]
            cells += [f"{run[key]:.2f}" for key in ("wall", "cpu", "db") for run in (cold, warm)]
            cells += [f"{run['queries']:.0f}" for run in (cold, warm)]
            # Without a reset the peak also covers everything before this cut
            peak = f"{memory['peak']:.0f}" if memory["reset"] else f"at most {memory['peak']:.0f}"
            cells += [f"{memory['before']:.0f}", peak]
            self.stdout.write(f"| {' | '.join(cells)} |")
        self.stdout.write("Before the next run: VACUUM ANALYZE, or use a fresh database.")
