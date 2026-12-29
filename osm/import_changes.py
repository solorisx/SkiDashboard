"""What the last import changed, for the OSM admin page: worked out from the dates of the lifts and pistes.

``confirm_lifts_and_pistes`` gives all of them in a file one date, so those with the newest date are in the last
file, and those with the date before it were not in it. The former import dated rows batch by batch (``history``).
"""

from django.db import connection
from django.db.models import Count, F, Max, Q

from . import area_map, history
from .models import Aerialway, LiftFilterConfig, Piste

LISTED = 50
AREAS = 10
PISTE_TYPES = ("downhill", "connection")

_JIT_OFF = "SET LOCAL jit = off;"  # as in ``history``
_LIFT_AREAS_SQL = """
SELECT DISTINCT ON (link.aerialway_id) link.aerialway_id, area.name
FROM osm_aerialway_station_nodes AS link
JOIN osm_station AS station ON station.id = link.station_id
JOIN osm_node AS node ON node.id = station.node_id
JOIN osm_skiarea AS area ON ST_Covers(area.geom, node.geom)
WHERE link.aerialway_id = ANY(%s) AND area.id IN ({covered})
ORDER BY link.aerialway_id, area.id
"""
_PISTE_AREAS_SQL = """
SELECT area.name, COUNT(*) FILTER (WHERE piste.id = ANY(%s)), COUNT(*) FILTER (WHERE piste.id = ANY(%s))
FROM osm_piste AS piste
JOIN osm_skiarea AS area ON ST_Intersects(area.geom, piste.geom)
WHERE piste.id = ANY(%s) AND area.id IN ({covered})
GROUP BY area.id
ORDER BY COUNT(*) DESC, area.name, area.id
LIMIT %s
"""


def changes():
    """The changes of the last import, or None if nothing can be said. "before" is None without removals to show."""
    lifts = Aerialway.objects.exclude(aerialway__in=LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES)
    pistes = Piste.objects.all()
    last = _newest(lifts, pistes)
    if last is None or _dated_in_batches(last, lifts, pistes):
        return None
    # A row no import dated has the time it was stored as its date
    dated = ~Q(verified_on=F("created_on"))
    before = _newest(*(rows.filter(dated, verified_on__lt=last) for rows in (lifts, pistes)))
    since = last - history.SPREAD
    if before is None:
        # Without rows older than that, this was the first import
        if not any(rows.filter(verified_on=last, created_on__lte=since).exists() for rows in (lifts, pistes)):
            return None
        removed = Q(pk__in=[])
    else:
        since = max(since, before)
        # ``before`` may be one batch of many. A lift that came back has its own date twice, so those at it all count
        removed = Q(verified_on__gt=before - history.SPREAD, verified_on__lte=before) & (Q(verified_on=before) | dated)
    new = Q(verified_on=last, created_on__gt=since)
    pistes = pistes.filter(piste_type__in=PISTE_TYPES)
    return {
        "before": before,
        "last": last,
        "lifts": _lift_changes(lifts.filter(new), lifts.filter(removed)),
        "pistes": _piste_changes(pistes.filter(new), pistes.filter(removed)),
    }


def _dated_in_batches(last, *querysets):
    """Whether fewer than half of the rows dated within SPREAD up to ``last`` hold exactly it."""
    counts = [
        rows.filter(verified_on__gt=last - history.SPREAD).aggregate(
            all=Count("pk"), at_last=Count("pk", filter=Q(verified_on=last))
        )
        for rows in querysets
    ]
    return sum(count["at_last"] for count in counts) * 2 < sum(count["all"] for count in counts)


def _newest(*querysets):
    dates = (rows.aggregate(newest=Max("verified_on"))["newest"] for rows in querysets)
    return max((date for date in dates if date), default=None)


def _lift_changes(new, removed):
    fields = ("pk", "aerialway", "name", "way__osm_id")
    new, removed = ({row["pk"]: row for row in rows.values(*fields)} for rows in (new, removed))
    again = history.drawn_again(removed, new)
    lists = []
    for label, rows, drawn_again in (("New", new, again.values()), ("Removed", removed, again.keys())):
        rows = [row for pk, row in rows.items() if pk not in set(drawn_again)]
        rows.sort(key=lambda row: (not row["name"], (row["name"] or "").casefold(), row["pk"]))
        lists.append({"label": label, "count": len(rows), "rows": rows[:LISTED], "more": max(len(rows) - LISTED, 0)})
    areas = _lift_areas([row["pk"] for part in lists for row in part["rows"]])
    for part in lists:
        for row in part["rows"]:
            row["area"] = areas.get(row["pk"])
            row["url"] = row["way__osm_id"] and f"https://www.openstreetmap.org/way/{row['way__osm_id']}"
    return {"lists": lists, "drawn_again": len(again)}


def _lift_areas(ids):
    """{lift id: name of the covered area with the lowest id that has one of its stations}."""
    covered, params = _covered()
    return dict(_rows(_LIFT_AREAS_SQL.format(covered=covered), [ids, *params]))


def _piste_changes(new, removed):
    new, removed = (list(rows.values_list("pk", flat=True)) for rows in (new, removed))
    covered, params = _covered()
    areas = _rows(_PISTE_AREAS_SQL.format(covered=covered), [new, removed, new + removed, *params, AREAS])
    return {"new": len(new), "removed": len(removed), "areas": areas}


def _covered():
    return area_map.covered().values("pk").query.sql_with_params()


def _rows(sql, params):
    with connection.cursor() as cursor:
        cursor.execute(_JIT_OFF + sql, params)
        cursor.nextset()  # past the result of SET
        return cursor.fetchall()
