"""Re-run the parser on stored activities, always rolled back, and write what would change.

The output holds personal data (lift names show where someone skied), so it stays on this machine: it is
written readable by its owner only and never inside the project.
"""

import contextlib
import csv
import json
import logging
import os
import warnings
from collections import Counter
from datetime import date
from functools import partial
from pathlib import Path
from unittest.mock import patch

import numpy as np
import requests
from celery.app.task import Task
from django.core import mail
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.test import override_settings

from activities.activity_parser import ActivityParser, _without_stale_positions
from activities.models import Activity, ActivityPisteSegment, ActivitySource, Lap, LiftRide, PisteRide
from activities.reprocess import NO_STORED_FILE, load_stored_track, reprocess_provider
from activities.sport_types import is_imported_type
from activities.strava_cache import cache_path, is_inside_project, load_payload
from osm.models import Aerialway, Piste

COUNTS = ("laps", "lift_rides", "piste_rides", "segments")
MEASURES = ("distance", "descent", "ascent", "avg_speed")
NUMERIC = COUNTS + MEASURES
FIGURES = NUMERIC + ("ski_area",)
LIFT_COLUMNS = ("ref_lifts", "new_lifts", "lifts_added", "lifts_removed")
HEADER = (
    ["id", "track", "status", "reason"]
    + [f"{side}_{figure}" for figure in FIGURES for side in ("ref", "new", "delta")]
    + list(LIFT_COLUMNS)
)
DECIMALS = 6
TOP = 20


class SideEffectBlocked(RuntimeError):
    pass


def _blocked(*args, **kwargs):
    raise SideEffectBlocked("compare_parse sends nothing and calls no one")


@contextlib.contextmanager
def _isolated():
    """No tasks, no HTTP, no real email, and nothing printed or logged: the parser logs personal data."""
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with (
            patch.object(Task, "apply_async", _blocked),
            patch("activities.strava_interface._client", _blocked),
            # A country lookup swallows errors, so the blocked HTTP below would not show: give it no answer
            patch("osm.models.get_country_code", return_value=None),
            # Anything else that tries HTTP fails into an error row
            patch.object(requests.Session, "request", _blocked),
            override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"),
            warnings.catch_warnings(),
            open(os.devnull, "w") as devnull,
            contextlib.redirect_stdout(devnull),
            contextlib.redirect_stderr(devnull),
        ):
            warnings.simplefilter("ignore")
            yield
    finally:
        logging.disable(previous)


def _round(value):
    return None if value is None else round(float(value), DECIMALS)


def _lift_label(aerialway):
    if aerialway.name:
        return aerialway.name
    return f"way:{aerialway.way.osm_id}" if aerialway.way else "way:unknown"


def capture(activity_id):
    """The compared figures of one activity, as currently stored."""
    activity = Activity.objects.select_related("ski_area").get(pk=activity_id)
    rides = LiftRide.objects.filter(lap__activity=activity).select_related("aerialway__way")
    lifts = sorted(_lift_label(ride.aerialway) for ride in rides)
    return {
        "laps": Lap.objects.filter(activity=activity).count(),
        "lift_rides": len(lifts),
        "piste_rides": PisteRide.objects.filter(lap__activity=activity).count(),
        "segments": ActivityPisteSegment.objects.filter(activity=activity).count(),
        "distance": _round(activity.total_distance),
        "descent": _round(activity.total_descent),
        "ascent": _round(activity.total_ascent),
        "avg_speed": _round(activity.avg_speed),
        "ski_area": activity.ski_area.osm_id if activity.ski_area else None,
        "lifts": lifts,
    }


def _reparse_file(activity, track, force=False):
    ActivityParser().process_track(activity.user, track, activity=activity, final=False, force=force, notify=False)


def _reparse_strava(activity, detail, streams):
    """What ``sync_strava_activity(update=True)`` does with these two, without badges, write-back or email."""
    parser = ActivityParser()
    streams = _without_stale_positions(streams, parser.config.RECORDING_GAP_SECONDS)
    instance, created = parser._process_strava_activity(detail, streams, activity.user, activity.strava_id, update=True)
    parser._finalize_activity_processing(instance, streams, created, final=False, write_back=False)


def choose_track(activity, result, strava_cache=None, force=False):
    """The call that re-parses ``activity`` from the best local track, or None if it can't be re-run.

    Sets ``track`` in ``result``, and ``status`` and ``reason`` when there is nothing to run. ``force`` also
    re-parses a manually modified day from a file; the Strava path always does.
    """
    provider = reprocess_provider(activity)
    if provider is None:
        result["reason"] = "no_source"
        return None
    cached = None
    if strava_cache and provider == ActivitySource.Provider.STRAVA and activity.strava_id:
        cached = cache_path(strava_cache, activity.strava_id)
    if cached is not None and cached.exists():
        result["track"] = "strava_cache"
        detail, streams, _ = load_payload(cached)
        if detail.id != int(activity.strava_id):
            result.update(status="error", reason="strava_cache_mismatch")
            return None
        if not is_imported_type(detail.type):
            result["reason"] = "not_ski_or_snowboard"
            return None
        return partial(_reparse_strava, activity, detail, streams)
    attached = provider == ActivitySource.Provider.STRAVA
    track, reason = load_stored_track(activity, canonical_only=not attached)
    if track is None:
        result["reason"] = "strava_no_local_track" if attached and reason == NO_STORED_FILE else reason
        return None
    result["track"] = "attached_file" if attached else "upload"
    return partial(_reparse_file, activity, track, force)


