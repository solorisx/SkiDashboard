"""Whether and when a season pass paid off, compared with one full-day ticket per ski day.

All amounts are ``Decimal`` in the pass's currency; nothing is converted. A missing ticket price stays missing.
Where a day ticket has a range, the lowest price counts.
A day with several areas can cost as much as the highest price among them.
"""

import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, ROUND_UP, Decimal
from typing import NamedTuple

from django.db.models import Q
from djmoney.money import Money

from cost.models import TicketPrice

CENT = Decimal("0.01")


@dataclass(frozen=True)
class Verdict:
    """``saving`` is tickets minus price: negative while or when short.

    ``tickets`` and ``saving`` are at least that much if tickets are missing or ``from_lowest``.
    """

    state: str
    days: int
    cost_per_day: Money | None  # rounded half to even, as on the current pass pages
    tickets: Money | None  # the known ones; None without any
    unpriced_days: int
    saving: Money | None = None
    paid_off_on: date | None = None
    paid_off_day: int | None = None
    at_latest: bool = False  # up to the day it paid off, a ticket is missing or has a range
    more_days: int | None = None  # rounded up
    break_even_ticket: Money | None = None  # rounded up
    from_lowest: bool = False  # a counted ticket has a range


def verdict(price, tickets, valid_from, valid_until, today, ranged=frozenset()):
    """The verdict on one pass. ``tickets`` is [(day, Money or None)] by day, one per counted day.

    ``ranged`` are the days whose ticket is only the lowest price of a range.
    """
    currency = price.currency
    total, known, missing, paid = Decimal(0), 0, 0, None
    from_lowest = False
    for number, (day, ticket) in enumerate(tickets, 1):
        if ticket is None or ticket.currency != currency:
            missing += 1
        else:
            known += 1
            total += ticket.amount
            from_lowest = from_lowest or day in ranged
        if paid is None and total >= price.amount:
            paid = {"paid_off_on": day, "paid_off_day": number, "at_latest": missing > 0 or from_lowest}
    days = len(tickets)
    common = {
        "days": days,
        "cost_per_day": Money((price.amount / days).quantize(CENT, ROUND_HALF_EVEN), currency) if days else None,
        "tickets": Money(total, currency) if known else None,
        "unpriced_days": missing,
        "from_lowest": from_lowest,
    }
    saving = Money(total - price.amount, currency)
    if paid:
        return Verdict("paid_off", saving=saving, **paid, **common)
    left = price.amount - total
    if missing:
        each = (left / missing).quantize(CENT, ROUND_UP)
        return Verdict("unpriced", break_even_ticket=Money(each, currency), **common)
    if today > valid_until:
        return Verdict("not_paid_off", saving=saving, **common)
    if not days:
        return Verdict("not_started" if today < valid_from else "no_days", **common)
    # The rest divided by the average ticket; unknown while the tickets cost nothing
    more = math.ceil(left * known / total) if total else None
    return Verdict("open", saving=saving, more_days=more, **common)


class Assignment(NamedTuple):
    counted: dict  # {pass pk: {day: area ids}}
    elsewhere: dict  # {pass pk: the days it covers that count for another pass}
    uncovered: dict  # {day: area ids that no pass could take, so they cost a ticket}


def assign(passes, visits):
    """Give each ski day to one pass: a single-area pass before a network, then the earlier start, then the id.

    ``visits`` is [(day, area id)]; ``passes`` come with their network members loaded. An area of a day is uncovered
    if no pass covers it that day, or each that does has used up its days there.
    """
    order = sorted(passes, key=lambda p: (p.skiarea_id is None, p.valid_from, p.pk))

    def open_on(season_pass, area_id, day):
        """Whether the pass, which covers the area that day, has a day left there.

        The limit is that of the period that holds the day; the days used count over the whole pass.
        """
        if season_pass.skiarea_id is not None:
            return True
        limit = season_pass.member_on(area_id, day).max_days
        return not 0 < limit < 365 or used[season_pass.pk, area_id] < limit

    by_day = defaultdict(set)
    for day, area_id in visits:
        by_day[day].add(area_id)
    used = defaultdict(int)  # (pass pk, area id) -> days counted there
    counted, elsewhere, uncovered = defaultdict(dict), defaultdict(set), {}
    for day, areas in sorted(by_day.items()):
        taken, held = False, set()
        for season_pass in order:
            covered = {a for a in areas if season_pass.covers_day(a, day)}
            if not covered:
                continue
            allowed = {a for a in covered if open_on(season_pass, a, day)}
            held |= allowed
            if taken:
                elsewhere[season_pass.pk].add(day)
            elif allowed:
                for area_id in allowed:
                    used[season_pass.pk, area_id] += 1
                counted[season_pass.pk][day] = allowed
                taken = True
        if areas - held:
            uncovered[day] = areas - held
    return Assignment(counted, elsewhere, uncovered)


