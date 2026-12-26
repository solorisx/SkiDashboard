"""Laps that the recording missed and the user added. No ``Lap`` row holds one: only its rides, on a neighbouring run.

An added lap is all rides of a run in one minute outside the run, before its start or after its end, with at least one
piste. Every other ride is the run's own.
"""


def lap_keys(lifts, pistes):
    """(a key per lift ride, a key per piste ride): the lap id, or (lap id, minute) for a ride of an added lap.

    A ride is given as (lap id, start of the run, its end or None, its elapsed time, time of the ride).
    """
    rides = [[(ride[0], _minute_outside(*ride[1:])) for ride in kind] for kind in (lifts, pistes)]
    added = {key for key in rides[1] if key[1]}
    return tuple([key if key in added else key[0] for key in kind] for kind in rides)


def _minute_outside(start, end, elapsed, timestamp):
    """The minute of a ride before the start or after the end of its run, else None."""
    if start <= timestamp <= (end or start + elapsed):
        return None
    return timestamp.replace(second=0, microsecond=0)
