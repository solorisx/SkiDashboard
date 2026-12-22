from django.conf import settings

from core.premium import is_premium_user


def premium_status(request):
    """Tell templates whether premium is switched on and the current user may use its features."""
    return {
        "user_is_premium": request.user.is_authenticated and is_premium_user(request.user),
        "premium_enabled": settings.PREMIUM_ENABLED,
        "support_url": settings.SUPPORT_URL,
    }


def map_tiles(request):
    """Expose the map tile configuration to every template."""
    from core.map_tiles import get_map_tile_config

    return {"map_tile_config": get_map_tile_config()}
