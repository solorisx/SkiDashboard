"""The public season pass calculator: what areas and days would cost with each listed pass and with day tickets.

No account. Only general data is read: listed offers, listed ticket prices and rates, never a user's own. The inputs,
a visitor's own day-ticket prices among them, are in the address and are stored nowhere.
"""

import math
import re
from collections import Counter
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from typing import NamedTuple
from zoneinfo import ZoneInfo

from django.db.models import Prefetch
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from djmoney.money import Money

from activities.utils.seasons import get_season_dates_containing
from core.public_pages import by_name
from core.templatetags.sl_format import amount as amount_text, sl_date
from cost import advisor
from cost.models import ComparisonRate, PassOffer
from cost.verdict import CENT, highest_price, main_currency, next_season_price, ticket_prices
from osm.models import SkiAreaNetworkMember

AREAS, AREA_DAYS, ALL_DAYS = 8, 100, 150
SHOWN = 5  # rows with passes; day tickets only is shown besides
SEASON_START = (7, 1)  # the visitor has no setting
ZONE = ZoneInfo("Europe/Zurich")  # where a pre-sale ends; the server's own time is UTC

NUMBER = re.compile(r"[0-9]{1,18}")

OWN_MOST = Decimal("999.99")  # the highest day-ticket price a visitor can enter
TYPED_MOST = 20  # the longest text that comes back in the field of a refused price
PRICE = re.compile(r"[0-9]{1,18}(\.[0-9]{1,2})?|\.[0-9]{1,2}")
OWN_FIELD = re.compile(r"own-([0-9]{1,18})-(CHF|EUR)")  # the form's field of a visitor's price
TYPED_FIELD = re.compile(r"own-([0-9]{1,18})-(.*)", re.DOTALL)  # also one that is refused
# Countries that pay in euro, for the currency of that field
EURO = frozenset("AD AT BE BG CY DE EE ES FI FR GR HR IE IT LT LU LV MC ME MT NL PT SI SK SM VA XK".split())


class Refused(Exception):
    """Inputs the page does not take; the message says why."""


class RefusedPrice(Refused):
    """A typed price that isn't one."""


def today():
    return timezone.localdate(timezone=ZONE)


def _number(text):
    return int(text) if NUMBER.fullmatch(text) else None


def _typed(price):
    """A price as somebody typed it: "67,50" is "67.50"."""
    return price.strip().replace(",", ".")


def price_hint(names):
    """The refusal of the prices of these areas: which, and how to write one. Without a name, only how."""
    most = {"most": OWN_MOST}
    if not names:
        return _("Enter a day-ticket price from 0 to %(most)s, in CHF or EUR.") % most
    text = _("%(areas)s: enter a day-ticket price from 0 to %(most)s, for example 67.50.")
    return text % {**most, "areas": ", ".join(names)}


def _own_price(text):
    """(amount, currency) of "85-CHF", or None for anything else."""
    amount, _sep, code = text.partition("-")
    if code not in ("CHF", "EUR") or not PRICE.fullmatch(amount) or Decimal(amount) > OWN_MOST:
        return None
    return Decimal(amount), code


def _wanted(entries):
    """({area id: days}, {area id: own price}) from (area, days, price) texts, the same area added up.

    A price is "85-CHF" or None. ``Refused`` for anything else.
    """
    wanted, own = Counter(), {}
    # More entries than fields of the form: nothing the page made
    if len(entries) > 2 * AREAS:
        raise Refused(_("Choose at most %(areas)s ski areas.") % {"areas": AREAS})
    for area, days, text in entries:
        area_id, number = _number(area), _number(days)
        if area_id is None:
            raise Refused(_("Choose a ski area for each number of days."))
        if number is None or not 1 <= number <= AREA_DAYS:
            raise Refused(_("Enter 1 to %(days)s days for each ski area.") % {"days": AREA_DAYS})
        wanted[area_id] += number
        if text is None:
            continue
        price = _own_price(text)
        if price is None:
            raise RefusedPrice(price_hint(()))
        if own.setdefault(area_id, price) != price:
            raise Refused(_("Enter one day-ticket price for each ski area."))
    if not wanted:
        raise Refused(_("Choose a ski area and enter your days."))
    if len(wanted) > AREAS:
        raise Refused(_("Choose at most %(areas)s ski areas.") % {"areas": AREAS})
    if max(wanted.values()) > AREA_DAYS:
        raise Refused(_("Enter 1 to %(days)s days for each ski area.") % {"days": AREA_DAYS})
    if sum(wanted.values()) > ALL_DAYS:
        raise Refused(_("Enter at most %(days)s days in all.") % {"days": ALL_DAYS})
    return dict(wanted), own


