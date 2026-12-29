"""The user's season passes, their ski days and whether they paid off. The calculation is ``cost.verdict``.

Which pass a ski day counts for comes from ``ski_days`` alone, so that the list, the page of a pass, the days without
a pass and the page of a day agree.
"""

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from decimal import Decimal
from typing import Literal

from django.contrib.postgres.aggregates import ArrayAgg
from django.db.models import Q
from django.http import Http404
from ninja import Field, Schema, Status
from pydantic import ConfigDict, model_validator
from pydantic_core import PydanticCustomError

from activities.models import Activity
from activities.utils.seasons import (
    _season_start_month_day,
    get_season_dates_containing,
    local_date,
    season_start_datetime,
    user_today,
)
from core.premium import filter_seasons_for_user
from core.ratelimit import hit
from cost import advisor
from cost.models import PassOffer, SeasonPass
from cost.passes import add_pass, change_pass, delete_pass
from cost.ticket_prices import clear_price, set_price
from cost.verdict import assign, day_ticket, highest_price, pass_days, pass_verdict, ticket_prices
from osm.models import SkiArea, SkiAreaNetwork
from osm.same_areas import cached_polygon_of, without_parts

from .base import ScopedRouter, shared_data
from .errors import ApiError
from .schemas import MoneyIn, MoneyOut, NamedArea

router = ScopedRouter()

# The dates a pass can have
FIRST_DATE, LAST_DATE = date(1990, 1, 1), date(2100, 12, 31)


class VerdictOut(Schema):
    state: Literal["paid_off", "unpriced", "not_paid_off", "open", "no_days", "not_started"]
    days: int
    days_on_other_pass: int
    cost_per_day: MoneyOut | None
    tickets: MoneyOut | None
    saving: MoneyOut | None
    paid_off_on: date | None
    paid_off_day: int | None
    at_latest: bool
    from_lowest: bool  # a counted day's ticket has a range: its lowest price counts
    more_days: int | None
    unpriced_days: int
    break_even_ticket: MoneyOut | None


class SeasonPassOut(Schema):
    id: int
    name: str
    area_id: int | None  # the one ski area the pass is for, or
    network_id: int | None  # the network
    price: MoneyOut
    valid_from: date
    valid_until: date
    verdict: VerdictOut


class PassIn(Schema):
    """A pass as the user enters it, for one ski area or one network."""

    model_config = ConfigDict(extra="forbid")

    # Strict: true or "1" isn't taken for the id 1
    area_id: int | None = Field(None, strict=True)
    network_id: int | None = Field(None, strict=True)
    price: MoneyIn
    valid_from: date = Field(ge=FIRST_DATE, le=LAST_DATE)
    valid_until: date = Field(ge=FIRST_DATE, le=LAST_DATE)

    @model_validator(mode="after")
    def _consistent(self):
        if (self.area_id is None) == (self.network_id is None):
            raise PydanticCustomError("one_target", "Choose one ski area or one network")
        if self.valid_until < self.valid_from:
            raise PydanticCustomError("end_before_start", "The pass ends before it starts")
        return self


class PassIdOut(Schema):
    id: int


class NetworkOut(Schema):
    id: int
    name: str
    areas: int  # members today or later


class DayArea(NamedArea):
    price: MoneyOut | None  # the full-day ticket known for the date, in its own currency
    price_high: MoneyOut | None  # the highest price, where ``price`` is the lowest of a range
    own: bool  # whether that price is the user's own


class TicketDayOut(Schema):
    date: date
    season: str  # of the date, as in /ticket-prices
    areas: list[DayArea]
    day_ids: list[int]
    ticket: MoneyOut | None
    other_ticket: MoneyOut | None
    source: Literal["own", "listed"] | None
    ticket_high: MoneyOut | None  # the highest price among the day's areas, if above ``ticket``
    other_ticket_high: MoneyOut | None


class PassDayOut(TicketDayOut):
    pays_off: bool


class OtherDayOut(Schema):
    date: date
    pass_id: int
    pass_name: str


class SeasonPassDetailOut(SeasonPassOut):
    days: list[PassDayOut]
    other_days: list[OtherDayOut]