def compare(activity_id, baseline, strava_cache=None):
    """Reprocess one activity, roll everything back and return its result.

    ``baseline`` maps activity ids to figures and replaces the stored figures as the reference; None without one.
    """
    result = {"id": activity_id, "track": "", "status": "skipped", "reason": "", "ref": None, "new": None}
    try:
        activity = Activity.objects.select_related("user").get(pk=activity_id)
        if activity.manually_modified:
            result["reason"] = "manually_modified"
            return result
        reparse = choose_track(activity, result, strava_cache)
        if reparse is None:
            return result

        with transaction.atomic():
            reference = capture(activity_id) if baseline is None else baseline.get(activity_id)
            reparse()
            new = capture(activity_id)
            transaction.set_rollback(True)
        result.update(status="ok", ref=reference, new=new)
    except Exception as exc:
        # The type only: messages can quote coordinates, names or addresses
        result.update(status="error", reason=type(exc).__name__)
    return result


def _delta(figure, ref, new):
    if figure == "ski_area":
        return int(ref != new)
    if ref is None or new is None:
        return None
    delta = round(new - ref, DECIMALS)
    return int(delta) if figure in COUNTS else delta


def _cell(value):
    return "" if value is None else value


def to_row(result):
    row = {key: result[key] for key in ("id", "track", "status", "reason")}
    ref, new = result["ref"], result["new"]
    for figure in FIGURES:
        row[f"ref_{figure}"] = _cell(ref and ref[figure])
        row[f"new_{figure}"] = _cell(new and new[figure])
        row[f"delta_{figure}"] = _cell(_delta(figure, ref[figure], new[figure]) if ref and new else None)
    row["ref_lifts"] = json.dumps(ref["lifts"], ensure_ascii=False) if ref else ""
    row["new_lifts"] = json.dumps(new["lifts"], ensure_ascii=False) if new else ""
    for column, lifts in (("lifts_added", _lifts_added(result)), ("lifts_removed", _lifts_removed(result))):
        row[column] = "" if lifts is None else json.dumps(lifts, ensure_ascii=False)
    return row


def _lift_difference(minuend, subtrahend):
    return sorted((Counter(minuend) - Counter(subtrahend)).elements())


def _lifts_added(result):
    ref, new = result["ref"], result["new"]
    return _lift_difference(new["lifts"], ref["lifts"]) if ref and new else None


def _lifts_removed(result):
    ref, new = result["ref"], result["new"]
    return _lift_difference(ref["lifts"], new["lifts"]) if ref and new else None


