from django.conf import settings

from core.moved import OLD_APP_COOKIE
from core.new_client import client_enabled_for, client_for_everyone
from core.premium import is_premium_user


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
    }


def map_tiles(request):
    """Expose the map tile configuration to every template."""
    from core.map_tiles import get_map_tile_config

    return {"map_tile_config": get_map_tile_config()}
