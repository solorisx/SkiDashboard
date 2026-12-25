"""Badges for an area's lifts, its pistes and all its pistes of a colour, by the count of the area page.

One row per user, area and step, on the day that reached it: the earliest one. A new map or a new day never takes one
away. Where removing is allowed (a correction, a deletion, a re-read, changed lift types) it stays if the step is
reached on today's map, or without the lines stored after the award.

The lines of an area are read once per map version and kept: finding its lifts reads the nodes of the whole map.

Pass networks have two badges of their own: every area visited, and every area at least half ridden. An area of a
network is one with a period (``SkiAreaNetworkMember``, not one for summer only) that holds the day of judging, that
the app covers and that has a lift for this user; a network needs three of them for an award. So the areas needed are
those of the day the award is made: one that has left isn't needed any more, and one that returned isn't new if it was
ever visited, in the network or before. Visited: a day in the area, or a ride on one of its lifts or pistes. The award
hangs on the day of the last of these areas.

A line that another took the place of after a time was there then, and the other one wasn't: the old one counts, ridden
if it or the one in its place is.

Where removing is allowed it also stays if reached without what came later: by the areas of the day it was made, going by
the periods stored by then, each with its lines as stored then. A replaced outline counts as visited if the one on the
map for the same place is. A line first ridden before then was there, though it may
be stored later: drawn anew or back, with the rides moved to it. A badge is only removed after a day was corrected or
deleted, and one of the areas then unreached is one where removing is allowed: a change of the network or the map alone
takes it away with no correction elsewhere.

The lines of a network's areas are read only once all of them are visited, or a badge of it is held.
"""

from datetime import timedelta

from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

from api.base import Scope
from osm import area_map, history, piste_groups, same_areas, topology
from osm.models import Aerialway, LiftFilterConfig, Piste, SkiAreaNetworkMember, ValidDuring

from . import days
from .activity_parser import REDRAWN_PISTE_METERS, REDRAWN_PISTE_SHARE
from .badges import COMPLETENESS_TIERS, get_or_create_badge_by_natural_key
from .models import Activity, ActivityBadge, Badge, LiftRide, PisteRide

PREFIX = "AREA:"
NETWORK_PREFIX = "NETWORK:"
NETWORK_MINIMUM = 3  # fewer areas than this have no badge of the network
# An old badge is taken over once: that changes its modified_on, which before was set with created_on
UNTOUCHED = timedelta(seconds=1)
FORMAT = 2  # raise when the kept lines of an area change their shape
LOCK_NAMESPACE = 0x534C4244  # "SLBD": with the user's id, the advisory lock of the user's awards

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
        SELECT point.old, point.path, new.id AS new, new.created_on
        FROM point
        JOIN osm_piste new ON new.piste_type = point.piste_type AND new.created_on > point.verified_on + %(spread)s
            AND ST_DWithin(point.line, new.geom, 0.002)
            AND ST_DWithin(
                point.geom, ST_Scale(new.geom, cos(radians(ST_Y(ST_StartPoint(point.line)))), 1), %(degrees)s
            )
    ), took AS (
        SELECT old, new, created_on FROM near GROUP BY old, new, created_on HAVING COUNT(*) >= 5
    )
    SELECT old, array_agg(new), min(created_on)
    FROM took
    WHERE old IN (SELECT old FROM near GROUP BY old HAVING COUNT(DISTINCT path) >= %(share)s * 20)
    GROUP BY old
