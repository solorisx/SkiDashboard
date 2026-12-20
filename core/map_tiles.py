"""Resolve the map base-layer configuration from settings (see CLAUDE.md, MAP_TILE_* vars)."""

import logging
from urllib.parse import urlparse

from django.conf import settings

logger = logging.getLogger(__name__)

DEFAULT_TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
DEFAULT_ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
DEFAULT_SUBDOMAINS = ""
DEFAULT_MAX_ZOOM = 19
# Origin-only Referer on tile requests (no activity ids leak); needed by OSM and domain-restricted keys.
REFERRER_POLICY = "strict-origin-when-cross-origin"

_warned = False


def _tile_host(url):
    return urlparse(url.replace("{", "").replace("}", "")).hostname or "unknown"


def get_map_tile_config():
    """Return the tile layer config dict; falls back to OSM if {apikey} is used without a key."""
    global _warned
    url = getattr(settings, "MAP_TILE_URL", "") or DEFAULT_TILE_URL
    attribution = getattr(settings, "MAP_TILE_ATTRIBUTION", DEFAULT_ATTRIBUTION)
    subdomains = getattr(settings, "MAP_TILE_SUBDOMAINS", DEFAULT_SUBDOMAINS)
    max_zoom = getattr(settings, "MAP_TILE_MAX_ZOOM", DEFAULT_MAX_ZOOM)
    api_key = getattr(settings, "MAP_TILE_API_KEY", "")

    if "{apikey}" in url and not api_key:
        if not _warned:
            _warned = True
            logger.warning(
                "MAP_TILE_URL for host %s needs MAP_TILE_API_KEY, which is empty; using the default OSM tiles.",
                _tile_host(url),
            )
        url, attribution, subdomains, max_zoom = (
            DEFAULT_TILE_URL,
            DEFAULT_ATTRIBUTION,
            DEFAULT_SUBDOMAINS,
            DEFAULT_MAX_ZOOM,
        )

    return {
        "url": url,
        "attribution": attribution,
        "subdomains": subdomains,
        "maxZoom": max_zoom,
        "apikey": api_key,
        "referrerPolicy": REFERRER_POLICY,
    }
