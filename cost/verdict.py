"""Whether and when a season pass paid off, compared with one full-day ticket per ski day.

All amounts are ``Decimal`` in the pass's currency; nothing is converted. A missing ticket price stays missing.
"""

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, ROUND_UP, Decimal

from django.db.models import Q
from djmoney.money import Money

from cost.models import TicketPrice

CENT = Decimal("0.01")


@dataclass(frozen=True)
class Verdict:
    """``saving`` is tickets minus price: negative while or when short, at least that much if tickets are missing."""

    state: str
    days: int
    cost_per_day: Money | None  # rounded half to even, as on the current pass pages
    tickets: Money | None  # the known ones; None without any
    unpriced_days: int
    saving: Money | None = None
    paid_off_on: date | None = None
    paid_off_day: int | None = None
    at_latest: bool = False  # a ticket is missing before the day it paid off
    more_days: int | None = None  # rounded up
    break_even_ticket: Money | None = None  # rounded up


def verdict(price, tickets, valid_from, valid_until, today):
    """The verdict on one pass. ``tickets`` is [(day, Money or None)] by day, one per counted day."""
    currency = price.currency
    total, known, missing, paid = Decimal(0), 0, 0, None
    for number, (day, ticket) in enumerate(tickets, 1):
        if ticket is None or ticket.currency != currency:
            missing += 1
        else:
            known += 1
            total += ticket.amount
        if paid is None and total >= price.amount:
            paid = {"paid_off_on": day, "paid_off_day": number, "at_latest": missing > 0}
    days = len(tickets)
    common = {
        "days": days,
        "cost_per_day": Money((price.amount / days).quantize(CENT, ROUND_HALF_EVEN), currency) if days else None,
        "tickets": Money(total, currency) if known else None,
        "unpriced_days": missing,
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


def assign(passes, visits):
    """Give each ski day to one pass: a single-area pass before a network, then the earlier start, then the id.

    ``visits`` is [(day, area id)]; ``passes`` come with their network members loaded. Returns
    ({pass pk: {day: area ids}}, {pass pk: the days it covers that count for another pass}).
    """
    order = sorted(passes, key=lambda p: (p.skiarea_id is None, p.valid_from, p.pk))
    limits = {
        (p.pk, member.member_id): member.max_days
        for p in order
        if p.skiarea_id is None and p.skiarea_network_id is not None
        for member in p.skiarea_network.members.all()
        if 0 < member.max_days < 365
    }
    by_day = defaultdict(set)
    for day, area_id in visits:
        by_day[day].add(area_id)
    used = defaultdict(int)  # (pass pk, area id) -> days counted there
    counted, elsewhere = defaultdict(dict), defaultdict(set)
    for day, areas in sorted(by_day.items()):
        taken = False
        for season_pass in order:
            covered = {a for a in areas if season_pass.covers_day(a, day)}
            if not covered:
                continue
            if taken:
                elsewhere[season_pass.pk].add(day)
                continue
            allowed = {
                a
                for a in covered
                if (season_pass.pk, a) not in limits or used[season_pass.pk, a] < limits[season_pass.pk, a]
            }
            if allowed:
                for area_id in allowed:
                    used[season_pass.pk, area_id] += 1
                counted[season_pass.pk][day] = allowed
                taken = True
    return counted, elsewhere


def ticket_prices(user, area_ids):
    """(area id, day) -> the user's own full-day ticket, else the general one, else None.

    Never another user's: the rows are filtered here.
    """
    rows = defaultdict(list)
    for ticket in TicketPrice.objects.filter(Q(user=user) | Q(user=None), skiarea_id__in=area_ids).order_by("pk"):
        rows[ticket.skiarea_id].append(ticket)
    for found in rows.values():
        found.sort(key=lambda ticket: ticket.user_id is None)

    def price_of(area_id, day):
        return next((ticket.price for ticket in rows.get(area_id, ()) if ticket.is_valid(day)), None)

    return price_of


def day_ticket(area_ids, day, price_of, currency):
    """The dearest known ticket in the pass's currency among the day's areas, or None."""
    found = [t for t in (price_of(a, day) for a in area_ids) if t is not None and t.currency == currency]
    return max(found, key=lambda ticket: ticket.amount, default=None)


def pass_verdicts(user, passes, visits, today):
    """{pass pk: (Verdict, number of days that count for another pass)} for the user's ``passes``."""
    counted, elsewhere = assign(passes, visits)
    price_of = ticket_prices(user, {a for days in counted.values() for areas in days.values() for a in areas})
    result = {}
    for season_pass in passes:
        currency = season_pass.price.currency
        tickets = [
            (day, day_ticket(areas, day, price_of, currency))
            for day, areas in sorted(counted.get(season_pass.pk, {}).items())
        ]
        found = verdict(season_pass.price, tickets, season_pass.valid_from, season_pass.valid_until, today)
        result[season_pass.pk] = (found, len(elsewhere.get(season_pass.pk, ())))
    return result
