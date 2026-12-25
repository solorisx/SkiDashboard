"""What a set of ski days would have cost without a pass, with each pass and with each pair of passes.

No database access: the caller hands in everything. Amounts are ``Decimal``; a missing price stays missing.

``prices`` is {pass pk: (low, high, currency)}, ``days`` is {date: area ids}, ``ticket_of(area_id, day)`` returns
(low, high, currency) or None, and ``rates`` is {currency: CHF per unit}. Totals are in ``currency``.
"""

from copy import copy
from decimal import ROUND_HALF_EVEN, Decimal
from functools import cache
from itertools import combinations
from typing import NamedTuple

from activities.utils.seasons import season_start_datetime
from cost.models import SeasonPass
from cost.verdict import CENT, assign


class Row(NamedTuple):
    passes: tuple  # pass pks, ascending; empty for day tickets only
    low: Decimal
    high: Decimal
    counted: dict  # {pass pk: number of days counted for it}
    ticket_days: int  # days that need a ticket
    unpriced: tuple  # those of them without a price, by date; not part of low and high


class Comparison(NamedTuple):
    rows: list  # cheapest first
    verdict: str  # "cheapest", "close" or "incomplete"
    close: list  # when "close": the rows that overlap the first
    left_out: tuple  # pks of the offers in a currency without a rate


def offer_pass(offer):
    """A listed offer as a pass that is never saved, so that it covers days as a user's pass does.

    The offer comes with its network's members loaded.
    """
    return SeasonPass(
        pk=offer.pk,
        skiarea_id=offer.skiarea_id,
        skiarea_network=offer.skiarea_network,
        valid_from=offer.valid_from,
        valid_until=offer.valid_until,
        price=offer.price,
    )


def offer_price(offer, on=None):
    """(low, high, currency) of an offer bought on the day ``on``.

    Without a day, as when looking back: the pre-sale price where there was one.
    """
    amount = offer.price.amount
    if offer.presale_price is not None and (on is None or on <= offer.presale_until):
        amount = offer.presale_price
    return amount, amount, str(offer.price.currency)


def season_of(season_pass, start_month, start_day):
    """The start year of the season that holds the middle day of a pass or an offer."""
    middle = season_pass.valid_from + (season_pass.valid_until - season_pass.valid_from) / 2
    return middle.year - (middle < season_start_datetime(middle.year, start_month, start_day).date())


def total(passes, prices, days, ticket_of, rates, currency):
    """The ``Row`` of exactly these passes, or None if one of their prices has no rate."""
    factors = _factors(rates, currency)
    if any(prices[season_pass.pk][2] not in factors for season_pass in passes):
        return None
    return _row(passes, prices, _visits(days), _tickets(days, ticket_of, factors), factors, factors[currency])


def compare(offers, prices, days, ticket_of, rates, currency):
    """Day tickets only, each offer, and each pair of offers that is worth a row."""
    factors = _factors(rates, currency)
    offers = sorted(offers, key=lambda offer: offer.pk)
    usable = [offer for offer in offers if prices[offer.pk][2] in factors]
    usable = [_remembering(offer) for offer in usable]
    fixed = (prices, _visits(days), _tickets(days, ticket_of, factors), factors, factors[currency])

    singles = {offer.pk: _row((offer,), *fixed) for offer in usable}
    rows = [_row((), *fixed), *singles.values()]
    for first, second in combinations(usable, 2):
        if (first.skiarea_id, first.skiarea_network_id) == (second.skiarea_id, second.skiarea_network_id):
            continue
        pair, halves = _row((first, second), *fixed), (singles[first.pk], singles[second.pk])
        cheaper = all(_cost(pair) < _cost(half) for half in halves)
        if cheaper or all(len(pair.unpriced) < len(half.unpriced) for half in halves):
            rows.append(pair)
    rows.sort(key=lambda row: (_cost(row), len(row.passes), row.passes))

    left_out = tuple(offer.pk for offer in offers if offer.pk not in singles)
    if any(row.unpriced for row in rows):
        return Comparison(rows, "incomplete", [], left_out)
    # All rows, not only the second: with ranges a later one can reach further down
    close = [row for row in rows[1:] if row.low <= rows[0].high]
    return Comparison(rows, "close" if close else "cheapest", close, left_out)


def _remembering(season_pass):
    """A copy that looks up each area and day once: ``assign`` asks again for every pair, through all members."""
    known = copy(season_pass)
    known.covers_day = cache(known.covers_day)
    known.member_on = cache(known.member_on)
    return known


def _factors(rates, currency):
    """CHF per unit for each currency that can be converted into ``currency``."""
    factors = {"CHF": Decimal(1), **rates}
    # Without a rate for the result's currency only amounts already in it can be added up
    return factors if currency in factors else {currency: Decimal(1)}


def _visits(days):
    return [(day, area_id) for day, area_ids in days.items() for area_id in area_ids]


def _tickets(days, ticket_of, factors):
    """{(day, area id): (low, high) in CHF} for the tickets that have a price and a rate."""
    found = {}
    for day, area_id in _visits(days):
        ticket = ticket_of(area_id, day)
        if ticket is not None and ticket[2] in factors:
            low, high, code = ticket
            found[day, area_id] = (low * factors[code], high * factors[code])
    return found


def _row(passes, prices, visits, tickets, factors, unit):
    """``unit`` is the CHF value of one unit of the result's currency; rounded here, once."""
    assigned = assign(passes, visits)
    low = high = Decimal(0)
    for season_pass in passes:
        price_low, price_high, code = prices[season_pass.pk]
        low += price_low * factors[code]
        high += price_high * factors[code]
    unpriced = []
    for day, area_ids in sorted(assigned.uncovered.items()):
        known = [tickets[day, area_id] for area_id in area_ids if (day, area_id) in tickets]
        if not known:
            unpriced.append(day)
            continue
        ticket_low, ticket_high = max(known)
        low += ticket_low
        high += ticket_high
    pks = tuple(sorted(season_pass.pk for season_pass in passes))
    return Row(
        pks,
        (low / unit).quantize(CENT, ROUND_HALF_EVEN),
        (high / unit).quantize(CENT, ROUND_HALF_EVEN),
        {pk: len(assigned.counted.get(pk, ())) for pk in pks},
        len(assigned.uncovered),
        tuple(unpriced),
    )


def _cost(row):
    return row.low + row.high
