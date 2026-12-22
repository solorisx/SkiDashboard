"""Freeze eye-checked ski days into a baseline file, and check the parser against it.

A day is marked by being in the file, keyed by where its data came from (``strava:<id>`` or ``file:<sha256>``),
so the mark survives reprocessing, restores and new activity ids. The file shows where someone skied: it stays on
this machine, readable by its owner only, never inside the project. Nothing printed names a day, place or lift.
"""

import json
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from activities.models import Activity, ActivitySource, LiftRide, PisteRide
from activities.strava_cache import is_inside_project, write_private_json
from activities.utils.seasons import local_date
from core.management.commands.compare_parse import _isolated, choose_track

FORMAT = 1
KINDS = ("lifts", "pistes")
CONTENT = KINDS + ("chain",)
ACTIVITY_GONE, NO_TRACK, ERROR = "activity gone", "no track", "error"


def _way_order(value):
    return (isinstance(value, str), value)


def stored_rides(activity_id):
    """The lifts and pistes of the stored rides, and whether two lifts follow each other without a piste."""
    lifts = list(LiftRide.objects.filter(lap__activity_id=activity_id).select_related("aerialway__way"))
    pistes = list(PisteRide.objects.filter(lap__activity_id=activity_id).select_related("piste__way"))
    # Over the whole day, not per lap: older Strava days have device laps. A piste at the same instant as a lift
    # counts as ridden after it.
    order = sorted([(ride.timestamp, 0) for ride in lifts] + [(ride.timestamp, 1) for ride in pistes])
    return {
        "lifts": sorted(
            (r.aerialway.way.osm_id if r.aerialway.way else f"name:{r.aerialway.name or ''}" for r in lifts),
            key=_way_order,
        ),
        "pistes": sorted(r.piste.way.osm_id for r in pistes),
        "chain": any(first == second == 0 for (_, first), (_, second) in zip(order, order[1:])),
    }


def source_keys(activity):
    """The keys an activity can be found under, the preferred one first."""
    sources = activity.sources.order_by("-canonical", "pk").values_list("provider", "external_id")
    strava = [f"strava:{external}" for provider, external in sources if provider == ActivitySource.Provider.STRAVA]
    if activity.strava_id:
        strava.append(f"strava:{activity.strava_id}")
    files = [f"file:{external}" for provider, external in sources if provider == ActivitySource.Provider.FILE]
    return list(dict.fromkeys(strava + files))


def find_activity(user_id, key):
    """The user's activity behind a key, or None."""
    provider, _, external = key.partition(":")
    source = (
        ActivitySource.objects.filter(user_id=user_id, provider=provider, external_id=external)
        .select_related("activity__user__userprofile")
        .first()
    )
    if source is not None:
        return source.activity
    if provider == ActivitySource.Provider.STRAVA and external.isdecimal():
        return Activity.objects.filter(user_id=user_id, strava_id=int(external)).first()
    return None


def parse_days(values):
    days = set()
    for value in values:
        first, separator, last = value.partition("..")
        try:
            first = date.fromisoformat(first)
            last = date.fromisoformat(last) if separator else first
        except ValueError:
            raise CommandError("--days takes YYYY-MM-DD or YYYY-MM-DD..YYYY-MM-DD")
        if last < first:
            raise CommandError("A --days range ends before it starts")
        days.update(first + timedelta(days=offset) for offset in range((last - first).days + 1))
    return days


