"""A tiny FIT writer for tests: every test file is synthetic and built here."""

import struct
from datetime import datetime, timezone

FIT_EPOCH = 631065600  # unix time of the FIT date_time zero

ENUM = 0x00
UINT8 = 0x02
STRING = 0x07
UINT16 = 0x84
SINT32 = 0x85
UINT32 = 0x86
UINT32Z = 0x8C

_FORMATS = {ENUM: "B", UINT8: "B", UINT16: "H", SINT32: "i", UINT32: "I", UINT32Z: "I"}

FILE_ID = 0
SESSION = 18
RECORD = 20

GARMIN = 1
ALPINE_SKIING = 13

# name -> (field number, base type, scale, offset)
RECORD_FIELDS = {
    "timestamp": (253, UINT32, 1, 0),
    "lat": (0, SINT32, 1, 0),
    "lon": (1, SINT32, 1, 0),
    "altitude": (2, UINT16, 5, 500),
    "heart_rate": (3, UINT8, 1, 0),
    "distance": (5, UINT32, 100, 0),
    "speed": (6, UINT16, 1000, 0),
    "enhanced_speed": (73, UINT32, 1000, 0),
    "enhanced_altitude": (78, UINT32, 5, 500),
}

_INVALID = {ENUM: 0xFF, UINT8: 0xFF, UINT16: 0xFFFF, SINT32: 0x7FFFFFFF, UINT32: 0xFFFFFFFF, UINT32Z: 0}


def crc16(data: bytes, crc: int = 0) -> int:
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def semicircles(degrees: float) -> int:
    return round(degrees * 2**31 / 180)


def fit_time(moment: datetime) -> int:
    return int(moment.astimezone(timezone.utc).timestamp()) - FIT_EPOCH


def wrap(body: bytes, header_size: int = 14, body_size=None) -> bytes:
    """A complete FIT file (header, body, CRC) around ``body``."""
    size = len(body) if body_size is None else body_size
    header = struct.pack("<2BHI4s", header_size, 0x20, 2132, size, b".FIT")
    if header_size == 14:
        header += struct.pack("<H", crc16(header))
    content = header + body
    return content + struct.pack("<H", crc16(content))


def definition(local: int, global_num: int, fields) -> bytes:
    """``fields`` is a list of (field number, size in bytes, base type)."""
    message = struct.pack("<BBBHB", 0x40 | local, 0, 0, global_num, len(fields))
    return message + b"".join(struct.pack("<3B", *field) for field in fields)


def data(local: int, *values) -> bytes:
    """``values`` are (base type, raw value); ``None`` writes the type's invalid value."""
    message = bytes([local])
    for base_type, value in values:
        message += struct.pack("<" + _FORMATS[base_type], _INVALID[base_type] if value is None else value)
    return message


def message(local: int, global_num: int, fields) -> bytes:
    """A definition followed by one data message. ``fields`` is (field number, base type, raw value)."""
    sizes = [(number, struct.calcsize(_FORMATS[base_type]), base_type) for number, base_type, _ in fields]
    return definition(local, global_num, sizes) + data(local, *[(base_type, value) for _, base_type, value in fields])


def file_id(manufacturer=GARMIN, product=3589, serial=123456789) -> bytes:
    return message(0, FILE_ID, [(0, ENUM, 4), (1, UINT16, manufacturer), (2, UINT16, product), (3, UINT32Z, serial)])


def session(sport=ALPINE_SKIING) -> bytes:
    return message(1, SESSION, [(5, ENUM, sport)])


def record(**values) -> bytes:
    """One ``record`` (with its own definition). Values are in natural units, lat/lon in degrees.

    Pass ``None`` for the invalid value; leave a field out to omit it from the definition.
    """
    fields = []
    for name, value in values.items():
        number, base_type, scale, offset = RECORD_FIELDS[name]
        if value is not None:
            if name == "timestamp" and isinstance(value, datetime):
                value = fit_time(value)
            elif name in ("lat", "lon"):
                value = semicircles(value)
            else:
                value = round((value + offset) * scale)
        fields.append((number, base_type, value))
    return message(2, RECORD, fields)
