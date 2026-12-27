"""Badges for an area's lifts, its pistes and all its pistes of a colour, by the count of the area page.

One row per user, area and step, on the day that reached it: the earliest one. A new map or a new day never takes one
away. Where removing is allowed (a correction, a deletion, a re-read, changed lift types) it stays if the step is
reached on today's map, or without the lines stored after the award.

A badge that counts pistes (of an area's pistes or a colour, and a network's half) is removed only if the change of the
day is the reason: with the rides that the day had before, it would be reached, today or without what came later, and
without them it isn't. So new names, grades or rules of grouping take none away, whatever is corrected later. Those
rides stand in place of what the changed days have now. Two days changed at the same time, whose tasks run after both
writes, each know only their own rides; a badge then stays. Without those rides (a change queued by older code, a
reassignment) it stays too. An area of a network is missing by a correction only if its half is reached with them.

The lines of an area are read once per map version and kept: finding its lifts reads the nodes of the whole map.

Pass networks have two badges of their own: every area visited, and every area at least half ridden. An area of a
network is one with a period (``SkiAreaNetworkMember``, not one for summer only) that holds the day of judging, that
the app covers and that has a lift for this user; a network needs three of them for an award. So the areas needed are
those of the day the award is made: one that has left isn't needed any more, and one that returned isn't new if it was
ever visited, in the network or before. Visited: a day in the area, or a ride on one of its lifts or pistes. The award
hangs on the day of the last of these areas.

A line that another took the place of after a time was there then, and the other one wasn't: the old one counts, ridden
if it or the one in its place is. An unridden one only if the last import before that time still had it.

Where removing is allowed it also stays if reached without what came later: by the areas of the day it was made, going by
the periods stored by then, each with its lines as stored then. A replaced outline counts as visited if the one on the
map for the same place is. A line first ridden before then was there, though it may
be stored later: drawn anew or back, with the rides moved to it. A badge is only removed after a day was corrected or
deleted, and one of the areas then unreached is one where removing is allowed: a change of the network or the map alone
takes it away with no correction elsewhere.

The lines of a network's areas are read only once all of them are visited, or a badge of it is held.

Countries and regions (ADR-0015) have a badge for a quarter (from 8 areas on), half and all of their areas visited. Only
the areas that count (``SkiArea.counted_since``) are asked for, and only when there are 3 of them. An area visited is a
day in it, or a ride on a lift or piste that meets its outline; no line of an area is read for it. A held badge is only
moved or removed after a correction or deletion, of a day that started no later than the badge's, in an area that is
first visited after the badge's day or not at all: what a map or staff changed costs nothing by itself. It is removed if
such an area is unvisited, the step isn't reached without what came later (areas that count only since after the day of
the award and aren't visited), and it would be with that visit.
"""

import re
from datetime import timedelta, timezone as datetime_timezone
from functools import lru_cache
from typing import NamedTuple

from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Exists, F, Max, OuterRef, Q
from django.utils import timezone

from api.base import Scope
from osm import area_map, history, piste_groups, places as area_places, same_areas, topology
from osm.models import (
    Aerialway,
    LiftFilterConfig,
    Piste,
    Region,
    SkiArea,
    SkiAreaNetworkMember,
    ValidDuring,
)

from . import days
from .activity_parser import REDRAWN_PISTE_METERS, REDRAWN_PISTE_SHARE
from .badges import COMPLETENESS_TIERS, get_or_create_badge_by_natural_key
from .models import Activity, ActivityBadge, Badge, LiftRide, PisteRide

PREFIX = "AREA:"
NETWORK_PREFIX = "NETWORK:"
NETWORK_MINIMUM = 3  # fewer areas than this have no badge of the network
REGION_PREFIX = "REGION:"
COUNTRY_PREFIX = "COUNTRY:"
PLACE_STEPS = (25, 50, 100)
PLACE_MINIMUM = 3  # fewer counted areas than this have no badge of the country or region
QUARTER_FROM = 8  # counted areas; a quarter of fewer is one or two visits
PLACE_TITLES = {25: "a quarter of the areas", 50: "half of the areas", 100: "every area"}
PLACE_RARITIES = {
    "region": {25: "bronze", 50: "silver", 100: "platinum"},
    "country": {25: "silver", 50: "gold", 100: "legendary"},
}
# An old badge is taken over once: that changes its modified_on, which before was set with created_on
UNTOUCHED = timedelta(seconds=1)
FORMAT = 3  # raise when the kept lines of an area change their shape
KEPT_KEY = "zz-area-badges:{}"  # "zz-": culled last, as the other entries of the map version
LOCK_NAMESPACE = 0x534C4244  # "SLBD": with the user's id, the advisory lock of the user's awards
BEFORE = 0  # in place of an activity: a ride that a changed day had before

STEPS = (25, 50, 75, 100)
RARITIES = {25: "bronze", 50: "silver", 75: "gold", 100: "platinum"}
SMALL = 5  # fewer lines than this give silver at most
COLOUR_MINIMUM = 3
COLOURS = ("blue", "red", "black")

# The colour of a grade by place, as `gradeOf` and `schemeAt` in web/src/lines/signs.tsx
_EUROPE = {"easy": "blue", "intermediate": "red", "advanced": "black", "expert": "black", "extreme": "black"}
_NORTH_AMERICA = {**_EUROPE, "easy": "green", "intermediate": "blue"}
_EAST_ASIA = {**_EUROPE, "easy": "green"}


def _colours_at(lon, lat):
    if (lon < -50 and lat > 14) or (lon > 110 and lat < -10):
        return _NORTH_AMERICA
    # The box without the Himalaya
    if 80 <= lon <= 146 and 18 <= lat <= 46 and not (lon < 88 and lat < 36):
        return _EAST_ASIA
    return _EUROPE


# For each gone way, the newer ways that lie on it, if together they took its place; one with a quarter of it at least
REPLACED_SQL = """
    WITH point AS (
        SELECT id AS old, piste_type, verified_on, geom AS line, (ST_DumpPoints(
            ST_LineInterpolatePoints(ST_Scale(geom, cos(radians(ST_Y(ST_StartPoint(geom)))), 1), 0.05)
        )).*
        FROM osm_piste
        WHERE id = ANY(%(old)s)
    ), near AS (
        -- the points of the old way that each newer one lies on
        SELECT point.old, point.path, point.verified_on AS seen, new.id AS new, new.created_on
        FROM point
        JOIN osm_piste new ON new.piste_type = point.piste_type AND new.created_on > point.verified_on + %(spread)s
            AND ST_DWithin(point.line, new.geom, 0.002)
            AND ST_DWithin(
                point.geom, ST_Scale(new.geom, cos(radians(ST_Y(ST_StartPoint(point.line)))), 1), %(degrees)s
            )
    ), took AS (
        SELECT old, seen, new, created_on FROM near GROUP BY old, seen, new, created_on HAVING COUNT(*) >= 5
    )
    SELECT old, array_agg(new), min(created_on), seen
    FROM took
    WHERE old IN (SELECT old FROM near GROUP BY old HAVING COUNT(DISTINCT path) >= %(share)s * 20)
    GROUP BY old, seen
"""


