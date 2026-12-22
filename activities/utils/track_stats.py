"""Distance, vertical and average speed of a run and of a day. Every import path stores these figures."""

from typing import Any, Dict, Iterable, Optional, Sequence, Tuple

import numpy as np

SMOOTHING_WINDOW = 5  # samples
# Smoothed altitude has to leave a band of +/- this many metres to count, so a change of direction counts from twice that
ALTITUDE_HYSTERESIS_M = 5

Span = Tuple[int, int]  # first and last sample of a lap, both included


def smooth_altitude(alt: Sequence[float], window: int = SMOOTHING_WINDOW) -> np.ndarray:
    """Centred moving mean over ``window`` (odd) samples; the first and last value are repeated at the edges."""
    padded = np.pad(np.asarray(alt, dtype=float), window // 2, mode="edge")
    return np.convolve(padded, np.ones(window) / window, mode="valid")


def vertical(alt: Optional[Sequence[float]]) -> Tuple[Optional[float], Optional[float]]:
    """
    (ascent, descent) in metres of raw altitude samples, (None, None) without any.

    Each climb or drop is measured between its extremes, so ignoring small wiggles costs no height at a summit
    or in a valley.
    """
    if alt is None or len(alt) == 0:
        return None, None
    values = smooth_altitude(alt).tolist()
    reversal = 2 * ALTITUDE_HYSTERESIS_M
    ascent = descent = 0.0
    low = high = values[0]
    direction = 0  # 1 climbing, -1 dropping, 0 not known yet
    for value in values:
        # While climbing, low is where the climb began and high the top so far; while dropping, the reverse
        if direction >= 0:
            high = max(high, value)
        if direction <= 0:
            low = min(low, value)
        if direction >= 0 and high - value >= reversal:
            if direction:
                ascent += high - low
            direction, low = -1, value
        elif direction <= 0 and value - low >= reversal:
            if direction:
                descent += high - low
            direction, high = 1, value
    if direction > 0:
        ascent += high - low
    elif direction < 0:
        descent += high - low
    return ascent, descent


def day_vertical(alt: Optional[Sequence[float]], laps: Iterable[Span]) -> Tuple[Optional[float], Optional[float]]:
    """(ascent, descent) of a day: climbed over the whole track (mostly on lifts), descended inside the laps."""
    ascent, descent = vertical(alt)
    laps = list(laps)
    if laps and descent is not None:
        descent = sum(vertical(alt[start : end + 1])[1] for start, end in laps)
    return ascent, descent


def _distance_and_seconds(streams: Dict[str, Any], start: int, end: int) -> Tuple[float, float]:
    distance, time = streams["distance"].data, streams["time"].data
    return distance[end] - distance[start], time[end] - time[start]


def altitude_data(streams: Dict[str, Any]) -> Optional[Sequence[float]]:
    """The altitude samples, or None if the recording has none."""
    stream = streams.get("altitude")
    return stream.data if stream else None


def lap_figures(streams: Dict[str, Any], start: int, end: int) -> Dict[str, Optional[float]]:
    """Figures of the samples ``start`` to ``end`` (included), keyed by model field name."""
    distance, seconds = _distance_and_seconds(streams, start, end)
    alt = altitude_data(streams)
    ascent, descent = vertical(alt[start : end + 1] if alt is not None else None)
    return {
        "total_distance": distance,
        "total_ascent": ascent,
        "total_descent": descent,
        "avg_speed": distance / seconds if seconds else None,
    }


def day_figures(streams: Dict[str, Any], laps: Iterable[Span]) -> Dict[str, Optional[float]]:
    """
    Figures of a day, keyed by model field name.

    Distance and average speed cover the laps only, breaks inside a lap included. Without laps they cover the
    whole track.
    """
    laps = list(laps)
    spans = laps or [(0, len(streams["time"].data) - 1)]
    parts = [_distance_and_seconds(streams, start, end) for start, end in spans]
    distance, seconds = (sum(values) for values in zip(*parts))
    ascent, descent = day_vertical(altitude_data(streams), laps)
    return {
        "total_distance": distance,
        "total_ascent": ascent,
        "total_descent": descent,
        "avg_speed": distance / seconds if seconds else None,
    }
