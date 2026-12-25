"""What a season would have cost with other passes. The calculation is ``cost.advisor``; nothing is stored.

It reports what would have been cheapest, and never what to buy.
"""

import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from django.db.models import Q
from ninja import Query, Schema

from activities.utils.seasons import (
    _season_start_month_day,
    get_season_bounds,
    get_season_dates_containing,
    get_seasons,
    user_today,
)
from core.premium import filter_seasons_for_user
from cost import advisor
from cost.models import ComparisonRate, PassOffer
from cost.verdict import day_ticket, highest_price, ticket_prices

from .base import ScopedRouter
from .errors import ApiError
from .passes import SkiDays, _name, _user_passes
from .schemas import MoneyOut

router = ScopedRouter()

SHOWN = 5  # rows with passes; day tickets only is shown besides

# What can be asked of a planned season
ENTRIES, AREA_DAYS, ALL_DAYS = 50, 200, 250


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


class NextTicket(SkiedTicket):
    # For some of these days next season's price isn't known or has no rate: the one 364 days earlier counts
    from_last_season: bool


class PlannedArea(Schema):
    id: int
    name: str
    days: int  # in the season the days are taken from
    wanted: int  # in the season planned


class NextComparisonOut(ComparisonOut):
    """``season`` is next season; ``days`` and the tickets are the planned ones, ``days_without_area`` the basis's.

    ``seasons``: those the days can be taken from. ``no_days`` with ``rows``: no day is wanted anywhere.
    """

    basis: str
    basis_days: int  # ski days of the basis
    areas: list[PlannedArea]
    tickets: list[NextTicket]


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

    ``same_passes(row)``: whether the row is made of what the user holds, for the same ski days. The own passes stand among the rows by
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


def _empty(season):
    return {
        "season": season,
        "running": False,
        "seasons": [],
        "days": 0,
        "days_without_area": 0,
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


def _compare(request, out, offers, days, names, price_of, year, rate_day, bought=None, usual_days=()):
    """Fill ``out`` with what ``days`` cost with the ``offers`` of the season that starts in the year ``year``.

    ``bought``: the day the offers are bought, None when looking back. ``usual_days`` decide the currency while
    there is no day; then there are prices to show, and no winner.
    """
    rates = _rates(request, rate_day)
    values = {code: rate.chf for code, rate in rates.items()}
    convertible = {"CHF", *values}
    currency = _currency(days or usual_days, price_of, convertible)

    def ticket_of(area_id, day):
        row = price_of(area_id, day)
        if row is None:
            return None
        return row.price.amount, (highest_price(row) or row.price).amount, str(row.price.currency)

    passes = [advisor.offer_pass(offer) for offer in offers]
    prices = {offer.pk: advisor.offer_price(offer, bought) for offer in offers}
    result = advisor.compare(passes, prices, days, ticket_of, values, currency)
    listed = {}
    for offer, season_pass in zip(offers, passes):
        presale = offer.presale_price is not None and (bought is None or bought <= offer.presale_until)
        listed[offer.pk] = {
            "name": _name(offer),
            "price": {"amount": Decimal(prices[offer.pk][0]), "currency": prices[offer.pk][2]},
            "presale_until": offer.presale_until if presale else None,
            "later_price": offer.price if presale else None,
            "valid_from": offer.valid_from,
            "valid_until": offer.valid_until,
            "limited": _limited(season_pass, days),
        }

    season_start = _season_start_month_day(request.user)
    own = [p for p in _user_passes(request) if advisor.season_of(p, *season_start) == year]
    paid = {p.pk: (p.price.amount, p.price.amount, str(p.price.currency)) for p in own}
    mine = advisor.total(own, paid, days, ticket_of, values, currency) if own else None

    out["currency"] = currency
    out["tickets"], out["missing"] = _tickets(days, names, price_of, convertible)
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

    # Without a day every pass is listed: they are prices, not a ranking
    rows = _shown(result) if days else result.rows

    def held(season_pass):
        """What a pass is for, and which of the days it covers: with other dates it is another pass."""
        covered = sorted(
            (day, area_id)
            for day, area_ids in days.items()
            for area_id in area_ids
            if season_pass.covers_day(area_id, day)
        )
        return str((season_pass.skiarea_id, season_pass.skiarea_network_id)), covered

    by_pk = {season_pass.pk: held(season_pass) for season_pass in passes}
    own_held = sorted(map(held, own))

    def same_passes(row):
        return sorted(by_pk[pk] for pk in row.passes) == own_held

    if not days:
        out["verdict"] = "no_days"
    elif result.verdict == "incomplete":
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
        **_empty(season),
        "running": first <= today <= last,
        "seasons": filter_seasons_for_user(get_seasons(user), user),
        "days": len(days),
        "days_without_area": sum(first <= day <= last for day in ski_days.without_area),
    }
    offers = _offers(request, first.year)
    if not offers:
        return out
    if not days:
        return {**out, "verdict": "no_days"}

    price_of = ticket_prices(user, sorted({area_id for areas in days.values() for area_id in areas}))
    return _compare(request, out, offers, days, ski_days.names, price_of, first.year, min(last, today))