def _replaced_lifts(area, lifts):
    """{gone lift of ``lifts``: (when another took its place, [the lift on the map there now], when it was last
    seen)}."""
    gone = [pk for pk, (_, is_gone) in lifts.items() if is_gone]
    found = history.replacements(gone, area.geom.extent) if gone else {}
    if not found:
        return {}
    ids = {*found, *found.values()}
    rows = Aerialway.objects.filter(pk__in=list(ids)).values_list("pk", "created_on", "verified_on")
    created, seen = {}, {}
    for pk, first, last in rows:
        created[pk], seen[pk] = first, last
    replaced = {}
    for old, new in found.items():
        # Redrawn more than once: each was there until the next one
        later = [created[pk] for pk, other in found.items() if other == new and created[pk] > created[old]]
        replaced[old] = (min(later, default=created[new]), [new], seen[old])
    return replaced


def _replaced_ways(gone):
    """``_replaced_lifts`` for the ways ``gone`` of pistes."""
    if not gone:
        return {}
    params = {
        "old": gone,
        "degrees": REDRAWN_PISTE_METERS / 111200,
        "share": REDRAWN_PISTE_SHARE,
        "spread": history.SPREAD,
    }
    with connection.cursor() as cursor:
        cursor.execute(REPLACED_SQL, params)
        return {old: (created, new, seen) for old, new, created, seen in cursor.fetchall()}


def _last_import(time):
    """When the last import before ``time`` was: the latest date that it left on a lift or piste, as it stored one for
    the first time or saw one for the last time. None without any.

    The dates of living lines are those of the latest import, so older ones are only known from these two.
    """
    found = []
    for model in (Aerialway, Piste):
        dates = model.objects.aggregate(
            first=Max("created_on", filter=Q(created_on__lte=time)),
            last=Max("verified_on", filter=Q(verified_on__lte=time)),
        )
        found += dates.values()
    return max(filter(None, found), default=None)


def _build(area_ids):
    """{area id: its name and lines as ``_areas`` keeps them, or None if the app doesn't cover it}."""
    areas = {area.pk: area for area in area_map.covered().filter(pk__in=area_ids).only("osm_id", "name", "geom")}
    cutoff = history.cutoff()
    # With the gone ones: a badge is also judged by the lines that were there then
    members = area_map.members(areas, cutoff=None)

    def stored(model, ids):
        rows = model.objects.filter(pk__in=ids).values_list("pk", "created_on", "verified_on")
        return {pk: (created, bool(cutoff and verified and verified < cutoff)) for pk, created, verified in rows}

    lifts = stored(Aerialway, {pk for found in members.lifts.values() for pk in found})
    counted = {area: [pk for pk, counts in found.items() if counts] for area, found in members.pistes.items()}
    ways = stored(Piste, {pk for found in counted.values() for pk in found})
    _, piste_of = piste_groups.lookup([pk for pk, (_, gone) in ways.items() if not gone], cutoff)
    ways.update(stored(Piste, set(piste_of) - set(ways)))

    # The grade of a piste is that of all its ways on the maps, also of those outside the area
    graded = {}
    rows = (
        Piste.objects.filter(pk__in=list(piste_of), piste_type__in=("downhill", "connection"))
        .exclude(piste_difficulty="freeride")
        .exclude(piste_grooming="backcountry")
        .values_list("pk", "length", "piste_difficulty")
    )
    for pk, length, difficulty in rows:
        graded.setdefault(piste_of[pk], []).append((length, difficulty))
    ways_of = {}
    for way, piste in piste_of.items():
        ways_of.setdefault(piste, []).append(way)

    found = dict.fromkeys(area_ids)
    for pk, area in areas.items():
        colours = _colours_at(area.geom.centroid.x, area.geom.centroid.y)
        keys = {piste_of.get(way, way) for way in counted[pk]}
        near = {way for key in keys for way in ways_of.get(key, [key])} | set(counted[pk])
        old_ways = _replaced_ways([way for way in counted[pk] if ways[way][1]])
        rows = Piste.objects.filter(pk__in=list(old_ways)).values_list("pk", "length", "piste_difficulty")
        found[pk] = {
            "old_lifts": _replaced_lifts(area, {line: lifts[line] for line in members.lifts[pk]}),
            "old_ways": old_ways,
            "old_colours": {
                way: colours.get(area_map.shown_grade([(length, difficulty)])) for way, length, difficulty in rows
            },
            "osm_id": area.osm_id,
            "name": area.name,
            "cutoff": cutoff,
            "lifts": {line: (kind, *lifts[line]) for line, kind in members.lifts[pk].items()},
            "ways": {way: (piste_of.get(way, way), *ways[way]) for way in near},
            "own": counted[pk],
            "colours": {key: colours.get(area_map.shown_grade(graded[key])) for key in keys if key in graded},
        }
    return found


def _areas(area_ids):
    """``_build``, from the cache where this map version has it."""
    stamp = (FORMAT, piste_groups.RULE, topology.map_version())  # before the reads, as the map may change
    keys = {KEPT_KEY.format(pk): pk for pk in area_ids}
    found = {keys[key]: area for key, (kept_for, area) in cache.get_many(keys).items() if kept_for == stamp}
    missing = [pk for pk in area_ids if pk not in found]
    if missing:
        built = _build(missing)
        # No expiry, and one entry per area: a new version replaces it
        cache.set_many({key: (stamp, built[pk]) for key, pk in keys.items() if pk in built}, None)
        found.update(built)
    return {pk: area for pk, area in found.items() if area}


def _need(total, step):
    """How many of ``total`` lines a step takes; a colour (no step) takes all."""
    return -(-total * (step or 100) // 100)


def _exists(total, step):
    """Of steps that need the same number only the highest exists."""
    if step is None:
        return total >= COLOUR_MINIMUM
    return total > 0 and all(_need(total, higher) != _need(total, step) for higher in STEPS if higher > step)


def _crossing(ridden, total, step):
    """(start, activity id) of the day that reached the step, or None. ``ridden`` is {line: (start, activity id)}."""
    need = _need(total, step)
    return sorted(ridden.values())[need - 1] if 0 < need <= len(ridden) else None


def _config(area, family, step, total):
    name = area["name"]
    colour = family.lower()
    if family in ("LIFTS", "PISTES"):
        share = f"every one of the {colour}" if step == 100 else f"{step}% of the {colour}"
        title = f"all {colour}" if step == 100 else f"{step}% of the {colour}"
        rarity, icon = RARITIES[step], "fa-solid fa-cable-car" if family == "LIFTS" else "fa-solid fa-person-skiing"
    else:
        share, title = f"every {colour} piste", f"every {colour} piste"
        rarity, icon = "gold", "fa-solid fa-flag-checkered"
    if total < SMALL and rarity in ("gold", "platinum"):
        rarity = "silver"
    return {
        "name": f"{name[: 97 - len(title)]}: {title}",
        "description": f"You rode {share} of {name}!",
        "icon": icon,
        "rarity": rarity,
        "sort_key": f"500_area_{colour}_{step or 100:03d}",
    }


def _key(area, family, step):
    return f"{PREFIX}{area['osm_id']}:{family}" + (f":{step}" if step else "")


_KEY = re.compile(
    rf"{PREFIX}(?P<area>-?\d+):(?:(?P<lines>LIFTS|PISTES):(?P<step>25|50|75|100)|(?P<colour>BLUE|RED|BLACK))"
    rf"|{NETWORK_PREFIX}(?P<network>\d+):(?P<kind>VISITED|HALF)"
    rf"|(?:{REGION_PREFIX}(?P<region>[A-Z]{{2}}-[A-Z0-9]+)|{COUNTRY_PREFIX}(?P<country>[A-Z]{{2}}))"
    rf":VISITED:(?P<share>25|50|100)"
)


class Key(NamedTuple):
    family: str  # visit, lifts, pistes, blue, red, black, network_visited, network_half, region or country
    step: int | None = None  # of lifts, pistes and the areas of a country or region
    area: int | None = None  # the osm_id of the ski area; None also for a first visit
    network: int | None = None
    place: str | None = None  # the code of the country or region


def parse_key(key):
    """The ``Key`` of a shown badge's natural key, or None."""
    if key == "FIRST_SKI_AREA":
        return Key("visit")
    found = _KEY.fullmatch(key)
    if not found:
        return None
    if found["network"]:
        return Key(f"network_{found['kind'].lower()}", network=int(found["network"]))
    if found["share"]:
        family = "region" if found["region"] else "country"
        return Key(family, int(found["share"]), place=found["region"] or found["country"])
    family = (found["lines"] or found["colour"]).lower()
    return Key(family, int(found["step"]) if found["step"] else None, int(found["area"]))


def _badge(key, config):
    """The shared row of the badge. Who writes such rows holds one lock for all of them until the commit.

    Without it, two users' tasks that write the same rows in the order of each user's days would deadlock.
    """
    badge = Badge.objects.filter(natural_key=key).first()
    if badge is None or any(getattr(badge, field) != value for field, value in config.items()):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s, 0)", [LOCK_NAMESPACE])  # no user has the id 0
        badge, _ = get_or_create_badge_by_natural_key(key, **config)
    return badge