def read_baseline(path):
    """The ``new_`` figures of an earlier run's ``ok`` rows, by activity id."""
    try:
        with open(path, newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            if not set(HEADER) <= set(reader.fieldnames or ()):
                raise CommandError("The baseline is not a compare_parse CSV")
            baseline = {}
            for row in reader:
                if row["status"] != "ok":
                    continue
                figures = {f: float(row[f"new_{f}"]) if row[f"new_{f}"] else None for f in MEASURES}
                figures.update({f: int(row[f"new_{f}"]) for f in COUNTS})
                figures["ski_area"] = int(row["new_ski_area"]) if row["new_ski_area"] else None
                figures["lifts"] = json.loads(row["new_lifts"])
                baseline[int(row["id"])] = figures
    except (OSError, ValueError) as exc:
        raise CommandError(f"Cannot read the baseline: {type(exc).__name__}")
    return baseline


def figure_stats(results):
    """Statistics of the deltas (new - reference) of the compared activities."""
    compared = [r for r in results if r["ref"] and r["new"]]
    stats = {}
    for figure in NUMERIC:
        pairs = [(r["id"], _delta(figure, r["ref"][figure], r["new"][figure])) for r in compared]
        deltas = [delta for _, delta in pairs if delta is not None]
        entry = {
            "compared": len(compared),
            # A value that appeared or disappeared is a change too, though it has no delta
            "changed": sum(
                (r["ref"][figure] is None) != (r["new"][figure] is None) or bool(delta)
                for r, (_, delta) in zip(compared, pairs)
            ),
        }
        if deltas:
            p5, p50, p95 = (round(float(v), DECIMALS) for v in np.percentile(deltas, [5, 50, 95]))
            entry.update(
                mean=round(float(np.mean(deltas)), DECIMALS),
                p5=p5,
                p50=p50,
                p95=p95,
                min=min(deltas),
                max=max(deltas),
            )
        changed = sorted((pair for pair in pairs if pair[1]), key=lambda pair: (-abs(pair[1]), pair[0]))
        entry["top"] = [{"id": pk, "delta": delta} for pk, delta in changed[:TOP]]
        stats[figure] = entry
    stats["ski_area"] = {
        "compared": len(compared),
        "changed": sum(r["ref"]["ski_area"] != r["new"]["ski_area"] for r in compared),
    }
    return stats


def lift_stats(results):
    return {
        "activities_with_added": sum(bool(_lifts_added(r)) for r in results),
        "activities_with_removed": sum(bool(_lifts_removed(r)) for r in results),
    }


def summarise(results, filters, emails):
    def count(key, rows=results):
        return dict(Counter(r[key] for r in rows if r[key]))

    tracks = {}
    for kind in sorted(count("track")):
        rows = [r for r in results if r["track"] == kind]
        tracks[kind] = {"figures": figure_stats(rows), "lifts": lift_stats(rows)}
    return {
        "filters": filters,
        "activities": len(results),
        "status": count("status"),
        "reason": count("reason"),
        "track": count("track"),
        "error_types": count("reason", [r for r in results if r["status"] == "error"]),
        "emails_blocked": emails,
        "osm": {"aerialways": Aerialway.objects.count(), "pistes": Piste.objects.count()},
        "figures": figure_stats(results),
        "lifts": lift_stats(results),
        "by_track": tracks,
    }


def output_paths(output):
    base = Path(output)
    if base.suffix in (".csv", ".json"):
        base = base.with_suffix("")
    paths = [Path(f"{base}{suffix}").resolve() for suffix in (".csv", ".json")]
    if any(is_inside_project(path) for path in paths):
        raise CommandError("The output holds personal data: choose a path outside the project directory")
    return paths


def open_private(path):
    """Open for writing, readable by the owner only."""
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
        os.fchmod(descriptor, 0o600)
        os.ftruncate(descriptor, 0)
    except OSError as exc:
        raise CommandError(f"Cannot write the output: {type(exc).__name__}")
    return open(descriptor, "w", newline="", encoding="utf-8")


class Command(BaseCommand):
    help = "Re-run the parser on stored activities without saving anything, and write what would change."

    def add_arguments(self, parser):
        parser.add_argument("output", help="Path prefix for <output>.csv and <output>.json, outside the project")
        parser.add_argument("--user", type=int, help="Only this user id")
        parser.add_argument("--since", type=date.fromisoformat, help="Only activities from this date (YYYY-MM-DD)")
        parser.add_argument("--source", choices=["strava", "upload"], help="Only activities reprocessed from this")
        parser.add_argument("--limit", type=int, help="Only the first N activities by id")
        parser.add_argument("--baseline", help="CSV of an earlier run to compare against, instead of stored figures")
        parser.add_argument("--strava-cache", help="Directory written by fetch_strava_tracks, for Strava days")

    def handle(self, *args, **options):
        csv_path, json_path = output_paths(options["output"])
        if options["limit"] is not None and options["limit"] < 1:
            raise CommandError("--limit must be at least 1")
        baseline = read_baseline(options["baseline"]) if options["baseline"] else None
        strava_cache = options["strava_cache"]
        if strava_cache and not Path(strava_cache).is_dir():
            raise CommandError("--strava-cache is not a directory")
        ids = self.select(options)
        filters = {
            "user": options["user"] is not None,
            "since": options["since"] is not None,
            "source": options["source"],
            "limit": options["limit"],
            "baseline": baseline is not None,
            "strava_cache": bool(strava_cache),
        }

        results = []
        sent = len(getattr(mail, "outbox", []))
        with open_private(csv_path) as csv_file, open_private(json_path) as json_file:
            writer = csv.DictWriter(csv_file, HEADER)
            writer.writeheader()
            for number, activity_id in enumerate(ids, 1):
                with _isolated():
                    result = compare(activity_id, baseline, strava_cache)
                results.append(result)
                writer.writerow(to_row(result))
                csv_file.flush()
                if number % 50 == 0:
                    self.stdout.write(f"{number}/{len(ids)}")
            emails = len(getattr(mail, "outbox", [])) - sent
            summary = summarise(results, filters, emails)
            json.dump(summary, json_file, indent=2)

        self.stdout.write(f"{len(results)} activity(ies): {summary['status']}")
        self.stdout.write(f"Written: {csv_path} and {json_path}")

    def select(self, options):
        activities = Activity.objects.order_by("pk")
        if options["user"] is not None:
            activities = activities.filter(user_id=options["user"])
        if options["since"] is not None:
            activities = activities.filter(timestamp__date__gte=options["since"])
        source = options["source"]
        if source is None:
            return list(activities.values_list("pk", flat=True)[: options["limit"]])
        provider = ActivitySource.Provider.STRAVA if source == "strava" else ActivitySource.Provider.FILE
        ids = [a.pk for a in activities.only("pk", "strava_id") if reprocess_provider(a) == provider]
        return ids[: options["limit"]]
