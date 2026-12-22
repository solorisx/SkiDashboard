"""FIT file adapter: turn an uploaded FIT file into a canonical ``Track`` (ADR-0001, option B).

Untrusted binary input. Pure functions only: no DB, no network.
"""

from __future__ import annotations

import hashlib
import io
import logging
import math
from dataclasses import replace
from datetime import datetime
from typing import Optional, Union

import fitdecode
from celery.exceptions import SoftTimeLimitExceeded

from .files import (
    CREATOR_MAX_LENGTH,
    MAX_DURATION,
    MAX_FILE_BYTES,
    MAX_HEART_RATE,
    MAX_POINTS,
    MSG_BAD_COORDINATES,
    MSG_NO_POINTS,
    MSG_NO_TIME,
    MSG_TOO_FEW_POINTS,
    MSG_TOO_LARGE,
    MSG_TOO_LONG,
    MSG_TOO_MANY_POINTS,
    SPORT_TYPE_MAX_LENGTH,
    FileParseError,
    _clean,
    _fill_missing_elevation,
)
from .track import Track, TrackPoint

logger = logging.getLogger(__name__)

MAX_FIT_MESSAGES = 1_000_000  # everything the reader yields: headers, definitions, data, CRCs
MAX_FIT_FIELDS = 4_000_000  # decoded fields over all data messages: decode time grows with these
SEMICIRCLE_DEGREES = 180.0 / 2**31

MSG_BAD_FIT = "The file is not a valid FIT file."
MSG_TOO_MANY_MESSAGES = "The file contains too many messages."


def _number(message: fitdecode.FitDataMessage, *names: str) -> Optional[float]:
    """The first finite number among the named fields, in order of preference."""
    for name in names:
        # A name can occur twice: the field itself, and a copy the decoder derives from a smaller field
        # (e.g. enhanced_altitude from altitude). The recorded one has a definition and goes first.
        derived = None
        for field in message.get_fields(name):
            if isinstance(field.value, (int, float)) and math.isfinite(field.value):
                if field.field_def is not None:
                    return field.value
                derived = field.value
        if derived is not None:
            return derived
    return None


def _text(message: fitdecode.FitDataMessage, name: str) -> Optional[str]:
    """A field as text: the profile's enum name, or the number if it has none."""
    value = message.get_value(name, fallback=None)
    return str(value) if isinstance(value, (str, int)) else None


class _Reader:
    """Collects the track from the decoded messages, enforcing limits as they arrive."""

    def __init__(self, track: Track) -> None:
        self.track = track
        self.records = 0
        self.has_time = False
        self._seen_file_id = False

    def message(self, message: fitdecode.FitDataMessage) -> None:
        if message.name == "record":
            self._record(message)
        elif message.name == "session" and self.track.sport_type is None:
            sport = _text(message, "sport")
            self.track.sport_type = _clean(sport, SPORT_TYPE_MAX_LENGTH) if sport else None
        elif message.name == "file_id" and not self._seen_file_id:
            self._seen_file_id = True
            # Manufacturer and product only: never the serial number
            parts = [_text(message, name) for name in ("manufacturer", "product")]
            creator = _clean(" ".join(part for part in parts if part), CREATOR_MAX_LENGTH)
            self.track.device = {"creator": creator} if creator else {}

    def _record(self, message: fitdecode.FitDataMessage) -> None:
        self.records += 1
        if self.records > MAX_POINTS:
            raise FileParseError(MSG_TOO_MANY_POINTS)

        # A device-relative timestamp (seconds since power on) stays a plain int
        timestamp: Union[datetime, int, None] = message.get_value("timestamp", fallback=None)
        if not isinstance(timestamp, datetime):
            return
        self.has_time = True

        lat = _number(message, "position_lat")
        lon = _number(message, "position_long")
        if lat is None or lon is None:
            return
        lat, lon = lat * SEMICIRCLE_DEGREES, lon * SEMICIRCLE_DEGREES
        if not -90.0 <= lat <= 90.0 or not -180.0 <= lon <= 180.0:
            raise FileParseError(MSG_BAD_COORDINATES)
        if self.track.points and timestamp - self.track.start_time > MAX_DURATION:
            raise FileParseError(MSG_TOO_LONG)

        heart_rate = _number(message, "heart_rate")
        self.track.extend(
            [
                TrackPoint(
                    time=timestamp,
                    lat=lat,
                    lon=lon,
                    altitude=_number(message, "enhanced_altitude", "altitude"),
                    distance=_number(message, "distance"),
                    speed=_number(message, "enhanced_speed", "speed"),
                    heart_rate=int(heart_rate) if heart_rate and 0 < heart_rate <= MAX_HEART_RATE else None,
                )
            ]
        )