class _Rides:
    """The user's first rides on the lines of some areas.

    With ``before``, [(start of the day, lift ids, way ids, activity id)], those days have the rides on these lines
    instead of those that they have now.
    """

    def __init__(self, user, areas, before=()):
        self.scope = Scope(user)
        self.excluded = LiftFilterConfig.get_excluded_lift_types(user)
        # The same for all areas of one map version
        self.cutoff = next((area["cutoff"] for area in areas.values()), None)
        self.starts = {}  # activity id: start time
        self.found = {}  # the ways asked about: ``pistes`` of them
        self.imports = {}  # time: ``_last_import`` before it
        self.had_lifts, self.had_ways = {}, {}  # line: start of the earliest day of ``before`` on it
        self.changed = [activity for *_, activity in before]
        for start, lifts, ways, _ in before:
            for had, lines in ((self.had_lifts, lifts), (self.had_ways, ways)):
                for line in lines:
                    had[line] = min(start, had.get(line, start))
        rows = (
            self.mine(LiftRide)
            .filter(aerialway_id__in=list({pk for area in areas.values() for pk in area["lifts"]}))
            .order_by("aerialway_id", "lap__activity__start_time", "lap__activity_id")
            .distinct("aerialway_id")
            .values_list("aerialway_id", "lap__activity__start_time", "lap__activity_id")
        )
        self.lifts = {}
        for lift, start, activity in rows:
            self.lifts[lift] = (start, activity)
            self.starts[activity] = start
        for lift, start in self.had_lifts.items():
            if lift not in self.lifts or start < self.lifts[lift][0]:
                self.lifts[lift] = (start, BEFORE)
        # Gone ways join the pistes the user rode them on, as on the area page
        self.gone = []
        if self.cutoff and any(area["own"] for area in areas.values()):
            gone = self.mine(PisteRide).filter(piste__verified_on__lt=self.cutoff)
            self.gone = list(gone.values_list("piste_id", flat=True).distinct())
            if self.had_ways:
                had = Piste.objects.filter(pk__in=list(self.had_ways), verified_on__lt=self.cutoff)
                self.gone = list({*self.gone, *had.values_list("pk", flat=True)})
        # All areas at once, so that a day in several costs no more
        every = {way: key for area in areas.values() for way, (key, *_) in area["ways"].items()}
        self.joined = piste_groups.lookup({*every, *self.gone}, self.cutoff)[1] if self.gone else {}
        self.ways = {pk: self._ways(area) for pk, area in areas.items()}
        self.ridden_pistes = self.pistes({way: key for ways in self.ways.values() for way, key in ways.items()})

    def mine(self, model):
        """The user's lift or piste rides, without those that the days of ``before`` have now."""
        rides = self.scope.mine(model)
        return rides.exclude(lap__activity_id__in=self.changed) if self.changed else rides

    def _ways(self, area):
        """{way: piste} with all parts of the area's pistes, as the user's rides join them."""
        if not self.gone:
            return {way: key for way, (key, *_) in area["ways"].items()}
        keys = {self.joined.get(way, way) for way in area["own"]}
        found = {way: self.joined.get(way, way) for way in {*area["ways"], *self.joined}}
        return {way: key for way, key in found.items() if key in keys}

    def still_there(self, replaced, lines, time, model, line):
        """{gone line: [those in its place]} of ``replaced`` that were on the map at ``time``.

        One that the import before had not seen any more was away: it counts only if the user rode it or one in its
        place, which also keeps it where that import is not known.
        """
        there = {old: found for old, found in replaced.items() if lines[old][1] <= time < found[0]}
        if not there:
            return {}
        if time not in self.imports:
            self.imports[time] = _last_import(time)
        last = self.imports[time]
        away = {old: [old, *new] for old, (_, new, seen) in there.items() if last and seen < last - history.SPREAD}
        ridden = set()
        if away:
            rides = self.mine(model).filter(**{f"{line}__in": [pk for asked in away.values() for pk in asked]})
            ridden = set(rides.values_list(line, flat=True))
            ridden.update(self.had_lifts if model is LiftRide else self.had_ways)
        return {old: new for old, (_, new, _) in there.items() if old not in away or ridden & set(away[old])}

    def pistes(self, ways):
        """{piste: (start, activity id)} of the ridden ones; ``ways`` is {way: piste} with all their counted ways."""
        if not ways:
            return {}
        asked = frozenset(ways.items())
        if asked in self.found:
            return self.found[asked]
        progress, metres = days.piste_lengths(self.mine(PisteRide), ways, self.cutoff)
        ridden = {key: piste.ridden for key, piste in progress.items() if piste.ridden}
        missing = set(ridden.values()) - set(self.starts)
        if missing:
            self.starts.update(self.scope.mine(Activity).filter(pk__in=missing).values_list("pk", "start_time"))
        self.found[asked] = {key: (self.starts[activity], activity) for key, activity in ridden.items()}
        for key, start in self._ridden_before(ways, metres).items():
            self.found[asked].setdefault(key, (start, BEFORE))
        return self.found[asked]

    def _ridden_before(self, ways, metres):
        """{piste: start} of those that pass half with the ways of ``before``, by the rule of ``days.piste_lengths``,
        whose ``metres`` are {piste: (ridden, left)}.
        """
        had = [way for way in ways if way in self.had_ways]
        if not had:
            return {}
        rode = set(self.mine(PisteRide).filter(piste_id__in=had).values_list("piste_id", flat=True))
        rows = Piste.objects.filter(days._counted_q(), pk__in=had).values_list("pk", "length", "verified_on")
        metres, starts = dict(metres), {}
        for way, length, verified in rows:
            key = ways[way]
            starts[key] = min(self.had_ways[way], starts.get(key, self.had_ways[way]))
            if way not in rode:
                ridden, left = metres.get(key, (0.0, 0.0))
                if not (self.cutoff and verified and verified < self.cutoff):  # a gone one wasn't part of it yet
                    left -= length
                metres[key] = (ridden + length, left)
        return {key: start for key, start in starts.items() if metres[key][0] > metres[key][1]}


