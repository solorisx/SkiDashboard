"""Why a piste near a day's track is not on the day: the rules it met, and the figures they went by.

Only reads. The parser's own code matches the stored runs again (``activity_parser._pistes_of_run``) and notes its
figures. What counts comes from the stored rides, as the day's page shows them, never from the new match.
"""

from collections import defaultdict
from types import SimpleNamespace

import numpy as np
import shapely
from django.contrib.gis.geos import LineString, MultiLineString
from django.db.models import Q

from osm import area_map, piste_places
from osm.geodesy import line_length_m, metric_buffer, utm_srid
from osm.models import Piste

from . import activity_parser as rules
from . import days
from .added_laps import minute_of
from .corrected_days import _run_line
from .models import Lap, PisteRide, RideCorrection

# Why a run doesn't count for a way, by how far it got: a piste has the reason of its way and run that got furthest.
# "no_run": no run was near. "removed": by hand. "short" and "unnamed": stored, but not listed on the day's page.
# "would_count": parsed today it would count, so the map or the rules have changed since
REASONS = (
    "type", "not_then", "area", "no_run", "share", "crossed", "redrawn", "beside",
    "removed", "short", "unnamed", "would_count",
)  # fmt: skip
WIDER_METERS = (75, 100)  # is it much more a little farther off? No rule goes by these
STEP_METERS = 10  # between the points of a way whose distance to the runs is measured,
MIN_STEPS = 100  # and at least this many steps, so that a share is right to about 1 %


def limits():
    """What the figures are compared with: the parser's constants, and those of the day's page."""
    config = rules.ActivityParserConfig
    return {
        "metres": config.PISTE_BUFFER_METERS,
        "share": rules.PISTE_RIDDEN_PERCENT / 100,
        "along": rules.PISTE_FOLLOW_MIN_SPAN,
        "redrawn_overlap": rules.REDRAWN_PISTE_SHARE,
        "beside_overlap": rules.BESIDE_PISTE_SHARE,
        "fitting_metres": rules.PISTE_SHARE_METERS,
        "fitting": rules.FITTING_PISTE_SHARE,
        "nearer_metres": rules.NEARER_PISTE_METERS,
        "run_descent": config.TURNING_POINT_PROMINENCE,
        "gap_seconds": config.RECORDING_GAP_SECONDS,
        "short_metres": days.SHORT_UNLABELLED_M,
        "short_connection_metres": days.SHORT_CONNECTION_M,
        "counted_metres": days.MIN_COUNTED_PISTE_M,
    }


def check(scope, user, activity):
    """The pistes near the track of the user's ``activity``, as ``api.days.PisteCheckOut`` has them."""
    return {"limits": limits(), "pistes": _pistes(scope, user, activity)}


def _pistes(scope, user, activity):
    laps = list(scope.mine(Lap).filter(activity=activity).order_by("lap_index"))
    # Points that all lie at one place are no line, as in corrected_days
    lines = {lap.pk: lap.geom for lap in laps if lap.geom and len(np.unique(_coords(lap.geom), axis=0)) > 1}
    if not lines:
        return []
    track = _coords(activity.geom) if activity.geom else np.empty((0, 2))
    parser = _parser_of(activity, track if len(track) else np.concatenate([_coords(line) for line in lines.values()]))
    traces, followed = {}, []
    for lap in laps:
        if lap.pk in lines and rules._is_downhill(lap):
            run, traces[lap.pk] = _followed(lap, track), {}
            parser._pistes_of_run(lap, lap.geom, run, traces[lap.pk])
            followed.append(run)

    # By the runs read above: a parse that replaces them meanwhile has rides on others
    stored = scope.mine(PisteRide).filter(lap__in=laps).order_by("timestamp", "id")
    rides = list(stored.values("id", "lap", "piste", "timestamp"))
    entries = days.day_rides(scope, user, [activity.pk])[activity.pk]
    items = {ride: item for entry in entries.values() for item in entry["pistes"] for ride in item["ride_ids"]}
    for ride in rides:
        # As in day_rides, a lap that the user added is one of its own
        added = (ride["lap"], minute_of(ride["timestamp"]))
        ride["run"] = added if added in entries else ride["lap"]
    removed = _removed(activity, laps)
    ids = {ride["piste"] for ride in rides}.union(*(trace["ways"] for trace in traces.values()))
    near = metric_buffer(_track_line(activity, lines), parser.config.PISTE_BUFFER_METERS)
    ways = list(
        Piste.objects.filter(Q(geom__intersects=near) | Q(pk__in=ids), geom__isnull=False).select_related("way")
    )
    if not ways:
        return []
    known = Piste.objects.filter(pk__in=[way.pk for way in ways])
    rideable = set(parser._rideable_pistes(known).values_list("pk", flat=True))
    existing = set(parser._pistes_of_day(known).values_list("pk", flat=True))
    for way in ways:
        if way.pk not in rideable or way.pk not in existing:
            for trace in traces.values():  # no candidate for the parser: its share is only for the page
                note = {"reason": "not_then" if way.pk in rideable else "type"}
                note["share"] = parser._calculate_piste_coverage(way, trace["near"], note) / 100
                if note["share"] or note.get("closed"):
                    trace["ways"][way.pk] = note

    distances = _distances(ways, followed)
    runs = _runs(laps, traces, rides, items, removed)
    checked = {}
    for way in ways:
        found = _way(way, runs.get(way.pk, []), distances[way.pk])
        reason = "type" if way.pk not in rideable else "not_then" if way.pk not in existing else "no_run"
        checked[way.pk] = (way, found, reason)
    return _whole_pistes(scope, checked, rides, items)