def _check_definition(definition: fitdecode.FitDefinitionMessage) -> None:
    """Refuse a repeated field number: the format forbids it, and it makes later messages very slow to decode.

    The definition is checked before any data message that uses it is decoded.
    """
    numbers = [field.def_num for field in definition.field_defs]
    if len(numbers) != len(set(numbers)):
        raise FileParseError(MSG_BAD_FIT)


def _decode(data: bytes, reader: _Reader) -> None:
    # Field-size mismatches are common in real files (fitdecode#13), so only CRC errors are strict
    with fitdecode.FitReader(
        io.BytesIO(data), check_crc=fitdecode.CrcCheck.RAISE, error_handling=fitdecode.ErrorHandling.IGNORE
    ) as frames:
        fields = 0
        for count, frame in enumerate(frames, start=1):
            if count > MAX_FIT_MESSAGES:
                raise FileParseError(MSG_TOO_MANY_MESSAGES)
            if frame.frame_type == fitdecode.FIT_FRAME_DEFINITION:
                _check_definition(frame)
            elif frame.frame_type == fitdecode.FIT_FRAME_DATA:
                fields += len(frame.fields)
                if fields > MAX_FIT_FIELDS:
                    raise FileParseError(MSG_TOO_MANY_MESSAGES)
                reader.message(frame)


def _drop_unusable_distance(track: Track) -> None:
    """Distance is only useful if every point has one and it never goes down."""
    distances = [p.distance for p in track.points]
    if any(d is None for d in distances) or any(b < a for a, b in zip(distances, distances[1:])):
        track.points = [replace(p, distance=None) for p in track.points]


def parse_fit(data: bytes) -> Track:
    """Parse an untrusted FIT file (or chain of files) into a ``Track`` that ``track_to_streams()`` accepts.

    Raises ``FileParseError`` (fixed, user-safe message; the original error is chained) for anything
    unusable. Limits: ``MAX_FILE_BYTES`` before decoding; ``MAX_FIT_MESSAGES``, ``MAX_FIT_FIELDS``,
    ``MAX_POINTS`` records and ``MAX_DURATION`` while reading.
    """
    if len(data) > MAX_FILE_BYTES:
        raise FileParseError(MSG_TOO_LARGE)

    track = Track(provider="file", external_id=hashlib.sha256(data).hexdigest())
    reader = _Reader(track)
    try:
        _decode(data, reader)
    except (FileParseError, SoftTimeLimitExceeded):
        raise
    except Exception as exc:  # the decoder can fail in many ways on corrupt input
        logger.info("FIT import failed: %s", type(exc).__name__)
        raise FileParseError(MSG_BAD_FIT) from exc

    if reader.records == 0:
        raise FileParseError(MSG_NO_POINTS)
    if not reader.has_time:
        raise FileParseError(MSG_NO_TIME)
    if len(track.points) < 2:
        raise FileParseError(MSG_TOO_FEW_POINTS)

    _drop_unusable_distance(track)
    filled = _fill_missing_elevation(track)
    if filled:
        logger.info("FIT import: copied elevation from the previous point for %d of %d points", filled, len(track))
    return track
