"""What a season would have cost with other passes. The calculation is ``cost.advisor``; nothing is stored.

It reports what would have been cheapest, and never what to buy.
"""

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from typing import Literal

from django.db.models import Q
from ninja import Schema

from activities.utils.seasons import _season_start_month_day, get_seasons, user_today
from core.premium import filter_seasons_for_user
from cost import advisor
from cost.models import ComparisonRate, PassOffer
from cost.verdict import day_ticket, highest_price, ticket_prices

from .base import ScopedRouter
from .passes import SkiDays, _name, _user_passes
from .schemas import MoneyOut

router = ScopedRouter()

SHOWN = 5  # rows with passes; day tickets only is shown besides


class ComparedPass(Schema):
    name: str
    price: MoneyOut  # the offer's pre-sale price where it has one, or the price the user paid
    presale_until: date | None
    later_price: MoneyOut | None  # the price after the pre-sale, where ``price`` is the pre-sale one
    valid_from: date
    valid_until: date
    limited: bool  # a limit of days applies on a day skied: the comparison spreads those days itself


class ComparisonRow(Schema):
    passes: list[ComparedPass]  # none: day tickets only
    low: MoneyOut
    high: MoneyOut
    ticket_days: int
    days_on_passes: int
    unpriced_days: int  # ticket days without a price: not part of ``low`` and ``high``


class SkiedTicket(Schema):
    id: int
    name: str
    days: int
    low: MoneyOut
    high: MoneyOut
    currency: str
    own: bool


class MissingPrice(Schema):
    id: int
    name: str
    days: list[date]
    currency: str | None  # of the price there is, which can't be converted


class UsedRate(Schema):
    currency: str
    chf: str
    valid_from: date


class ComparisonOut(Schema):
    season: str
    running: bool
    seasons: list[str]  # those with a ski day, newest first
    days: int
    days_without_area: int
    currency: str
    rates: list[UsedRate]
    verdict: Literal["cheapest", "close", "incomplete", "no_offers", "no_days"]
    # What the verdict names: positions in ``rows``, None for the user's own passes
    named: list[int | None]
    rows: list[ComparisonRow]
    mine: ComparisonRow | None
    mine_left_out: bool  # own passes there are, but one is in a currency without a rate
    left_out: list[str]  # offers in a currency without a rate
    tickets: list[SkiedTicket]
    missing: list[MissingPrice]


def _offers(request, start):
    """The offers of the season that starts in the year ``start``."""
    offers = (
        request.scope.shared(PassOffer)
        .select_related("skiarea", "skiarea_network")
        .prefetch_related("skiarea_network__members")
        .order_by("pk")
    )
    season_start = _season_start_month_day(request.user)
    return [offer for offer in offers if advisor.season_of(offer, *season_start) == start]


def _rates(request, on):
    """{currency: its latest ``ComparisonRate`` that started on or before ``on``}."""
    found = request.scope.shared(ComparisonRate).filter(Q(valid_from__lte=on)).order_by("valid_from", "pk")
    return {rate.currency: rate for rate in found}


def _tickets(days, names, price_of, convertible):
    """The ticket prices of the areas skied, and the areas with days without a price that can be used."""
    priced, missing, unconvertible = defaultdict(list), defaultdict(list), {}
    for day, area_ids in sorted(days.items()):
        for area_id in area_ids:
            row = price_of(area_id, day)
            code = str(row.price.currency) if row else None
            if code in convertible:
                priced[area_id, code].append(row)
                continue
            missing[area_id].append(day)
            if code:
                unconvertible[area_id] = code
    tickets = [
        {
            "id": area_id,
            "name": names[area_id],
            "days": len(rows),
            "low": min(row.price for row in rows),
            "high": max(highest_price(row) or row.price for row in rows),
            "currency": code,
            "own": any(row.user_id is not None for row in rows),
        }
        for area_id, code in sorted(priced, key=lambda key: (names[key[0]], *key))
        for rows in [priced[area_id, code]]
    ]
    return tickets, [
        {"id": area_id, "name": names[area_id], "days": missing[area_id], "currency": unconvertible.get(area_id)}
        for area_id in sorted(missing, key=lambda area_id: (names[area_id], area_id))
    ]


