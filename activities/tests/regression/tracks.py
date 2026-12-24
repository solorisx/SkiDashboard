"""Synthetic ski days: scripted legs over the resort, one sample every 2 s, with seeded noise."""

import math
import random
import zlib
from datetime import datetime, timedelta, timezone

from activities.ingest.track import Track, TrackPoint

from .resort import DROP_LIFT, DROP_RUN, LIFTS, PISTES, POINTS, lonlat, xy

SAMPLE_SECONDS = 2
LIFT_SPEED = 5.0  # m/s
RUN_SPEED = 10.0
HORIZONTAL_SIGMA = 4.0  # m
ALTITUDE_SIGMA = 3.0
START = datetime(2026, 1, 15, 8, 0, tzinfo=timezone.utc)


def lift(name, board=None, leave=None):
    """Ride a lift uphill, optionally boarding or leaving at one of its stations."""
    points = LIFTS[name][1]
    first = points.index(board) if board else 0
    last = points.index(leave) if leave else len(points) - 1
    return ("move", points[first : last + 1], LIFT_SPEED)


def run(name):
    return ("move", PISTES[name], RUN_SPEED)


def pause(seconds=60):
    return ("pause", seconds)


def gap(seconds):
    """The recording stops; the next leg starts wherever it starts."""
    return ("gap", seconds)


def _laps(times, *legs):
    return [leg for _ in range(times) for leg in legs]


def _alpha_down():
    return [run("Alpha Upper"), run("Alpha Valley")]


DAYS = {
    "gondola_and_chair": [
        pause(),
        lift("Alpha Gondola"),
        pause(),
        run("Ridge Traverse"),
        pause(),
        lift("Bravo East"),
        pause(),
        run("Bravo Red"),
        pause(),
    ],
    "tbar_laps": [pause(), *_laps(3, lift("Charlie T-Bar"), pause(), run("Charlie Liftline"), pause())],
    "same_lift_twice": [pause(), *_laps(2, lift("Alpha Gondola"), pause(), *_alpha_down(), pause())],
    "parallel_chairs": [
        pause(),
        lift("Alpha Gondola"),
        pause(),
        run("Ridge Traverse"),
        pause(),
        lift("Bravo West"),
        pause(),
        run("Bravo Red"),
        pause(),
        lift("Bravo West"),
        pause(),
        run("Bravo Blue"),
        pause(),
    ],
    "recording_gap": [
        pause(),
        lift("Alpha Gondola"),
        pause(),
        *_alpha_down(),
        pause(),
        lift("Alpha Gondola", leave="alpha_mid"),
        gap(600),
        run("Charlie Side"),
        pause(),
        lift("Charlie T-Bar"),
        pause(),
        run("Charlie Side"),
        pause(),
    ],
    "lift_without_stations": [pause(), *_laps(2, lift("Echo Chair"), pause(), run("Echo Run"), pause())],
    "two_areas": [
        pause(),
        lift("Alpha Gondola"),
        pause(),
        *_alpha_down(),
        pause(),
        gap(1800),
        pause(),
        *_laps(2, lift("Foxtrot Chair"), pause(), run("Foxtrot Run"), pause()),
    ],
    "start_at_top": [pause(), *_alpha_down(), pause(), lift("Alpha Gondola"), pause(), *_alpha_down(), pause()],
    "short_vertical_laps": [pause(), *_laps(4, lift("Delta Platter"), pause(), run("Delta Nursery"), pause())],
    "beside_lift_piste": [pause(), *_laps(2, lift("Charlie T-Bar"), pause(), run("Charlie Side"), pause())],
    "mid_station": [
        pause(),
        *_laps(2, lift("Alpha Gondola", board="alpha_mid"), pause(), run("Alpha Upper"), pause()),
    ],
    "lift_with_a_drop": [
        pause(),
        *_laps(2, ("move", DROP_LIFT, LIFT_SPEED), pause(), ("move", DROP_RUN, RUN_SPEED), pause()),
    ],
    "device_laps": [pause(), *_laps(2, lift("Alpha Gondola"), pause(), *_alpha_down(), pause())],
}


def _altitude(point):
    """Altitude of a named point; unnamed towers and piste bends are interpolated by the caller."""
    return POINTS[point][2] if isinstance(point, str) else None


def _vertices(points):
    """(x, y, altitude) per vertex, interpolating missing altitudes by distance along the line."""
    if all(isinstance(p, tuple) and len(p) == 3 for p in points):
        return list(points)
    xys = [xy(p) for p in points]
    along = [0.0]
    for a, b in zip(xys, xys[1:]):
        along.append(along[-1] + math.dist(a, b))
    altitudes = [_altitude(p) for p in points]
    # A piste that starts or ends beside a station takes the altitude of the nearest named point
    for end in (0, -1):
        if altitudes[end] is None:
            altitudes[end] = min(POINTS.values(), key=lambda p: math.dist(p[:2], xys[end]))[2]
    known = [i for i, a in enumerate(altitudes) if a is not None]
    for i, j in zip(known, known[1:]):
        for k in range(i + 1, j):
            share = (along[k] - along[i]) / (along[j] - along[i])
            altitudes[k] = altitudes[i] + share * (altitudes[j] - altitudes[i])
    return [(x, y, a) for (x, y), a in zip(xys, altitudes)]


def _samples(legs):
    """(seconds, x, y, altitude) without noise."""
    seconds = 0
    position = None
    for index, leg in enumerate(legs):
        if leg[0] == "gap":
            seconds += leg[1]
            position = None
        elif leg[0] == "pause":
            if position is None:  # stand where the next move starts
                following = next(later for later in legs[index:] if later[0] == "move")
                position = _vertices(following[1])[0]
            for _ in range(leg[1] // SAMPLE_SECONDS):
                yield (seconds, *position)
                seconds += SAMPLE_SECONDS
        else:
            vertices = _vertices(leg[1])
            for a, b in zip(vertices, vertices[1:]):
                steps = max(1, round(math.dist(a[:2], b[:2]) / (leg[2] * SAMPLE_SECONDS)))
                for step in range(steps):
                    position = tuple(a[n] + (b[n] - a[n]) * step / steps for n in range(3))
                    yield (seconds, *position)
                    seconds += SAMPLE_SECONDS
            position = vertices[-1]


def day(name) -> Track:
    rng = random.Random(zlib.crc32(name.encode()))
    points = []
    for seconds, x, y, altitude in _samples(DAYS[name]):
        lon, lat = lonlat(x + rng.gauss(0, HORIZONTAL_SIGMA), y + rng.gauss(0, HORIZONTAL_SIGMA))
        points.append(
            TrackPoint(
                time=START + timedelta(seconds=seconds),
                lat=lat,
                lon=lon,
                altitude=round(altitude + rng.gauss(0, ALTITUDE_SIGMA), 1),
            )
        )
    return Track(provider="file", external_id=name, points=points, timezone="Europe/Zurich")