def read_entries(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        if data["format"] != FORMAT:
            raise ValueError
        entries = data["entries"]
        for entry in entries.values():
            if not all(isinstance(entry[kind], list) for kind in KINDS) or not isinstance(entry["chain"], bool):
                raise ValueError
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise CommandError(f"Cannot read the baseline: {type(exc).__name__}")
    return entries


def check_entry(user_id, entry_key, strava_cache=None):
    """``(activity id, figures, reason, provider parsed from)``: re-parse one entry's activity and roll it back."""
    activity = None
    try:
        activity = find_activity(user_id, entry_key)
        if activity is None:
            return None, None, ACTIVITY_GONE, None
        result = {"track": "", "status": "skipped", "reason": ""}
        reparse = choose_track(activity, result, strava_cache, force=True)
        if reparse is None:
            return activity.pk, None, ERROR if result["status"] == "error" else NO_TRACK, None
        with transaction.atomic():
            reparse()
            figures = stored_rides(activity.pk)
            transaction.set_rollback(True)
        provider = "strava" if result["track"] == "strava_cache" else "file"
        return activity.pk, figures, "", provider
    except Exception:
        # No message: it can quote coordinates, names or addresses
        return activity and activity.pk, None, ERROR, None


def _percent(part, whole):
    """One decimal, rounded down so that only a full match reads 100%, with the counts behind it."""
    if not whole:
        return "n/a (0/0)"
    return f"{1000 * part // whole / 10:.1f}% ({part}/{whole})"


def agreement(pairs, kind):
    """Precision and recall of ``(baseline entry, new figures)`` pairs, summed over days as multisets."""
    same = sum(sum((Counter(entry[kind]) & Counter(new[kind])).values()) for entry, new in pairs)
    found = sum(len(new[kind]) for _, new in pairs)
    expected = sum(len(entry[kind]) for entry, _ in pairs)
    return f"precision {_percent(same, found)}, recall {_percent(same, expected)}"


def _changed(entry, new):
    return any(Counter(entry[kind]) != Counter(new[kind]) for kind in KINDS)


class Command(BaseCommand):
    help = "Freeze eye-checked days into a baseline file (freeze), and check the parser against it (check)."

    def add_arguments(self, parser):
        actions = parser.add_subparsers(dest="action", required=True)
        freeze = actions.add_parser("freeze", help="Add the stored rides of checked days to the file")
        check = actions.add_parser("check", help="Re-parse the days of the file, rolled back, and compare")
        for action in (freeze, check):
            action.add_argument("file", help="The baseline file, outside the project")
            action.add_argument("--user", type=int, required=True, help="The user id whose days these are")
        freeze.add_argument("--days", nargs="+", default=[], help="Local dates: YYYY-MM-DD or YYYY-MM-DD..YYYY-MM-DD")
        freeze.add_argument("--replace", action="store_true", help="Also overwrite existing entries of these days")
        check.add_argument("--strava-cache", help="Directory written by fetch_strava_tracks, for Strava days")
        check.add_argument("--aggregate", action="store_true", help="Print no activity ids")

    def handle(self, *args, **options):
        path = Path(options["file"]).resolve()
        if is_inside_project(path):
            raise CommandError("The baseline holds personal data: choose a path outside the project directory")
        if options["action"] == "freeze":
            self.freeze(path, options)
        else:
            self.check_baseline(path, options)

    def freeze(self, path, options):
        user_id, days = options["user"], parse_days(options["days"])
        entries = read_entries(path) if path.exists() else {}

        # Key -> (activity, whether an existing entry may be overwritten). An activity can have two entries.
        todo = {}
        for key in entries:
            activity = find_activity(user_id, key)
            if activity is not None and activity.manually_modified:
                todo[key] = (activity, True)
        no_source = 0
        if days:
            activities = Activity.objects.filter(user_id=user_id).select_related("user__userprofile").order_by("pk")
            for activity in activities.defer("geom", "polyline", "summary_polyline"):
                if local_date(activity) not in days:
                    continue
                keys = source_keys(activity)
                if not keys:
                    no_source += 1
                    continue
                overwrite = options["replace"] or activity.manually_modified
                for key in [key for key in keys if key in entries] or keys[:1]:
                    todo[key] = (activity, overwrite)

        counts = Counter()
        now = timezone.now().isoformat(timespec="seconds")
        for key, (activity, overwrite) in todo.items():
            rides = stored_rides(activity.pk)
            old = entries.get(key)
            if old is not None and (not overwrite or all(old[field] == rides[field] for field in CONTENT)):
                counts["kept"] += 1
                continue
            counts["added" if old is None else "refreshed"] += 1
            processed = activity.processed_on
            entries[key] = {**rides, "verified_on": now, "parsed_on": processed and processed.isoformat()}

        try:
            write_private_json(path, {"format": FORMAT, "entries": dict(sorted(entries.items()))})
        except OSError as exc:
            raise CommandError(f"Cannot write the baseline: {type(exc).__name__}")

        self.stdout.write(
            f"added {counts['added']}, refreshed {counts['refreshed']}, kept {counts['kept']}, no source {no_source}"
        )
        values = entries.values()
        self.stdout.write(
            f"In the file: {len(entries)} day(s), no lifts {sum(not e['lifts'] for e in values)}, "
            f"no pistes {sum(not e['pistes'] for e in values)}, chains {sum(e['chain'] for e in values)}"
        )

    def check_baseline(self, path, options):
        strava_cache = options["strava_cache"]
        if strava_cache and not Path(strava_cache).is_dir():
            raise CommandError("--strava-cache is not a directory")
        entries = read_entries(path)

        compared, changed, skipped = [], [], Counter()
        seen, duplicates, other_source = set(), 0, 0
        # Latest first: of two entries for one activity, the one verified last counts
        latest = sorted(entries.items(), key=lambda item: str(item[1].get("verified_on")), reverse=True)
        for number, (key, entry) in enumerate(latest, 1):
            with _isolated():
                activity_id, figures, reason, provider = check_entry(options["user"], key, strava_cache)
            if activity_id in seen:
                duplicates += 1
            elif reason:
                skipped[reason] += 1
            else:
                compared.append((entry, figures))
                other_source += provider != key.partition(":")[0]
                if _changed(entry, figures):
                    changed.append(activity_id)
            if activity_id is not None:
                seen.add(activity_id)
            if number % 50 == 0:
                self.stdout.write(f"{number}/{len(entries)}")

        reasons = ", ".join(f"{reason}: {skipped[reason]}" for reason in (ACTIVITY_GONE, NO_TRACK, ERROR))
        self.stdout.write(
            f"{len(entries) - duplicates} day(s): unchanged {len(compared) - len(changed)}, changed {len(changed)}, "
            f"not checked {sum(skipped.values())} ({reasons})"
        )
        self.stdout.write(f"Parsed from another source than their key's: {other_source} day(s)")
        if duplicates:
            self.stdout.write(f"Further entries of a day already counted: {duplicates}")
        chains = [(entry, new) for entry, new in compared if entry["chain"]]
        for title, pairs in (("Checked days", compared), ("Chain days", chains)):
            self.stdout.write(f"{title} ({len(pairs)}):")
            for kind in KINDS:
                self.stdout.write(f"  {kind}: {agreement(pairs, kind)}")
        if changed and not options["aggregate"]:
            self.stdout.write(f"Changed activity ids: {', '.join(map(str, sorted(changed)))}")
