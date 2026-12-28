"""The user's ski areas and the lines they have ridden in them.

Which lifts and pistes belong to an area is the map's rule (``osm.area_map.members``). A ride on a member counts
whichever area its day was assigned to, because neighbouring areas share lines.
"""

import datetime
import math
import re
import unicodedata
from typing import Annotated, NamedTuple

from django.db.models import Max
from django.http import Http404
from ninja import Schema
from pydantic import AfterValidator
from pydantic_core import PydanticCustomError

from activities import days
from activities.models import Activity, LiftRide, PisteRide
from activities.utils.seasons import count_ski_days, local_dates, user_today
from core.premium import is_premium_user
from cost.models import SeasonPass
from osm import area_map as area_maps
from osm import piste_groups
from osm.models import LiftFilterConfig
from osm.same_areas import cached_polygon_of

from .base import ScopedRouter
from .errors import ApiError

router = ScopedRouter()

SEARCH_MIN, SEARCH_MAX = 2, 100
SEARCH_LIMIT = 25


class RiddenLine(Schema):
    id: int
    first_ridden: datetime.date
    rides: int


class PisteLine(Schema):
    id: int
    share: int
    started: datetime.date
    first_ridden: datetime.date | None


class RiddenOut(Schema):
    lifts: list[RiddenLine]
    pistes: list[PisteLine]
    piste_share: int | None = None
    excluded_lift_types: list[str]
    days: int = 0


class Completeness(Schema):
    ridden: int
    total: int


class PisteCompleteness(Completeness):
    share: int | None = None  # not in an answer a device stored before


class AreaOut(Schema):
    id: int
    name: str
    country: str | None
    lifts: Completeness
    pistes: PisteCompleteness
    last_visit: datetime.date | None
    on_pass: bool


class PassOut(Schema):
    name: str
    area_ids: list[int]
    lifts: Completeness
    pistes: Completeness


class TotalsOut(Schema):
    lifts: Completeness
    pistes: PisteCompleteness
    passes: list[PassOut]


class NextPass(Schema):
    name: str
    max_days: int | None


class NextArea(Schema):
    id: int
    name: str
    lifts: Completeness
    pistes: Completeness
    last_visit: datetime.date | None
    passes: list[NextPass]


class UpcomingPass(Schema):
    name: str
    valid_from: datetime.date


class NextOut(Schema):
    on_pass: bool
    areas: list[NextArea]
    upcoming: UpcomingPass | None
    unmapped: int


def _search_text(value):
    """Without the spaces around it. Empty means no search."""
    value = value.strip()
    if value and not (SEARCH_MIN <= len(value) <= SEARCH_MAX and "\x00" not in value):
        raise PydanticCustomError("invalid_search", "Invalid search text")
    return value


Search = Annotated[str, AfterValidator(_search_text)]


# Letters that Unicode doesn't split into a letter and an accent, and apostrophes as people and maps type them
_FOLDED = str.maketrans(
    {
        "ø": "o",
        "ł": "l",
        "đ": "d",
        "æ": "ae",
        "œ": "oe",
        "ı": "i",
        **dict.fromkeys("\u2018\u2019\u201b\u02bc\u2032\u00b4`", "'"),
    }
)


def _fold(text):
    """The text without case, accents and typographic apostrophes. To compare with, not to show."""
    # Apostrophes first: NFKD turns the acute accent that stands for one into a space
    text = unicodedata.normalize("NFKD", text.casefold().translate(_FOLDED))
    return "".join(char for char in text if not unicodedata.combining(char))


def _search(covered, text):
    """The first covered areas with the text in their name: names that begin with it, then a word, then the rest.

    Compared in Python, over all covered names: the database can't ignore accents without an extension.
    """
    text = _fold(text)
    if not text:  # accents only
        return []
    word = re.compile(rf"(?<![^\W_]){re.escape(text)}")
    hits = []
    for area in covered.values("id", "name", "country"):
        name = _fold(area["name"])
        if text in name:
            rank = 0 if name.startswith(text) else 1 if word.search(name) else 2
            hits.append((rank, name, area["id"], area))
    return [area for *_, area in sorted(hits, key=lambda hit: hit[:3])[:SEARCH_LIMIT]]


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


