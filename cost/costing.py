"""What an activity cost its user (0 when a season pass covers it) and what it was worth."""

from djmoney.money import Money

from activities.utils.seasons import local_date
from .prices import get_daypass_price


def compute_activity_cost(activity, passes, prices=None):
    """``(cost, value)`` for the activity given its user's passes, or ``None`` without a ski area.

    ``prices`` is an optional dict that a caller looping over one user's activities passes in to look up each
    ski area and day only once.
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
    value = prices[key]
    covered = any(season_pass.covers(activity) for season_pass in passes)
    return Money(0, value.currency) if covered else value, value