def _own_fields(query):
    """[(area id text, "85-CHF")] of the price fields that are filled in."""
    fields = []
    for name in query:
        if not name.startswith("own-"):
            continue
        field = OWN_FIELD.fullmatch(name)
        for value in map(_typed, query.getlist(name)):
            if value:
                # A field the form doesn't have is refused like a wrong price
                fields.append((field[1], f"{value}-{field[2]}") if field else (None, value))
    return fields


def from_form(query):
    """What the form sent, as ``_wanted`` gives it. A row with nothing filled in is left out, as is the price of an
    area that no row has any more.
    """
    areas, days = query.getlist("area"), query.getlist("days")
    length = max(len(areas), len(days))
    areas, days = areas + [""] * (length - len(areas)), days + [""] * (length - len(days))
    entries = [(area, number.strip(), None) for area, number in zip(areas, days) if area or number.strip()]
    wanted, _none = _wanted(entries)
    own = {}
    fields = _own_fields(query)
    if len(fields) > 2 * AREAS:
        raise Refused(_("Choose at most %(areas)s ski areas.") % {"areas": AREAS})
    for area, text in fields:
        price = _own_price(text)
        if area is None or price is None:
            raise RefusedPrice(price_hint(()))
        if own.setdefault(int(area), price) != price:
            raise Refused(_("Enter one day-ticket price for each ski area."))
    return wanted, {area_id: price for area_id, price in own.items() if area_id in wanted}


def from_address(query):
    """What the address holds, as ``_wanted`` gives it. An entry is "area:days" or "area:days:price-currency"."""
    entries = []
    for entry in query.getlist("in"):
        area, _sep, rest = entry.partition(":")
        days, sep, price = rest.partition(":")
        entries.append((area, days, price if sep else None))
    return _wanted(entries)


def as_typed(query):
    """Refused inputs, so that they can be put right in the form.

    Returns (area id, days text, own price) per row, {area id: currency or None} of the areas that had a price,
    whether or not it can be taken, and {area id: text} of the prices that can't, as they were typed.
    """
    prices, asked, wrong = {}, {}, {}

    def note(area_id, text, code):
        amount = _typed(text)
        asked.setdefault(area_id, None)
        price = _own_price(f"{amount}-{code}")
        if price:
            prices.setdefault(area_id, price)
        elif amount and code in ("CHF", "EUR"):
            # Nobody types a longer price: that isn't given back
            wrong.setdefault(area_id, text.strip() if len(text) <= TYPED_MOST else "")
        if code in ("CHF", "EUR") and asked[area_id] is None:
            asked[area_id] = code

    for name in query:
        if field := TYPED_FIELD.fullmatch(name):
            for value in query.getlist(name):
                note(int(field[1]), value, field[2])
    typed = list(zip(query.getlist("area"), query.getlist("days")))
    for entry in query.getlist("in"):
        area, _sep, rest = entry.partition(":")
        days, sep, price = rest.partition(":")
        typed.append((area, days))
        if sep and _number(area) is not None:
            amount, _sep, code = price.partition("-")
            note(_number(area), amount, code)
    asked.update({area_id: price[1] for area_id, price in prices.items()})
    rows = [
        (_number(area), days if _number(days) is not None else "", prices.get(_number(area)))
        for area, days in typed[:AREAS]
    ]
    return rows, asked, wrong


def _plain(amount):
    """An amount as the address and a number field have it: "85" or "85.5"."""
    return f"{amount.normalize():f}"