class _Area:
    """The ridden and all lines of one area by family, today and as they were stored at a time."""

    def __init__(self, pk, area, rides):
        self.area, self.rides = area, rides
        self.ways, self.ridden_pistes = rides.ways[pk], rides.ridden_pistes
        self.stored = {}  # (time, ridden by then): ``as_stored``

    def rode(self, activity_id, family):
        """Whether the day has a ride on a lift of the area or, for the other families, on one of its pistes."""
        if family == "LIFTS":
            rides = self.rides.scope.mine(LiftRide).filter(aerialway_id__in=list(self.area["lifts"]))
        else:
            rides = self.rides.scope.mine(PisteRide).filter(piste_id__in=list(self.ways))
        return rides.filter(lap__activity_id=activity_id).exists()

    def today(self):
        """{family: (ridden {line: (start, activity id)}, total)}."""
        lifts, pistes = self._lines_today()
        return self._families(lifts, self.rides.lifts, pistes, self.ways, self.ridden_pistes)

    def _lines_today(self):
        """(the lifts, the pistes) on today's map."""
        area = self.area
        lifts = {pk for pk, (kind, _, gone) in area["lifts"].items() if not gone and kind not in self.rides.excluded}
        pistes = {self.ways.get(way, way) for way in area["own"] if not area["ways"][way][2]}
        return lifts, pistes

    def new_since(self, family, time):
        """How many lines of the family on today's map were first stored after ``time`` and aren't ridden."""
        lifts, pistes = self._lines_today()
        if family == "LIFTS":
            return sum(1 for pk in lifts if pk not in self.rides.lifts and self.area["lifts"][pk][1] > time)
        first = {}  # piste: when the first of its ways in the area was stored
        for way in self.area["own"]:
            key, (_, created, gone) = self.ways.get(way, way), self.area["ways"][way]
            if not gone or way in self.rides.gone:  # gone lines count only if ridden, as in ``as_stored``
                first[key] = min(created, first.get(key, created))
        if family != "PISTES":
            colours = self._colours(self.ways, self.area["colours"])
            pistes = {key for key in pistes if colours.get(key) == family.lower()}
        return sum(1 for key in pistes if key not in self.ridden_pistes and first[key] > time)

    def as_stored(self, time, ridden_by_then=True):
        if (time, ridden_by_then) not in self.stored:
            self.stored[time, ridden_by_then] = self._as_stored(time, ridden_by_then)
        return self.stored[time, ridden_by_then]

    def _as_stored(self, time, ridden_by_then):
        """``today`` without what was stored after ``time``. Gone lines count if ridden.

        With ``ridden_by_then``, a line that the user first rode on a day before ``time`` counts too: it was there,
        and was drawn anew or came back since, with the rides moved or matched to it.
        """
        area, rides = self.area, self.rides
        lifts = {
            pk
            for pk, (kind, created, gone) in area["lifts"].items()
            if (created <= time or (ridden_by_then and pk in rides.lifts and rides.lifts[pk][0] <= time))
            and kind not in rides.excluded
            and (not gone or pk in rides.lifts)
        }
        old_lifts = rides.still_there(area["old_lifts"], area["lifts"], time, LiftRide, "aerialway_id")
        old_lifts = {pk: new for pk, new in old_lifts.items() if area["lifts"][pk][0] not in rides.excluded}
        lifts = lifts.difference(*old_lifts.values()) | set(old_lifts)
        ridden_lifts = rides.lifts
        if old_lifts:
            ridden_lifts = self._ridden_in_place(old_lifts, {pk: pk for pk in old_lifts}, rides.lifts, rides.lifts)
        old_ways = rides.still_there(area["old_ways"], area["ways"], time, PisteRide, "piste_id")
        in_place = {way for new in old_ways.values() for way in new}
        created = {way: found[1] for way, found in area["ways"].items()}
        unknown = set(self.ways) - set(created)
        if unknown:  # parts that only gone ways join
            created.update(Piste.objects.filter(pk__in=unknown).values_list("pk", "created_on"))
        later = [way for way in self.ways if created[way] > time]
        if later and ridden_by_then:
            before = rides.mine(PisteRide).filter(piste_id__in=later, lap__activity__start_time__lte=time)
            later = set(later) - set(before.values_list("piste_id", flat=True))
            later -= {way for way, start in rides.had_ways.items() if start <= time}
        later = {*later, *(in_place & set(self.ways))}
        ways = {way: key for way, key in self.ways.items() if way not in later}
        gone = set(rides.gone)
        own = [way for way in area["own"] if way in ways and (not area["ways"][way][2] or way in gone)]
        colours = dict(self.area["colours"])
        # Nothing of the pistes came later: they are ridden as today
        ridden = self.ridden_pistes
        if len(ways) != len(self.ways):
            ways, colours = self._grouped_then(ways, colours)
            ridden = rides.pistes(ways)
        if old_ways:
            ways, colours = self._with_old(ways, colours, old_ways)
            own += list(old_ways)
            found = rides.mine(PisteRide).filter(piste_id__in=list(in_place))
            found = found.order_by("-lap__activity__start_time", "-lap__activity_id")
            rows = found.values_list("piste_id", "lap__activity__start_time", "lap__activity_id")
            first = {way: (start, activity) for way, start, activity in rows}  # the earliest one is kept
            for way in in_place & set(rides.had_ways):
                first.setdefault(way, (rides.had_ways[way], BEFORE))
            ridden = self._ridden_in_place(old_ways, ways, rides.pistes(ways), first)
        pistes = {ways[way] for way in own}
        return self._families(lifts, ridden_lifts, pistes, ways, ridden, colours)

    def _with_old(self, ways, colours, old_ways):
        """(``ways``, ``colours``) with the gone ways too, each with its piste as for gone ways that are ridden."""
        joined = piste_groups.lookup({*ways, *self.rides.gone, *old_ways}, self.rides.cutoff)[1]
        keys = {joined.get(way, way): key for way, key in ways.items()}
        ways, colours = dict(ways), dict(colours)
        for way in old_ways:
            piste = joined.get(way, way)
            ways[way] = keys.get(piste, piste)
            if self.area["old_colours"].get(way):
                colours.setdefault(ways[way], self.area["old_colours"][way])
        return ways, colours

    def _ridden_in_place(self, old, keys, ridden, first):
        """``ridden`` with each old line also ridden if one of those in its place is; ``first`` has their first rides."""
        ridden = dict(ridden)
        for line, new in old.items():
            found = [first[pk] for pk in new if pk in first]
            if found:
                ridden.setdefault(keys[line], min(found))
        return ridden

    def _grouped_then(self, ways, colours):
        """(``ways`` as they were grouped without the later ones, the colours by those pistes).

        A later way can have joined two pistes into one, of which the badge counted each. Only a piste that a later
        way is part of is grouped again.
        """
        gone = set(self.rides.gone)
        split = {key for way, key in self.ways.items() if way not in ways}
        again = [way for way, key in ways.items() if key in split and way not in gone]
        then = piste_groups.as_if_only(again, self.rides.cutoff)
        # A gone way goes with the living ones it is with today
        joined = {ways[way]: piste for way, piste in then.items() if way in ways}
        grouped = {way: then.get(way, joined.get(key, way)) if key in split else key for way, key in ways.items()}
        return grouped, {grouped[way]: colours[key] for way, key in ways.items() if key in colours}

    def _colours(self, ways, colours):
        colours = dict(colours)
        # A piste that gone ways joined has the colour of any of its living ways
        for way, key in ways.items():
            living = self.area["ways"].get(way)
            if living and living[0] in self.area["colours"]:
                colours.setdefault(key, self.area["colours"][living[0]])
        return colours

    def _families(self, lifts, ridden_lifts, pistes, ways, ridden_pistes, colours=None):
        colours = self._colours(ways, self.area["colours"] if colours is None else colours)
        lines = {"LIFTS": (lifts, ridden_lifts), "PISTES": (pistes, ridden_pistes)}
        for colour in COLOURS:
            lines[colour.upper()] = ({key for key in pistes if colours.get(key) == colour}, ridden_pistes)
        return {
            family: ({line: ridden[line] for line in all_lines if line in ridden}, len(all_lines))
            for family, (all_lines, ridden) in lines.items()
        }


