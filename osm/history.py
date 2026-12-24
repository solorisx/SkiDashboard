"""Which lifts and pistes are gone from OSM.

The import dates them only when it has read all ways of a complete file (``confirm_lifts_and_pistes``), so a row that
kept an older date was not in that file. Rows without a date are not yet confirmed and count as existing.
"""

from datetime import timedelta

from django.core.cache import cache
from django.db.models import Count, Max, Q

from . import topology
from .models import Aerialway, LiftFilterConfig

# The former import dated rows batch by batch, so those of one import are not all equal
SPREAD = timedelta(days=1)


def compute_cutoff():
    """``cutoff()`` read from the database."""
    # The import never confirms lifts of an excluded type, so their dates say nothing
    lifts = Aerialway.objects.exclude(aerialway__in=LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES)
    newest = lifts.aggregate(newest=Max("verified_on"))["newest"]
    if newest is None:
        return None
    limit = newest - SPREAD
    # The former import could stop half way and leave most rows with an older date
    dated = lifts.aggregate(all=Count("verified_on"), recent=Count("pk", filter=Q(verified_on__gte=limit)))
    return limit if dated["recent"] * 2 >= dated["all"] else None


def cutoff():
    """Lifts and pistes last confirmed before this time are gone; None if none is."""
    key = f"osm_history_cutoff:{topology.version()}"
    return cache.get_or_set(key, lambda: (compute_cutoff(),))[0]


def gone_q(prefix=""):
    """Filter for the lifts or pistes that are gone; ``prefix`` leads to them, as in ``"aerialway__"``."""
    limit = cutoff()
    if limit is None:
        return Q(**{f"{prefix}pk__in": []})
    return Q(**{f"{prefix}verified_on__lt": limit})
