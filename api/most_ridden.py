"""The lifts and pistes the user has ridden most, over all areas.

Lifts by rides, pistes by the metres ridden on them. A run is a lap, which counts once per whole piste however many
ways or rows it has; its metres are the lengths of the different counted ways it has a ride on, not the whole piste.
A whole piste is that of the Areas and Day pages (``osm.piste_groups``), with the user's gone ways.
"""

from collections import defaultdict
from typing import NamedTuple

from django.contrib.gis.geos import MultiLineString, MultiPoint
from django.db.models import Count, Q
from ninja import Schema

from activities import days
from activities.models import LiftRide, PisteRide
from osm import area_map as area_maps
from osm import piste_places
from osm.models import Aerialway, LiftFilterConfig, Piste

from .areas import _period, _pistes, _rides
from .base import ScopedRouter
from .days import PlaceOut
from .schemas import Metres, NamedArea

router = ScopedRouter()

TOP = 10


class MostLine(Schema):
    id: int  # a lift, or a way of a piste: of the area that is named, if there is one
    area: NamedArea | None  # where the line's page is; a gone line has no page
    gone: bool
    count: int  # rides of a lift, runs of a piste
    days: int


class MostLift(MostLine):
    name: str
    type: str


class MostPiste(MostLine):
    metres: int
    name: str | None
    ref: str | None
    difficulty: str | None
    place: PlaceOut | None = None  # only of a piste without name and number (``osm.piste_places``)
    length: Metres | None = None  # of such a piste, the whole of it
    lon: float  # roughly where it is, for the colour of its grade
    lat: float


class MostLifts(Schema):
    items: list[MostLift]
    unnamed: bool  # one without a name would be among them


class MostPistes(Schema):
    items: list[MostPiste]
    unnamed: bool  # one without a name, a number and a place would be among them


class MostRiddenOut(Schema):
    lifts: MostLifts
    pistes: MostPistes


class _Way(NamedTuple):
    name: str | None
    ref: str | None
    difficulty: str | None
    length: float
    gone: bool
    mapped: bool  # on the map if it isn't gone (``area_map.MAP_PISTES``)
    counted: bool  # for completeness if it is mapped and isn't gone (``days._counted_q``)


class _Ridden:
    """What the user did on one lift or whole piste in the period."""

    def __init__(self, key):
        self.key, self.count, self.activities = key, 0, set()
        self.metres = 0  # pistes only
        self.by_area = defaultdict(set)  # {area the day is assigned to: activities}

    def day(self, activity, area):
        self.activities.add(activity)
        if area is not None:
            self.by_area[area].add(activity)

    def order(self):
        return (-self.metres, -self.count, -len(self.activities), self.key)


def _top(found, label):
    """([the first ``TOP`` with a label, each with it], whether one without a label would be among them)."""
    top, unnamed = [], False
    for ridden in sorted(found, key=_Ridden.order):
        if len(top) == TOP:
            break
        named = label(ridden)
        if named:
            top.append((ridden, named))
        else:
            unnamed = True
    return top, unnamed


def _lifts(request, period, cutoff):
    """(the top lifts as ``_top``, whether one is unnamed). A label is (name, type, gone)."""
    rows = (
        _rides(request, LiftRide, period)
        .exclude(aerialway__aerialway__in=LiftFilterConfig.get_excluded_lift_types(request.user))
        .values_list(
            "aerialway_id",
            "lap__activity_id",
            "lap__activity__ski_area_id",
            "aerialway__name",
            "aerialway__aerialway",
            "aerialway__verified_on",
        )
        .annotate(rides=Count("pk"))
        .order_by()
    )
    found, labels = {}, {}
    for lift, activity, area, name, kind, verified, rides in rows:
        ridden = found.setdefault(lift, _Ridden(lift))
        ridden.count += rides
        ridden.day(activity, area)
        if days._text(name) and not name.startswith(area_maps.NO_NAME):
            labels[lift] = (name, kind, bool(cutoff and verified and verified < cutoff))
    return _top(found.values(), lambda ridden: labels.get(ridden.key))


