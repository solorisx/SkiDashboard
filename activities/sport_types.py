"""Which activity types are imported, from Strava and from files."""

import re

ALPINE_SKI = "AlpineSki"
SNOWBOARD = "Snowboard"
IMPORTED_TYPES = (ALPINE_SKI, SNOWBOARD)


def is_imported_type(value) -> bool:
    """``value`` is a string or stravalib's activity type, which equals a string but cannot be hashed."""
    return value in IMPORTED_TYPES  # a tuple compares by equality; a set or dict would hash


def plain_type(value) -> str | None:
    """The plain form of a type: None, a string, stravalib's activity type or the text ``root='X'``.

    Rows written before migration 0035, or by a worker still running older code, can hold ``root='X'``. A query
    that filters on ``type`` must first run that migration's update again in a migration of its own.
    """
    value = getattr(value, "root", value)
    if value is None:
        return None
    match = re.fullmatch(r"root='([A-Za-z]+)'", value)
    return match[1] if match else value


def type_from_file(sport: str | None) -> str:
    """The activity type for the sport a file names: snowboard, or else alpine ski."""
    letters = re.sub(r"[^a-z]", "", (sport or "").lower())
    return SNOWBOARD if "snowboard" in letters else ALPINE_SKI
