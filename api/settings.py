"""The user's settings, with the rules and effects of the old profile page (core/profile_settings.py)."""

from datetime import datetime
from typing import Literal

from ninja import Schema
from pydantic import ConfigDict, StrictBool, StrictInt, field_validator
from pydantic_core import PydanticCustomError

from core import profile_settings
from core.forms import timezone_names
from core.languages import language_of, offered
from core.models import UserProfile

from .base import ScopedRouter
from .errors import error_response

router = ScopedRouter()

# core/languages.py KNOWN, as the schema names them
Language = Literal["en", "de", "fr"]


class SeasonStart(Schema):
    model_config = ConfigDict(extra="forbid")

    month: StrictInt
    day: StrictInt


class SettingsOut(Schema):
    language: Language  # what the person sees
    languages: list[Language]  # what they may choose
    time_zone: str
    time_zones: list[str]
    season_start: SeasonStart
    excluded_lift_types: list[str]
    lift_types: list[str]
    summary_email: bool
    newsletter: bool
    theme: Literal["light", "dark"]


class SettingsIn(Schema):
    """Only the fields that are sent are changed; null is not a value."""

    model_config = ConfigDict(extra="forbid")

    language: str = None
    time_zone: str = None
    season_start: SeasonStart = None
    excluded_lift_types: list[str] = None
    summary_email: StrictBool = None
    newsletter: StrictBool = None
    theme: Literal["light", "dark"] = None

    @field_validator("time_zone")
    @classmethod
    def known_time_zone(cls, value):
        if value not in timezone_names():
            raise PydanticCustomError("unknown_time_zone", "Unknown time zone")
        return value

    @field_validator("season_start")
    @classmethod
    def day_of_every_year(cls, value):
        try:
            datetime(2001, value.month, value.day)  # 2001 is not a leap year
        except (ValueError, OverflowError):
            raise PydanticCustomError("no_such_day", "Not a day of every year")
        return value


class DetectedTimeZoneIn(Schema):
    model_config = ConfigDict(extra="forbid")

    time_zone: str

    @field_validator("time_zone")
    @classmethod
    def detectable(cls, value):
        if not profile_settings.is_detectable(value):
            raise PydanticCustomError("unknown_time_zone", "Unknown time zone")
        return value


class DetectedTimeZoneOut(Schema):
    updated: bool


def _settings(user, profile):
    zones = timezone_names()
    return {
        "language": language_of(user),
        "languages": list(offered(user)),
        # A stored zone that isn't offered counts as UTC, as on the old page
        "time_zone": profile.timezone if profile.timezone in zones else "UTC",
        "time_zones": zones,
        "season_start": {"month": profile.season_start_month, "day": profile.season_start_day},
        "excluded_lift_types": profile.excluded_lift_types or [],
        "lift_types": profile_settings.offered_lift_types(),
        "summary_email": profile.opt_in_summary_email,
        "newsletter": profile.opt_in_newsletter,
        "theme": "dark" if profile.dark_mode else "light",
    }


@router.get("/settings", response=SettingsOut)
def get_settings(request):
    # Without a profile, answer with the model's defaults; nothing is saved
    return _settings(request.user, getattr(request.user, "userprofile", None) or UserProfile())


# The API's field and the profile's
FIELDS = {
    "language": "language",
    "time_zone": "timezone",
    "excluded_lift_types": "excluded_lift_types",
    "summary_email": "opt_in_summary_email",
    "newsletter": "opt_in_newsletter",
}


@router.patch("/settings", response=SettingsOut)
def change_settings(request, body: SettingsIn):
    sent = body.dict(exclude_unset=True)
    if "language" in sent and sent["language"] not in offered(request.user):
        return error_response(422, fields=[{"path": ["body", "language"], "code": "unknown_language"}])
    changes = {FIELDS[name]: value for name, value in sent.items() if name in FIELDS}
    if "season_start" in sent:
        changes["season_start_month"] = sent["season_start"]["month"]
        changes["season_start_day"] = sent["season_start"]["day"]
    if "theme" in sent:
        changes["dark_mode"] = sent["theme"] == "dark"
    try:
        profile = profile_settings.apply(request.user, changes)
    except profile_settings.UnknownLiftType:
        field = {"path": ["body", "excluded_lift_types"], "code": "unknown_lift_type"}
        return error_response(422, fields=[field])
    return _settings(request.user, profile)


@router.post("/settings/detected-time-zone", response=DetectedTimeZoneOut)
def detected_time_zone(request, body: DetectedTimeZoneIn):
    return {"updated": profile_settings.store_detected_time_zone(request.user, body.time_zone)}