def _coords(line):
    """The (lon, lat) points of a stored line; ``line.coords`` reads them one by one."""
    return shapely.get_coordinates(shapely.from_wkb(bytes(line.wkb)))


def _parser_of(activity, points):
    """A parser with the map of the day, as in corrected_days."""
    parser = rules.ActivityParser()
    corners = [tuple(edge[::-1]) for edge in (points.min(axis=0).tolist(), points.max(axis=0).tolist())]
    parser._set_history(activity, {"latlng": SimpleNamespace(data=corners)})
    return parser


def _followed(lap, track):
    """The line through all samples of the run, as a parse has it, if the stored track still has them."""
    start, end = lap.start_index_stream, lap.end_index_stream
    if start is not None and end is not None and start < end < len(track):
        if tuple(track[start]) == lap.start_position.coords and tuple(track[end]) == lap.end_position.coords:
            return LineString(track[start : end + 1].tolist(), srid=4326)
    return _run_line(lap)


def _track_line(activity, lines):
    """The whole track, a little simplified and cut where the recording stopped; without one, the runs."""
    parts = [LineString(part) for part in days.track_parts(activity)]
    return MultiLineString(parts or list(lines.values()), srid=4326)


def _removed(activity, laps):
    """{(run, way)} of the rides that a person has removed or swapped since the last parse."""
    kinds = (RideCorrection.Kind.PISTE_DELETE, RideCorrection.Kind.PISTE_EDIT)
    rows = RideCorrection.objects.filter(activity=activity, activity_version=activity.version, kind__in=kinds)
    ids = {lap.lap_index: lap.pk for lap in laps}
    return {(ids.get(row["lap_index"]), row["piste"]) for row in rows.values_list("before", flat=True) if row}


def _runs(laps, traces, rides, items, removed):
    """{way: its runs} with the run's reason, None where the ride counts."""
    started = {lap.pk: lap.start_time for lap in laps}
    notes = {(key, way): note for key, trace in traces.items() for way, note in trace["ways"].items()}
    reasons = {place: note.get("reason", "would_count") for place, note in notes.items()}
    reasons.update({(run, way): "removed" for run, way in removed if run is not None})
    for ride in rides:
        item = items.get(ride["id"])
        reasons[ride["run"], ride["piste"]] = "unnamed" if item is None else None if item["listed"] else "short"
    runs = defaultdict(list)
    for (key, way), reason in reasons.items():
        # A lap that the user added has no line of its own
        at = started[key] if key in started else key[1]
        # On a run that was matched, but not near the way
        note = notes.get((key, way), {"share": 0.0} if key in traces else {})
        runs[way].append({"started_at": at, "reason": reason, "note": note})
    return {way: sorted(found, key=lambda run: run["started_at"]) for way, found in runs.items()}


def _distances(ways, followed):
    """{way: metres from evenly spaced points of it to the nearest run}; empty arrays without a run."""
    if not followed:
        return {way.pk: np.empty(0) for way in ways}
    srid = utm_srid(followed[0].centroid)
    steps = [_coords(run.transform(srid, clone=True)) for run in followed]
    tree = shapely.STRtree(np.concatenate([shapely.linestrings(np.stack([p[:-1], p[1:]], axis=1)) for p in steps]))
    found = {}
    for way in ways:
        line = shapely.LineString(_coords(way.geom.transform(srid, clone=True)))
        points = rules._even_points(line, min(STEP_METERS, line.length / MIN_STEPS or STEP_METERS))
        index, metres = tree.query_nearest(points, return_distance=True, all_matches=False)
        found[way.pk] = metres[np.argsort(index[0])]
    return found


def _way(way, runs, distances):
    line = _coords(way.geom)
    parts = _joined([part for run in runs for part in _parts(way, run["note"].get("covered"))])
    together = sum(end - start for start, end in parts)
    wider = [max(together, float((distances <= metres).mean())) if len(distances) else 0.0 for metres in WIDER_METERS]
    return {
        "id": way.pk,
        "osm_way": way.way.osm_id,
        "name": days._text(way.name),
        "ref": days._text(way.ref),
        "metres": way.length or line_length_m(way.geom),
        "coordinates": np.round(line, area_map.DECIMALS).tolist(),
        "covered": _cut(way, line, parts),
        "spans": parts,
        "runs": [_run(run) for run in runs],
        "together": together,
        "within_75": wider[0],
        "within_100": wider[1],
        "farthest": float(distances.max()) if len(distances) else None,
    }