def _ridden_lifts(request, lift_ids, period):
    """[{id, first_ridden, rides}] of the user's rides on the given lifts, by lift id."""
    rows = (
        _rides(request, LiftRide, period)
        .filter(aerialway_id__in=lift_ids)
        .order_by("lap__activity__start_time", "lap__activity_id")
        .values_list("aerialway_id", "lap__activity_id")
    )
    first, count = {}, {}
    for lift_id, activity_id in rows:
        first.setdefault(lift_id, activity_id)
        count[lift_id] = count.get(lift_id, 0) + 1
    dates = local_dates(set(first.values()))
    return [{"id": pk, "first_ridden": dates[first[pk]], "rides": count[pk]} for pk in sorted(first)]


def _pistes(request, ways, cutoff):
    """(the map's pistes, the user's) of ``ways`` and their other parts, as ``piste_groups.lookup``.

    The parts hold the rides outside the areas. The user's pistes join also by the gone ways they ever rode, as on the
    Day page; a gone way counts only in a period with a ride on it (``days.piste_progress``).
    """
    if cutoff:
        gone = request.scope.mine(PisteRide).filter(piste__verified_on__lt=cutoff)
        ways = {*ways, *gone.values_list("piste_id", flat=True).distinct()}
    return piste_groups.lookup(ways, cutoff)


def _length_share(keys, lengths):
    """The ridden percentage of the length of the pistes ``keys``, from the metres of ``days.piste_lengths``.

    Rounded down; at least 1 if anything is ridden, 100 only if every way is. None without a piste.
    """
    found = [lengths[key] for key in keys if key in lengths]
    if not found:
        return None
    ridden, left = (math.fsum(metres) for metres in zip(*found))
    if not ridden:
        return 0
    if not left:
        return 100
    # The inner round() keeps 28.999999999 at 29
    return min(99, max(1, int(round(100 * ridden / (ridden + left), 6))))


def _started_pistes(request, area_id, ways, period):
    """([{id, share, started, first_ridden}] of the area's pistes with a ride, by piste id; the area's ``_length_share``).

    ``ways`` is {way id: counted} of the area. ``id`` is the ``piste`` of the map document.
    """
    counted = {pk for pk, counts in ways.items() if counts}
    cutoff = days.cutoff_of(request.scope)
    # With all parts of the area's pistes, so that a ride outside the area counts too
    on_map, pistes = _pistes(request, ways, cutoff)
    piste_of = area_maps.ids_inside(ways, on_map)
    progress, lengths = days.piste_lengths(_rides(request, PisteRide, period), pistes, cutoff)
    found = progress.values()
    dates = local_dates({pk for piste in found for pk in (piste.started, piste.ridden) if pk})
    lines = {}
    for piste in found:
        line = {
            # Rounded down; the inner round() keeps 28.999999999 at 29
            "share": max(1, int(round(100 * piste.share, 6))),
            "started": dates[piste.started],
            "first_ridden": dates.get(piste.ridden),
        }
        # One piste of the user can be two on the map, joined only by a gone way
        for pk in {piste_of[way] for way in piste.ways & counted}:
            lines[pk] = {"id": pk, **line}
    share = _length_share({pistes.get(way, way) for way in counted}, lengths)
    return [lines[pk] for pk in sorted(lines)], share


