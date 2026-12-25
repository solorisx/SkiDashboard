"""One season or all of them: what was new, in which areas, on which dates, the best days and the metres.

And what the ski days of a season cost, at an address of its own: prices change without a day changing.
"""

import datetime
from collections import defaultdict
from decimal import ROUND_HALF_EVEN, Decimal
from types import SimpleNamespace
from typing import Literal

from django.db.models import Count, Sum
from ninja import Schema

from activities import days
from activities.models import Activity, Lap, LiftRide, PisteRide
from activities.utils.seasons import local_date
from cost.verdict import CENT, day_ticket, ticket_prices
from osm import area_map as area_maps
from osm.piste_groups import whole_pistes

from .areas import _period
from .base import ScopedRouter
from .days import NewCounts
from .passes import SkiDays, _user_passes
from .schemas import Metres, MoneyOut

router = ScopedRouter()


class RecapArea(Schema):
    id: int
    name: str
    page: bool  # false: the app doesn't cover the area, so it has no page
    days: int
    new: NewCounts | None  # null over all time
    first_time: bool | None  # likewise


class BestDay(Schema):
    kind: Literal["lift_rides", "pistes", "new", "descent"]
    value: int
    date: datetime.date
    day_id: int  # the recording of the date with the most of it
    area: str | None  # its area


class RecapDate(Schema):
    date: datetime.date
    day_id: int  # the recording of the date with the most lift rides
    area: str | None  # its area
    new: int  # lifts and pistes first ridden on the date


class RecapMonth(Schema):
    month: datetime.date  # its first day
    days: int


class RecapSeason(Schema):
    season: str
    days: int
    months: list[RecapMonth]  # those with a ski day, oldest first


class RecapOut(Schema):
    season: str | None  # null: all time
    first: datetime.date | None
    last: datetime.date | None
    days: int
    new: NewCounts | None  # null over all time: GET /areas/totals says what was ridden
    areas: list[RecapArea]
    days_without_area: int
    lift_rides: int
    descent: Metres
    distance: Metres
    best: list[BestDay] = []  # optional for stored answers, as is ``seasons``
    seasons: list[RecapSeason] | None = None  # only for all time, newest first
    dates: list[RecapDate] | None = None  # only for a season: its ski days, oldest first


class CostOut(Schema):
    per_day: MoneyOut | None  # null with a ``reason``, and without a ski day with an area
    reason: Literal["missing", "currencies", "two_seasons"] | None
    from_lowest: bool  # a day ticket may have cost more: ``tickets`` and ``per_day`` are at least that much
    passes: list[MoneyOut]  # the full prices, a sum per currency
    tickets: list[MoneyOut]  # likewise, of the days with a price of the user's own
    pass_ids: list[int]  # with a day counted in the season
    unused_pass_ids: list[int]  # valid in the season without one
    days: int  # the ski days with an area
    ticket_days: int  # those with an area that no pass covers
    unpriced_days: int  # those of them without a price of the user's own
    days_without_area: int


def _day_pistes(scope, activity_ids):
    """{activity id: the whole pistes with a counted ride on it}, by the grouping of the Day page."""
    rides = scope.mine(PisteRide)
    pairs = rides.filter(days._counted_q("piste__"), lap__activity__in=activity_ids)
    pairs = list(pairs.values_list("lap__activity_id", "piste_id").order_by().distinct())
    cutoff = days.cutoff_of(scope)
    ways = {way for _, way in pairs}
    if cutoff:
        # The user's gone ways join the parts of a piste
        gone = rides.filter(piste__verified_on__lt=cutoff).values_list("piste_id", flat=True)
        ways.update(gone.order_by().distinct())
    pistes = whole_pistes(ways, cutoff)
    found = {}
    for activity_id, way in pairs:
        found.setdefault(activity_id, set()).add(pistes.get(way, way))
    return found


def _best(activities, figures):
    """The record ski day of each of ``figures``, {kind: {activity id: a number, or for "pistes" a set}}.

    A ski day is all recordings of a local date; those still being analysed make it a day but count for nothing.
    At a tie the earlier date; 0 is no record; none with fewer than two ski days.
    """
    dates = {}
    for activity in sorted(activities, key=lambda activity: (activity.start_time, activity.pk)):
        recordings = dates.setdefault(local_date(activity), [])
        if activity.processed_on:
            recordings.append(activity)
    if len(dates) < 2:
        return []
    found = []
    for kind, figure in figures.items():
        best = None
        for date in sorted(dates):
            if kind == "pistes":  # each once a day
                values = [figure.get(activity.pk, set()) for activity in dates[date]]
                value, sizes = len(set().union(*values)), [len(value) for value in values]
            else:
                sizes = [figure.get(activity.pk) or 0 for activity in dates[date]]
                value = round(sum(sizes))
            if value > (best["value"] if best else 0):
                recording = dates[date][sizes.index(max(sizes))]  # of two alike the earlier
                area = recording.ski_area.name if recording.ski_area_id else None
                best = {"kind": kind, "value": value, "date": date, "day_id": recording.pk, "area": area or None}
        if best:
            found.append(best)
    return found


