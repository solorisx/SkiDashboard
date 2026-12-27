"""Canonical, provider-neutral in-memory GPS track (ADR-0001, option B)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Dict, Iterable, List, Optional

EARTH_RADIUS_M = 6_371_000.0


@dataclass(frozen=True, slots=True)
class TrackPoint:
    """One GPS sample. ``time`` must be timezone-aware."""

    time: datetime
    lat: float
    lon: float
    altitude: Optional[float] = None  # metres
    distance: Optional[float] = None  # cumulative metres
    speed: Optional[float] = None  # m/s
    heart_rate: Optional[int] = None

    def __post_init__(self) -> None:
        if self.time.tzinfo is None or self.time.utcoffset() is None:
            raise ValueError("TrackPoint.time must be timezone-aware")
        if not -90.0 <= self.lat <= 90.0:
            raise ValueError(f"Latitude out of range: {self.lat}")
        if not -180.0 <= self.lon <= 180.0:
            raise ValueError(f"Longitude out of range: {self.lon}")


def _check_not_backwards(points: Iterable[TrackPoint], previous: Optional[datetime] = None) -> None:
    for point in points:
        if previous is not None and point.time < previous:
            raise ValueError("Track point times must not go backwards")
        previous = point.time


@dataclass
class Track:
    """A GPS track from any source. The only input the parser will accept."""

    provider: str
    external_id: Optional[str]
    points: List[TrackPoint] = field(default_factory=list)
    name: Optional[str] = None
    sport_type: Optional[str] = None
    timezone: Optional[str] = None  # IANA name
    device: Dict[str, Any] = field(default_factory=dict)
    # Of the whole recording, from a source that has none per point. They win over those of the points
    avg_heart_rate: Optional[int] = None
    max_heart_rate: Optional[int] = None

    def __post_init__(self) -> None:
        self.points = list(self.points)
        _check_not_backwards(self.points)

    def __len__(self) -> int:
        return len(self.points)

    @property
    def start_time(self) -> Optional[datetime]:
        return self.points[0].time if self.points else None

    @property
    def end_time(self) -> Optional[datetime]:
        return self.points[-1].time if self.points else None

    @property
    def duration(self) -> Optional[timedelta]:
        if not self.points:
            return None
        return self.points[-1].time - self.points[0].time

    def extend(self, points: Iterable[TrackPoint]) -> int:
        """Append a batch of points (live use) and return how many were added.

        Points at or before the current last point are dropped silently (retried batches).
        Anything else invalid raises ``ValueError`` and leaves the track unchanged.
        """
        last_time = self.end_time
        fresh = [p for p in points if last_time is None or p.time > last_time]
        _check_not_backwards(fresh)
        self.points.extend(fresh)
        return len(fresh)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


def track_to_streams(track: Track) -> Dict[str, SimpleNamespace]:
    """Shim: build the stream dict the parser reads (``streams[key].data``).

    Raises ``ValueError`` for fewer than 2 points or any point without altitude.
    """
    points = track.points
    if len(points) < 2:
        raise ValueError("A track needs at least 2 points")
    if any(p.altitude is None for p in points):
        raise ValueError("Every point needs an altitude")

    start = points[0].time
    if all(p.distance is not None for p in points):
        distance = [p.distance for p in points]
    else:
        distance = [0.0]
        for prev, cur in zip(points, points[1:]):
            distance.append(distance[-1] + haversine_m(prev.lat, prev.lon, cur.lat, cur.lon))

    streams = {
        "time": SimpleNamespace(data=[(p.time - start).total_seconds() for p in points]),
        "latlng": SimpleNamespace(data=[[p.lat, p.lon] for p in points]),
        "distance": SimpleNamespace(data=distance),
        "altitude": SimpleNamespace(data=[p.altitude for p in points]),
    }
    # Optional sensor streams, only when complete
    for key, attribute in (("velocity_smooth", "speed"), ("heartrate", "heart_rate")):
        values = [getattr(p, attribute) for p in points]
        if all(value is not None for value in values):
            streams[key] = SimpleNamespace(data=values)
    return streams