class TicketDaysOut(Schema):
    days: list[TicketDayOut]
    totals: list[MoneyOut]
    unpriced_days: int
    days_without_area: int
    compare_season: str | None  # the newest season to compare: see /pass-comparison
    next_season: bool  # next season has a listed offer, and this or the last one a day: see /pass-comparison/next


def _user_passes(request):
    """All passes of the user, newest first, with what ``covers_day`` needs."""
    return list(
        request.scope.mine(SeasonPass)
        .select_related("skiarea", "skiarea_network")
        .prefetch_related("skiarea_network__members")
        .order_by("-valid_from", "-pk")
    )


def _name(season_pass):
    covered = season_pass.skiarea or season_pass.skiarea_network
    return (covered and covered.name) or ""


class SkiDays:
    """The user's activities by local date and area, and which pass each counts for.

    With ``over_passes`` only the time of the passes is read: other days count for no pass anyway.
    """

    def __init__(self, request, passes, over_passes=True):
        self.season_start = _season_start_month_day(request.user)
        activities = (
            request.scope.mine(Activity)
            .select_related("user__userprofile", "ski_area")
            .only("user", "ski_area__name", "start_time", "timezone", "user__userprofile__timezone")
            .order_by("start_time", "pk")
        )
        if over_passes:
            # A local date is at most one day off the UTC date; covers_day decides about the exact day
            padding = timedelta(days=1)
            first = max(min(p.valid_from for p in passes), date.min + padding) - padding
            last = min(max(p.valid_until for p in passes), date.max - padding) + padding
            activities = activities.filter(
                ski_area__isnull=False,
                start_time__gte=datetime.combine(first, time.min, tzinfo=dt_timezone.utc),
                start_time__lte=datetime.combine(last, time.max, tzinfo=dt_timezone.utc),
            )
        self.ids = defaultdict(list)  # (date, area id) -> activity ids, by start
        self.names = {}  # area id -> name
        without_area, with_area = set(), set()
        self.order = {}  # activity id -> place by start
        for activity in activities:
            day = local_date(activity)
            if activity.ski_area_id is None:
                without_area.add(day)
                continue
            with_area.add(day)
            self.order[activity.pk] = len(self.order)
            self.ids[day, activity.ski_area_id].append(activity.pk)
            self.names[activity.ski_area_id] = activity.ski_area.name
        self.without_area = without_area - with_area
        self.areas = defaultdict(set)  # date -> area ids
        for day, area_id in self.ids:
            self.areas[day].add(area_id)
        self.assignment = assign(passes, self.ids)

    def held(self, day):
        """The areas of the date that stand under the pass the date counts for: all but the uncovered ones."""
        return self.areas.get(day, set()) - self.assignment.uncovered.get(day, set())

    def pass_of(self, day, area_id):
        """The id of the pass under which an activity of this date and area stands, or None."""
        if area_id not in self.held(day):
            return None
        return next((pk for pk, days in self.assignment.counted.items() if day in days), None)

    def season(self, day):
        """The label of the season that the date is in, by the user's season start."""
        first = day.year if day >= season_start_datetime(day.year, *self.season_start).date() else day.year - 1
        return f"{first:04d}-{first + 1:04d}"

    def _area(self, day, area_id, price_of):
        known = price_of(area_id, day)
        return {
            "id": area_id,
            "name": self.names[area_id],
            "price": known.price if known else None,
            "price_high": highest_price(known),
            "own": known is not None and known.user_id is not None,
        }

    def row(self, day, area_ids, found, price_of):
        """A day of the response: the named areas, all their activities by start and the ``DayTicket``."""
        return {
            "date": day,
            "season": self.season(day),
            "areas": sorted(
                (self._area(day, a, price_of) for a in area_ids), key=lambda area: (area["name"], area["id"])
            ),
            "day_ids": sorted((i for a in area_ids for i in self.ids[day, a]), key=self.order.get),
            **found._asdict(),
        }


def _judge(request, passes, ski_days):
    """{pass pk: (Verdict, its ``pass_days``)} and the lookup of ticket prices."""
    price_of = ticket_prices(request.user, list(ski_days.names))
    today = user_today(request.user)
    result = {}
    for season_pass in passes:
        days = pass_days(season_pass, ski_days.assignment.counted, price_of)
        result[season_pass.pk] = (pass_verdict(season_pass, days, today), days)
    return result, price_of


