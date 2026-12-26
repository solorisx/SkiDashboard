"""Laps that the recording missed and the user added. No ``Lap`` row holds one: only its rides, on a neighbouring run.

An added lap is all rides of a run in one minute that lies wholly before the run's start or after its end, with at
least one piste that the user added along with a lift for that minute (``PISTE_ADD`` and ``LIFT_ADD`` rows of the
correction log, read for display only). Every other ride is the run's own, so that a day on which the user added no lap
is shown as its rides alone say: also a piste that was added to a run and whose ways were stamped past its end.
"""

from datetime import datetime, timedelta


def added_pistes(rows):
    """``rows`` of the log as (activity id, kind, ride id, after). Returns a test for a piste ride, given as
    (activity id, ride id, time): whether the user added it, and a lift for its minute.
    """
    pistes, lift_minutes = set(), set()
    for activity, kind, ride_id, after in rows:
        if kind == "piste_add":
            pistes.add(ride_id)
        elif kind == "lift_add" and after:
            lift_minutes.add((activity, minute_of(datetime.fromisoformat(after["timestamp"]))))
    return lambda activity, ride_id, time: ride_id in pistes and (activity, minute_of(time)) in lift_minutes


def minute_of(time):
    return time.replace(second=0, microsecond=0)


def lap_keys(lifts, pistes):
    """(a key per lift ride, a key per piste ride): the lap id, or (lap id, minute) for a ride of an added lap.

    A lift ride is given as (lap id, start of the run, its end or None, its elapsed time, time of the ride), a piste
    ride with a sixth value: the answer of ``added_pistes``.
    """
    lifts, pistes = list(lifts), list(pistes)
    rides = [[(ride[0], _minute_outside(*ride[1:5])) for ride in kind] for kind in (lifts, pistes)]
    added = {key for key, ride in zip(rides[1], pistes) if key[1] and ride[5]}
    return tuple([key if key in added else key[0] for key in kind] for kind in rides)


def _minute_outside(start, end, elapsed, timestamp):
    """The ride's minute if it lies wholly before the start or after the end of its run, else None."""
    minute = minute_of(timestamp)
    if minute + timedelta(minutes=1) <= start or minute > (end or start + elapsed):
        return minute
    return None
