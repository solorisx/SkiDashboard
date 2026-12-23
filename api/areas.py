"""The user's ski areas and the lines they have ridden in them.

Which lifts and pistes belong to an area is the map's rule (``osm.area_map.members``). A ride on a member counts
whichever area its day was assigned to, because neighbouring areas share lines.
"""

import datetime
from typing import Annotated

from django.db.models import Max
from django.http import Http404
from django.utils import timezone
from ninja import Schema
from pydantic import AfterValidator
from pydantic_core import PydanticCustomError

from activities.models import Activity, LiftRide, PisteRide
from activities.utils.seasons import local_dates
from core.premium import is_premium_user
from cost.models import SeasonPass
from osm import area_map as area_maps
from osm.models import LiftFilterConfig

from .base import ScopedRouter
from .errors import ApiError

router = ScopedRouter()

SEARCH_MIN, SEARCH_MAX = 2, 100
SEARCH_LIMIT = 25


class RiddenLine(Schema):
    id: int
    first_ridden: datetime.date
    rides: int


class RiddenOut(Schema):
    lifts: list[RiddenLine]
    pistes: list[RiddenLine]
    excluded_lift_types: list[str]


class Completeness(Schema):
    ridden: int
    total: int


class AreaOut(Schema):
    id: int
    name: str
    country: str | None
    lifts: Completeness
    pistes: Completeness
    last_visit: datetime.date | None
    on_pass: bool


def _search_text(value):
    """Empty means no search."""
    if value and not (SEARCH_MIN <= len(value) <= SEARCH_MAX and "\x00" not in value):
        raise PydanticCustomError("invalid_search", "Invalid search text")
    return value


Search = Annotated[str, AfterValidator(_search_text)]


def _period(request, season):
    """Aware (start, end) of the season, or None for all time, which only premium users get."""
    if season:
        return request.scope.season(season)
    if not is_premium_user(request.user):
        raise ApiError(403, "plan_limit")
    return None


def _rides(request, model, period):
    rides = request.scope.mine(model)
    return rides.filter(lap__activity__start_time__range=period) if period else rides


def _ridden_lines(request, model, line, line_ids, period):
    """[{id, first_ridden, rides}] of the user's rides on the given lines, by line id."""
    rows = (
        _rides(request, model, period)
        .filter(**{f"{line}__in": list(line_ids)})
        .order_by("lap__activity__start_time", "lap__activity_id")
        .values_list(line, "lap__activity_id")
    )
    first, count = {}, {}
    for line_id, activity_id in rows:
        first.setdefault(line_id, activity_id)
        count[line_id] = count.get(line_id, 0) + 1
    days = local_dates(set(first.values()))
    return [{"id": pk, "first_ridden": days[first[pk]], "rides": count[pk]} for pk in sorted(first)]


@router.get("/areas/{area_id}/ridden", response=RiddenOut)
def area_ridden(request, area_id: int, season: str = ""):
    """Pistes are listed by way, not by whole piste: join them on ``piste`` of the map document."""
    period = _period(request, season)
    if not area_maps.covered().filter(pk=area_id).exists():
        raise Http404
    found = area_maps.members([area_id])
    excluded = LiftFilterConfig.get_excluded_lift_types(request.user)
    lifts = [pk for pk, kind in found.lifts[area_id].items() if kind not in excluded]
    return {
        "lifts": _ridden_lines(request, LiftRide, "aerialway_id", lifts, period),
        "pistes": _ridden_lines(request, PisteRide, "piste_id", found.pistes[area_id], period),
        "excluded_lift_types": sorted(excluded - LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES),
    }


def _last_visits(request, period):
    """{area id: local date of the user's latest activity there}."""
    activities = request.scope.mine(Activity).filter(ski_area__isnull=False)
    if period:
        activities = activities.filter(start_time__range=period)
    latest = dict(
        activities.values("ski_area_id").annotate(last=Max("start_time")).values_list("ski_area_id", "last").order_by()
    )
    if not latest:
        return {}
    rows = activities.filter(start_time__in=list(latest.values())).values_list("pk", "ski_area_id", "start_time")
    newest = {area_id: pk for pk, area_id, start in rows if latest[area_id] == start}
    days = local_dates(newest.values())
    return {area_id: days[pk] for area_id, pk in newest.items()}


