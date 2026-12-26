"""What a set of ski days would have cost without a pass, with each pass and with each pair of passes.

No database access: the caller hands in everything. Amounts are ``Decimal``; a missing price stays missing.

``prices`` is {pass pk: (low, high, currency)}, ``days`` is {date: area ids}, ``ticket_of(area_id, day)`` returns
(low, high, currency) or None, and ``rates`` is {currency: CHF per unit}. Totals are in ``currency``.

Who covers an area on a day comes from the pass (``covers_day``, ``member_on``). Which of the limited days are
spent where is chosen here for the lowest total (``_split``); ``assign`` in ``cost.verdict`` takes them by date,
as on the pages about a user's own passes.
"""

from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from itertools import combinations
from typing import NamedTuple

from activities.utils.seasons import season_start_datetime
from cost.models import SeasonPass
from cost.verdict import CENT


class Row(NamedTuple):
    passes: tuple  # pass pks, ascending; empty for day tickets only
    low: Decimal
    high: Decimal
    counted: dict  # {pass pk: number of days it is used on; a day can be on two passes}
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


def plan(days, wanted, first, last, years=1):
    """The days of a season planned from the ``days`` of the one ``years`` before: {date: area ids}.

    ``first`` and ``last`` are the planned season's. Each day moves by 364 days a year, so its weekday stays; one that
    would fall before ``first`` (a season that starts in January) takes the next free date of its weekday.
    ``wanted`` is {area id: number of days}; an area not named stays. With fewer days the latest of the area go. More
    are new days on free dates, the nearest to 1 February first. Fewer than wanted if the season has no free date left.
    """
    moved, early = {}, []
    for day, area_ids in sorted(days.items()):
        new = day + timedelta(weeks=52 * years)
        if new < first:
            early.append((new, area_ids))
        else:
            moved[new] = set(area_ids)
    for new, area_ids in early:
        while new < first or new in moved:
            new += timedelta(weeks=1)
        moved[new] = set(area_ids)

    for area_id, number in sorted(wanted.items()):
        for day in sorted(day for day, area_ids in moved.items() if area_id in area_ids)[number:]:
            moved[day].discard(area_id)
            if not moved[day]:
                del moved[day]

    february = date(first.year, 2, 1)
    if february < first:
        february = date(first.year + 1, 2, 1)
    season = (first + timedelta(days=number) for number in range((last - first).days + 1))
    dates = iter(sorted(season, key=lambda day: (abs(day - february), day)))
    # After all that go, so that their dates are free again
    for area_id, number in sorted(wanted.items()):
        missing = number - sum(area_id in area_ids for area_ids in moved.values())
        while missing > 0 and (day := next((day for day in dates if day not in moved), None)):
            moved[day] = {area_id}
            missing -= 1
    return dict(sorted(moved.items()))


def total(passes, prices, days, ticket_of, rates, currency):
    """The ``Row`` of exactly these passes, or None if one of their prices has no rate."""
    factors = _factors(rates, currency)
    if any(prices[season_pass.pk][2] not in factors for season_pass in passes):
        return None
    visits = _visits(days)
    covers = [_cover(season_pass, visits) for season_pass in sorted(passes, key=_precedence)]
    return _row(covers, prices, visits, _tickets(visits, ticket_of, factors), factors, factors[currency])


def compare(offers, prices, days, ticket_of, rates, currency):
    """Day tickets only, each offer, and each pair of offers that is worth a row."""
    factors = _factors(rates, currency)
    offers = sorted(offers, key=lambda offer: offer.pk)
    usable = [offer for offer in offers if prices[offer.pk][2] in factors]
    visits = _visits(days)
    covers = {offer.pk: _cover(offer, visits) for offer in usable}  # asked once, used for every pair
    fixed = (prices, visits, _tickets(visits, ticket_of, factors), factors, factors[currency])

    singles = {offer.pk: _row([covers[offer.pk]], *fixed) for offer in usable}
    rows = [_row([], *fixed), *singles.values()]
    # A pass that covers none of the days only adds its price to a pair, so such a pair is never worth a row
    covering = [offer for offer in usable if covers[offer.pk].limits]
    for first, second in combinations(covering, 2):
        if (first.skiarea_id, first.skiarea_network_id) == (second.skiarea_id, second.skiarea_network_id):
            continue
        ordered = sorted((first, second), key=_precedence)
        pair = _row([covers[offer.pk] for offer in ordered], *fixed)
        halves = (singles[first.pk], singles[second.pk])
        # Dropped if one half is no dearer at the low and at the high end: with ranges the sum isn't enough
        beaten = any(half.low <= pair.low and half.high <= pair.high for half in halves)
        if not beaten or all(len(pair.unpriced) < len(half.unpriced) for half in halves):
            rows.append(pair)
    rows.sort(key=lambda row: (_cost(row), len(row.passes), row.passes))

    left_out = tuple(offer.pk for offer in offers if offer.pk not in singles)
    if any(row.unpriced for row in rows):
        return Comparison(rows, "incomplete", [], left_out)
    # All rows, not only the second: with ranges a later one can reach further down
    close = [row for row in rows[1:] if row.low <= rows[0].high]
    return Comparison(rows, "close" if close else "cheapest", close, left_out)