def _dates(activities, lift_rides, new):
    """[{date, day_id, area, new}] of the ski days, oldest first.

    A tap leads to the recording with the most lift rides, of those alike to the earliest.
    """
    dates = {}
    for activity in sorted(activities, key=lambda activity: (activity.start_time, activity.pk)):
        dates.setdefault(local_date(activity), []).append(activity)
    found = []
    for date, recordings in sorted(dates.items()):
        main = max(recordings, key=lambda activity: lift_rides.get(activity.pk, 0))  # the first of those alike
        counts = [new[activity.pk] for activity in recordings if activity.pk in new]
        area = main.ski_area.name if main.ski_area_id else None
        total = sum(count["lifts"] + count["pistes"] for count in counts)
        found.append({"date": date, "day_id": main.pk, "area": area or None, "new": total})
    return found


def _seasons(activities):
    """[{season, days, months}] with a ski day, newest first. A recording is in the season that has its start."""
    dates = {}
    for activity in activities:
        dates.setdefault(days.season_of(activity)[0], set()).add(local_date(activity))
    found = []
    for label, of_season in sorted(dates.items(), reverse=True):
        months = {}
        for date in sorted(of_season):
            month = date.replace(day=1)
            months[month] = months.get(month, 0) + 1
        months = [{"month": month, "days": count} for month, count in months.items()]
        found.append({"season": label, "days": len(of_season), "months": months})
    return found


def recap(scope, user, label):
    """The season ``label`` of the user, or all time for ``""``, which the caller has to allow by the plan.

    Ski days are local dates. A day belongs to the season whose bounds contain its start, and to the area it is
    assigned to. The number of queries depends neither on the days nor on the rides.
    """
    bounds = scope.season(label) if label else None
    mine = scope.mine(Activity)
    chosen = mine.filter(start_time__range=bounds) if bounds else mine
    activities = list(
        chosen.select_related("ski_area", "user__userprofile").only(
            "start_time",
            "timezone",
            "total_descent",
            "processed_on",
            "ski_area__name",
            "user__userprofile__timezone",
            "user__userprofile__season_start_month",
            "user__userprofile__season_start_day",
        )
    )
    ids = [activity.pk for activity in activities]
    # Over all time only ids and counts: ``day_rides`` holds every ride
    if bounds:
        rides = days.day_rides(scope, user, ids)
        lift_rides = {pk: sum(len(lap["lifts"]) for lap in laps.values()) for pk, laps in rides.items()}
        new = {pk: days.new_counts(laps.values()) for pk, laps in rides.items()}
    else:
        counted = scope.mine(LiftRide).filter(lap__activity__in=ids).order_by()
        lift_rides = dict(counted.values_list("lap__activity").annotate(Count("pk")))
        new = days.new_by_activity(scope, user)

    dates, areas = set(), {}
    for activity in activities:
        date = local_date(activity)
        dates.add(date)
        if activity.ski_area_id is not None:
            area = areas.setdefault(
                activity.ski_area_id, {"name": activity.ski_area.name or "", "dates": set(), "ids": []}
            )
            area["dates"].add(date)
            area["ids"].append(activity.pk)
    covered = set(area_maps.covered().filter(pk__in=list(areas)).values_list("pk", flat=True))
    visited = set()
    if bounds:
        earlier = mine.filter(ski_area__in=list(areas), start_time__lt=bounds[0]).order_by()
        visited = set(earlier.values_list("ski_area", flat=True).distinct())

    def new_of(activity_ids):
        found = [new[pk] for pk in activity_ids if pk in new]
        return {kind: sum(counts[kind] for counts in found) for kind in ("lifts", "pistes")}

    seasons = None if bounds else _seasons(activities)
    distance = scope.mine(Lap).filter(activity__in=ids)
    return {
        "season": label or None,
        "first": min(dates, default=None),
        "last": max(dates, default=None),
        # Over all time the days of the seasons added up, as their own pages have them
        "days": len(dates) if bounds else sum(season["days"] for season in seasons),
        "new": new_of(ids) if bounds else None,
        "areas": [
            {
                "id": pk,
                "name": area["name"],
                "page": pk in covered,
                "days": len(area["dates"]),
                "new": new_of(area["ids"]) if bounds else None,
                "first_time": pk not in visited if bounds else None,
            }
            for pk, area in sorted(
                areas.items(), key=lambda item: (-len(item[1]["dates"]), item[1]["name"].casefold(), item[0])
            )
        ],
        "days_without_area": len(dates.difference(*(area["dates"] for area in areas.values()))),
        "lift_rides": sum(lift_rides.values()),
        "descent": sum(activity.total_descent or 0 for activity in activities),
        # Activity.total_distance of days imported before 2.0 includes the lifts
        "distance": distance.aggregate(metres=Sum("total_distance"))["metres"] or 0,
        "best": _best(
            activities,
            {
                "lift_rides": lift_rides,
                "pistes": _day_pistes(scope, ids),
                "new": {pk: counts["lifts"] + counts["pistes"] for pk, counts in new.items()},
                "descent": {activity.pk: activity.total_descent for activity in activities},
            },
        ),
        "seasons": seasons,
        "dates": _dates(activities, lift_rides, new) if bounds else None,
    }


