"""The signed-in user."""

from typing import Literal

from django.middleware.csrf import get_token
from ninja import Schema

from activities import polar_link
from activities.models import Activity, ActivitySource, PolarConnection
from activities.reprocess_campaign import read_again
from core.models import UserProfile
from core.premium import get_current_season_label

from .base import ScopedRouter

router = ScopedRouter()


class Flags(Schema):
    beta_tester: bool
    staff: bool


class MeOut(Schema):
    id: int
    display_name: str
    theme: Literal["light", "dark"]
    time_zone: str
    current_season: str  # YYYY-YYYY, by the profile's season start
    flags: Flags
    read_again: bool  # tell the user once that older days were read again
    # "off": Polar isn't set up. "available": no connection, or Polar has ended its access
    polar: Literal["off", "available", "connected"]
    polar_days: bool  # a day is made from Polar's data: the app credits Polar, whatever the settings


def _display_name(user):
    """Full name, else the username unless it looks like an email address."""
    return user.get_full_name() or ("" if "@" in user.username else user.username)


def _polar(request):
    if not polar_link.configured():
        return "off"
    return "connected" if request.scope.mine(PolarConnection).filter(reconnect=False).exists() else "available"


def _polar_days(request):
    # An attached copy from Polar shows none of its data
    polar = ActivitySource.Provider.POLAR
    return request.scope.mine(Activity).filter(sources__provider=polar, sources__canonical=True).exists()


@router.get("/me", response=MeOut)
def me(request):
    get_token(request)  # sets the CSRF cookie the client needs for unsafe requests
    user = request.user
    # Without a profile, answer with the model's defaults; nothing is saved
    profile = getattr(user, "userprofile", None) or UserProfile()
    return {
        "id": user.pk,
        "display_name": _display_name(user),
        "theme": "dark" if profile.dark_mode else "light",
        "time_zone": profile.timezone,
        "current_season": get_current_season_label(user),
        "flags": {"beta_tester": profile.beta_tester, "staff": user.is_staff},
        "read_again": read_again(user),
        "polar": _polar(request),
        "polar_days": _polar_days(request),
    }