def _precedence(season_pass):
    """The order in which passes are tried, that of ``assign``: a single area first, then start and pk."""
    return season_pass.skiarea_id is None, season_pass.valid_from, season_pass.pk


class Cover(NamedTuple):
    pk: int
    limits: dict  # {(day, area id): the limit of days at that area then, 0 for none}, only for covered visits


def _cover(season_pass, visits):
    limits = {}
    for day, area_id in visits:
        if season_pass.covers_day(area_id, day):
            limit = 0 if season_pass.skiarea_id is not None else season_pass.member_on(area_id, day).max_days
            limits[day, area_id] = limit if 0 < limit < 365 else 0
    return Cover(season_pass.pk, limits)


def _factors(rates, currency):
    """CHF per unit for each currency that can be converted into ``currency``."""
    factors = {"CHF": Decimal(1), **rates}
    # Without a rate for the result's currency only amounts already in it can be added up
    return factors if currency in factors else {currency: Decimal(1)}


def _visits(days):
    return [(day, area_id) for day, area_ids in sorted(days.items()) for area_id in sorted(area_ids)]


def _tickets(visits, ticket_of, factors):
    """{(day, area id): (low, high) in CHF} for the tickets that have a price and a rate."""
    found = {}
    for day, area_id in visits:
        ticket = ticket_of(area_id, day)
        if ticket is not None and ticket[2] in factors:
            low, high, code = ticket
            found[day, area_id] = (low * factors[code], high * factors[code])
    return found


def _day_cost(day, area_ids, tickets):
    """(1 if unpriced else 0, low, high) of the one ticket for these areas of a day; nothing for no area."""
    known = [tickets[day, area_id] for area_id in area_ids if (day, area_id) in tickets]
    if known:
        # Each end on its own: the area with the higher low need not have the higher high
        return 0, max(low for low, _ in known), max(high for _, high in known)
    return int(bool(area_ids)), Decimal(0), Decimal(0)


def _split(covers, visits, tickets):
    """({pass pk: days it is used on}, {day: areas that need a ticket}), as cheap as found.

    An area covered without a limit is free. For the others, days are taken in the order of what they save, and a
    limited day is spent only where it lowers that day's ticket. A day already placed moves to the other pass if
    that makes room. With one area a day this finds the lowest total: that way while a pass's limit at the area
    stays the same all season, by ``_by_date`` where it changes. With several areas on a day it can end a little
    dear, so several orders are tried and the cheapest is kept. It never spends more days than a limit allows.
    """
    used = {cover.pk: set() for cover in covers}
    needed, options = {}, {}  # {day: areas not free}, {(day, area id): [(pk, limit)]}
    for day, area_id in visits:
        holders = [(cover.pk, cover.limits[day, area_id]) for cover in covers if (day, area_id) in cover.limits]
        unlimited = next((pk for pk, limit in holders if not limit), None)
        if unlimited is not None:
            used[unlimited].add(day)
            continue
        needed.setdefault(day, []).append(area_id)
        if holders:
            options[day, area_id] = holders

    limits = defaultdict(set)  # {(pass pk, area id): the different limits it has there}
    for (_, area_id), holders in options.items():
        for pk, limit in holders:
            limits[pk, area_id].add(limit)
    changing = {area_id for (_, area_id), found in limits.items() if len(found) > 1}
    for area_id in sorted(changing):
        dates = sorted(day for day, other in options if other == area_id)
        if any(len(needed[day]) > 1 for day in dates):
            continue
        values = {day: _day_cost(day, [area_id], tickets) for day in dates}
        for day, pk in _by_date(dates, {day: options.pop((day, area_id)) for day in dates}, values):
            used[pk].add(day)
            del needed[day]

    savings = {}  # {day: (unpriced days, amount) saved if all that can be covered is, areas that takes}
    for day, area_ids in needed.items():
        can = [area_id for area_id in area_ids if (day, area_id) in options]
        if can:
            before = _day_cost(day, area_ids, tickets)
            after = _day_cost(day, [area_id for area_id in area_ids if area_id not in can], tickets)
            savings[day] = ((before[0] - after[0], before[1] + before[2] - after[1] - after[2]), len(can))

    orders = [sorted(savings, key=lambda day: (-savings[day][0][0], -savings[day][0][1], day))]
    if any(areas > 1 for _, areas in savings.values()):
        # What a day saves for each limited day it takes
        orders.append(sorted(savings, key=lambda d: (-savings[d][0][0], -savings[d][0][1] / savings[d][1], d)))
    if any(area_id in changing for _, area_id in options):
        orders.append(sorted(savings))  # by date

    best = None
    for order in orders:
        taken = _take(order, needed, options, tickets, changing)
        uncovered = {
            day: rest
            for day, area_ids in needed.items()
            if (
                rest := [
                    a for a in area_ids if all(day not in taken.get((pk, a), ()) for pk, _ in options.get((day, a), ()))
                ]
            )
        }
        costs = [_day_cost(day, area_ids, tickets) for day, area_ids in uncovered.items()]
        score = (sum(cost[0] for cost in costs), sum(cost[1] + cost[2] for cost in costs))
        if best is None or score < best[0]:
            best = score, taken, uncovered
    _, taken, uncovered = best
    for (pk, _), days in taken.items():
        used[pk] |= days.keys()
    return used, uncovered