"""


def _replaced_lifts(area, lifts):
    """{gone lift of ``lifts``: (when another took its place, [the lift on the map there now])}."""
    gone = [pk for pk, (_, is_gone) in lifts.items() if is_gone]
    found = history.replacements(gone, area.geom.extent) if gone else {}
    if not found:
        return {}
    ids = {*found, *found.values()}
    created = dict(Aerialway.objects.filter(pk__in=list(ids)).values_list("pk", "created_on"))
    replaced = {}
    for old, new in found.items():
        # Redrawn more than once: each was there until the next one
        later = [created[pk] for pk, other in found.items() if other == new and created[pk] > created[old]]
        replaced[old] = (min(later, default=created[new]), [new])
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
        return {old: (created, new) for old, new, created in cursor.fetchall()}


def _still_there(replaced, lines, time):
    """{gone line: [those in its place]} of ``replaced`` that were on the map at ``time``."""
    return {old: found[1] for old, found in replaced.items() if lines[old][1] <= time < found[0]}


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
    version = topology.map_version()
    keys = {f"area-badges:{FORMAT}:{version}:{pk}": pk for pk in area_ids}
    kept = cache.get_many(keys)
    found = {keys[key]: value for key, value in kept.items()}
    missing = [pk for pk in area_ids if pk not in found]
    if missing:
        built = _build(missing)
        cache.set_many({key: built[pk] for key, pk in keys.items() if pk in built}, area_map.CACHE_SECONDS)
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
    """The user's first rides on the lines of some areas."""

    def __init__(self, user, areas):
        self.scope = Scope(user)
        self.excluded = LiftFilterConfig.get_excluded_lift_types(user)
        # The same for all areas of one map version
        self.cutoff = next((area["cutoff"] for area in areas.values()), None)
        self.starts = {}  # activity id: start time
        self.found = {}  # the ways asked about: ``pistes`` of them
        rows = (
            self.scope.mine(LiftRide)
            .filter(aerialway_id__in=list({pk for area in areas.values() for pk in area["lifts"]}))
            .order_by("aerialway_id", "lap__activity__start_time", "lap__activity_id")
            .distinct("aerialway_id")
            .values_list("aerialway_id", "lap__activity__start_time", "lap__activity_id")
        )
        self.lifts = {}
        for lift, start, activity in rows:
            self.lifts[lift] = (start, activity)
            self.starts[activity] = start
        # Gone ways join the pistes the user rode them on, as on the area page
        self.gone = []
        if self.cutoff and any(area["own"] for area in areas.values()):
            gone = self.scope.mine(PisteRide).filter(piste__verified_on__lt=self.cutoff)
            self.gone = list(gone.values_list("piste_id", flat=True).distinct())
        # All areas at once, so that a day in several costs no more
        every = {way: key for area in areas.values() for way, (key, *_) in area["ways"].items()}
        self.joined = piste_groups.lookup({*every, *self.gone}, self.cutoff)[1] if self.gone else {}
        self.ways = {pk: self._ways(area) for pk, area in areas.items()}
        self.ridden_pistes = self.pistes({way: key for ways in self.ways.values() for way, key in ways.items()})

    def _ways(self, area):
        """{way: piste} with all parts of the area's pistes, as the user's rides join them."""
        if not self.gone:
            return {way: key for way, (key, *_) in area["ways"].items()}
        keys = {self.joined.get(way, way) for way in area["own"]}
        found = {way: self.joined.get(way, way) for way in {*area["ways"], *self.joined}}
        return {way: key for way, key in found.items() if key in keys}

    def pistes(self, ways):
        """{piste: (start, activity id)} of the ridden ones; ``ways`` is {way: piste} with all their counted ways."""
        if not ways:
            return {}
        asked = frozenset(ways.items())
        if asked in self.found:
            return self.found[asked]
        progress = days.piste_lengths(self.scope.mine(PisteRide), ways, self.cutoff)[0]
        ridden = {key: piste.ridden for key, piste in progress.items() if piste.ridden}
        missing = set(ridden.values()) - set(self.starts)
        if missing:
            self.starts.update(self.scope.mine(Activity).filter(pk__in=missing).values_list("pk", "start_time"))
        self.found[asked] = {key: (self.starts[activity], activity) for key, activity in ridden.items()}
        return self.found[asked]