def _steps(family):
    return STEPS if family in ("LIFTS", "PISTES") else (None,)


def _touched(area_ids):
    """The networks with one of the areas, as a subquery."""
    return SkiAreaNetworkMember.objects.filter(member_id__in=list(area_ids)).values("ski_area_network_id")


def _networks(network_ids):
    """{network id: (name, {area id: [its periods]})}, in one query.

    A period is (first day, last day, season, stored on).
    """
    rows = SkiAreaNetworkMember.objects.filter(ski_area_network_id__in=network_ids).values_list(
        "ski_area_network_id",
        "ski_area_network__name",
        "member_id",
        "valid_from",
        "valid_to",
        "valid_during",
        "created_on",
    )
    found = {}
    for network, name, area, *period in rows:
        found.setdefault(network, (name, {}))[1].setdefault(area, []).append(period)
    # Passes for one or two areas need no lines
    return {pk: network for pk, network in found.items() if len(network[1]) >= NETWORK_MINIMUM}


def _members(periods, day, made=None):
    """Ids of the areas in the network on ``day``; with ``made``, by the periods stored until then."""
    return {
        area
        for area, rows in periods.items()
        if any(
            season != ValidDuring.summer and (start is None or start <= day) and (end is None or day <= end)
            for start, end, season, stored in rows
            if made is None or stored <= made
        )
    }


# The covered areas asked about, each with the user's first day in it or ride on one of its lifts or pistes. Lines are
# found from the rides, which are few, and as ``area_map.members`` finds them: a lift by a station inside, a piste where
# it crosses the boundary. JIT would take longer than the query.
VISITS_SQL = """
    SET LOCAL jit = off;
    WITH area AS MATERIALIZED (
        SELECT id, geom FROM osm_skiarea WHERE id IN (SELECT covered.area FROM ({covered}) AS covered)
    ),
    lift AS MATERIALIZED ({lifts}),
    piste AS MATERIALIZED ({pistes}),
    node AS MATERIALIZED (
        SELECT node.geom, lift.start, lift.activity
        FROM lift
        JOIN osm_aerialway_station_nodes link ON link.aerialway_id = lift.line
        JOIN osm_station station ON station.id = link.station_id
        JOIN osm_node node ON node.id = station.node_id
    ),
    visit AS (
        SELECT DISTINCT ON (area) area, start, activity
        FROM (
            SELECT day.line AS area, day.start, day.activity FROM ({days}) AS day
            UNION ALL
            SELECT area.id, node.start, node.activity FROM area JOIN node ON ST_Intersects(area.geom, node.geom)
            UNION ALL
            SELECT area.id, piste.start, piste.activity
            FROM area
            CROSS JOIN piste
            JOIN osm_piste line ON line.id = piste.line AND line.piste_type IN ('downhill', 'connection')
            WHERE ST_Intersects(area.geom, line.geom)
        ) AS every
        ORDER BY area, start, activity
    )
    SELECT area.id, visit.start, visit.activity, {columns}
    FROM area LEFT JOIN visit ON visit.area = area.id
"""


def _visit_rows(scope, ids, columns="NULL", params=()):
    """(area id, start, activity id, *``columns``) of the covered areas of ``ids``, the two empty without a visit."""

    def firsts(model, line, start, activity):
        rows = scope.mine(model).order_by(line, start, activity).distinct(line)
        return rows.values(line=F(line), start=F(start), activity=F(activity))

    ride = ("lap__activity__start_time", "lap__activity_id")
    parts = {
        "covered": area_map.covered().filter(pk__in=list(ids)).values(area=F("pk")),
        "lifts": firsts(LiftRide, "aerialway_id", *ride),
        "pistes": firsts(PisteRide, "piste_id", *ride),
        "days": firsts(Activity, "ski_area_id", "start_time", "id").filter(ski_area_id__in=list(ids)),
    }
    compiled = {name: rows.query.sql_with_params() for name, rows in parts.items()}
    sql = VISITS_SQL.format(columns=columns, **{name: part for name, (part, _) in compiled.items()})
    values = [value for name in ("covered", "lifts", "pistes", "days") for value in compiled[name][1]]
    with connection.cursor() as cursor:
        cursor.execute(sql, [*values, *params])
        cursor.nextset()  # past SET
        return cursor.fetchall()


def _first_visits(scope, ids):
    """{area id: (start, activity id)} of the first day in the area, or with a ride on a lift or piste of it."""
    return {area: (start, activity) for area, start, activity, _ in _visit_rows(scope, ids) if activity}


def _standing(user, ids, found, column="NULL", params=()):
    """(those of the areas ``ids`` with a lift for the user, {area id: first visit}, ``column``), in one query and
    without their lines. ``found`` is ``_areas`` of any areas. ``column`` is SQL that is the same for every area; its
    value is empty without a covered area.
    """
    # The one of the lines, if any were read: asking takes two queries
    cutoff = next((area["cutoff"] for area in found.values()), None) if found else history.cutoff()
    columns = f"""
        EXISTS (
            SELECT 1
            FROM osm_node node
            JOIN osm_station station ON station.node_id = node.id
            JOIN osm_aerialway_station_nodes link ON link.station_id = station.id
            JOIN osm_aerialway lift ON lift.id = link.aerialway_id
            WHERE ST_Intersects(area.geom, node.geom) AND NOT lift.aerialway = ANY(%s)
                AND (lift.verified_on < %s::timestamptz) IS NOT TRUE
        ),
        {column}
    """
    excluded = list(LiftFilterConfig.get_excluded_lift_types(user))
    rideable, visits, value = set(), {}, None
    rows = _visit_rows(Scope(user), ids, columns, [excluded, cutoff, *params])
    for area, start, activity, has_lift, value in rows:
        if has_lift:
            rideable.add(area)
        if activity:
            visits[area] = (start, activity)
    return rideable, visits, value


def _to_judge(user, networks, found):
    """Of ``networks`` those whose lines are needed, in one query: a badge of it is held, or every area that it needs
    today is visited. ``found`` is ``_areas`` of the touched areas.
    """
    held = Scope(user).mine(ActivityBadge).filter(badge__natural_key__startswith=NETWORK_PREFIX)
    held_sql, held_params = held.values("badge__natural_key").query.sql_with_params()
    ids = {area for _, periods in networks.values() for area in periods}
    rideable, visits, keys = _standing(user, ids, found, f"ARRAY({held_sql})", held_params)
    today = timezone.localdate()

    def needed(network, periods):
        if any(key.startswith(f"{NETWORK_PREFIX}{network}:") for key in keys or []):
            return True
        members = _members(periods, today) & rideable
        return len(members) >= NETWORK_MINIMUM and not members - set(visits)

    return {pk: network for pk, network in networks.items() if needed(pk, network[1])}


