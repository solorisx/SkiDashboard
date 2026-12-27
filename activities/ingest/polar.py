"""Polar's training sessions as ``Track`` (ADR-0019). No database, no requests.

What Polar's answers look like is known here and nowhere else (tried in solorisx/slopelog-planning#648):

- the plain list names the sport, of the session and of its exercises. With several sports the two differ
- start and stop, also of a route, are local time; UTC is that minus the offset in minutes. No offset means that it is
  unknown, not zero: such a session is left out
- the feature ``routes`` brings the points, each with milliseconds since the start of its route, the first without
- heights are whole metres, without gaps. Not yet seen from a real watch (solorisx/slopelog-planning#656)
- the average and highest heart rate can be missing at the session
- a list covers at most 90 days, the end not counted, and reaches back ten years
"""

from __future__ import annotations

import gzip
import json
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from activities.sport_types import ALPINE_SKI, SNOWBOARD

from .files import (
    CREATOR_MAX_LENGTH,
    MAX_DURATION,
    MAX_HEART_RATE,
    MAX_POINTS,
    MSG_BAD_TIME,
    MSG_NO_POINTS,
    MSG_TOO_FEW_POINTS,
    MSG_TOO_LONG,
    MSG_TOO_MANY_POINTS,
    FileParseError,
    _clean,
    _fill_missing_elevation,
    gunzip_capped,
)
from .track import Track, TrackPoint

PROVIDER = "polar"
# Polar's sport id to the activity type. Telemark (112) and backcountry (113) stay out
SPORTS = {"7": ALPINE_SKI, "22": SNOWBOARD}
# What to ask for besides the plain list, to read a track
FEATURES = ("routes",)

DATA_VERSION = 1  # of ``StoredTrack.data``
ID_MAX_LENGTH = 64  # ActivitySource.external_id
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
MILLISECOND = timedelta(milliseconds=1)
YEARS = range(1970, 2100)  # of a session; far from what a date can hold


@dataclass(frozen=True)
class Session:
    """A ski session of the plain list."""

    id: str
    start: datetime  # UTC, like ``end``
    end: datetime
    day: date  # the day to ask Polar for


def _id(session) -> str | None:
    return session.identifier.id if session.identifier else None


def _sport(exercise, session) -> str | None:
    """The activity type of an exercise, or of the session if the exercise names no sport. None: not skied."""
    sport = exercise.sport or session.sport
    return SPORTS.get(sport.id) if sport else None


def _utc(local: datetime, *owners) -> datetime | None:
    """``local`` in UTC, by the offset of the first of ``owners`` that has one. None if none has."""
    if local.tzinfo is not None:
        return local.astimezone(timezone.utc)
    offsets = (owner.timezone_offset_minutes for owner in owners)
    offset = next((offset for offset in offsets if offset is not None), None)
    if offset is None:
        return None
    return local.replace(tzinfo=timezone.utc) - timedelta(minutes=offset)


def listed(sessions) -> list[Session]:
    """The ski sessions of a plain list, newest first. One without a usable id or time is left out."""
    found = {}
    for session in sessions:
        session_id = _id(session)
        if not session_id or len(session_id) > ID_MAX_LENGTH or not session_id.isprintable():
            continue
        if not any(_sport(exercise, session) for exercise in session.exercises or [session]):
            continue
        try:
            start = _utc(session.start_time, session, *session.exercises)
            if start is None:
                continue
            if session.stop_time:
                end = _utc(session.stop_time, session, *session.exercises)
            else:
                end = start + timedelta(milliseconds=session.duration_millis or 0)
            if end is None:
                continue
        except OverflowError:
            continue
        if start.year not in YEARS or end - start > MAX_DURATION:
            continue
        found[session_id] = Session(session_id, start, max(start, end), session.start_time.date())
    return sorted(found.values(), key=lambda session: session.start, reverse=True)


