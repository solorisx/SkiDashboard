"""Version token of the imported OSM topology.

Cache keys for data derived from stations and aerialways contain ``version()``; ``bump`` orphans those entries,
which then expire or are culled.
"""

from uuid import uuid4

from django.core.cache import cache

VERSION_KEY = "osm_topology_version"


def version():
    current = cache.get(VERSION_KEY)
    if current is None:
        token = uuid4().hex
        # add() keeps the token of a concurrent process that got there first
        cache.add(VERSION_KEY, token, None)
        current = cache.get(VERSION_KEY) or token
    return current


def bump():
    cache.set(VERSION_KEY, uuid4().hex, None)
