"""The reprocess campaign's turn for a manually corrected day (ADR-0011).

The day is not parsed again: its runs, lift rides and their times are a person's. From what is stored, the pistes of
every downhill run on which nobody changed a piste are matched again, and rides on a redrawn lift move to it.
"""

import logging
from types import SimpleNamespace

import numpy as np
import shapely
from django.contrib.gis.geos import LineString
from django.utils import timezone

from osm import history
from osm.geodesy import utm_srid

from .activity_parser import PISTE_COMPARE_STEP_METERS, ActivityParser, _even_points, _is_downhill, _track_box
from .models import Activity, LiftRide, PisteRide, RideCorrection
from .ride_edits import Gone, _correction, lap_end

logger = logging.getLogger(__name__)

PISTE_KINDS = (RideCorrection.Kind.PISTE_ADD, RideCorrection.Kind.PISTE_EDIT, RideCorrection.Kind.PISTE_DELETE)


class _NotNeeded(Exception):
    pass


def reprocess(activity_id, before):
    """Redo a corrected day that was last processed before ``before``; returns whether it was redone.

    Raises ``ride_edits.Busy`` if someone else is writing the day.
    """
    activity = Activity.objects.select_related("user").filter(pk=activity_id).first()
    if activity is None:
        return False
    try:
        # The locks of a correction, and what follows from one once the block ends
        with _correction(activity.user, activity_id, None) as locked:
            if not locked.manually_modified or (locked.processed_on and locked.processed_on >= before):
                raise _NotNeeded
            _redo(locked)
            locked.processed_on = timezone.now()
    except (_NotNeeded, Gone):
        return False
    logger.info("Corrected activity %s reprocessed", activity_id)
    return True


def _redo(activity):
    laps = list(activity.laps.order_by("lap_index"))
    touched = _touched_runs(activity)
    # Stored points that all lie at one place are no line: nothing can be measured along it
    lines = {lap.pk: _run_line(lap) for lap in laps if lap.geom and len(set(lap.geom.coords)) > 1}
    # Without the recording: the runs' lines, and where each lap starts and ends
    track = [point for line in lines.values() for point in line.coords]
    track += [point.coords for lap in laps for point in (lap.start_position, lap.end_position)]
    if not track:
        return
    latlng = [(lat, lon) for lon, lat in track]

    parser = ActivityParser()
    parser._set_history(activity, {"latlng": SimpleNamespace(data=latlng)})
    for lap in laps:
        if lap.lap_index not in touched and lap.pk in lines and _is_downhill(lap):
            _match_run(parser, lap, lines[lap.pk])
    _move_lift_rides(activity, touched, _track_box(latlng, parser.config.GRAPH_MAX_AREA))


def _touched_runs(activity):
    """The ``lap_index`` of the runs on which a person has added, swapped or removed a piste since the last parse."""
    rows = RideCorrection.objects.filter(activity=activity, activity_version=activity.version, kind__in=PISTE_KINDS)
    return {state["lap_index"] for states in rows.values_list("before", "after") for state in states if state}


def _run_line(lap):
    """The stored line of a run, which stops short of its last sample, with where the run ends."""
    coords = list(lap.geom.coords)
    if coords[-1] != lap.end_position.coords:
        coords.append(lap.end_position.coords)
    return LineString(coords, srid=4326)


def _match_run(parser, lap, line):
    """Make the run's piste rides those the parser finds on it; a ride that is found again stays as it is."""
    # As a fresh parse does: the stored line has to cover a piste, the whole run to follow it
    _, found = parser._pistes_of_run(lap, lap.geom, line)
    stored = list(PisteRide.objects.filter(lap=lap))
    wanted = {piste.pk for piste in found}
    PisteRide.objects.filter(pk__in=[ride.pk for ride in stored if ride.piste_id not in wanted]).delete()
    held = {ride.piste_id for ride in stored}
    added = [piste for piste in found if piste.pk not in held]
    if not added:
        return

    srid = utm_srid(line.centroid)
    run = line.transform(srid, clone=True)
    points = _even_points(shapely.LineString(run.coords), PISTE_COMPARE_STEP_METERS)
    duration = lap_end(lap) - lap.start_time
    rides = []
    for piste in added:
        piste_line = shapely.LineString(piste.geom.transform(srid, clone=True).coords)
        # Timed by how far along the run the piste is first near
        first = int(np.argmax(shapely.dwithin(points, piste_line, parser.config.PISTE_BUFFER_METERS)))
        timestamp = lap.start_time + duration * (first / max(len(points) - 1, 1))
        rides.append(PisteRide(lap=lap, piste=piste, timestamp=timestamp))
    PisteRide.objects.bulk_create(rides)


def _move_lift_rides(activity, touched, box):
    """Move rides on a lift that was redrawn to the new one: by its id it would count as never ridden."""
    rides = list(LiftRide.objects.filter(lap__activity=activity).exclude(lap__lap_index__in=touched))
    moves = history.replacements({ride.aerialway_id for ride in rides}, box)
    for ride in rides:
        if ride.aerialway_id in moves:
            ride.aerialway_id = moves[ride.aerialway_id]
            ride.save(update_fields=["aerialway"])
