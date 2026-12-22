"""Records manual ride corrections for analysis (ADR-0011). They are never re-applied."""

from .models import LiftRide, RideCorrection


def snapshot(ride):
    """The state of a lift or piste ride, as ids and times only."""
    is_lift = isinstance(ride, LiftRide)
    kind = "aerialway" if is_lift else "piste"
    target = getattr(ride, kind)
    data = {
        kind: target.pk,
        "way": target.way.osm_id if target.way else None,
        "timestamp": ride.timestamp.isoformat(),
    }
    if is_lift:
        data["uphill"] = ride.uphill
    data["lap_index"] = ride.lap.lap_index
    return data


def record(activity, kind, ride_id, before, after):
    """Store one correction. Call it in the transaction of the edit, with the locked ``activity``."""
    return RideCorrection.objects.create(
        activity=activity,
        kind=kind,
        ride_id=ride_id,
        before=before,
        after=after,
        activity_version=activity.version,
        parsed_on=activity.processed_on,
    )
