"""Which activity types are imported, from Strava and from files."""

import re

ALPINE_SKI = "AlpineSki"
SNOWBOARD = "Snowboard"
IMPORTED_TYPES = (ALPINE_SKI, SNOWBOARD)


def is_imported_type(value) -> bool:
    """``value`` is a string or stravalib's activity type, which equals a string but cannot be hashed."""
    return value in IMPORTED_TYPES  # a tuple compares by equality; a set or dict would hash


def type_from_file(sport: str | None) -> str:
    """The activity type for the sport a file names: snowboard, or else alpine ski."""
    letters = re.sub(r"[^a-z]", "", (sport or "").lower())
    return SNOWBOARD if "snowboard" in letters else ALPINE_SKI
