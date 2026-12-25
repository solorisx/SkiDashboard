"""The badges the user has earned, and how far the next ones are.

Nothing is awarded here. What counts and how is ``activities.area_badges``, the module that awards.
"""

import datetime
from typing import Literal

from django.db.models import Exists, OuterRef
from ninja import Schema

from activities import area_badges
from activities.badges import shown
from activities.models import Activity, ActivityBadge
from activities.utils.seasons import local_dates
from osm import area_map as area_maps
from osm.models import SkiArea, SkiAreaNetwork

from .areas import _pass_areas, _period
from .base import ScopedRouter
from .days import BadgeOut
from .schemas import BadgeFamily, Rarity

router = ScopedRouter()


class BadgeArea(Schema):
    id: int
    name: str
    country: str | None
    has_page: bool  # false: the app doesn't cover the area, so there is no area page


class NamedNetwork(Schema):
    id: int
    name: str


class NamedPlace(Schema):
    """A country or a region of one, from ``Region``."""

    code: str  # ISO 3166: "CH", "CH-VS"; "XK" for Kosovo
    name: str  # in the local language
    name_en: str
    name_de: str
    name_fr: str


class EarnedBadge(Schema):
    family: BadgeFamily
    step: Literal[25, 50, 75, 100] | None  # of lifts, pistes, or the areas of a country or region
    rarity: Rarity
    name: str
    description: str
    day_id: int
    date: datetime.date
    area: BadgeArea | None  # null if the area is gone
    network: NamedNetwork | None
    place: NamedPlace | None = None  # of the families "region" and "country"; optional for stored answers
    # Not ridden and there only since the award: lines of a 100 % or colour badge, areas of a country or region badge
    new_since: int


class NextBadge(Schema):
    family: BadgeFamily
    step: Literal[25, 50, 75, 100] | None
    rarity: Rarity
    name: str
    area: BadgeArea | None
    network: NamedNetwork | None
    place: NamedPlace | None = None
    done: int
    needed: int  # for this step, not the total
    to_go: int


class BadgesOut(Schema):
    earned: list[EarnedBadge]
    next: list[NextBadge]


def _highest(rows):
    """[(row, ``area_badges.Key``, area)] of the highest step per family and area, network, country or region, newest
    day first.

    ``area`` is the osm_id in the key; of a first visit the id of the day's area, of which the earliest counts.
    ``rows`` are by start of the day.
    """
    found = {}
    for row in rows:
        key = area_badges.parse_key(row.badge.natural_key)
        if key is None:
            continue
        if key.family == "visit":
            area = row.activity.ski_area_id
            found.setdefault((key.family, area or -row.pk, None), (row, key, area))
            continue
        which = key.family, key.area, key.network, key.place
        if which not in found or (key.step or 0) > (found[which][1].step or 0):
            found[which] = (row, key, key.area)
    newest = sorted(found.values(), key=lambda entry: entry[0].badge.name)
    newest.sort(key=lambda entry: (entry[0].activity.start_time, entry[0].activity_id), reverse=True)
    return newest


def _areas(request, ids, osm_ids):
    """({id: area}, {osm_id: area}) of those with a name, as the answer has them."""
    by_id, by_osm = {}, {}
    if ids or osm_ids:
        named = request.scope.shared(SkiArea).filter(name__gt="")
        wanted = named.filter(pk__in=ids) | named.filter(osm_id__in=osm_ids)
        wanted = wanted.annotate(has_page=Exists(area_maps.covered().filter(pk=OuterRef("pk"))))
        for row in wanted.values("id", "osm_id", "name", "country", "has_page"):
            osm_id = row.pop("osm_id")
            row["country"] = row["country"].upper() if row["country"] else None
            by_id[row["id"]] = by_osm[osm_id] = row
    return by_id, by_osm


@router.get("/badges", response=BadgesOut)
def badges(request):
    """All time, so not for a limited plan.

    ``earned``: the highest step per family and area, network, country or region, newest day first. ``next``: per family
    and area visited, per network on a pass, and per country and region with a visited area, the next badge; fewest
    ``to_go`` first, then the larger share, then by name.
    """
    _period(request, "")
    if not request.scope.mine(Activity).exists():
        return {"earned": [], "next": []}
    rows = list(
        request.scope.mine(ActivityBadge)
        .filter(shown())
        .select_related("badge", "activity")
        .order_by("activity__start_time", "activity_id", "pk")
    )
    made = {row.badge.natural_key: row.created_on for row in rows}
    on_pass = {network for network, _ in _pass_areas(request, None) if network is not None}
    open_, new = area_badges.progress(request.user, made, on_pass)

    earned = _highest(rows)
    by_id, by_osm = _areas(
        request,
        {area for _, key, area in earned if key.family == "visit" and area} | {o.area for o in open_ if o.area},
        {area for _, key, area in earned if key.family != "visit" and area is not None},
    )
    wanted = {key.network for _, key, _ in earned if key.network} | {o.network for o in open_ if o.network}
    networks = {
        pk: {"id": pk, "name": name}
        for pk, name in request.scope.shared(SkiAreaNetwork).filter(pk__in=wanted).values_list("pk", "name")
    }
    codes = {key.place for _, key, _ in earned if key.place} | {o.place for o in open_ if o.place}
    places = area_badges.place_names(codes)
    dates = local_dates({row.activity_id for row, _, _ in earned})

    open_.sort(
        key=lambda o: (
            o.needed - o.done,
            -o.done / o.needed,
            o.name.casefold(),
            o.family,
            o.area or 0,
            o.network or 0,
            o.place or "",
        )
    )
    return {
        "earned": [
            {
                "family": key.family,
                "step": key.step,
                "rarity": row.badge.rarity,
                "name": row.badge.name,
                "description": BadgeOut.resolve_description(row.badge),
                "day_id": row.activity_id,
                "date": dates[row.activity_id],
                "area": (by_id if key.family == "visit" else by_osm).get(area),
                "network": networks.get(key.network),
                "place": places.get(key.place),
                "new_since": new.get(row.badge.natural_key, 0),
            }
            for row, key, area in earned
        ],
        "next": [
            {
                **o._asdict(),
                "area": by_id.get(o.area),
                "network": networks.get(o.network),
                "place": places.get(o.place),
                "to_go": o.needed - o.done,
            }
            for o in open_
        ],
    }