def _network_day(kind, families, visits):
    """(start, activity id) of the day that completed the network, or None.

    ``families`` is {area id: its families} of the areas needed, ``visits`` {area id: its first visit}.
    """
    reached = []
    for area, found in families.items():
        if area not in visits:
            day = None
        elif kind == "VISITED":
            day = visits[area]
        else:
            (lifts, lift_total), (pistes, piste_total) = found["LIFTS"], found["PISTES"]
            day = _crossing({**{("lift", k): v for k, v in lifts.items()}, **pistes}, lift_total + piste_total, 50)
        if day is None:
            return None
        reached.append(day)
    return max(reached, default=None)


def _network_config(name, kind):
    if kind == "VISITED":
        title, rarity, icon = "every area", "platinum", "fa-solid fa-map-location-dot"
        description, order = f"You visited every ski area of {name}!", 1
    else:
        title, rarity, icon = "every area half ridden", "legendary", "fa-solid fa-crown"
        description, order = f"You rode half of every ski area of {name}!", 2
    return {
        "name": f"{name[: 98 - len(title)]}: {title}",
        "description": description,
        "icon": icon,
        "rarity": rarity,
        "sort_key": f"600_network_{order}",
    }


def _settle(held, key, day, config, *, removing, since, then, rode, reached_before=None):
    """Award, move or remove one badge. ``held`` is {key: (row id, (start, activity id), made on)}.

    ``day`` is the day that reaches it today, or None, and ``config`` the badge's fields if it is to be awarded.
    ``then`` gives the day without what came after a time, ``rode`` whether a day still counts. With
    ``reached_before``, a badge that nothing reaches goes only if that says it was reached before the change.
    """
    if key not in held:
        if day and config:
            ActivityBadge.objects.create(activity_id=day[1], badge=_badge(key, config), achieved_on=day[0])
        return
    pk, holder, created = held[key]
    if day is None or day > holder:
        # Without the later lines it can only be earlier than the holder if an older day changed
        if not removing and since is not None and since >= holder[0]:
            return
        day = min(filter(None, (day, then(created, holder))), default=None)
    if day is None:
        if removing and (reached_before is None or reached_before(created)):
            ActivityBadge.objects.filter(pk=pk).delete()
    # A later day takes it over only from a holder that has lost its rides
    elif day < holder or (day > holder and removing and not rode(holder[1])):
        ActivityBadge.objects.filter(pk=pk).update(activity_id=day[1], achieved_on=day[0], modified_on=timezone.now())


def _judge_networks(rides, areas, lines, held, networks, since, corrected, lines_before):
    """The badges of the networks. ``lines`` is {area id: ``_Area``} of all their areas that the app covers,
    ``lines_before`` as ``_lines_before``.
    """
    today = timezone.localdate()
    ids = {area for _, periods in networks.values() for area in periods} & set(lines)
    if not ids:
        return
    visits = _first_visits(rides.scope, ids)
    now = {area: lines[area].today() for area in ids}

    def half(area, found):
        return _network_day("HALF", {area: found}, {area: None}) is not None  # ridden, so visited

    def lost_half(area, made, ridden_by_then):
        """Whether the area's half is reached only with the rides from before the change."""
        had = lines_before().get(area)
        if had is None or half(area, now[area]):
            return False
        return half(area, had.today()) or half(area, had.as_stored(made, ridden_by_then))

    for network, (name, periods) in networks.items():
        # Others can't be ridden
        needed = {area: now[area] for area in _members(periods, today) & ids if now[area]["LIFTS"][1]}
        removing = corrected and any(areas.get(area) for area in periods)

        def rode(activity_id):
            there = rides.scope.mine(Activity).filter(pk=activity_id, ski_area_id__in=list(periods))
            return there.exists() or any(
                lines[area].rode(activity_id, family) for area in ids & set(periods) for family in ("LIFTS", "PISTES")
            )

        for kind in ("VISITED", "HALF"):

            def reached(created, holder, ridden_by_then):
                was = _members(periods, timezone.localdate(created), created) & ids
                was = {area: lines[area].as_stored(created, ridden_by_then) for area in was}
                was = {area: found for area, found in was.items() if found["LIFTS"][1]}
                # Only a correction in an area that is now missing can take it away. None missing, or none left to ask
                # for, as after an upload that made every row anew: it stays where it is
                missing = {area for area, found in was.items() if _network_day(kind, {area: found}, visits) is None}
                seen, moved = visits, {}
                if missing and kind == "VISITED":  # days move with a replaced outline, and needn't have rides
                    moved = same_areas.polygon_of(missing)
                    there = _first_visits(rides.scope, set(moved.values())) if moved else {}
                    seen = {**visits, **{old: there[new] for old, new in moved.items() if new in there}}
                    missing = {area for area in missing if area not in seen}
                if missing and kind == "HALF" and day is None:  # about to go
                    missing = {area for area in missing if lost_half(area, created, ridden_by_then)}
                    if not missing:  # without the lines ridden by then there may be: ``then`` asks again
                        return None if ridden_by_then else holder
                changed = missing or set(moved)
                if not was or (changed and not any(areas.get(a) or areas.get(moved.get(a)) for a in changed)):
                    return holder
                return _network_day(kind, was, seen)

            def then(created, holder):
                return reached(created, holder, True) or reached(created, holder, False)

            day = _network_day(kind, needed, visits) if len(needed) >= NETWORK_MINIMUM else None
            key = f"{NETWORK_PREFIX}{network}:{kind}"
            config = _network_config(name, kind)
            _settle(held, key, day, config, removing=removing, since=since, then=then, rode=rode)


def _places(area_ids, codes=()):
    """{code: {area id: counted_since}} of the countries and regions of the areas ``area_ids`` and of ``codes``, with all
    their covered areas, in one query. A region's code has a "-", a country's hasn't. False instead of a date: the area
    doesn't count and has too few lifts to have ever counted.
    """
    touched = SkiArea.objects.filter(pk__in=list(area_ids), region__isnull=False)
    countries = {code for code in codes if "-" not in code}
    regions = {code for code in codes if "-" in code}
    rows = area_map.covered().filter(
        Q(country__in=touched.values("country"))
        | Q(country__in=countries)
        | Q(region__in=touched.filter(region__code__contains="-").values("region"))
        | Q(region__code__in=regions),
        region__isnull=False,
    )
    wanted, found = set(countries | regions), {}
    fields = ("pk", "country", "region__code", "counted_since", "lift_count")
    for pk, country, region, since, lifts in rows.values_list(*fields):
        if since is None and lifts < area_places.MIN_LIFTS:
            since = False
        own = [code for code in (str(country or ""), region if "-" in region else "") if code]
        for code in own:
            found.setdefault(code, {})[pk] = since
        if pk in area_ids:
            wanted.update(own)
    return {code: members for code, members in found.items() if code in wanted}


def _place_exists(total, step):
    return total >= (QUARTER_FROM if step == 25 else PLACE_MINIMUM)


def _place_key(code, step):
    return f"{REGION_PREFIX if '-' in code else COUNTRY_PREFIX}{code}:VISITED:{step}"


