def premium_status(request):
    """Tell templates whether the current user has active premium."""
    if request.user.is_authenticated:
        try:
            return {"user_is_premium": request.user.userprofile.is_premium_active()}
        except Exception:
            return {"user_is_premium": False}
    return {"user_is_premium": False}


def map_tiles(request):
    """Expose the map tile configuration to every template."""
    from core.map_tiles import get_map_tile_config

    return {"map_tile_config": get_map_tile_config()}