@router.get("/areas/{area_id}/ridden", response=RiddenOut)
def area_ridden(request, area_id: int, season: str = ""):
    """Lifts by id. Pistes by the ``piste`` of the map document, also those of which only a part was ridden.

    A piste's ``share`` is the percentage of its length that was ridden, rounded down and at least 1; ``started`` is
    the day of the first ride and ``first_ridden`` the day the share passed half, null up to half.
    ``piste_share`` is the same percentage over all counted pistes of the area, null without one.

    ``days``: the ski days (local dates) of the period that are assigned to the area.
    """
    period = _period(request, season)
    if not area_maps.covered().filter(pk=area_id).exists():
        raise Http404
    found = area_maps.members([area_id], days.cutoff_of(request.scope))
    excluded = LiftFilterConfig.get_excluded_lift_types(request.user)
    lifts = [pk for pk, kind in found.lifts[area_id].items() if kind not in excluded]
    pistes, share = _started_pistes(request, area_id, found.pistes[area_id], period)
    return {
        "lifts": _ridden_lifts(request, lifts, period),
        "pistes": pistes,
        "piste_share": share,
        "days": count_ski_days(_visits(request, period).filter(ski_area_id=area_id)),
        "excluded_lift_types": sorted(excluded - LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES),
    }


def _visits(request, period):
    """The user's activities of the period that are assigned to an area."""
    activities = request.scope.mine(Activity).filter(ski_area__isnull=False)
    return activities.filter(start_time__range=period) if period else activities


def _latest_visits(request, period):
    """{area id: id of the user's latest activity assigned to it}."""
    activities = _visits(request, period)
    latest = dict(
        activities.values("ski_area_id").annotate(last=Max("start_time")).values_list("ski_area_id", "last").order_by()
    )
    if not latest:
        return {}
    rows = activities.filter(start_time__in=list(latest.values())).values_list("pk", "ski_area_id", "start_time")
    return {area_id: pk for pk, area_id, start in rows if latest[area_id] == start}


def _last_visits(request, period):
    """{area id: local date of the user's latest activity there}."""
    newest = _latest_visits(request, period)
    days = local_dates(newest.values())
    return {area_id: days[pk] for area_id, pk in newest.items()}


def _latest_rides(request, model, field, period):
    """{lift or piste way id: (start, activity id)} of the user's latest activity with a ride on it."""
    rows = (
        _rides(request, model, period)
        .order_by(field, "-lap__activity__start_time", "-lap__activity_id")
        .distinct(field)
        .values_list(field, "lap__activity__start_time", "lap__activity_id")
    )
    return {line: (start, activity) for line, start, activity in rows}


def _pass_areas(request, period):
    """{(network id, area id): (name, ids of its areas)}, one entry per network or single area on a pass of the user.

    Passes that are current or in the future, or those that overlap the season. Without a season, a network member that
    left before today is no longer on a pass.
    """
    today = user_today(request.user)
    passes = request.scope.mine(SeasonPass)
    if period:
        start, end = period
        passes = passes.filter(valid_from__lte=end.date(), valid_until__gte=start.date())
    else:
        passes = passes.filter(valid_until__gte=today)
    member = "skiarea_network__members__"
    rows = passes.values_list(
        "skiarea_id",
        "skiarea__name",
        "skiarea_network_id",
        "skiarea_network__name",
        "valid_from",
        "valid_until",
        f"{member}member_id",
        f"{member}valid_from",
        f"{member}valid_to",
    )
    found = {}
    for area_id, area_name, network_id, network_name, valid_from, valid_until, member_id, joined, left in rows:
        if area_id is not None:
            found.setdefault((None, area_id), (area_name or "", set()))[1].add(area_id)
        elif network_id is not None:
            areas = found.setdefault((network_id, None), (network_name, set()))[1]
            since = valid_from if period else max(valid_from, today)
            if member_id is not None and (joined is None or joined <= valid_until) and (left is None or left >= since):
                areas.add(member_id)
    return found


def _on_a_pass(passes):
    return set().union(*(areas for _, areas in passes.values()))


def _ridden_lift_ids(request, lift_ids, period):
    if not lift_ids:
        return set()
    rides = _rides(request, LiftRide, period).filter(aerialway_id__in=list(lift_ids))
    return set(rides.values_list("aerialway_id", flat=True).distinct())