class _Area:
    """The ridden and all lines of one area by family, today and as they were stored at a time."""

    def __init__(self, pk, area, rides):
        self.area, self.rides = area, rides
        self.ways, self.ridden_pistes = rides.ways[pk], rides.ridden_pistes

    def rode(self, activity_id, family):
        """Whether the day has a ride on a lift of the area or, for the other families, on one of its pistes."""
        if family == "LIFTS":
            rides = self.rides.scope.mine(LiftRide).filter(aerialway_id__in=list(self.area["lifts"]))
        else:
            rides = self.rides.scope.mine(PisteRide).filter(piste_id__in=list(self.ways))
        return rides.filter(lap__activity_id=activity_id).exists()

    def today(self):
        """{family: (ridden {line: (start, activity id)}, total)}."""
        area = self.area
        lifts = {pk for pk, (kind, _, gone) in area["lifts"].items() if not gone and kind not in self.rides.excluded}
        pistes = {self.ways.get(way, way) for way in area["own"] if not area["ways"][way][2]}
        return self._families(lifts, self.rides.lifts, pistes, self.ways, self.ridden_pistes)

    def as_stored(self, time, ridden_by_then=True):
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
        old_lifts = _still_there(area["old_lifts"], area["lifts"], time)
        old_lifts = {pk: new for pk, new in old_lifts.items() if area["lifts"][pk][0] not in rides.excluded}
        lifts = lifts.difference(*old_lifts.values()) | set(old_lifts)
        ridden_lifts = rides.lifts
        if old_lifts:
            ridden_lifts = self._ridden_in_place(old_lifts, {pk: pk for pk in old_lifts}, rides.lifts, rides.lifts)
        old_ways = _still_there(area["old_ways"], area["ways"], time)
        in_place = {way for new in old_ways.values() for way in new}
        created = {way: found[1] for way, found in area["ways"].items()}
        unknown = set(self.ways) - set(created)
        if unknown:  # parts that only gone ways join
            created.update(Piste.objects.filter(pk__in=unknown).values_list("pk", "created_on"))
        later = [way for way in self.ways if created[way] > time]
        if later and ridden_by_then:
            before = rides.scope.mine(PisteRide).filter(piste_id__in=later, lap__activity__start_time__lte=time)
            later = set(later) - set(before.values_list("piste_id", flat=True))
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
            found = rides.scope.mine(PisteRide).filter(piste_id__in=list(in_place))
            found = found.order_by("-lap__activity__start_time", "-lap__activity_id")
            rows = found.values_list("piste_id", "lap__activity__start_time", "lap__activity_id")
            first = {way: (start, activity) for way, start, activity in rows}  # the earliest one is kept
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

    def _families(self, lifts, ridden_lifts, pistes, ways, ridden_pistes, colours=None):
        colours = dict(self.area["colours"] if colours is None else colours)
        # A piste that gone ways joined has the colour of any of its living ways
        for way, key in ways.items():
            living = self.area["ways"].get(way)
            if living and living[0] in self.area["colours"]:
                colours.setdefault(key, self.area["colours"][living[0]])
        lines = {"LIFTS": (lifts, ridden_lifts), "PISTES": (pistes, ridden_pistes)}
        for colour in COLOURS:
            lines[colour.upper()] = ({key for key in pistes if colours.get(key) == colour}, ridden_pistes)
        return {
            family: ({line: ridden[line] for line in all_lines if line in ridden}, len(all_lines))
            for family, (all_lines, ridden) in lines.items()
        }


def _steps(family):
    return STEPS if family in ("LIFTS", "PISTES") else (None,)


