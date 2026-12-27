"""File adapters: turn an uploaded file into a canonical ``Track`` (ADR-0001, option B).

Everything here handles untrusted input. Pure functions only: no DB, no network, stdlib XML only.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import xml.etree.ElementTree as ET
import zlib
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from .track import Track, TrackPoint

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_POINTS = 100_000
MAX_DURATION = timedelta(hours=48)

GPX_NAMESPACES = ("http://www.topografix.com/GPX/1/1", "http://www.topografix.com/GPX/1/0")
NAME_MAX_LENGTH = 100  # Activity.name
SPORT_TYPE_MAX_LENGTH = 100
CREATOR_MAX_LENGTH = 255
MAX_ELEMENT_DEPTH = 64
MAX_TEXT_CHARS = 4096  # per collected text element; far above any real value
MAX_HEART_RATE = 300

# GPX never needs a DTD, so any of these (in any encoding expat accepts) is rejected up front.
_FORBIDDEN_MARKERS = (b"<!DOCTYPE", b"<!ENTITY")
_MARKER_ENCODINGS = ("utf-8", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be")
_FORBIDDEN_BYTE_PATTERNS = tuple(
    marker.decode("ascii").encode(encoding) for marker in _FORBIDDEN_MARKERS for encoding in _MARKER_ENCODINGS
)

# Fixed, user-safe messages: never include file content or library exception text.
MSG_TOO_LARGE = "The file is too large."
MSG_FORBIDDEN_DECLARATION = "The file contains an unsupported XML declaration."
MSG_MALFORMED = "The file is not valid XML."
MSG_NOT_GPX = "The file is not a GPX 1.0 or 1.1 file."
MSG_TOO_MANY_POINTS = "The file contains too many track points."
MSG_TOO_LONG = "The recording is too long."
MSG_TOO_DEEP = "The file is nested too deeply."
MSG_BAD_COORDINATES = "A track point has invalid coordinates."
MSG_BAD_ELEVATION = "A track point has an invalid elevation."
MSG_NO_TIME = "A track point has no time."
MSG_BAD_TIME = "A track point has an invalid time."
MSG_NO_POINTS = "The file contains no track points."
MSG_TOO_FEW_POINTS = "The file needs at least 2 track points with increasing times."
MSG_NO_ELEVATION = "The file contains no elevation data."


class FileParseError(ValueError):
    """An uploaded file could not be turned into a Track. The message is safe to show to the user."""


ZEROS = re.compile(rb"\0*")


def gunzip_capped(data: bytes) -> Optional[bytes]:
    """Decompress a gzip file, all its members, without ever holding more than the file limit.

    None if it is incomplete or too big; ``zlib.error`` if it is damaged or other bytes than zeros follow it.
    """
    # Not gzip.GzipFile: since Python 3.12 it takes seconds for a file of very many small members
    view, start, parts, room = memoryview(data), 0, [], MAX_FILE_BYTES + 1
    while start == 0 or start < len(view):
        member = zlib.decompressobj(wbits=31)
        while not member.eof:
            sent = view[start : start + 16384]
            if not sent:
                return None
            part = member.decompress(sent, room)
            start += len(sent) - len(member.unused_data)
            room -= len(part)
            if not room:
                return None
            parts.append(part)
        start = ZEROS.match(data, start).end()  # padding after a member
    return b"".join(parts)


def _local(tag: str) -> str:
    return tag.rpartition("}")[2]


def _parse_float(raw: Optional[str], message: str) -> float:
    if raw is None:
        raise FileParseError(message)
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise FileParseError(message) from exc
    if not math.isfinite(value):
        raise FileParseError(message)
    return value


def _parse_time(raw: str) -> datetime:
    """ISO 8601; no offset means UTC. Always returns an aware UTC datetime."""
    try:
        parsed = datetime.fromisoformat(raw.strip())
    except ValueError as exc:
        raise FileParseError(MSG_BAD_TIME) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _parse_heart_rate(raw: str) -> Optional[int]:
    """Heart rate is optional extra data: an unusable value is ignored rather than failing the file."""
    try:
        value = int(float(raw.strip()))
    except (ValueError, OverflowError):
        return None
    return value if 0 < value <= MAX_HEART_RATE else None


def _clean(text: str, max_length: int) -> Optional[str]:
    text = text.strip()[:max_length].strip()
    return text or None


class _GpxTarget:
    """Event-driven XML target: no tree is built, and limits are enforced while reading."""

    def __init__(self, track: Track) -> None:
        self.track = track
        self.creator: Optional[str] = None
        self.seen_points = 0
        self.dropped_points = 0
        self.trk_name: Optional[str] = None
        self.metadata_name: Optional[str] = None
        self.sport_type: Optional[str] = None
        self._saw_trk_name = False
        self._saw_trk_type = False
        self._ns: Optional[str] = None
        self._stack: List[str] = []
        self._point: Optional[Dict] = None
        self._collect: Optional[str] = None
        self._collect_depth = 0
        self._buffer: List[str] = []
        self._buffer_len = 0

    def _label(self, tag: str) -> str:
        """Local name for elements in the root's namespace, '?'-prefixed local name for any other."""
        local = _local(tag)
        return local if tag.startswith("{" + (self._ns or "") + "}") else "?" + local

    def _path(self) -> str:
        return "/".join(self._label(tag) for tag in self._stack)

    def start(self, tag: str, attrib: Dict[str, str]) -> None:
        if len(self._stack) >= MAX_ELEMENT_DEPTH:
            raise FileParseError(MSG_TOO_DEEP)
        if not self._stack:
            namespace, _, local = tag.rpartition("}")
            namespace = namespace.lstrip("{")
            if local != "gpx" or namespace not in GPX_NAMESPACES:
                raise FileParseError(MSG_NOT_GPX)
            self._ns = namespace
            self.creator = attrib.get("creator")
        self._stack.append(tag)
        path = self._path()

        if self._collect is not None:
            return  # nested element inside a text element: its text is ignored (see data())

        if path == "gpx/trk/trkseg/trkpt":
            self._start_point(attrib)
        elif self._point is not None and path in ("gpx/trk/trkseg/trkpt/ele", "gpx/trk/trkseg/trkpt/time"):
            self._begin_collect(_local(tag))
        elif self._point is not None and self._is_heart_rate_path(path):
            self._begin_collect("hr")
        elif path == "gpx/trk/name" and not self._saw_trk_name:
            self._begin_collect("trk_name")
        elif path == "gpx/trk/type" and not self._saw_trk_type:
            self._begin_collect("trk_type")
        elif path == "gpx/metadata/name" and self.metadata_name is None:
            self._begin_collect("metadata_name")

    @staticmethod
    def _is_heart_rate_path(path: str) -> bool:
        parts = path.split("/")
        return (
            len(parts) == 7
            and parts[:5] == ["gpx", "trk", "trkseg", "trkpt", "extensions"]
            and parts[5].startswith("?")
            and parts[5].endswith("TrackPointExtension")
            and parts[6] == "?hr"
        )

    def _start_point(self, attrib: Dict[str, str]) -> None:
        self.seen_points += 1
        if self.seen_points > MAX_POINTS:
            raise FileParseError(MSG_TOO_MANY_POINTS)
        lat = _parse_float(attrib.get("lat"), MSG_BAD_COORDINATES)
        lon = _parse_float(attrib.get("lon"), MSG_BAD_COORDINATES)
        if not -90.0 <= lat <= 90.0 or not -180.0 <= lon <= 180.0:
            raise FileParseError(MSG_BAD_COORDINATES)
        self._point = {"lat": lat, "lon": lon, "ele": None, "time": None, "hr": None}

    def _begin_collect(self, key: str) -> None:
        self._collect = key
        self._collect_depth = len(self._stack)
        self._buffer = []
        self._buffer_len = 0

    def data(self, text: str) -> None:
        if self._collect is None or len(self._stack) != self._collect_depth:
            return
        if self._buffer_len < MAX_TEXT_CHARS:
            self._buffer.append(text[: MAX_TEXT_CHARS - self._buffer_len])
            self._buffer_len += len(self._buffer[-1])

    def end(self, tag: str) -> None:
        if self._collect is not None and len(self._stack) == self._collect_depth:
            self._finish_collect("".join(self._buffer))
            self._collect = None
        if self._point is not None and self._path() == "gpx/trk/trkseg/trkpt":
            self._finish_point()
        self._stack.pop()

    def _finish_collect(self, text: str) -> None:
        key = self._collect
        if key == "ele":
            self._point["ele"] = _parse_float(text, MSG_BAD_ELEVATION)
        elif key == "time":
            self._point["time"] = _parse_time(text)
        elif key == "hr":
            self._point["hr"] = _parse_heart_rate(text)
        elif key == "trk_name":
            self._saw_trk_name = True
            self.trk_name = _clean(text, NAME_MAX_LENGTH)
        elif key == "trk_type":
            self._saw_trk_type = True
            self.sport_type = _clean(text, SPORT_TYPE_MAX_LENGTH)
        elif key == "metadata_name":
            self.metadata_name = _clean(text, NAME_MAX_LENGTH)

    def _finish_point(self) -> None:
        raw, self._point = self._point, None
        if raw["time"] is None:
            raise FileParseError(MSG_NO_TIME)
        point = TrackPoint(time=raw["time"], lat=raw["lat"], lon=raw["lon"], altitude=raw["ele"], heart_rate=raw["hr"])
        if self.track.points and point.time - self.track.start_time > MAX_DURATION:
            raise FileParseError(MSG_TOO_LONG)
        # One point at a time: duplicate or backward times are dropped silently by Track.extend.
        if not self.track.extend([point]):
            self.dropped_points += 1

    def doctype(self, *_args) -> None:
        # Defence in depth for encodings the byte check cannot see: any DTD (and so any ENTITY) is refused.
        raise FileParseError(MSG_FORBIDDEN_DECLARATION)

    def close(self) -> None:
        return None