def _row(season_pass, found, ski_days):
    return {
        "id": season_pass.pk,
        "name": _name(season_pass),
        "area_id": season_pass.skiarea_id,
        "network_id": season_pass.skiarea_network_id,
        "price": season_pass.price,
        "valid_from": season_pass.valid_from,
        "valid_until": season_pass.valid_until,
        "verdict": {**vars(found), "days_on_other_pass": len(ski_days.assignment.elsewhere.get(season_pass.pk, ()))},
    }


@router.get("/passes", response=list[SeasonPassOut])
def season_passes(request):
    """All passes of the user, newest first, whatever the plan.

    A ski day counts for one pass and is compared with one full-day ticket. ``verdict.saving`` is tickets minus price
    (negative when short). Where a day ticket has a range its lowest price counts, so ``tickets`` and ``saving`` are at
    least that much if ``from_lowest`` or ``unpriced_days`` is not 0. Today is in the profile's time zone.
    """
    passes = _user_passes(request)
    if not passes:
        return []
    ski_days = SkiDays(request, passes)
    judged, _ = _judge(request, passes, ski_days)
    return [_row(season_pass, judged[season_pass.pk][0], ski_days) for season_pass in passes]


@router.get("/passes/{pass_id}", response=SeasonPassDetailOut)
def get_season_pass(request, pass_id: int):
    """The row of ``/passes`` with the days counted for the pass and those counted for another, newest first."""
    passes = _user_passes(request)
    season_pass = next((p for p in passes if p.pk == pass_id), None)
    if season_pass is None:
        raise Http404
    ski_days = SkiDays(request, passes)
    judged, price_of = _judge(request, passes, ski_days)
    found, days = judged[pass_id]
    counted_for = {day: pk for pk, counted in ski_days.assignment.counted.items() for day in counted}
    names = {p.pk: _name(p) for p in passes}
    return {
        **_row(season_pass, found, ski_days),
        "days": [
            {**ski_days.row(day, ski_days.held(day), ticket, price_of), "pays_off": day == found.paid_off_on}
            for day, ticket in reversed(days)
        ],
        "other_days": [
            {"date": day, "pass_id": counted_for[day], "pass_name": names[counted_for[day]]}
            for day in sorted(ski_days.assignment.elsewhere.get(pass_id, ()), reverse=True)
        ],
    }


def _comparable(request, ski_days):
    """``compare_season`` and ``next_season`` of ``/ticket-days``.

    The first is the newest season of the plan with a listed offer and a day in a ski area, or None.
    """
    offers = request.scope.shared(PassOffer).only("valid_from", "valid_until")
    offered = {advisor.season_of(offer, *ski_days.season_start) for offer in offers}
    skied = {ski_days.season(day) for day in ski_days.areas}
    both = [label for label in skied if int(label[:4]) in offered]
    year = get_season_dates_containing(user_today(request.user), request.user)[0].year
    usual = [label for label in skied if int(label[:4]) in (year, year - 1)]
    return (
        max(filter_seasons_for_user(both, request.user), default=None),
        year + 1 in offered and bool(filter_seasons_for_user(usual, request.user)),
    )


@router.get("/ticket-days", response=TicketDaysOut)
def ticket_days(request, season: str = ""):
    """The days with an area that no pass covers, newest first; without ``season`` all time.

    ``totals`` adds up the known tickets, the lowest price of a range, one amount per currency;
    ``days_without_area`` counts the dates whose
    activities have no ski area at all. ``compare_season`` and ``next_season`` don't depend on ``season``.
    """
    bounds = request.scope.season(season) if season else None
    first, last = (bounds[0].date(), bounds[1].date()) if bounds else (date.min, date.max)
    passes = _user_passes(request)
    ski_days = SkiDays(request, passes, over_passes=False)
    price_of = ticket_prices(request.user, list(ski_days.names))
    days, totals, unpriced = [], defaultdict(Decimal), 0
    for day, areas in sorted(ski_days.assignment.uncovered.items(), reverse=True):
        if not first <= day <= last:
            continue
        found = day_ticket(areas, day, price_of)
        if found.ticket is None:
            unpriced += 1
        else:
            totals[str(found.ticket.currency)] += found.ticket.amount
        days.append(ski_days.row(day, areas, found, price_of))
    compare_season, next_season = _comparable(request, ski_days)
    return {
        "days": days,
        "totals": [{"amount": totals[code], "currency": code} for code in sorted(totals)],
        "unpriced_days": unpriced,
        "days_without_area": sum(first <= day <= last for day in ski_days.without_area),
        "compare_season": compare_season,
        "next_season": next_season,
    }