def _sums(totals):
    """{currency: amount} as money, by currency."""
    return [{"amount": totals[code], "currency": code} for code in sorted(totals)]


def cost(scope, user, label):
    """What the ski days of the season ``label`` cost: passes and day tickets, divided by the days.

    A pass counts in full if one of its days is in the season. Each date with an area that no pass covers costs one
    day ticket, by the prices the user entered only; a general price counts as missing. Which pass a day counts for,
    and the season of a date, are those of ``SkiDays``. The number of queries doesn't depend on the days.
    """
    first, last = (bound.date() for bound in scope.season(label))
    asking = SimpleNamespace(scope=scope, user=user)  # what api.passes reads of a request
    passes = _user_passes(asking)
    ski_days = SkiDays(asking, passes, over_passes=False)
    price_of = ticket_prices(user, list(ski_days.names))

    def own_price(area_id, day):
        row = price_of(area_id, day)
        return row if row and row.user_id is not None else None

    def here(day):
        return ski_days.season(day) == label

    counted = ski_days.assignment.counted
    used = [p for p in passes if any(map(here, counted.get(p.pk, ())))]
    pass_totals = defaultdict(Decimal)
    for season_pass in used:
        pass_totals[str(season_pass.price.currency)] += season_pass.price.amount

    ticket_totals, ticket_days, unpriced, from_lowest = defaultdict(Decimal), 0, 0, False
    for day, areas in ski_days.assignment.uncovered.items():
        if not here(day):
            continue
        ticket_days += 1
        paid = day_ticket(areas, day, own_price).ticket
        if paid is None:
            unpriced += 1
            continue
        ticket_totals[str(paid.currency)] += paid.amount
        # Another area of the day can cost more, by a range or a general price, or has no price to compare: what was
        # paid is then not less
        known = day_ticket(areas, day, price_of, paid.currency)
        rows = [price_of(area_id, day) for area_id in areas]
        unknown = any(row is None or row.price.currency != paid.currency for row in rows)
        from_lowest = from_lowest or unknown or (known.ticket_high or known.ticket) > paid

    days = sum(map(here, ski_days.areas))
    currencies = pass_totals.keys() | ticket_totals.keys()
    if unpriced:
        reason = "missing"
    elif len(currencies) > 1:
        reason = "currencies"
    elif not all(all(map(here, counted[p.pk])) for p in used):
        reason = "two_seasons"
    else:
        reason = None
    per_day = None
    if reason is None and days and currencies:
        [currency] = currencies
        total = pass_totals.get(currency, 0) + ticket_totals.get(currency, 0)
        per_day = {"amount": (total / days).quantize(CENT, ROUND_HALF_EVEN), "currency": currency}
    return {
        "per_day": per_day,
        "reason": reason,
        "from_lowest": from_lowest,
        "passes": _sums(pass_totals),
        "tickets": _sums(ticket_totals),
        "pass_ids": [p.pk for p in used],
        "unused_pass_ids": [p.pk for p in passes if p not in used and p.valid_from <= last and p.valid_until >= first],
        "days": days,
        "ticket_days": ticket_days,
        "unpriced_days": unpriced,
        "days_without_area": sum(map(here, ski_days.without_area)),
    }


@router.get("/recap/cost", response=CostOut)
def get_recap_cost(request, season: str):
    """What the ski days of a season cost; there is no figure over all time.

    ``per_day``: the passes with a day counted in the season, at their full price, and one day ticket for each date no
    pass covers, divided by the ski days with an area. Only day-ticket prices the user entered count. Without a figure,
    ``reason`` says why: a price is ``missing``, there are two ``currencies`` (never converted), or a pass also counts
    days of another season (``two_seasons``). 404 for a malformed season, 403 ``plan_limit`` for one outside the plan.
    """
    return cost(request.scope, request.user, season)


@router.get("/recap", response=RecapOut)
def get_recap(request, season: str = ""):
    """A season, or without ``season`` all time: ski days, areas, the best days and the figures.

    ``new``: lifts and pistes ridden for the first time ever, as on the days; ``first_time``: no earlier day there.
    ``best``: by ski day, the most lift rides, different pistes, new lifts and pistes, and metres down. ``seasons``:
    days per month of each season. ``dates``: a season's ski days with what was new on each. 404 for a malformed season,
    403 ``plan_limit`` for one outside the plan, and for all time in a limited plan.
    """
    _period(request, season)
    return recap(request.scope, request.user, season)
