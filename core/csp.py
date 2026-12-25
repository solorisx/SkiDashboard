"""The Content-Security-Policy of the new client: its page and its worker (core/client_shell.py).

``NEW_CLIENT_CSP``, read per request: ``enforce``, ``off``; unset or anything else only reports.
"""

import logging
import os
import re
from urllib.parse import urlsplit

from .map_tiles import get_map_tile_config

logger = logging.getLogger(__name__)

ENFORCE = "Content-Security-Policy"
REPORT_ONLY = "Content-Security-Policy-Report-Only"
# Inline styles: the notes shown before the client runs. data: and blob: images, blob: workers: the map library
POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:{tiles}; "
    "connect-src 'self'{tiles}; worker-src 'self' blob:; object-src 'none'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)
# A host name or IPv4 address and perhaps a port: nothing else may get into the header
HOST = re.compile(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*(:[0-9]{1,5})?")

_warned = False


def _origin(address):
    try:
        parts = urlsplit(address)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not HOST.fullmatch(parts.netloc):
        return None
    return f"{parts.scheme}://{parts.netloc}"


def tile_origins():
    """The origins the map's tiles come from; ``{s}`` spelled out as in web/src/map/createMap.ts."""
    global _warned
    config = get_map_tile_config()
    url = config["url"]
    addresses = [url.replace("{s}", s) for s in config["subdomains"] or "abc"] if "{s}" in url else [url]
    found = [_origin(address) for address in addresses]
    if None in found and not _warned:
        _warned = True
        # Not the address: it may hold a key
        logger.warning("MAP_TILE_URL or MAP_TILE_SUBDOMAINS: an unusable address is left out of the page's policy.")
    return list(dict.fromkeys(origin for origin in found if origin))


def policy_header():
    """The header as ``{name: value}``; empty when switched off."""
    mode = os.getenv("NEW_CLIENT_CSP", "").strip().lower()
    if mode == "off":
        return {}
    tiles = "".join(f" {origin}" for origin in tile_origins())
    return {ENFORCE if mode == "enforce" else REPORT_ONLY: POLICY.format(tiles=tiles)}