def _piste_ways(request, ids, cutoff):
    """{way id: _Way}."""
    rows = (
        request.scope.shared(Piste)
        .filter(pk__in=ids)
        .values_list("pk", "name", "ref", "piste_difficulty", "length", "verified_on", "piste_type", "piste_grooming")
    )
    return {
        pk: _Way(
            days._text(name),
            days._text(ref),
            difficulty,
            length or 0,
            bool(cutoff and verified and verified < cutoff),
            kind in ("downhill", "connection") and difficulty != "freeride" and grooming != "backcountry",
            kind == "downhill" and (length or 0) > days.MIN_COUNTED_PISTE_M,
        )
        for pk, name, ref, difficulty, length, verified, kind, grooming in rows
    }


class _Piste(NamedTuple):
    name: str | None
    ref: str | None
    difficulty: str | None
    living: list  # ways on the map today; none: the piste is gone
    ways: list  # all ways of the piste, the living ones first, the longest first
    info: dict  # {way id: _Way}, at least of ``ways``
    place: piste_places.Place | None = None  # only without name and number


def _describe(members, ways):
    """A whole piste from its ``members``; a name or number of a living way goes before one of a gone way."""
    ids = sorted((way for way in members if way in ways), key=lambda way: (ways[way].gone, -ways[way].length, way))
    living = [way for way in ids if not ways[way].gone and ways[way].mapped]
    graded = [ways[way] for way in living] or [ways[way] for way in ids]
    return _Piste(
        next((ways[way].name for way in ids if ways[way].name), None),
        next((ways[way].ref for way in ids if ways[way].ref), None),
        area_maps.shown_grade([(way.length, way.difficulty) for way in graded]),
        living,
        ids,
        ways,
    )


def _labelled(piste):
    """The piste if something tells it from others: a name, a number, or a lift."""
    return piste if piste.name or piste.ref or (piste.place and piste.place.kind) else None


def _pistes_ridden(request, period, cutoff):
    """(the top pistes as ``_top``, each with its ``_Piste``; whether one is unnamed)."""
    rides = _rides(request, PisteRide, period).filter(days._counted_q("piste__"))
    # One row a way and lap
    rows = list(
        rides.values_list(
            "piste_id", "lap_id", "lap__activity_id", "lap__activity__ski_area_id", "piste__length"
        ).distinct()
    )
    _, piste_of = _pistes(request, {way for way, *_ in rows}, cutoff)
    found, laps = {}, defaultdict(set)
    for way, lap, activity, area, length in rows:
        key = piste_of.get(way, way)
        ridden = found.setdefault(key, _Ridden(key))
        ridden.day(activity, area)
        ridden.metres += length
        laps[key].add(lap)
    members = defaultdict(set)
    for key, ridden in found.items():
        ridden.count = len(laps[key])
        ridden.metres = round(ridden.metres)  # ordered and placed by whole metres
        members[key].add(key)
    for way, key in piste_of.items():
        if key in found:
            members[key].add(way)
    ways = _piste_ways(request, set().union(*members.values()), cutoff) if members else {}
    pistes = {key: _describe(members[key], ways) for key in found}
    unnamed = {key: members[key] for key, piste in pistes.items() if not (piste.name or piste.ref)}
    for key, place in piste_places.places(unnamed, cutoff).items():
        pistes[key] = pistes[key]._replace(place=place)
    return _top(found.values(), lambda ridden: _labelled(pistes[ridden.key]))


def _label_in(piste, inside):
    """(name, number) as the page of the piste in an area has them: the first of its ways there, by id. Where those
    have neither, the whole piste's, so that the row can be told apart.
    """
    ways = [piste.info[way] for way in sorted(inside)]
    name = next((way.name for way in ways if way.name), None)
    ref = next((way.ref for way in ways if way.ref), None)
    return (name, ref) if name or ref else (piste.name, piste.ref)


def _shapes(request, lifts, ways):
    """({lift id: its stations}, {way id: its line}) of the given living lifts and ways."""
    stations = defaultdict(list)
    rows = request.scope.shared(Aerialway).filter(pk__in=lifts).values_list("pk", "station_nodes__node__geom")
    for lift, point in rows:
        if point is not None:
            stations[lift].append(point)
    rows = request.scope.shared(Piste).filter(pk__in=ways, geom__isnull=False).values_list("pk", "geom")
    return stations, dict(rows)