def _run(run):
    note = run["note"]
    beside = {"way": note["instead"]} if run["reason"] in ("redrawn", "beside") else None
    if beside:
        beside.update({name: note.get(name) for name in ("overlap", "fitting", "its_fitting", "metres", "its_metres")})
    return {
        "started_at": run["started_at"],
        "share": note.get("share"),
        "along": note.get("along"),
        "reason": run["reason"],
        "beside": beside,
    }


def _positions(way, srid):
    """The metres along the way in a projection, at each of its points."""
    points = _coords(way.geom.transform(srid, clone=True))
    return np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(points, axis=0).T))]), points


def _parts(way, covered):
    """The covered geometry of the parser as (from, to), shares of the length of the way."""
    if not covered:
        return []
    metres, points = _positions(way, covered.srid)
    line, length = shapely.LineString(points), metres[-1]
    parts = []
    for part in shapely.get_parts(shapely.from_wkb(bytes(covered.wkb))):
        if part.length:
            # By its middle: an end can lie on two places of a way that crosses itself
            middle = line.project(part.interpolate(0.5, normalized=True))
            start, end = middle - part.length / 2, middle + part.length / 2
            parts.append((max(start / length, 0.0), min(end / length, 1.0)))
    return parts


def _joined(parts):
    """The parts in order, those that touch or overlap as one."""
    joined = []
    for start, end in sorted(parts):
        # At a corner of the way the parser's geometry can be in two pieces that touch
        if joined and start <= joined[-1][1] + 1e-6:
            joined[-1][1] = max(joined[-1][1], end)
        else:
            joined.append([start, end])
    return joined


def _cut(way, line, parts):
    """The lines of the way at the given parts."""
    if not parts:
        return []
    metres, _ = _positions(way, utm_srid(way.geom.centroid))
    shares = metres / metres[-1]
    lines = []
    for start, end in parts:
        ends = [[np.interp(share, shares, line[:, axis]) for axis in (0, 1)] for share in (start, end)]
        points = np.concatenate([ends[:1], line[(shares > start) & (shares < end)], ends[1:]])
        lines.append(np.round(points, area_map.DECIMALS).tolist())
    return lines


def _whole_pistes(scope, checked, rides, items):
    """One entry per whole piste of the ways of ``checked``, {way id: (way, its answer, its reason without a run)}."""
    cutoff = days.cutoff_of(scope)
    seeds = set(checked)
    if cutoff:  # as on the day's page: a gone way joins parts only if the user rode it, then wherever it is
        seeds = {pk for pk, (way, *_) in checked.items() if not (way.verified_on and way.verified_on < cutoff)}
        gone = scope.mine(PisteRide).filter(piste__verified_on__lt=cutoff)
        seeds.update(gone.values_list("piste", flat=True).distinct())
    whole = days._whole_pistes(seeds, cutoff)
    groups = defaultdict(list)
    for way in sorted(checked):
        groups[whole.setdefault(way, way)].append(checked[way])
    shown = defaultdict(list)  # what the day's page has of a piste, listed ones first
    for ride in rides:
        if ride["id"] in items:
            shown[whole.get(ride["piste"], ride["piste"])].append(items[ride["id"]])
    # Not on the page: the label it would have there, that of its nearest ways, else of another way of it
    others = [_as_ride(way) for key, ways in groups.items() if key not in shown for way, *_ in ways]
    borrowed = days._borrowed_labels(others, whole)
    pistes, unnamed = [], {}
    for key, ways in groups.items():
        item = min(shown[key], key=lambda found: not found["listed"]) if key in shown else None
        if item is None:
            longest = sorted((way for way, *_ in ways), key=lambda way: (-(way.length or 0), way.pk))
            name = next(filter(None, (days._text(way.name) for way in longest)), None)
            ref = next(filter(None, (days._text(way.ref) for way in longest)), None)
            if not (name or ref):
                name, ref = borrowed.get(key, (None, None))
            grade = area_map.shown_grade([(way.length, way.piste_difficulty) for way in longest])
            item = {"name": name, "ref": ref, "difficulty": grade, "listed": False}
        if not (item["name"] or item["ref"]):
            unnamed[len(pistes)] = key
        pistes.append(
            {
                "piste_ids": [way.pk for way, *_ in ways],
                **{field: item[field] for field in ("name", "ref", "difficulty")},
                "counted": item["listed"],
                "reason": None if item["listed"] else _furthest(ways),
                "ways": [answer for _, answer, _ in ways],
            }
        )
    # One look for all of them: those of the day's page too, which was read without
    places = piste_places.of_ways(whole, set(unnamed.values()), cutoff)
    for index, piste in enumerate(pistes):
        piste.update(piste_places.fields(places.get(unnamed.get(index))))
    return pistes


def _as_ride(way):
    return {"lap_id": None, "piste_id": way.pk, "piste__name": way.name, "piste__ref": way.ref}


def _furthest(ways):
    """The reason of the way and run that got furthest; of two as far, the one with the larger share."""
    found = [(reason, 0.0) for _, answer, reason in ways if not answer["runs"]]
    found += [(run["reason"], run["share"] or 0.0) for _, answer, _ in ways for run in answer["runs"]]
    return max(found, key=lambda reason: (REASONS.index(reason[0]), reason[1]))[0]