def place_names(codes):
    """{code: {code, name, name_en, name_de, name_fr}} of the countries and regions; never their outlines."""
    fields = ("code", "name", "name_en", "name_de", "name_fr")
    return {row["code"]: row for row in Region.objects.filter(code__in=codes).values(*fields)} if codes else {}


def _place_name(name, step):
    title = PLACE_TITLES[step]
    return f"{name[: 98 - len(title)]}: {title}"


def _place_config(code, step):
    name = place_names([code]).get(code, {}).get("name_en", code)
    family = "region" if "-" in code else "country"
    share = {25: "a quarter of the ski areas", 50: "half of the ski areas", 100: "every ski area"}[step]
    return {
        "name": _place_name(name, step),
        "description": f"You visited {share} of {name}!",
        "icon": "fa-solid fa-earth-europe" if family == "country" else "fa-solid fa-mountain-sun",
        "rarity": PLACE_RARITIES[family][step],
        "sort_key": f"{'800_country' if family == 'country' else '700_region'}_{step:03d}",
    }


def _judge_places(scope, areas, places, held, since, corrected):
    """The badges of the countries and regions, ``_places``. A visit is all it takes: see the module's text."""
    if not places:
        return
    visits = _first_visits(scope, {pk for members in places.values() for pk in members})

    for code, members in places.items():
        counted = [pk for pk, counts in members.items() if counts]
        removing = corrected and any(areas.get(pk) for pk in members)
        reached = {pk: visits[pk] for pk in counted if pk in visits}

        for step in PLACE_STEPS:

            def then(created, holder):
                # A day that started after the badge's had no part in it
                if since is not None and since > holder[0]:
                    return holder
                made = created.astimezone(datetime_timezone.utc).date()
                # A visited area that no longer counts stays in, as it may have counted at the award
                was = {
                    pk
                    for pk, counts in members.items()
                    if (pk in visits and counts is not False) or (counts and counts <= made)
                }
                seen = {pk: visits[pk] for pk in was if pk in visits}
                # The corrected areas that are now first visited after the badge's day, or not at all
                changed = {pk for pk in was if areas.get(pk) and (pk not in seen or seen[pk] > holder)}
                if not changed:
                    return holder
                day = _crossing(seen, len(was), step)
                if day:
                    return max(day, holder)
                lost = changed - set(seen)
                return None if lost and len(seen) + len(lost) >= _need(len(was), step) else holder

            day = _crossing(reached, len(counted), step)
            key = _place_key(code, step)
            award = day and key not in held and _place_exists(len(counted), step)
            config = _place_config(code, step) if award else None
            # The badge's day has no say: ``then`` names another one only where the correction moved what was reached
            _settle(held, key, day, config, removing=removing, since=since, then=then, rode=lambda _: False)


def _lines_before(user, found, before):
    """A function for {area id: ``_Area``} with the rides of ``before`` (``_Rides``), empty if none are known. They are
    read once, and only if asked for: when a badge is about to go.
    """

    @lru_cache(maxsize=None)
    def lines():
        if not before:
            return {}
        rides = _Rides(user, found, before)
        return {pk: _Area(pk, area, rides) for pk, area in found.items()}

    return lines


def _judge(user, areas, found, networks, since=None, corrected=True, before=()):
    """Award, move and remove the badges of the areas, {area id: whether removing is allowed}, of their networks and of
    their countries and regions. Holds the user's lock.

    ``found`` is ``_areas`` of the areas and of those of ``networks``, which is ``_networks`` of the areas.

    ``since``: no day that started before this time has changed; None if any may have. ``before`` as in ``_Rides``: the
    rides that the changed days had.
    """
    places = _places(areas)
    if not found and not places:
        return
    rides = _Rides(user, found)
    held = _held(rides.scope)

    lines = {area_id: _Area(area_id, area, rides) for area_id, area in found.items()}
    lines_before = _lines_before(user, found, before)
    for area_id in found:
        if area_id in areas:
            _judge_area(held, lines[area_id], areas[area_id], since, lambda: lines_before().get(area_id))
    _judge_networks(rides, areas, lines, held, networks, since, corrected, lines_before)
    _judge_places(rides.scope, areas, places, held, since, corrected)


def _held(scope):
    """{natural key: (row id, (start, activity id), made on)} of the badges that ``_settle`` looks after."""
    ours = Q()
    for prefix in (PREFIX, NETWORK_PREFIX, REGION_PREFIX, COUNTRY_PREFIX):
        ours |= Q(badge__natural_key__startswith=prefix)
    rows = (
        scope.mine(ActivityBadge)
        .filter(ours)
        .order_by("activity__start_time", "activity_id")
        .values_list("badge__natural_key", "pk", "activity__start_time", "activity_id", "created_on")
    )
    held = {}
    for key, pk, start, activity, created in rows:
        held.setdefault(key, (pk, (start, activity), created))
    return held


def _judge_area(held, lines, removing, since, lines_before):
    for family, (ridden, total) in lines.today().items():
        for step in _steps(family):

            def reached(created, ridden_by_then, lines=lines):
                return _crossing(*lines.as_stored(created, ridden_by_then)[family], step)

            def then(created, holder):
                return reached(created, True) or reached(created, False)

            def reached_before(created):
                had = lines_before()
                return had is not None and bool(
                    _crossing(*had.today()[family], step) or reached(created, True, had) or reached(created, False, had)
                )

            _settle(
                held,
                _key(lines.area, family, step),
                _crossing(ridden, total, step),
                _config(lines.area, family, step, total) if _exists(total, step) else None,
                removing=removing,
                since=since,
                then=then,
                rode=lambda activity_id: lines.rode(activity_id, family),
                reached_before=None if family == "LIFTS" else reached_before,
            )


def _lock(user):
    """Until the commit, so that two tasks of one user can't both make an award."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [LOCK_NAMESPACE, user.pk])


def _read(user, areas):
    """(``_areas``, ``_networks``) to judge ``areas``. Outside a transaction: it would hold the written cache rows."""
    found = _areas(list(areas))
    networks = _networks(_touched(areas))
    if networks:
        networks = _to_judge(user, networks, found)
        members = {area for _, periods in networks.values() for area in periods} - set(areas)
        if members:
            found.update(_areas(list(members)))
    return found, networks


def backfill_places(user):
    """The badges of countries and regions for the days that were there before the places of the areas. Rerunnable."""
    areas = dict.fromkeys(visited(user), False)
    places = _places(areas)
    with transaction.atomic():
        _lock(user)
        _judge_places(Scope(user), areas, places, _held(Scope(user)), None, False)


def refresh(user, areas, since=None, corrected=True, before=None):
    """Bring the badges of ``areas``, {area id: whether removing is allowed}, of their networks, countries and regions
    up to date. Rerunnable.

    ``since`` and ``before`` as in ``_judge``. Without ``corrected``, no day was corrected or deleted: no badge of a
    network, country or region is removed.
    """
    if not areas:
        return
    found, networks = _read(user, areas)
    with transaction.atomic():
        _lock(user)
        _judge(user, areas, found, networks, since, corrected, before or ())


def visited(user):
    """Ids of the areas that the user's days are assigned to or cross."""
    mine = Scope(user).mine(Activity)
    crossed = area_map.covered().filter(Exists(mine.filter(geom__intersects=OuterRef("geom"))))
    assigned = mine.filter(ski_area__isnull=False).values_list("ski_area_id", flat=True)
    return {*crossed.values_list("pk", flat=True), *assigned}