def _label(year):
    return f"{year:04d}-{year + 1:04d}"


def _wanted(entries):
    """{area id: days} from "area:days" entries; 422 for anything else."""
    wanted = {}
    if len(entries) > ENTRIES:
        raise ApiError(422)
    for entry in entries:
        found = re.fullmatch(r"([0-9]{1,18}):([0-9]{1,3})", entry)
        if not found or int(found[1]) in wanted or int(found[2]) > AREA_DAYS:
            raise ApiError(422)
        wanted[int(found[1])] = int(found[2])
    if sum(wanted.values()) > ALL_DAYS:
        raise ApiError(422)
    return wanted


@router.get("/pass-comparison/next", response=NextComparisonOut)
def next_pass_comparison(request, basis: str = "", days: list[str] = Query([])):
    """What next season would cost with each listed pass, if the days of ``basis`` were skied again.

    ``basis``: this season or the last, without it the one with more ski days. ``days``: "area:number" for each
    area of the basis that is to have another number of days; at most 50, up to 200 each and 250 in all. Offers and
    own passes are next season's, offers at the price of today; a day ticket is next season's where known. The
    answer otherwise reads as that of ``/pass-comparison``. Nothing is stored.
    """
    user = request.user
    wanted = _wanted(days)
    today = user_today(user)
    year = get_season_dates_containing(today, user)[0].year
    ski_days = SkiDays(request, [], over_passes=False)

    skied = {}  # start year -> {date: area ids}
    for start in (year, year - 1):
        first, last = (bound.date() for bound in get_season_bounds(start, user))
        skied[start] = {day: areas for day, areas in ski_days.areas.items() if first <= day <= last}
    allowed = filter_seasons_for_user([_label(year), _label(year - 1)], user)
    if basis:
        start = request.scope.season(basis)[0].year
        if start not in skied:
            raise ApiError(422)
    else:
        start = max((int(label[:4]) for label in allowed), key=lambda each: (len(skied[each]), each), default=year)
    first, last = (bound.date() for bound in get_season_bounds(start, user))
    used = skied[start]
    counts = Counter(area_id for areas in used.values() for area_id in areas)
    if not set(wanted) <= set(counts):
        raise ApiError(422)

    next_first, next_last = (bound.date() for bound in get_season_bounds(year + 1, user))
    planned = advisor.plan(used, wanted, next_first, next_last, years=year + 1 - start)
    number = Counter(area_id for areas in planned.values() for area_id in areas)
    if any(number[area_id] != wanted[area_id] for area_id in wanted):
        raise ApiError(422)  # more days than the season has

    out = {
        **_empty(_label(year + 1)),
        "seasons": [label for label in allowed if skied[int(label[:4])]],
        "days": len(planned),
        "days_without_area": sum(first <= day <= last for day in ski_days.without_area),
        "basis": _label(start),
        "basis_days": len(used),
        "areas": [],
    }
    offers = _offers(request, year + 1)
    if not offers:
        return out
    if not used:
        return {**out, "verdict": "no_days"}
    out["areas"] = [
        {"id": area_id, "name": ski_days.names[area_id], "days": counts[area_id], "wanted": number[area_id]}
        for area_id in sorted(counts, key=lambda area_id: (ski_days.names[area_id], area_id))
    ]

    known = ticket_prices(user, sorted(counts))

    def earlier(day):
        """The same weekday before the planned season."""
        while day >= next_first:
            day -= timedelta(weeks=52)
        return day

    convertible = {"CHF", *_rates(request, today)}

    def price_of(area_id, day):
        """Next season's ticket, else the one before; one in a currency without a rate gives way to one with."""
        own, before = known(area_id, day), known(area_id, earlier(day))
        usable = (row for row in (own, before) if row and str(row.price.currency) in convertible)
        return next(usable, own or before)

    _compare(request, out, offers, planned, ski_days.names, price_of, year + 1, today, today, used)
    for ticket in out["tickets"]:
        ticket["from_last_season"] = any(
            ticket["id"] in areas and price_of(ticket["id"], day) is not known(ticket["id"], day)
            for day, areas in planned.items()
        )
    return out
