"""Aggregate figures on what imported activities take up: storage and parser time.

Read-only. The output holds no ids, users, places or names, and fits a phone screen.
"""

import math
import statistics
from collections import defaultdict
from datetime import datetime, timezone

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from activities.models import (
    Activity,
    ActivityParserProfile,
    ActivityPisteSegment,
    Lap,
    LiftRide,
    PisteRide,
    Record,
    UploadedFile,
)
from osm.models import Aerialway, Piste, Station

SIZED_MODELS = (
    Activity,
    Lap,
    LiftRide,
    PisteRide,
    ActivityPisteSegment,
    ActivityParserProfile,
    UploadedFile,
    Record,
)
COUNTED_MODELS = (Station, Aerialway, Piste)

# Operations nest, so parser seconds are only these: finalising plus either the Strava or the file entry points
FINALIZE = "finalize_activity_processing"
STRAVA_PARSE = "process_strava_activity"
FILE_PARSE = ("split_activity", "process_lift_rides")

NAME_WIDTH = 34

# One row per activity: stored bytes of its track and lap geometries, points, piste segments, seconds of the last parse
PER_ACTIVITY_SQL = f"""
    SELECT COALESCE(pg_column_size(a.geom), 0)
             + COALESCE(pg_column_size(a.summary_polyline), 0)
             + COALESCE(pg_column_size(a.polyline), 0)
             + COALESCE(l.bytes, 0),
           ST_NPoints(a.geom),
           COALESCE(s.segments, 0),
           EXTRACT(EPOCH FROM a.processing_time)::float
    FROM {Activity._meta.db_table} a
    LEFT JOIN (
        SELECT activity_id, SUM(pg_column_size(geom)) AS bytes FROM {Lap._meta.db_table} GROUP BY activity_id
    ) l ON l.activity_id = a.id
    LEFT JOIN (
        SELECT activity_id, COUNT(*) AS segments FROM {ActivityPisteSegment._meta.db_table} GROUP BY activity_id
    ) s ON s.activity_id = a.id
"""


def percentile_95(values):
    """95th percentile, interpolating between the two nearest values (as PostgreSQL's percentile_cont)."""
    ordered = sorted(values)
    position = 0.95 * (len(ordered) - 1)
    lower, upper = math.floor(position), math.ceil(position)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def format_bytes(value):
    """1 kB = 1024 B."""
    for unit in ("B", "kB", "MB"):
        if value < 1024:
            break
        value /= 1024
    else:
        unit = "GB"
    return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"


def format_count(value):
    return f"{value:.0f}"


def format_seconds(value):
    return f"{value:.2f}"


def parse_split(value):
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise CommandError("--split needs an ISO datetime, e.g. 2030-01-31T18:00")
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


class Command(BaseCommand):
    help = "Print aggregate storage and parser time figures of imported activities. Read-only."

    def add_arguments(self, parser):
        parser.add_argument("--split", help="ISO datetime (UTC): show parses before and from this time separately.")

    def handle(self, *args, **options):
        split = parse_split(options["split"]) if options["split"] else None
        # One transaction; PostgreSQL itself refuses any write in it
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                self.write_tables(cursor)
                self.write_per_activity(cursor)
            self.write_per_upload()
            self.write_operations(split)

    def write_tables(self, cursor):
        self.stdout.write("TABLES (size incl. indexes, 1 kB = 1024 B)")
        self.stdout.write(f"{'table':<28}{'rows':>12}{'size':>12}")
        for model in SIZED_MODELS:
            rows = model.objects.count()
            size = "-"
            if rows:
                cursor.execute("SELECT pg_total_relation_size(%s::regclass)", [model._meta.db_table])
                size = format_bytes(cursor.fetchone()[0])
            self.stdout.write(f"{model.__name__:<28}{rows or '-':>12}{size:>12}")
        for model in COUNTED_MODELS:
            self.stdout.write(f"{model.__name__:<28}{model.objects.count() or '-':>12}")
        cursor.execute("SELECT pg_database_size(current_database())")
        self.stdout.write(f"{'database':<28}{'':>12}{format_bytes(cursor.fetchone()[0]):>12}")

    def write_per_activity(self, cursor):
        cursor.execute(PER_ACTIVITY_SQL)
        rows = cursor.fetchall()
        columns = list(zip(*rows)) if rows else [()] * 4
        self.write_header("PER ACTIVITY", "value")
        for label, values, formatter in (
            ("stored bytes", columns[0], format_bytes),
            ("track points", columns[1], format_count),
            ("piste segments", columns[2], format_count),
            ("processing_time (s)", columns[3], format_seconds),
        ):
            self.write_stats(label, values, formatter)

    def write_per_upload(self):
        rows = list(UploadedFile.objects.filter(compressed_bytes__gt=0).values_list("size_bytes", "compressed_bytes"))
        columns = list(zip(*rows)) if rows else [()] * 2
        self.write_header("PER UPLOAD", "value")
        self.write_stats("size_bytes", columns[0], format_bytes)
        self.write_stats("compressed_bytes", columns[1], format_bytes)

    def write_operations(self, split):
        parses = defaultdict(dict)  # (activity, version) -> {operation: seconds}
        created = {}
        rows = ActivityParserProfile.objects.values_list(
            "activity_id", "version", "operation", "total_time", "created_on"
        )
        for activity_id, version, operation, total_time, created_on in rows.iterator():
            key = (activity_id, version)
            parses[key][operation] = total_time
            created[key] = min(created_on, created.get(key, created_on))

        if split is None:
            self.write_operation_table("PER OPERATION (s)", list(parses.values()))
            return
        label = f"{split:%Y-%m-%d %H:%M} UTC"
        before = [ops for key, ops in parses.items() if created[key] < split]
        after = [ops for key, ops in parses.items() if created[key] >= split]
        self.write_operation_table(f"PER OPERATION (s), before {label}", before)
        self.write_operation_table(f"PER OPERATION (s), from {label}", after)

    def write_operation_table(self, title, parses):
        operations = defaultdict(list)
        parser_seconds = []
        for timings in parses:
            for operation, seconds in timings.items():
                operations[operation].append(seconds)
            if FINALIZE not in timings:
                continue
            if STRAVA_PARSE in timings:
                parser_seconds.append(timings[FINALIZE] + timings[STRAVA_PARSE])
            elif all(part in timings for part in FILE_PARSE):
                parser_seconds.append(timings[FINALIZE] + sum(timings[part] for part in FILE_PARSE))

        self.write_header(title, "operation", count="parses")
        if not operations:
            self.stdout.write("-")
        for operation in sorted(operations):
            self.write_stats(operation, operations[operation], format_seconds, count=True)
        self.stdout.write("Operations nest: do not add them up.")
        self.write_stats("parser seconds per parse", parser_seconds, format_seconds, count=True)

    def write_header(self, title, label, count=""):
        self.stdout.write("")
        self.stdout.write(title)
        self.stdout.write(f"{label:<{NAME_WIDTH}}{count:>6}{'median':>10}{'p95':>10}")

    def write_stats(self, label, values, formatter, count=False):
        values = [value for value in values if value is not None]
        median, p95 = (formatter(statistics.median(values)), formatter(percentile_95(values))) if values else ("-", "-")
        number = str(len(values) or "-") if count else ""
        if len(label) > NAME_WIDTH:
            # Long operation names get their own line, so nothing is cut off on a narrow screen
            self.stdout.write(label[:60])
            label = ""
        self.stdout.write(f"{label:<{NAME_WIDTH}}{number:>6}{median:>10}{p95:>10}")