def _ridden_ways(request, period, pistes):
    """(all counted ways of the whole pistes that the user has ridden, the metres of ``days.piste_lengths``)."""
    rides = _rides(request, PisteRide, period)
    progress, lengths = days.piste_lengths(rides, pistes, days.cutoff_of(request.scope))
    return set().union(*(piste.ways for piste in progress.values() if piste.ridden)), lengths


def _completeness(lines, ridden, group_of=None):
    """How many of the lines are ridden; with ``group_of`` ({line id: group id}), how many of their groups."""
    ridden = lines & ridden
    if group_of is not None:
        lines, ridden = ({group_of.get(pk, pk) for pk in ids} for ids in (lines, ridden))
    return {"ridden": len(ridden), "total": len(lines)}


class _AreaLines(NamedTuple):
    """The lifts and counted piste ways of some areas, and which of them are ridden."""

    lifts: dict  # {area id: lift ids}, without the user's excluded types
    pistes: dict  # {area id: counted way ids}
    piste_of: dict  # {way id: piste id} of the whole map, for all these ways
    ridden_lifts: set
    ridden_pistes: set  # all counted ways of the ridden pistes, also ways outside the areas
    lengths: dict  # {piste id: (metres ridden, metres left)} of all counted ways, also outside the areas

    def completeness(self, area_ids):
        """{lifts, pistes} over the areas, each line once, also a piste with parts in several of them."""
        lifts = set().union(*(self.lifts[a] for a in area_ids))
        pistes = set().union(*(self.pistes[a] for a in area_ids))
        share = _length_share({self.piste_of.get(way, way) for way in pistes}, self.lengths)
        return {
            "lifts": _completeness(lifts, self.ridden_lifts),
            "pistes": {**_completeness(pistes, self.ridden_pistes, self.piste_of), "share": share},
        }


def _area_lines(request, area_ids, period, ridden_lifts=None, members=None):
    cutoff = days.cutoff_of(request.scope)
    members = members or area_maps.members(area_ids, cutoff)
    excluded = LiftFilterConfig.get_excluded_lift_types(request.user)
    lifts = {a: {pk for pk, kind in lines.items() if kind not in excluded} for a, lines in members.lifts.items()}
    pistes = {a: {pk for pk, counted in lines.items() if counted} for a, lines in members.pistes.items()}
    _, piste_of = _pistes(request, set().union(*pistes.values()), cutoff)
    return _AreaLines(
        lifts,
        pistes,
        piste_of,
        _ridden_lift_ids(request, set().union(*lifts.values()), period) if ridden_lifts is None else ridden_lifts,
        *_ridden_ways(request, period, piste_of),
    )


class _Listed(NamedTuple):
    found: list  # [{id, name, country}] of the covered areas of the list, unsorted
    lines: _AreaLines  # of these areas, and of some that are not listed
    last: dict  # {area id: id of the activity that dates its last visit}