def _currency(days, price_of, convertible):
    """The currency of most ticket days among those that can be converted into; CHF if equal."""
    count = Counter()
    for day, area_ids in days.items():
        ticket = day_ticket(area_ids, day, price_of).ticket
        if ticket is not None and str(ticket.currency) in convertible:
            count[str(ticket.currency)] += 1
    return min(count, key=lambda code: (-count[code], code != "CHF", code), default="CHF")


def _limited(season_pass, days):
    if season_pass.skiarea_id is not None:
        return False
    return any(
        season_pass.covers_day(area_id, day) and 0 < season_pass.member_on(area_id, day).max_days < 365
        for day, area_ids in days.items()
        for area_id in area_ids
    )


def _row(found, passes, currency, days):
    """A ``ComparisonRow``; ``passes`` is {pk: the ``ComparedPass`` of it}."""
    return {
        "passes": sorted((passes[pk] for pk in found.passes), key=lambda p: p["name"]),
        "low": {"amount": found.low, "currency": currency},
        "high": {"amount": found.high, "currency": currency},
        "ticket_days": found.ticket_days,
        "days_on_passes": days - found.ticket_days,
        "unpriced_days": len(found.unpriced),
    }


def _shown(result):
    """The best rows and day tickets only, in the order of the result."""
    with_passes = [row for row in result.rows if row.passes][:SHOWN]
    return [row for row in result.rows if not row.passes or row in with_passes]


def _named(rows, mine, same_passes):
    """(verdict, what it names: rows, None for the user's own passes), for ``rows`` cheapest first.

    ``same_passes(row)``: whether the row is made of what the user holds. The own passes stand among the rows by
    low plus high, behind a row on a tie; the first is named, with the next one that overlaps it. Left out are the
    own passes where they are the cheapest row's at a higher price, and, as no rivals of the own
    passes, rows of the same passes at no lower price and a row at the very same fixed amount.
    """
    ordered = rows
    if mine is not None and not mine.unpriced:
        best = rows[0]
        dearer = mine.low >= best.low and mine.high >= best.high and (mine.low, mine.high) != (best.low, best.high)
        if not (same_passes(best) and dearer):
            rivals = [
                row
                for row in rows
                if not (same_passes(row) and row.low >= mine.low and row.high >= mine.high)
                and not row.low == row.high == mine.low == mine.high
            ]
            ordered = sorted([*rivals, mine], key=lambda row: (row.low + row.high, row is mine))
    first = ordered[0]
    close = next((row for row in ordered[1:] if row.low <= first.high), None)
    named = [first] if close is None else [first, close]
    return "cheapest" if close is None else "close", [None if row is mine else row for row in named]


