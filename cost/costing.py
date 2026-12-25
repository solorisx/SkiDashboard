"""What an activity cost its user (0 when a season pass covers it) and what it was worth."""

from django.core.cache import cache
from django.db import transaction
from djmoney.money import Money

from activities.utils.seasons import local_date
from osm.models import SkiArea
from .models import TicketPrice
from .prices import get_daypass_price
from .tasks import fill_area_country, recompute_activity_costs

COUNTRY_LOOKUP_INTERVAL = 24 * 60 * 60  # at most one lookup per area in this many seconds


def _follow_up_country(user_id, area_id):
    """After a day was priced without knowing its area's country."""
    # Read again: the country may have arrived since the area was loaded
    if SkiArea.objects.filter(pk=area_id).values_list("country", flat=True).first():
        recompute_activity_costs.delay(user_id)
        return
    # "zz-": the database cache culls in key order, so this key is among the last to go
    key = f"zz-area-country:{area_id}"
    if cache.add(key, True, COUNTRY_LOOKUP_INTERVAL):
        try:
            fill_area_country.delay(area_id)
        except Exception:
            cache.delete(key)
            raise


def queue_country_follow_up(user_id, area_id):
    # A lambda: Django's handler for a failing robust callback needs a __qualname__
    transaction.on_commit(lambda: _follow_up_country(user_id, area_id), robust=True)


def compute_activity_cost(activity, passes, prices=None, unpriced=None):
    """``(cost, value)`` for the activity given its user's passes, or ``None`` without a ski area.

    ``prices`` is an optional dict that a caller looping over one user's activities passes in to look up each
    ski area and day only once.

    A fallback price in an area without a country is followed up after the commit. A caller that writes the
    amounts itself, outside a transaction, passes a set as ``unpriced``: it collects those areas' ids, to be
    given to ``queue_country_follow_up`` once everything is written.
    """
    skiarea = activity.ski_area
    if not skiarea:
        return None
    day = local_date(activity)
    prices = {} if prices is None else prices
    key = (activity.ski_area_id, day)
    if key not in prices:
        price = get_daypass_price(skiarea, day, activity.user)
        # A matching ticket price comes back as the TicketPrice row, the fallbacks as Money
        prices[key] = getattr(price, "price", price)
        if not isinstance(price, TicketPrice) and not skiarea.country:
            if unpriced is None:
                queue_country_follow_up(activity.user_id, activity.ski_area_id)
            else:
                unpriced.add(activity.ski_area_id)
    value = prices[key]
    covered = any(season_pass.covers(activity) for season_pass in passes)
    return Money(0, value.currency) if covered else value, value
