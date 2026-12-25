"""Badges for an area's lifts, its pistes and all its pistes of a colour, by the count of the area page.

One row per user, area and step, on the day that reached it: the earliest one. A new map or a new day never takes one
away. Where removing is allowed (a correction, a deletion, a re-read, changed lift types) it stays if the step is
reached on today's map, or without the lines stored after the award.

The lines of an area are read once per map version and kept: finding its lifts reads the nodes of the whole map.
"""

from datetime import timedelta

from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Exists, F, OuterRef
from django.utils import timezone

from api.base import Scope
from osm import area_map, history, piste_groups, topology
from osm.models import Aerialway, LiftFilterConfig, Piste

from . import days
from .badges import COMPLETENESS_TIERS, get_or_create_badge_by_natural_key
from .models import Activity, ActivityBadge, Badge, LiftRide, PisteRide

PREFIX = "AREA:"
# An old badge is taken over once: that changes its modified_on, which before was set with created_on
UNTOUCHED = timedelta(seconds=1)
FORMAT = 1  # raise when the kept lines of an area change their shape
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
        found[pk] = {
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

    def as_stored(self, time):
        """``today`` without what was stored after ``time``. Gone lines count if ridden."""
        area, rides = self.area, self.rides
        lifts = {
            pk
            for pk, (kind, created, gone) in area["lifts"].items()
            if created <= time and kind not in rides.excluded and (not gone or pk in rides.lifts)
        }
        created = {way: found[1] for way, found in area["ways"].items()}
        unknown = set(self.ways) - set(created)
        if unknown:  # parts that only gone ways join
            created.update(Piste.objects.filter(pk__in=unknown).values_list("pk", "created_on"))
        ways = {way: key for way, key in self.ways.items() if created[way] <= time}
        gone = set(rides.gone)
        own = [way for way in area["own"] if way in ways and (not area["ways"][way][2] or way in gone)]
        colours = dict(self.area["colours"])
        # Nothing of the pistes came later: they are ridden as today
        ridden = self.ridden_pistes
        if len(ways) != len(self.ways):
            ways, colours = self._grouped_then(ways, colours)
            ridden = rides.pistes(ways)
        pistes = {ways[way] for way in own}
        return self._families(lifts, rides.lifts, pistes, ways, ridden, colours)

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


def _judge(user, areas, found, since=None):
    """Award, move and remove the badges of the areas, {area id: whether removing is allowed}. Holds the user's lock.

    ``found`` is ``_areas`` of them.

    ``since``: no day that started before this time has changed; None if any may have.
    """
    if not found:
        return
    rides = _Rides(user, found)
    held = {}
    rows = (
        rides.scope.mine(ActivityBadge)
        .filter(badge__natural_key__startswith=PREFIX)
        .order_by("activity__start_time", "activity_id")
        .values_list("badge__natural_key", "pk", "activity__start_time", "activity_id", "created_on")
    )
    for key, pk, start, activity, created in rows:
        held.setdefault(key, (pk, (start, activity), created))

    for area_id, area in found.items():
        lines = _Area(area_id, area, rides)
        stored = {}  # award time: the families as stored then
        for family, (ridden, total) in lines.today().items():
            for step in _steps(family):
                key = _key(area, family, step)
                day = _crossing(ridden, total, step)
                if key not in held:
                    if day and _exists(total, step):
                        badge = _badge(key, _config(area, family, step, total))
                        ActivityBadge.objects.create(activity_id=day[1], badge=badge, achieved_on=day[0])
                    continue
                pk, holder, created = held[key]
                if day is None or day > holder:
                    # Without the later lines it can only be earlier than the holder if an older day changed
                    if not areas[area_id] and since is not None and since >= holder[0]:
                        continue
                    if created not in stored:
                        stored[created] = lines.as_stored(created)
                    day = min(filter(None, (day, _crossing(*stored[created][family], step))), default=None)
                if day is None:
                    if areas[area_id]:
                        ActivityBadge.objects.filter(pk=pk).delete()
                # A later day takes it over only from a holder that has lost its rides
                elif day < holder or (day > holder and areas[area_id] and not lines.rode(holder[1], family)):
                    ActivityBadge.objects.filter(pk=pk).update(
                        activity_id=day[1], achieved_on=day[0], modified_on=timezone.now()
                    )


def _lock(user):
    """Until the commit, so that two tasks of one user can't both make an award."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [LOCK_NAMESPACE, user.pk])


def refresh(user, areas, since=None):
    """Bring the badges of ``areas``, {area id: whether removing is allowed}, up to date. Rerunnable.

    ``since`` as in ``_judge``.
    """
    if not areas:
        return
    # Outside the transaction, which would hold the written cache rows until its end
    found = _areas(list(areas))
    with transaction.atomic():
        _lock(user)
        _judge(user, areas, found, since)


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
    found = _areas(list(areas))
    with transaction.atomic():
        _lock(user)
        _take_over(user)
        _judge(user, areas, found)
    # The first visit is bronze now; an award would bring the shared row up to date only with the next one
    if Scope(user).mine(ActivityBadge).filter(badge__natural_key="FIRST_SKI_AREA").exists():
        get_or_create_badge_by_natural_key("FIRST_SKI_AREA")