def _networks(area_ids):
    """{network id: (name, {area id: [its periods]})} of the networks with one of the areas, in one query.

    A period is (first day, last day, season, stored on).
    """
    touched = SkiAreaNetworkMember.objects.filter(member_id__in=list(area_ids)).values("ski_area_network_id")
    rows = SkiAreaNetworkMember.objects.filter(ski_area_network_id__in=touched).values_list(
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


def _to_judge(user, networks, found):
    """Of ``networks`` those whose lines are needed, in one query: a badge of it is held, or every area that it needs
    today is visited. ``found`` is ``_areas`` of the touched areas.
    """
    scope = Scope(user)
    # The one of the lines, if any were read: asking takes two queries
    cutoff = next((area["cutoff"] for area in found.values()), None) if found else history.cutoff()
    held = scope.mine(ActivityBadge).filter(badge__natural_key__startswith=NETWORK_PREFIX)
    held_sql, held_params = held.values("badge__natural_key").query.sql_with_params()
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
        ARRAY({held_sql})
    """
    excluded = list(LiftFilterConfig.get_excluded_lift_types(user))
    ids = {area for _, periods in networks.values() for area in periods}
    rideable, unvisited, keys = set(), set(), []
    for area, _, activity, has_lift, keys in _visit_rows(scope, ids, columns, [excluded, cutoff, *held_params]):
        if has_lift:
            rideable.add(area)
            if not activity:
                unvisited.add(area)
    today = timezone.localdate()

    def needed(network, periods):
        if any(key.startswith(f"{NETWORK_PREFIX}{network}:") for key in keys):
            return True
        members = _members(periods, today) & rideable
        return len(members) >= NETWORK_MINIMUM and not members & unvisited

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


def _settle(held, key, day, config, *, removing, since, then, rode):
    """Award, move or remove one badge. ``held`` is {key: (row id, (start, activity id), made on)}.

    ``day`` is the day that reaches it today, or None, and ``config`` the badge's fields if it is to be awarded.
    ``then`` gives the day without what came after a time, ``rode`` whether a day still counts.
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
        if removing:
            ActivityBadge.objects.filter(pk=pk).delete()
    # A later day takes it over only from a holder that has lost its rides
    elif day < holder or (day > holder and removing and not rode(holder[1])):
        ActivityBadge.objects.filter(pk=pk).update(activity_id=day[1], achieved_on=day[0], modified_on=timezone.now())


def _judge_networks(rides, areas, lines, held, networks, since, corrected):
    """The badges of the networks. ``lines`` is {area id: ``_Area``} of all their areas that the app covers."""
    today = timezone.localdate()
    ids = {area for _, periods in networks.values() for area in periods} & set(lines)
    if not ids:
        return
    visits = _first_visits(rides.scope, ids)
    now = {area: lines[area].today() for area in ids}
    stored = {}  # (area, award time, ridden by then): its families as stored then

    def as_stored(area, made, ridden_by_then):
        if (area, made, ridden_by_then) not in stored:
            stored[area, made, ridden_by_then] = lines[area].as_stored(made, ridden_by_then)
        return stored[area, made, ridden_by_then]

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
                was = {area: as_stored(area, created, ridden_by_then) for area in was}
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


def _judge(user, areas, found, networks, since=None, corrected=True):
    """Award, move and remove the badges of the areas, {area id: whether removing is allowed}, and of their networks.
    Holds the user's lock.

    ``found`` is ``_areas`` of the areas and of those of ``networks``, which is ``_networks`` of the areas.

    ``since``: no day that started before this time has changed; None if any may have.
    """
    if not found:
        return
    rides = _Rides(user, found)
    held = {}
    rows = (
        rides.scope.mine(ActivityBadge)
        .filter(Q(badge__natural_key__startswith=PREFIX) | Q(badge__natural_key__startswith=NETWORK_PREFIX))
        .order_by("activity__start_time", "activity_id")
        .values_list("badge__natural_key", "pk", "activity__start_time", "activity_id", "created_on")
    )
    for key, pk, start, activity, created in rows:
        held.setdefault(key, (pk, (start, activity), created))

    lines = {area_id: _Area(area_id, area, rides) for area_id, area in found.items()}
    for area_id in found:
        if area_id in areas:
            _judge_area(held, lines[area_id], areas[area_id], since)
    _judge_networks(rides, areas, lines, held, networks, since, corrected)


def _judge_area(held, lines, removing, since):
    stored = {}  # (award time, ridden by then): the families as stored then
    for family, (ridden, total) in lines.today().items():
        for step in _steps(family):

            def reached(created, ridden_by_then):
                if (created, ridden_by_then) not in stored:
                    stored[created, ridden_by_then] = lines.as_stored(created, ridden_by_then)
                return _crossing(*stored[created, ridden_by_then][family], step)

            def then(created, holder):
                return reached(created, True) or reached(created, False)

            _settle(
                held,
                _key(lines.area, family, step),
                _crossing(ridden, total, step),
                _config(lines.area, family, step, total) if _exists(total, step) else None,
                removing=removing,
                since=since,
                then=then,
                rode=lambda activity_id: lines.rode(activity_id, family),
            )


def _lock(user):
    """Until the commit, so that two tasks of one user can't both make an award."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [LOCK_NAMESPACE, user.pk])


def _read(user, areas):
    """(``_areas``, ``_networks``) to judge ``areas``. Outside a transaction: it would hold the written cache rows."""
    found = _areas(list(areas))
    networks = _networks(areas)
    if networks:
        networks = _to_judge(user, networks, found)
        members = {area for _, periods in networks.values() for area in periods} - set(areas)
        if members:
            found.update(_areas(list(members)))
    return found, networks


def refresh(user, areas, since=None, corrected=True):
    """Bring the badges of ``areas``, {area id: whether removing is allowed}, and of their networks up to date.
    Rerunnable.

    ``since`` as in ``_judge``. Without ``corrected``, no day was corrected or deleted: no network badge is removed.
    """
    if not areas:
        return
    found, networks = _read(user, areas)
    with transaction.atomic():
        _lock(user)
        _judge(user, areas, found, networks, since, corrected)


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