@router.get("/pass-comparison", response=ComparisonOut)
def pass_comparison(request, season: str = ""):
    """What the season's ski days would have cost with each listed pass, each pair and day tickets only.

    The days are those of ``/ticket-days``, before any pass covers them; offers and the user's own passes are those
    whose middle day is in the season. All totals are in ``currency``. ``rows`` are the best five and day tickets
    only, cheapest first; while the verdict is ``incomplete`` they lack the days without a price, and their order
    says nothing. ``close``: what ``named`` lists overlaps.
    """
    user = request.user
    first, last = (bound.date() for bound in request.scope.season(season))
    today = user_today(user)
    ski_days = SkiDays(request, [], over_passes=False)
    days = {day: areas for day, areas in ski_days.areas.items() if first <= day <= last}
    out = {
        "season": season,
        "running": first <= today <= last,
        "seasons": filter_seasons_for_user(get_seasons(user), user),
        "days": len(days),
        "days_without_area": sum(first <= day <= last for day in ski_days.without_area),
        "currency": "CHF",
        "rates": [],
        "verdict": "no_offers",
        "named": [],
        "rows": [],
        "mine": None,
        "mine_left_out": False,
        "left_out": [],
        "tickets": [],
        "missing": [],
    }
    offers = _offers(request, first.year)
    if not offers:
        return out
    if not days:
        return {**out, "verdict": "no_days"}

    rates = _rates(request, min(last, today))
    values = {code: rate.chf for code, rate in rates.items()}
    convertible = {"CHF", *values}
    price_of = ticket_prices(user, sorted({area_id for areas in days.values() for area_id in areas}))
    currency = _currency(days, price_of, convertible)

    def ticket_of(area_id, day):
        row = price_of(area_id, day)
        if row is None:
            return None
        return row.price.amount, (highest_price(row) or row.price).amount, str(row.price.currency)

    passes = [advisor.offer_pass(offer) for offer in offers]
    prices = {offer.pk: advisor.offer_price(offer) for offer in offers}
    result = advisor.compare(passes, prices, days, ticket_of, values, currency)
    listed = {}
    for offer, season_pass in zip(offers, passes):
        presale = offer.presale_price is not None
        listed[offer.pk] = {
            "name": _name(offer),
            "price": {"amount": Decimal(prices[offer.pk][0]), "currency": prices[offer.pk][2]},
            "presale_until": offer.presale_until if presale else None,
            "later_price": offer.price if presale else None,
            "valid_from": offer.valid_from,
            "valid_until": offer.valid_until,
            "limited": _limited(season_pass, days),
        }

    season_start = _season_start_month_day(user)
    own = [p for p in _user_passes(request) if advisor.season_of(p, *season_start) == first.year]
    paid = {p.pk: (p.price.amount, p.price.amount, str(p.price.currency)) for p in own}
    mine = advisor.total(own, paid, days, ticket_of, values, currency) if own else None

    out["currency"] = currency
    out["tickets"], out["missing"] = _tickets(days, ski_days.names, price_of, convertible)
    out["mine_left_out"] = bool(own) and mine is None
    out["left_out"] = sorted(listed[pk]["name"] for pk in result.left_out)
    if mine is not None:
        held = {
            p.pk: {
                "name": _name(p),
                "price": p.price,
                "presale_until": None,
                "later_price": None,
                "valid_from": p.valid_from,
                "valid_until": p.valid_until,
                "limited": _limited(p, days),
            }
            for p in own
        }
        out["mine"] = _row(mine, held, currency, len(days))
    if len(result.left_out) == len(offers):
        return out

    used = {currency, *(code for _, _, code in (*prices.values(), *paid.values()))}
    used |= {row["currency"] for row in out["tickets"]}
    if len(used) > 1:
        out["rates"] = [
            {"currency": code, "chf": f"{rates[code].chf.normalize():f}", "valid_from": rates[code].valid_from}
            for code in sorted(used & set(rates))
        ]

    rows = _shown(result)
    by_pk = {offer.pk: (offer.skiarea_id, offer.skiarea_network_id) for offer in offers}
    held_targets = sorted(((p.skiarea_id, p.skiarea_network_id) for p in own), key=str)

    def same_passes(row):
        return sorted((by_pk[pk] for pk in row.passes), key=str) == held_targets

    if result.verdict == "incomplete":
        out["verdict"], out["named"] = "incomplete", []
        # No order by price: day tickets only last, the rest by size and name
        rows.sort(key=lambda row: (not row.passes, len(row.passes), sorted(listed[pk]["name"] for pk in row.passes)))
    else:
        out["verdict"], named = _named(result.rows, mine, same_passes)
        # A named row can be further down than what is shown; the order stays that of the result
        rows = [row for row in result.rows if row in rows or row in named]
        out["named"] = [None if row is None else rows.index(row) for row in named]
    out["rows"] = [_row(row, listed, currency, len(days)) for row in rows]
    return out
