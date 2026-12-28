from django.conf import settings

from activities.models import Activity, ActivitySource
from core.moved import OLD_APP_COOKIE
from core.new_client import client_enabled_for, client_for_everyone
from core.premium import is_premium_user


def _polar_days(request):
    """Whether a day of the user is made from Polar's data. An attached copy shows none of it."""
    if not request.user.is_authenticated:
        return False
    polar = ActivitySource.Provider.POLAR
    return Activity.objects.filter(user=request.user, sources__provider=polar, sources__canonical=True).exists()


def premium_status(request):
    """Tell templates whether premium is switched on and the current user may use its features."""
    return {
        "user_is_premium": request.user.is_authenticated and is_premium_user(request.user),
        "premium_enabled": settings.PREMIUM_ENABLED,
        "support_url": settings.SUPPORT_URL,
        # The way out of the old app, for who has chosen it in this browser
        "old_app_chosen": OLD_APP_COOKIE in request.COOKIES and client_enabled_for(request.user),
        # Once the client is for all, installing from any page installs it
        "client_for_all": client_for_everyone(),
        # A call, so that only a template that shows the credit asks the database
        "polar_days": lambda: _polar_days(request),
    }


def map_tiles(request):
    """Expose the map tile configuration to every template."""
    from core.map_tiles import get_map_tile_config

    return {"map_tile_config": get_map_tile_config()}