def _pass_areas(request, period):
    """Ids of the areas on a pass of the user: current and future ones, or those that overlap the season.

    Without a season, a network member that left before today is no longer on a pass.
    """
    today = timezone.localdate()
    passes = request.scope.mine(SeasonPass)
    if period:
        start, end = period
        passes = passes.filter(valid_from__lte=end.date(), valid_until__gte=start.date())
    else:
        passes = passes.filter(valid_until__gte=today)
    member = "skiarea_network__members__"
    rows = passes.values_list(
        "skiarea_id", "valid_from", "valid_until", f"{member}member_id", f"{member}valid_from", f"{member}valid_to"
    )
    found = set()
    for area_id, valid_from, valid_until, member_id, joined, left in rows:
        if area_id is not None:
            found.add(area_id)
            continue
        since = valid_from if period else max(valid_from, today)
        if member_id is not None and (joined is None or joined <= valid_until) and (left is None or left >= since):
            found.add(member_id)
    return found


def _ridden_ids(request, model, line, line_ids, period):
    if not line_ids:
        return set()
    rides = _rides(request, model, period).filter(**{f"{line}__in": list(line_ids)})
    return set(rides.values_list(line, flat=True).distinct())


def _completeness(lines, ridden, group_of=None):
    """How many of the lines are ridden; with ``group_of`` ({line id: group id}), how many of their groups."""
    ridden = lines & ridden
    if group_of is not None:
        lines, ridden = ({group_of.get(pk, pk) for pk in ids} for ids in (lines, ridden))
    return {"ridden": len(ridden), "total": len(lines)}


@router.get("/areas", response=list[AreaOut])
def areas(request, q: Search = "", season: str = ""):
    """Without ``q``: the areas visited in the period or on a pass. With ``q``: covered areas by name.

    ``pistes`` counts whole pistes: in the total with at least one counted way, ridden with a counted way ridden.
    """
    period = _period(request, season)
    visits = _last_visits(request, period)
    on_pass = _pass_areas(request, period)
    covered = area_maps.covered()
    if q:
        covered = covered.filter(name__icontains=q).order_by("name", "pk")
        found = list(covered.values("id", "name", "country")[:SEARCH_LIMIT])
    else:
        found = list(covered.filter(pk__in=[*visits.keys() | on_pass]).values("id", "name", "country"))
        # Newest visit first, never visited last, then by name
        found.sort(key=lambda a: (a["name"].casefold(), a["id"]))
        found.sort(key=lambda a: visits.get(a["id"], datetime.date.min), reverse=True)
    if not found:
        return []

    members = area_maps.members([area["id"] for area in found])
    excluded = LiftFilterConfig.get_excluded_lift_types(request.user)
    lifts = {a: {pk for pk, kind in lines.items() if kind not in excluded} for a, lines in members.lifts.items()}
    pistes = {a: {pk for pk, counted in lines.items() if counted} for a, lines in members.pistes.items()}
    ridden_lifts = _ridden_ids(request, LiftRide, "aerialway_id", set().union(*lifts.values()), period)
    ridden_pistes = _ridden_ids(request, PisteRide, "piste_id", set().union(*pistes.values()), period)
    piste_of = area_maps.whole_pistes(pistes)
    return [
        {
            "id": area["id"],
            "name": area["name"],
            "country": str(area["country"]) if area["country"] else None,
            "lifts": _completeness(lifts[area["id"]], ridden_lifts),
            "pistes": _completeness(pistes[area["id"]], ridden_pistes, piste_of[area["id"]]),
            "last_visit": visits.get(area["id"]),
            "on_pass": area["id"] in on_pass,
        }
        for area in found
    ]