def address(wanted, own):
    """The query of a result: one address for the same areas, days and prices."""
    entries = (
        f"{area_id}:{days}" + (f":{_plain(own[area_id][0])}-{own[area_id][1]}" if area_id in own else "")
        for area_id, days in wanted.items()
    )
    return "&".join(f"in={entry}" for entry in sorted(entries))


def form_rows(entries, areas, fields, wrong):
    """The rows of the form: those filled in, and one empty one while there is room.

    ``entries`` are (area id, days, own price); ``fields`` is {area id: currency} of the areas that get a price field.
    ``wrong`` are the prices that were refused, as typed. An area entered twice has its field at the first row only.
    """
    rows, asked = [], set()
    for area, days, price in entries[:AREAS]:
        own = None
        if area in areas and area in fields and area not in asked:
            asked.add(area)
            value = wrong.get(area, _plain(price[0]) if price else "")
            own = {"area": areas[area], "code": fields[area], "value": value, "wrong": area in wrong}
        rows.append({"area": area, "days": days, "own": own})
    return rows + [{"area": None, "days": "", "own": None}] * (len(rows) < AREAS)


def offered():
    """The number of offers of the season the calculator shows. One query."""
    offers = PassOffer.objects.only("valid_from", "valid_until")
    seasons = Counter(advisor.season_of(offer, *SEASON_START) for offer in offers)
    return seasons[max(seasons)] if seasons else 0


def season_label(year):
    return f"{year}/{(year + 1) % 100:02d}"


class Listed:
    """The offers of the latest season that has one, with their areas."""

    def __init__(self):
        members = SkiAreaNetworkMember.objects.select_related("member").defer("member__geom")
        offers = list(
            PassOffer.objects.select_related("skiarea", "skiarea_network")
            .defer("skiarea__geom")
            .prefetch_related(Prefetch("skiarea_network__members", queryset=members))
            .order_by("pk")
        )
        seasons = {offer.pk: advisor.season_of(offer, *SEASON_START) for offer in offers}
        self.year = max(seasons.values(), default=None)
        self.offers = [offer for offer in offers if seasons[offer.pk] == self.year]
        now = {_target(offer) for offer in self.offers}
        self.not_yet = sorted(
            {
                _name(offer)
                for offer in offers
                if self.year is not None and seasons[offer.pk] == self.year - 1 and _target(offer) not in now
            },
            key=by_name,
        )
        counts = Counter(map(_name, self.offers))
        self.names = {
            offer.pk: (
                _name(offer)
                if counts[_name(offer)] == 1
                else f"{_name(offer)} ({sl_date(offer.valid_from)} – {sl_date(offer.valid_until)})"
            )
            for offer in self.offers
        }
        self.areas = {}  # {area id: name} of everything an offer covers
        countries = {}
        for offer in self.offers:
            if offer.skiarea_id is not None:
                covered = [offer.skiarea]
            else:
                covered = [member.member for member in offer.skiarea_network.members.all() if _during(member, offer)]
            for area in covered:
                self.areas[area.pk] = area.name
                countries[area.pk] = str(area.country or "")
        self.currencies = {pk: "EUR" if code in EURO else "CHF" for pk, code in countries.items()}
        self.areas = {
            pk: name for pk, name in sorted(self.areas.items(), key=lambda item: (by_name(item[1] or ""), item[0]))
        }
        self.areas = {pk: name for pk, name in self.areas.items() if name}

    def passes(self, on):
        """The passes as the bare page lists them, each in its own currency."""
        return sorted(
            (
                {"name": self.names[offer.pk], "price": _price_text(offer, on, str(offer.price.currency))}
                for offer in self.offers
            ),
            key=lambda item: by_name(item["name"]),
        )

    def as_of(self, tickets=()):
        """The oldest date on which one of these prices was entered or confirmed."""
        dates = [row.updated_at for row in (*self.offers, *tickets)]
        return sl_date(timezone.localtime(min(dates), ZONE)) if dates else None


def _target(offer):
    return offer.skiarea_id, offer.skiarea_network_id


def _name(offer):
    covered = offer.skiarea or offer.skiarea_network
    return covered.name or ""


def _amount(value):
    return amount_text(value, 0 if value == int(value) else 2)