def _fill_missing_elevation(track: Track) -> int:
    """Copy elevation from the nearest earlier point; leading gaps take the first known value.

    A fallback, not interpolation. Returns how many points were filled.
    """
    points = track.points
    first_known = next((p.altitude for p in points if p.altitude is not None), None)
    if first_known is None:
        raise FileParseError(MSG_NO_ELEVATION)
    filled = 0
    last = first_known
    for index, point in enumerate(points):
        if point.altitude is None:
            points[index] = replace(point, altitude=last)
            filled += 1
        else:
            last = point.altitude
    return filled


def parse_gpx(data: bytes) -> Track:
    """Parse an untrusted GPX 1.0/1.1 file into a ``Track`` that ``track_to_streams()`` accepts.

    Raises ``FileParseError`` (fixed, user-safe message; the original error is chained) for anything
    unusable. Limits: ``MAX_FILE_BYTES`` before parsing, ``MAX_POINTS`` while reading, no DTD at all.
    """
    if len(data) > MAX_FILE_BYTES:
        raise FileParseError(MSG_TOO_LARGE)
    if any(pattern in data for pattern in _FORBIDDEN_BYTE_PATTERNS):
        raise FileParseError(MSG_FORBIDDEN_DECLARATION)

    track = Track(provider="file", external_id=hashlib.sha256(data).hexdigest())
    target = _GpxTarget(track)
    parser = ET.XMLParser(target=target)
    try:
        parser.feed(data)
        parser.close()
    except FileParseError:
        raise
    except (ET.ParseError, ValueError, LookupError) as exc:  # ValueError covers UnicodeError
        raise FileParseError(MSG_MALFORMED) from exc

    if target.seen_points == 0:
        raise FileParseError(MSG_NO_POINTS)
    if len(track.points) < 2:
        raise FileParseError(MSG_TOO_FEW_POINTS)

    filled = _fill_missing_elevation(track)
    if filled:
        logger.info("GPX import: copied elevation from the previous point for %d of %d points", filled, len(track))

    track.name = target.trk_name or target.metadata_name
    track.sport_type = target.sport_type
    track.device = {"creator": target.creator[:CREATOR_MAX_LENGTH]} if target.creator else {}
    track.timezone = None
    return track


def parse_activity_file(data: bytes) -> Track:
    """Parse an uploaded file with the parser its content calls for: FIT by its header, else GPX."""
    if data[:1] in (b"\x0c", b"\x0e") and data[8:12] == b".FIT":
        from .fit import parse_fit  # imported late: fit.py builds on this module

        return parse_fit(data)
    return parse_gpx(data)