def _take_over(user):
    """A lift badge for each completeness badge of the earlier rule, on its day and as old as it was."""
    steps = {key: step for step, key in COMPLETENESS_TIERS}
    rows = (
        Scope(user)
        .mine(ActivityBadge)
        .filter(badge__natural_key__in=steps, activity__ski_area__isnull=False)
        .filter(modified_on__lt=F("created_on") + UNTOUCHED)  # not those taken over before
        .select_related("badge", "activity", "activity__ski_area")
        .order_by("activity__start_time", "activity_id", "created_on")
    )
    rows = list(rows)
    old = {}
    for row in rows:
        old.setdefault((row.activity.ski_area_id, steps[row.badge.natural_key]), row)
    areas = _areas(list({area_id for area_id, _ in old}))
    excluded = LiftFilterConfig.get_excluded_lift_types(user)
    for (area_id, step), row in old.items():
        # Also of an area that the app no longer covers: every old badge gets its successor
        ski_area = row.activity.ski_area
        area = areas.get(area_id) or {"osm_id": ski_area.osm_id, "name": ski_area.name or "Ski area", "lifts": {}}
        key = _key(area, "LIFTS", step)
        total = sum(1 for kind, _, gone in area["lifts"].values() if not gone and kind not in excluded)
        badge = _badge(key, _config(area, "LIFTS", step, total or SMALL))
        held = ActivityBadge.objects.filter(activity__user=user, badge=badge).select_related("activity").first()
        if held is None:
            held = ActivityBadge.objects.create(activity=row.activity, badge=badge, achieved_on=row.achieved_on)
        elif (row.activity.start_time, row.activity_id) < (held.activity.start_time, held.activity_id):
            held.activity, held.achieved_on = row.activity, row.achieved_on
        ActivityBadge.objects.filter(pk=held.pk).update(
            activity=held.activity, achieved_on=held.achieved_on, created_on=min(row.created_on, held.created_on)
        )
    ActivityBadge.objects.filter(pk__in=[row.pk for row in rows]).update(modified_on=timezone.now())


def backfill(user):
    """The user's badges for the days that were there before these badges. Rerunnable."""
    areas = dict.fromkeys(visited(user), False)
    found, networks = _read(user, areas)
    with transaction.atomic():
        _lock(user)
        _take_over(user)
        _judge(user, areas, found, networks)
    # The first visit is bronze now; an award would bring the shared row up to date only with the next one
    if Scope(user).mine(ActivityBadge).filter(badge__natural_key="FIRST_SKI_AREA").exists():
        get_or_create_badge_by_natural_key("FIRST_SKI_AREA")


class Open(NamedTuple):
    """A badge not yet reached."""

    family: str
    step: int | None
    area: int | None  # id of the ski area
    network: int | None
    name: str
    rarity: str
    done: int
    needed: int
    place: str | None = None  # the code of the country or region


def progress(user, made, network_ids):
    """(the ``Open`` badges, {natural key: what is new since the award and not ridden}). Awards nothing.

    New is counted in lines for the 100 % and colour badges of an area, and in areas for those of a country or region.

    ``made`` is {natural key: when awarded} of the user's badges. Open are, per family and area visited, the lowest
    step above those held that isn't reached, and the badges of ``network_ids`` that aren't held or reached. As for the
    awards, lines of a network's areas are read only of those visited. A country or region is open only with a visited
    area that counts.
    """
    keys = {key: parsed for key, parsed in ((key, parse_key(key)) for key in made) if parsed}
    held = {}  # (family, osm_id): the highest step held
    for parsed in keys.values():
        if parsed.area is not None:
            which = parsed.family, parsed.area
            held[which] = max(parsed.step or 100, held.get(which, 0))
    awarded = SkiArea.objects.filter(osm_id__in={osm_id for _, osm_id in held}).values_list("pk", flat=True)
    seen = visited(user)
    found = _areas(list({*seen, *awarded}))
    networks = _networks(list(network_ids)) if network_ids else {}
    rideable, visits = set(), {}
    if networks:
        members = {area for _, periods in networks.values() for area in periods}
        rideable, visits, _ = _standing(user, members, found)
        found.update(_areas(list(rideable & set(visits) - set(found))))
    rides = _Rides(user, found)
    lines = {pk: _Area(pk, area, rides) for pk, area in found.items()}
    now = {pk: area.today() for pk, area in lines.items()}

    open_ = []
    for pk in seen & set(found):
        area = found[pk]
        for family, (ridden, total) in now[pk].items():
            above = held.get((family.lower(), area["osm_id"]), 0)
            for step in _steps(family):
                if (step or 100) > above and _exists(total, step) and _need(total, step) > len(ridden):
                    config = _config(area, family, step, total)
                    needed = _need(total, step)
                    fields = (family.lower(), step, pk, None, config["name"], config["rarity"])
                    open_.append(Open(*fields, len(ridden), needed))
                    break

    for network, (name, periods) in networks.items():
        needed = _members(periods, timezone.localdate()) & rideable
        # As ``_judge_networks``, by the lines where they are read
        needed -= {area for area in needed & set(now) if not now[area]["LIFTS"][1]}
        if len(needed) < NETWORK_MINIMUM:
            continue
        for kind in ("VISITED", "HALF"):
            reached = (_network_day(kind, {area: now[area]}, visits) for area in needed & set(visits) & set(now))
            done = sum(day is not None for day in reached)
            if f"{NETWORK_PREFIX}{network}:{kind}" not in made and done < len(needed):
                config = _network_config(name, kind)
                fields = (f"network_{kind.lower()}", None, None, network, config["name"], config["rarity"])
                open_.append(Open(*fields, done, len(needed)))

    of_osm = {area["osm_id"]: pk for pk, area in found.items()}
    new = {
        key: lines[of_osm[parsed.area]].new_since(parsed.family.upper(), made[key])
        for key, parsed in keys.items()
        if parsed.area in of_osm and (parsed.step or 100) == 100
    }
    more_open, more_new = _place_progress(rides.scope, seen, keys, made)
    return open_ + more_open, {**new, **more_new}


def _place_progress(scope, seen, keys, made):
    """``progress`` of the countries and regions of the areas ``seen`` and of the badges held, ``keys``."""
    held = {}  # code: the highest step held
    for parsed in keys.values():
        if parsed.place:
            held[parsed.place] = max(parsed.step, held.get(parsed.place, 0))
    places = _places(seen, held)
    if not places:
        return [], {}
    visits = _first_visits(scope, {pk for members in places.values() for pk in members})

    open_ = []
    names = None
    for code, members in places.items():
        counted = [pk for pk, counts in members.items() if counts]
        done = sum(pk in visits for pk in counted)
        for step in PLACE_STEPS:
            if (
                done
                and step > held.get(code, 0)
                and _place_exists(len(counted), step)
                and _need(len(counted), step) > done
            ):
                if names is None:
                    names = {key: row["name_en"] for key, row in place_names(places).items()}
                family = "region" if "-" in code else "country"
                name = _place_name(names.get(code, code), step)
                fields = (family, step, None, None, name, PLACE_RARITIES[family][step])
                open_.append(Open(*fields, done, _need(len(counted), step), code))
                break

    new = {}
    for key, parsed in keys.items():
        if parsed.place in places:
            day = made[key].astimezone(datetime_timezone.utc).date()
            members = places[parsed.place].items()
            new[key] = sum(1 for pk, counts in members if counts and counts > day and pk not in visits)
    return open_, new