def _areas(stations, lines, assigned):
    """[(id, name, geometry)] of the covered areas that hold one of the points or lines, or are ``assigned``."""
    wanted = Q(pk__in=assigned)
    points = [point for found in stations.values() for point in found]
    if points:
        wanted |= Q(geom__intersects=MultiPoint(points, srid=4326))
    if lines:
        wanted |= Q(geom__intersects=MultiLineString(list(lines), srid=4326))
    rows = area_maps.covered().filter(wanted).order_by("pk").values_list("pk", "name", "geom")
    return [(pk, name, geom, geom.prepared) for pk, name, geom in rows]


def _most_days(ridden, areas):
    """Of ``areas`` [(id, name, ...)], the one with most of the user's days on the line, then the lowest id."""
    return max(areas, key=lambda area: (len(ridden.by_area.get(area[0], ())), -area[0]), default=None)


def _line(ridden, line_id, area, gone):
    return {
        "id": line_id,
        "area": area and {"id": area[0], "name": area[1]},
        "gone": gone,
        "count": ridden.count,
        "days": len(ridden.activities),
    }


@router.get("/areas/most-ridden", response=MostRiddenOut)
def most_ridden(request, season: str = ""):
    """The ten lifts ridden most, by rides, and the ten pistes, by metres then runs; then days, then lowest id.

    ``area`` is the covered area of the line with most of the user's days on it; a gone line has that of most of its
    days, also if it was not in it. Lifts of types the user leaves out are not listed.
    """
    period = _period(request, season)
    cutoff = days.cutoff_of(request.scope)
    lifts, unnamed_lift = _lifts(request, period, cutoff)
    pistes, unnamed_piste = _pistes_ridden(request, period, cutoff)

    living_lifts = [ridden.key for ridden, (_, _, gone) in lifts if not gone]
    stations, lines = _shapes(request, living_lifts, [way for _, piste in pistes for way in piste.ways])
    gone = [ridden for ridden, (_, _, is_gone) in lifts if is_gone]
    gone += [ridden for ridden, piste in pistes if not piste.living]
    areas = _areas(
        stations,
        [lines[way] for _, piste in pistes for way in piste.living if way in lines],
        {area for ridden in gone for area in ridden.by_area},
    )

    lift_items = []
    for ridden, (name, kind, is_gone) in lifts:
        if is_gone:
            area = _most_days(ridden, [area for area in areas if area[0] in ridden.by_area])
        else:
            area = _most_days(ridden, [a for a in areas if any(a[3].intersects(p) for p in stations[ridden.key])])
        lift_items.append({**_line(ridden, ridden.key, area, is_gone), "name": name, "type": kind})

    piste_items = []
    for ridden, piste in pistes:
        name, ref = piste.name, piste.ref
        if piste.living:
            inside = {
                a[0]: [way for way in piste.living if way in lines and a[3].intersects(lines[way])] for a in areas
            }
            # An area's page lists a piste only with a counted way there
            listed = [a for a in areas if any(piste.info[way].counted for way in inside[a[0]])]
            area = _most_days(ridden, listed)
            # A way inside the area, so that the page of the line in it finds the piste: the lowest, as on its map
            way = min(inside[area[0]]) if area else min(piste.living)
            if area:
                name, ref = _label_in(piste, inside[area[0]])
        else:
            area = _most_days(ridden, [a for a in areas if a[0] in ridden.by_area])
            way = min(piste.ways)
        lon, lat = lines[way].coords[0] if way in lines else (0, 0)
        piste_items.append(
            {
                **_line(ridden, way, area, not piste.living),
                "metres": ridden.metres,
                "name": name,
                "ref": ref,
                "difficulty": piste.difficulty,
                **piste_places.fields(piste.place),
                "lon": round(lon, 1),
                "lat": round(lat, 1),
            }
        )
    return {
        "lifts": {"items": lift_items, "unnamed": unnamed_lift},
        "pistes": {"items": piste_items, "unnamed": unnamed_piste},
    }
