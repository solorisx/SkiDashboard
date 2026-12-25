"""Version tokens of the imported OSM data.

Cache keys for data derived from stations and aerialways contain ``version()``; ``bump`` orphans those entries,
which then expire or are culled.

``map_version()`` covers everything drawn on a map: also pistes, nodes, ways and ski areas. ``bump_map`` renews it
alone; its users store the version inside the value, so that they rebuild in place.
"""

from uuid import uuid4

from django.core.cache import cache

VERSION_KEY = "osm_topology_version"
MAP_VERSION_KEY = "zz-osm_map_version"  # "zz-": culled last; without it the kept grouping is rebuilt


def _current(key):
    current = cache.get(key)
    if current is None:
        token = uuid4().hex
        # add() keeps the token of a concurrent process that got there first
        cache.add(key, token, None)
        current = cache.get(key) or token
    return current


def version():
    return _current(VERSION_KEY)


def map_version():
    return _current(MAP_VERSION_KEY)


def bump_map():
    cache.set(MAP_VERSION_KEY, uuid4().hex, None)


def bump():
    """Stations or lifts changed; they are on the maps too."""
    cache.set(VERSION_KEY, uuid4().hex, None)
    bump_map()