def read(sessions, session_id: str) -> Track:
    """The track of the session ``session_id``: its ski exercises by time, from a list with ``FEATURES``.

    Raises ``FileParseError`` if there is no usable one, by the limits for files.
    """
    session = next((session for session in sessions if _id(session) == session_id), None)
    if session is None:
        raise FileParseError(MSG_NO_POINTS)
    track = Track(provider=PROVIDER, external_id=session_id)
    try:
        legs = sorted(_legs(session), key=lambda leg: leg[0])
        if sum(len(points) for _, points, _ in legs) > MAX_POINTS:
            raise FileParseError(MSG_TOO_MANY_POINTS)
        for start, points, _ in legs:
            _add_points(track, start, points)
    except OverflowError as exc:
        raise FileParseError(MSG_BAD_TIME) from exc
    if len(track) < 2:
        raise FileParseError(MSG_TOO_FEW_POINTS)
    _fill_missing_elevation(track)

    track.sport_type = legs[0][2]
    model = _clean(session.product.model_name or "", CREATOR_MAX_LENGTH) if session.product else None
    if model and not model.lower().startswith("polar"):
        model = f"Polar {model}"[:CREATOR_MAX_LENGTH]
    track.device = {"creator": model or "Polar"}
    if all(_sport(exercise, session) for exercise in session.exercises):
        # Else they are also of the other sport
        track.avg_heart_rate = _heart_rate(session.hr_avg)
        track.max_heart_rate = _heart_rate(session.hr_max)
    return track


def _legs(session):
    """``(start, points, activity type)`` of each ski exercise with a route."""
    for exercise in session.exercises:
        sport = _sport(exercise, session)
        route = exercise.routes.route if exercise.routes else None
        if sport and route and route.way_points:
            # Not the session's start: the exercise may be a later one of several
            local = route.start_time or exercise.start_time
            # By any offset of the session, as ``listed``
            if local and (start := _utc(local, exercise, session, *session.exercises)):
                yield start, route.way_points, sport


def _add_points(track: Track, start: datetime, points) -> None:
    """Add what has a position and a later time than the point before."""
    since = round((start - EPOCH) / MILLISECOND)  # whole milliseconds, as they are stored
    for number, point in enumerate(points):
        lat, lon = point.latitude, point.longitude
        elapsed = 0 if number == 0 and point.elapsed_millis is None else point.elapsed_millis
        if elapsed is None or lat is None or lon is None or not (abs(lat) <= 90 and abs(lon) <= 180):
            continue
        # To the centimetre: more digits are noise, and twice the size once stored
        lat, lon = round(lat, 7), round(lon, 7)
        if not lat and not lon:  # no position
            continue
        height = point.altitude
        height = round(height, 2) if height is not None and math.isfinite(height) else None
        time = EPOCH + (since + elapsed) * MILLISECOND
        if track.points and time - track.start_time > MAX_DURATION:
            raise FileParseError(MSG_TOO_LONG)
        track.extend([TrackPoint(time=time, lat=lat, lon=lon, altitude=height)])


def _heart_rate(value) -> int | None:
    return value if value is not None and 0 < value <= MAX_HEART_RATE else None


def pack(track: Track) -> bytes:
    """The points for ``StoredTrack.data``, as gzipped JSON: ``{"version": 1, "points": [[time, lat, lon, height], ...]}``.

    ``time`` is in milliseconds since 1970-01-01 00:00 UTC, ``lat`` and ``lon`` in degrees (WGS84), ``height`` in
    metres. Another layout needs another ``DATA_VERSION``.
    """
    points = [[(p.time - EPOCH) // MILLISECOND, p.lat, p.lon, p.altitude] for p in track.points]
    return gzip.compress(json.dumps({"version": DATA_VERSION, "points": points}, separators=(",", ":")).encode())


def unpack(stored) -> Track:
    """The track of a ``StoredTrack``, as ``read`` returned it."""
    data = json.loads(gunzip_capped(bytes(stored.data)))
    if data["version"] != DATA_VERSION:
        raise ValueError("Unknown version of a stored track")
    return Track(
        provider=PROVIDER,
        external_id=stored.source.external_id,
        points=[TrackPoint(EPOCH + ms * MILLISECOND, lat, lon, height) for ms, lat, lon, height in data["points"]],
        sport_type=stored.sport_type,
        device={"creator": stored.device_name},
        avg_heart_rate=stored.avg_heart_rate,
        max_heart_rate=stored.max_heart_rate,
    )