def _by_date(dates, options, values):
    """[(day, pass pk)]: the limited days of one area that save the most, where a limit changes within the season.

    Goes through the days by date and keeps, for every number of days used of each pass, the best way there.
    """
    best = {(): ((0, Decimal(0)), [])}  # {((pass pk, days used), ...): ((unpriced days, amount) saved, choices)}
    for day in dates:
        unpriced, low, high = values[day]
        found = dict(best)  # not using the day
        for state, ((days, amount), chosen) in best.items():
            used = dict(state)
            for pk, limit in options[day]:
                if used.get(pk, 0) >= limit:
                    continue
                key = tuple(sorted({**used, pk: used.get(pk, 0) + 1}.items()))
                value = (days + unpriced, amount + low + high)
                if key not in found or value > found[key][0]:
                    found[key] = value, [*chosen, (day, pk)]
        best = found
    return max(best.values(), key=lambda found: found[0])[1]


def _take(order, needed, options, tickets, changing):
    """{(pass pk, area id): {day: limit}}: the limited days spent, going through the days in ``order``."""
    taken = defaultdict(dict)

    def fits(pk, area_id, day, limit):
        if area_id not in changing:
            return len(taken[pk, area_id]) < limit
        # Counted by date, as the limit is: the n-th day used there needs a limit of at least n on that day
        dated = sorted({**taken[pk, area_id], day: limit}.items())
        return all(number <= at_most for number, (_, at_most) in enumerate(dated, 1))

    def place(day, area_id, seen):
        for pk, limit in options[day, area_id]:
            if pk in seen:
                continue
            seen.add(pk)
            days = taken[pk, area_id]
            if fits(pk, area_id, day, limit):
                days[day] = limit
                return True
            for other, other_limit in list(days.items()):
                if all(holder in seen for holder, _ in options[other, area_id]):
                    continue  # no other pass could take it over
                del days[other]
                if fits(pk, area_id, day, limit) and place(other, area_id, seen):
                    days[day] = limit
                    return True
                days[other] = other_limit
        return False

    for day in order:
        area_ids = needed[day]
        can = [area_id for area_id in area_ids if (day, area_id) in options]
        choices = []
        for count in range(len(can) + 1):
            for covered in combinations(can, count):
                unpriced, low, high = _day_cost(day, [a for a in area_ids if a not in covered], tickets)
                choices.append((unpriced, low + high, count, covered))
        # The cheapest first, then the fewest limited days; taking none always works
        for *_, covered in sorted(choices):
            before = {key: dict(days) for key, days in taken.items()} if len(covered) > 1 else None
            if all(place(day, area_id, set()) for area_id in covered):
                break
            if before is not None:  # one area alone changes nothing when it fails
                taken.clear()
                taken.update(before)
    return taken


def _row(covers, prices, visits, tickets, factors, unit):
    """``unit`` is the CHF value of one unit of the result's currency; rounded here, once."""
    used, uncovered = _split(covers, visits, tickets)
    low = high = Decimal(0)
    for cover in covers:
        price_low, price_high, code = prices[cover.pk]
        low += price_low * factors[code]
        high += price_high * factors[code]
    unpriced = []
    for day, area_ids in sorted(uncovered.items()):
        missing, ticket_low, ticket_high = _day_cost(day, area_ids, tickets)
        if missing:
            unpriced.append(day)
        low += ticket_low
        high += ticket_high
    pks = tuple(sorted(used))
    return Row(
        pks,
        (low / unit).quantize(CENT, ROUND_HALF_EVEN),
        (high / unit).quantize(CENT, ROUND_HALF_EVEN),
        {pk: len(used[pk]) for pk in pks},
        len(uncovered),
        tuple(unpriced),
    )


def _cost(row):
    return row.low + row.high