def _listed(request, period, passes, visits):
    """The areas of the list: those with a day assigned (``visits``, by area id), those on a pass, and those crossed
    into.

    A day counts for one area but can cross into the next. Such an area is listed if it holds a ridden line (a lift,
    or a whole piste ridden over half) that is in no area listed for its days or a pass: a line that areas share
    brings in none that the user may never have been to. Its last visit is the latest day with a ride inside it; so
    is that of an area on a pass without a day of its own, if it holds a line of no area with a day.
    """
    on_pass = _on_a_pass(passes)
    lifts = _latest_rides(request, LiftRide, "aerialway_id", period)
    ways = _latest_rides(request, PisteRide, "piste_id", period)
    cutoff = days.cutoff_of(request.scope)
    covered = area_maps.covered().values("id", "name", "country")
    # Only the covered ones are listed, so only their lines say that an area need not be: a day can be assigned to an
    # outline the app doesn't cover, around the same lines
    found = list(covered.filter(pk__in=[*visits.keys() | on_pass]))
    ids = {area["id"] for area in found}
    members = area_maps.members(ids, cutoff)
    # Only an area with a ridden line outside these can be new to the list
    excluded = LiftFilterConfig.get_excluded_lift_types(request.user)
    outside_lifts = lifts.keys() - set().union(*members.lifts.values())
    outside_ways = ways.keys() - set().union(*members.pistes.values())
    if candidates := area_maps.areas_of(outside_lifts, outside_ways, cutoff, excluded) - ids:
        more = list(covered.filter(pk__in=candidates))
        found += more
        more_ids = {area["id"] for area in more}
        ids |= more_ids
        read = area_maps.members(more_ids, cutoff)
        members = area_maps.Members({**members.lifts, **read.lifts}, {**members.pistes, **read.pistes})
    lines = _area_lines(request, sorted(ids), period, set(lifts), members)
    ridden_pistes = {lines.piste_of.get(way, way) for way in lines.ridden_pistes}

    def inside(area_id):
        """The lines with a ride inside the area: ({lift id}, {piste id}, {way id})."""
        rode = lines.pistes[area_id] & ways.keys()
        pistes = {lines.piste_of.get(way, way) for way in rode} & ridden_pistes
        return lines.lifts[area_id] & lifts.keys(), pistes, rode

    def elsewhere(area_ids):
        """The lifts and pistes of the areas."""
        return (
            set().union(*(lines.lifts[a] for a in area_ids)),
            {lines.piste_of.get(way, way) for a in area_ids for way in lines.pistes[a]},
        )

    visited = ids & visits.keys()
    of_days, of_list = elsewhere(visited), elsewhere(ids & (visits.keys() | on_pass))
    last = {area_id: visits[area_id] for area_id in visited}
    crossed = set()
    for area_id in ids - visited:
        own_lifts, own_pistes, rode = inside(area_id)
        explained = of_days if area_id in on_pass else of_list
        if own_lifts - explained[0] or own_pistes - explained[1]:
            crossed.add(area_id)
            last[area_id] = max([lifts[pk] for pk in own_lifts] + [ways[pk] for pk in rode])[1]
    listed = visited | crossed | on_pass
    return _Listed([area for area in found if area["id"] in listed], lines, last)


@router.get("/areas", response=list[AreaOut])
def areas(request, q: Search = "", season: str = ""):
    """Without ``q``: the areas visited or crossed into in the period, or on a pass (``_listed``). With ``q``: covered
    areas by name, ``last_visit`` by assigned days only.

    ``pistes`` counts whole pistes: in the total with at least one counted way, ridden once more than half of the
    length of its counted ways was. Its ``share`` is the ridden percentage of the length of all those ways.
    """
    period = _period(request, season)
    if q:
        visits = _last_visits(request, period)
        on_pass = _on_a_pass(_pass_areas(request, period))
        found = _search(area_maps.covered(), q)
        if not found:
            return []
        lines = _area_lines(request, [area["id"] for area in found], period)
    else:
        passes = _pass_areas(request, period)
        on_pass = _on_a_pass(passes)
        found, lines, last = _listed(request, period, passes, _latest_visits(request, period))
        dates = local_dates(set(last.values()))
        visits = {area_id: dates[activity] for area_id, activity in last.items()}
        # Newest visit first, never visited last, then by name
        found.sort(key=lambda a: (a["name"].casefold(), a["id"]))
        found.sort(key=lambda a: visits.get(a["id"], datetime.date.min), reverse=True)
    return [
        {
            "id": area["id"],
            "name": area["name"],
            # Rows stored earlier can be in small letters
            "country": area["country"].upper() if area["country"] else None,
            # One area: the same figures as over several
            **lines.completeness([area["id"]]),
            "last_visit": visits.get(area["id"]),
            "on_pass": area["id"] in on_pass,
        }
        for area in found
    ]