def _count_write(request):
    """Every write of a price or a pass counts towards one limit."""
    allowance = hit("cost_write", request.user)
    if not allowance.allowed:
        raise ApiError(429, headers={"Retry-After": str(allowance.retry_after)})


def _pass_values(request, body):
    """The fields to write, after all that can refuse them."""
    if body.area_id is None:
        request.scope.get(SkiAreaNetwork, pk=body.network_id)
    else:
        request.scope.get(SkiArea, pk=body.area_id)
    _count_write(request)
    return {
        "skiarea_id": body.area_id,
        "skiarea_network_id": body.network_id,
        "price": body.price.money(),
        "valid_from": body.valid_from,
        "valid_until": body.valid_until,
    }


@router.get("/networks", response=list[NetworkOut])
@shared_data("the ski area networks")
def networks(request):
    """All networks by name, with the number of areas that are members today or later."""
    current = Q(members__valid_to__isnull=True) | Q(members__valid_to__gte=user_today(request.user))
    found = list(
        request.scope.shared(SkiAreaNetwork)
        # A network without members has one row in the join, which is not an area
        .annotate(member_ids=ArrayAgg("members__member", filter=current & Q(members__member__isnull=False)))
        .order_by("name", "pk")
        .values_list("pk", "name", "member_ids")
    )
    outlines = cached_polygon_of(member for *_, members in found for member in members or ())
    # One place each: an area with several periods, one that is a member together with its outline, or a joint area
    # and its parts
    places = without_parts([{outlines.get(member, member) for member in members or ()} for *_, members in found])
    return [{"id": pk, "name": name, "areas": len(areas)} for (pk, name, _), areas in zip(found, places)]


@router.post("/passes", response={200: PassIdOut, 201: PassIdOut})
def create_pass(request, body: PassIn):
    """Add a pass: 201. Where the user has one with this target, dates and price already, its id: 200."""
    season_pass, created = add_pass(request.user, _pass_values(request, body))
    return Status(201 if created else 200, {"id": season_pass.pk})


@router.put("/passes/{pass_id}", response={204: None})
def put_pass(request, pass_id: int, body: PassIn):
    """Replace the user's pass; nothing is recalculated if it is as sent. Another user's id is a 404."""
    if not change_pass(request.user, pass_id, _pass_values(request, body)):
        raise Http404
    return Status(204, None)


@router.delete("/passes/{pass_id}", response={204: None})
def remove_pass(request, pass_id: int):
    """Delete the user's pass; the ski days stay."""
    _count_write(request)
    if not delete_pass(request.user, pass_id):
        raise Http404
    return Status(204, None)


def _price_season(request, area_id, season):
    """The first and last date of a price to write, after all that can refuse it; counts towards the limit."""
    # The plan limits what is shown, not the user's own prices
    start, end = request.scope.season(season, any_plan=True)
    request.scope.get(SkiArea, pk=area_id)
    _count_write(request)
    return start.date(), end.date()


@router.put("/ticket-prices/{area_id}/{season}", response={204: None})
def put_ticket_price(request, area_id: int, season: str, body: MoneyIn):
    """Set the user's own full-day ticket price of the area for the season, replacing their own ones inside it."""
    first, last = _price_season(request, area_id, season)
    set_price(request.user, area_id, first, last, body.money())
    return Status(204, None)


@router.delete("/ticket-prices/{area_id}/{season}", response={204: None})
def delete_ticket_price(request, area_id: int, season: str):
    """Remove the user's own price of the area for the season; 204 also without one."""
    first, last = _price_season(request, area_id, season)
    clear_price(request.user, area_id, first, last)
    return Status(204, None)
