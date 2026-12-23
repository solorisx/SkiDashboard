"""The name of the recording device as shown to the user. The stored value stays as it was imported."""

import re

NUMBER = r"\d+(?:\.\d+)*"
# Software after "Garmin" that is no device
GARMIN_SOFTWARE = ("connect", "desktop", "basecamp", "international")


def shown_device(name: str | None) -> str | None:
    """``name`` for display, or None when it names no device."""
    name = " ".join((name or "").replace("_", " ").split())
    lower = name.lower()
    first, _, rest = name.partition(" ")
    if first.lower() == "garmin":
        # Garmin requires its name with data from its devices, also when the model is unknown
        if not rest or re.fullmatch(NUMBER, rest) or rest.lower().startswith(GARMIN_SOFTWARE):
            return "Garmin"
        return f"Garmin {rest}"
    if (
        not any(char.isalpha() for char in name)
        or any(part in lower for part in ("gpx", "gpsbabel", "://", ".com"))
        or lower.startswith("slopelog")
        or re.fullmatch(rf"(?:strava|development)(?: {NUMBER})?", lower)
    ):
        return None
    # Other makers in FIT files come in lower case with a product number, as "suunto 34"
    if first.isalpha() and first.islower() and (not rest or re.fullmatch(NUMBER, rest)):
        return first.capitalize()
    return name


def is_garmin(name: str | None) -> bool:
    """Whether ``name`` is a Garmin device."""
    return (shown_device(name) or "").partition(" ")[0] == "Garmin"