def money(currency, low, high=None):
    """ "CHF 65" or "CHF 65 to 89"."""
    if high is None or high == low:
        return f"{currency}\u00a0{_amount(low)}"
    return _("%(currency)s\u00a0%(low)s to %(high)s") % {
        "currency": currency,
        "low": _amount(low),
        "high": _amount(high),
    }


def _price_text(offer, on, currency):
    """What the offer costs on ``on``, with the price after a pre-sale."""
    price = advisor.offer_price(offer, on)[0]
    if offer.presale_price is not None and on <= offer.presale_until:
        return _("%(price)s until %(day)s, then %(later)s") % {
            "price": money(currency, price),
            "day": sl_date(offer.presale_until),
            "later": money(currency, offer.price.amount),
        }
    return money(currency, price)


class OwnPrice(NamedTuple):
    """A visitor's day-ticket price, exact and never saved; the fields of a ``TicketPrice`` that a ticket is read by."""

    price: Money
    price_high: None = None
    user_id: None = None


def _percent(value, scale):
    return f"{min(100 * value / scale, 100):.2f}"


def compare(listed, wanted, own, on):
    """The result for {area id: days}, areas of ``listed`` only, with prices and rates as they are on ``on``.

    ``own`` is {area id: (amount, currency)} of the visitor's day-ticket prices; a listed price goes before one.
    """
    first = date(listed.year, *SEASON_START)
    last = get_season_dates_containing(first)[1].date()
    days = advisor.plan({}, wanted, first, last)

    rates = {
        rate.currency: rate for rate in ComparisonRate.objects.filter(valid_from__lte=on).order_by("valid_from", "pk")
    }
    values = {code: rate.chf for code, rate in rates.items()}
    convertible = {"CHF", *values}
    known = ticket_prices(None, sorted(wanted))
    listed_price = next_season_price(known, first, convertible)
    mine = {area_id: OwnPrice(Money(amount, code)) for area_id, (amount, code) in own.items() if code in convertible}

    def usable(row):
        return row is not None and str(row.price.currency) in convertible

    def price_of(area_id, day):
        row = listed_price(area_id, day)
        return row if usable(row) or area_id not in mine else mine[area_id]

    currency = main_currency(days, price_of, convertible)

    def ticket_of(area_id, day):
        row = price_of(area_id, day)
        if row is None:
            return None
        return row.price.amount, (highest_price(row) or row.price).amount, str(row.price.currency)

    passes = [advisor.offer_pass(offer) for offer in listed.offers]
    prices = {offer.pk: advisor.offer_price(offer, on) for offer in listed.offers}
    result = advisor.compare(passes, prices, days, ticket_of, values, currency)

    tickets, used, missing, codes, fields, counted = [], [], [], {currency}, {}, []
    for area_id in sorted(wanted, key=lambda area_id: (by_name(listed.areas[area_id]), area_id)):
        dates = [day for day, area_ids in days.items() if area_id in area_ids]
        found = [(day, price_of(area_id, day)) for day in dates]
        found = [(day, row) for day, row in found if usable(row)]
        ticket = {"name": listed.areas[area_id], "days": _days(wanted[area_id])}
        ticket.update(price=None, season=None, own=None, no_rate=None, uncounted=None)
        # Listed, but in a currency without a rate: shown, as it is not part of any amount
        rows = [row for row in (listed_price(area_id, day) for day in dates) if row and not usable(row)]
        if rows:
            code = str(rows[0].price.currency)
            rows = [row for row in rows if str(row.price.currency) == code]
            low = min(row.price.amount for row in rows)
            high = max((highest_price(row) or row.price).amount for row in rows)
            ticket["uncounted"] = {"price": money(code, low, high), "code": code}
        if len(found) < len(dates):
            missing.append((area_id, listed.areas[area_id]))
        if any(isinstance(row, OwnPrice) for _day, row in found):
            row = mine[area_id]
            ticket["own"] = money(str(row.price.currency), row.price.amount)
            codes.add(str(row.price.currency))
            counted.append(listed.areas[area_id])
        if not all(usable(listed_price(area_id, day)) for day in dates):
            code = own[area_id][1] if area_id in own else listed.currencies[area_id]
            fields[area_id] = code
            if area_id in own and code not in convertible:
                ticket["no_rate"] = code
        found = [(day, row) for day, row in found if not isinstance(row, OwnPrice)]
        if found:
            code = str(found[0][1].price.currency)
            found = [(day, row) for day, row in found if str(row.price.currency) == code]
            rows = [row for _day, row in found]
            used += rows
            codes.add(code)
            low = min(row.price.amount for row in rows)
            high = max((highest_price(row) or row.price).amount for row in rows)
            ticket["price"] = money(code, low, high)
            # Only for a price taken from a year before, not for one of this season that leaves days out
            if any(row != known(area_id, day) for day, row in found):
                ticket["season"] = season_label(listed.year - 1)
        tickets.append(ticket)
    codes |= {prices[offer.pk][2] for offer in listed.offers if offer.pk not in result.left_out}

    with_passes = [row for row in result.rows if row.passes][:SHOWN]
    shown = [row for row in result.rows if not row.passes or row in with_passes]
    if result.verdict == "incomplete":
        # No order by price: day tickets only last, the rest by size and name
        shown.sort(
            key=lambda row: (not row.passes, len(row.passes), sorted(by_name(listed.names[pk]) for pk in row.passes))
        )
    no_pass = next(row for row in result.rows if not row.passes)
    offers = {offer.pk: offer for offer in listed.offers}
    in_result = {season_pass.pk: season_pass for season_pass in passes}
    factors = {"CHF": Decimal(1), **values}

    def cost(row):
        if row.unpriced and not row.low:
            # Nothing is known to add up
            return _("Day-ticket price missing")
        if row.unpriced:
            return _("at least %(amount)s") % {"amount": money(currency, row.low)}
        return money(currency, row.low, row.high)

    def title(row):
        return " + ".join(sorted((listed.names[pk] for pk in row.passes), key=by_name)) or _("Day tickets only")

    def figures(row):
        """What a row's passes cost, what they save in day tickets and from how many days on that is more."""
        price = sum(
            (
                prices[pk][0] * (1 if prices[pk][2] == currency else factors[prices[pk][2]] / factors[currency])
                for pk in row.passes
            ),
            Decimal(0),
        ).quantize(CENT, ROUND_HALF_EVEN)
        covered = len(days) - row.ticket_days
        low, high = no_pass.low - (row.low - price), no_pass.high - (row.high - price)
        unpriced = bool(set(no_pass.unpriced) - set(row.unpriced))
        after = None
        if covered and low > 0 and not unpriced:
            early, late = math.ceil(price * covered / high), math.ceil(price * covered / low)
            after = _pays_off(early, late, _most_days([in_result[pk] for pk in row.passes], days))
        return price, covered, low, high, unpriced, after

    found = {row.passes: figures(row) for row in shown if row.passes}
    scale = max((max(price, high) for price, _n, _low, high, _u, _a in found.values()), default=0) or 1
    rows = []
    for row in shown:
        item = {"name": title(row), "cost": cost(row), "bar": None, "covers": None, "notes": []}
        item["cheapest"] = result.verdict == "cheapest" and row is result.rows[0]
        if row.passes:
            price, covered, low, high, unpriced, after = found[row.passes]
            # An empty bar would read as nothing saved where that isn't known
            unknown = unpriced and not high
            if not unknown:
                item["bar"] = {
                    "low": _percent(low, scale),
                    "high": _percent(high, scale),
                    "price": _percent(price, scale),
                }
            item["covers"] = ngettext(
                "Covers %(covered)s of your %(days)s day", "Covers %(covered)s of your %(days)s days", len(days)
            ) % {"covered": covered, "days": len(days)}
            saved = money(currency, low, high)
            if unknown:
                item["saves"] = _("What it saves isn't known, as a day-ticket price is missing")
            elif unpriced:
                item["saves"] = _("Saves day tickets for at least %(amount)s") % {"amount": money(currency, low)}
            else:
                item["saves"] = _("Saves day tickets for %(amount)s") % {"amount": saved}
            item["after"] = after
            item["prices"] = [
                (listed.names[pk] if len(row.passes) > 1 else None, _price_text(offers[pk], on, prices[pk][2]))
                for pk in row.passes
            ]
            if any(_limited(in_result[pk], days) for pk in row.passes):
                item["notes"].append(
                    _("This pass limits the days at some areas. They are spread for the lowest total.")
                )
        rows.append(item)

    verdict = result.verdict
    if len(result.left_out) == len(listed.offers):
        verdict = "none"
    head = {"state": verdict, "days": _days(len(days)), "tickets": cost(no_pass), "enter": None}
    if no_pass.unpriced and not no_pass.low:
        head["tickets"] = None
    # Said once: not again below where the verdict names day tickets itself
    named = [result.rows[0], *result.close[:1]] if verdict in ("cheapest", "close") else []
    if no_pass in named:
        head["tickets"] = None
    best = result.rows[0]
    if verdict == "cheapest":
        head["title"] = (
            _("%(name)s would be cheapest") % {"name": title(best)}
            if best.passes
            else _("Day tickets would be cheapest")
        )
        head["cost"] = cost(best)
    elif verdict == "close":
        head["title"] = _("Too close to call")
        head["cost"] = _("%(first)s: %(first_cost)s. %(second)s: %(second_cost)s.") % {
            "first": title(best),
            "first_cost": cost(best),
            "second": title(result.close[0]),
            "second_cost": cost(result.close[0]),
        }
    elif verdict == "incomplete":
        head["title"] = _("A day-ticket price is missing")
        head["cost"] = _("No pass can be named the cheapest. No price for: %(areas)s.") % {
            "areas": ", ".join(name for _area_id, name in missing)
        }
        # The first field that is still to be filled in
        head["enter"] = next((area_id for area_id, _name_ in missing if area_id in fields and area_id not in own), None)
    else:
        head["title"] = _("No listed pass can be compared")
        head["cost"] = None

    return {
        "head": head,
        "rows": rows,
        "tickets": tickets,
        "fields": fields,
        "own": counted,
        "ranged": any(row.low != row.high for row in shown),
        "left_out": sorted((listed.names[pk] for pk in result.left_out), key=by_name),
        "rates": [
            {"currency": code, "chf": f"{rates[code].chf.normalize():f}", "from": sl_date(rates[code].valid_from)}
            for code in sorted(codes & set(rates))
        ],
        "as_of": listed.as_of(used),
    }