@router.get("/areas/totals", response=TotalsOut)
def area_totals(request, season: str = ""):
    """Over the areas that ``/areas`` lists without ``q``, and per network or single area on a pass, by name.

    Each lift and piste counts once, also where it lies in several areas.
    """
    period = _period(request, season)
    passes = _pass_areas(request, period)
    # No dates here, so which areas have a day is enough
    visited = _visits(request, period).values_list("ski_area_id", flat=True).order_by().distinct()
    listed, lines, _ = _listed(request, period, passes, dict.fromkeys(visited))
    found = sorted(area["id"] for area in listed)
    per_pass = []
    for _, (name, areas) in sorted(passes.items(), key=lambda entry: (entry[1][0].casefold(), str(entry[0]))):
        area_ids = sorted(areas.intersection(found))
        per_pass.append({"name": name, "area_ids": area_ids, **lines.completeness(area_ids)})
    return {**lines.completeness(found), "passes": per_pass}


def _pass_name(season_pass):
    covered = season_pass.skiarea or season_pass.skiarea_network
    return (covered and covered.name) or ""


def _limit(season_pass, area_id, day):
    """The days the pass allows in the area on a day it covers, or None without a limit under a year.

    That of the period that holds the day. 0 means no limit.
    """
    if season_pass.skiarea_id is not None:
        return None
    days = season_pass.member_on(area_id, day).max_days
    return days if 0 < days < 365 else None


def _covered_on(passes, day):
    """{area id: {pass name: max_days}} of the areas that one of the passes covers on the day."""
    found = {}
    for season_pass in passes:
        if season_pass.skiarea_id is not None:
            area_ids = [season_pass.skiarea_id]
        else:
            area_ids = [member.member_id for member in season_pass.skiarea_network.members.all()]
        name = _pass_name(season_pass)
        for area_id in area_ids:
            if season_pass.covers_day(area_id, day):
                names, limit = found.setdefault(area_id, {}), _limit(season_pass, area_id, day)
                # An area and a network can share a name: then the looser limit counts
                if name in names and (names[name] is None or limit is None):
                    limit = None
                names[name] = max(limit, names.get(name) or 0) if limit is not None else None
    return found


@router.get("/areas/next", response=NextOut)
def areas_next(request, date: datetime.date, season: str = ""):
    """The areas that a pass covers on the day; without such a pass, the areas visited. By name.

    ``season`` limits what counts as ridden and visited, never which passes count. Areas the app doesn't cover
    and areas without a lift for this user are only counted, in ``unmapped``.
    """
    period = _period(request, season)
    passes = list(
        request.scope.mine(SeasonPass)
        .filter(valid_until__gte=date)
        .exclude(skiarea=None, skiarea_network=None)  # covers nothing
        .select_related("skiarea", "skiarea_network")
        .prefetch_related("skiarea_network__members")
    )
    covering = _covered_on(passes, date)
    later = [p for p in passes if p.valid_from > date]
    upcoming = min(later, key=lambda p: (p.valid_from, _pass_name(p).casefold(), p.pk), default=None)
    visits = _last_visits(request, period)
    wanted = set(covering or visits)

    found = list(area_maps.covered().filter(pk__in=wanted).values_list("pk", "name")) if wanted else []
    listed = []
    if found:
        lines = _area_lines(request, [pk for pk, _ in found], period)
        listed = sorted(((pk, name) for pk, name in found if lines.lifts[pk]), key=lambda a: (a[1].casefold(), a[0]))
    # Counted by place: an area and its outline are one, and counted nowhere if one of them is listed
    shown = {pk for pk, _ in listed}
    outlines = cached_polygon_of(wanted) if wanted - shown else {}
    unmapped = {outlines.get(pk, pk) for pk in wanted} - {outlines.get(pk, pk) for pk in shown}
    return {
        "on_pass": bool(covering),
        "areas": [
            {
                "id": pk,
                "name": name,
                **lines.completeness([pk]),
                "last_visit": visits.get(pk),
                "passes": [
                    {"name": title, "max_days": days}
                    for title, days in sorted(covering.get(pk, {}).items(), key=lambda p: (p[0].casefold(), p[0]))
                ],
            }
            for pk, name in listed
        ],
        "upcoming": upcoming and {"name": _pass_name(upcoming), "valid_from": upcoming.valid_from},
        "unmapped": len(unmapped),
    }