def ticket_prices(user, area_ids):
    """(area id, day) -> the user's own full-day ``TicketPrice``, else the general one, else None.

    Never another user's: the rows are filtered here.
    """
    rows = defaultdict(list)
    for ticket in TicketPrice.objects.filter(Q(user=user) | Q(user=None), skiarea_id__in=area_ids).order_by("pk"):
        rows[ticket.skiarea_id].append(ticket)
    for found in rows.values():
        found.sort(key=lambda ticket: ticket.user_id is None)

    def price_of(area_id, day):
        return next((ticket for ticket in rows.get(area_id, ()) if ticket.is_valid(day)), None)

    return price_of


class DayTicket(NamedTuple):
    ticket: Money | None  # in the currency asked for
    other_ticket: Money | None  # one in another currency; never converted
    source: str | None  # "own" or "listed": where the ticket shown comes from
    ticket_high: Money | None = None  # the highest price among the day's areas, if above ``ticket``
    other_ticket_high: Money | None = None  # the same for ``other_ticket``


def highest_price(row):
    """The highest price of a ``TicketPrice`` with a range, else None. A user's own price is exact."""
    if row is None or row.user_id is not None or row.price_high is None or row.price_high <= row.price.amount:
        return None
    return Money(row.price_high, row.price.currency)


def day_ticket(area_ids, day, price_of, currency=None):
    """The one full-day ticket of a day: the dearest known among its areas in ``currency``, by the lowest price.

    Its highest price is the highest among all of them, also one that starts lower than the chosen ticket.

    Without a ``currency`` (no pass) it is the CHF one if there is one, else the first by code, and ``other_ticket``
    is the dearest in the next currency. For a pass ``other_ticket`` is set only if its currency has no ticket.
    """
    dearest, highest = {}, {}
    for area_id in sorted(area_ids):
        row = price_of(area_id, day)
        if row is None:
            continue
        code = str(row.price.currency)
        best = dearest.get(code)
        # At the same amount the user's own price
        if best is None or (row.price.amount, row.user_id is not None) > (best.price.amount, best.user_id is not None):
            dearest[code] = row
        top = highest_price(row) or row.price
        highest[code] = max(highest.get(code, top), top)
    codes = sorted(dearest, key=lambda code: (code != "CHF", code))
    wanted = str(currency) if currency else next(iter(codes), None)
    found = dearest.get(wanted)
    other = next((dearest[code] for code in codes if code != wanted), None)
    if currency and found:
        other = None
    shown = found or other

    def above(row):
        """The highest price of the day in the currency of ``row``, if it is above the price of ``row``."""
        top = highest[str(row.price.currency)] if row else None
        return top if top and top > row.price else None

    return DayTicket(
        found.price if found else None,
        other.price if other else None,
        ("listed" if shown.user_id is None else "own") if shown else None,
        above(found),
        above(other),
    )


def pass_days(season_pass, counted, price_of):
    """[(day, DayTicket)] by day: the days counted for the pass, as ``assign`` gave them."""
    currency = season_pass.price.currency
    return [
        (day, day_ticket(areas, day, price_of, currency))
        for day, areas in sorted(counted.get(season_pass.pk, {}).items())
    ]


def pass_verdict(season_pass, days, today):
    """The verdict on a pass from its ``pass_days``."""
    tickets = [(day, found.ticket) for day, found in days]
    ranged = {day for day, found in days if found.ticket_high is not None}
    return verdict(season_pass.price, tickets, season_pass.valid_from, season_pass.valid_until, today, ranged)


def main_currency(days, price_of, convertible):
    """The currency of most ticket days among those that can be converted into; CHF if equal.

    ``days`` is {date: area ids}.
    """
    count = Counter()
    for day, area_ids in days.items():
        ticket = day_ticket(area_ids, day, price_of).ticket
        if ticket is not None and str(ticket.currency) in convertible:
            count[str(ticket.currency)] += 1
    return min(count, key=lambda code: (-count[code], code != "CHF", code), default="CHF")


def next_season_price(known, first, convertible):
    """The ``price_of`` of the season that starts on ``first``, from the ``known`` one of ``ticket_prices``.

    The season's own ticket, else the one of the same weekday before it; one in a currency without a rate gives way
    to one with.
    """

    def earlier(day):
        while day >= first:
            day -= timedelta(weeks=52)
        return day

    def price_of(area_id, day):
        own, before = known(area_id, day), known(area_id, earlier(day))
        usable = (row for row in (own, before) if row and str(row.price.currency) in convertible)
        return next(usable, own or before)

    return price_of