def _pays_off(early, late, most):
    """From how many days on the passes pay off, at the highest and the lowest ticket; ``most`` is their limit."""
    if most is not None and early > most:
        return _("Doesn't pay off within the limit of days")
    after = _days(early) if early == late else _("%(early)s to %(late)s days") % {"early": early, "late": late}
    if most is not None and late > most:
        return _("Pays off after %(days)s, or not within the limit of days") % {"days": _days(early)}
    return _("Pays off after %(days)s") % {"days": after}


def _most_days(passes, days):
    """The most days the passes could ever cover at the areas of ``days``; None if one of them has no limit there."""
    most = 0
    for area_id in set().union(*days.values()):
        for season_pass in passes:
            if season_pass.skiarea_id is not None:
                if season_pass.skiarea_id == area_id:
                    return None
                continue
            limits = [
                member.max_days
                for member in season_pass.skiarea_network.members.all()
                if member.member_id == area_id and _during(member, season_pass)
            ]
            if any(not 0 < limit < 365 for limit in limits):
                return None
            most += max(limits, default=0)
    return most


def _during(member, offer):
    """Whether the membership overlaps the time the pass or offer is valid."""
    return (member.valid_from is None or member.valid_from <= offer.valid_until) and (
        member.valid_to is None or member.valid_to >= offer.valid_from
    )


def _days(number):
    return ngettext("%(number)s day", "%(number)s days", number) % {"number": number}


def _limited(season_pass, days):
    return season_pass.skiarea_id is None and any(
        season_pass.covers_day(area_id, day) and 0 < season_pass.member_on(area_id, day).max_days < 365
        for day, area_ids in days.items()
        for area_id in area_ids
    )
