import osmium
import osmium.geom
import json
import logging
import math
import os
import re
import resource
import tempfile
import time
from array import array
from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.gis.geos import LineString
from django.utils import timezone
from .geodesy import line_length_m
from .models import Way, WayNode, Node, Aerialway, Piste, SkiArea, Station, SkiAreaBoundary, LiftFilterConfig
from .osm_segments import mark_outdated_pistes
from . import history, topology
from django.db import connection, transaction
from django.db.models import F

# Get an instance of a logger
logger = logging.getLogger(__name__)
wkbfab = osmium.geom.WKBFactory()


# Items a handler holds before it writes them, so memory does not grow with the file
OSM_IMPORT_BATCH = 1000

# A piste drawn on one of these shares its line with the road, whose name is not the piste's. Tracks and paths are
# left out, and so are service roads: their name is mostly the piste's own
STREET_HIGHWAYS = {
    f"{kind}{suffix}" for kind in ("motorway", "trunk", "primary", "secondary", "tertiary") for suffix in ("", "_link")
} | {"unclassified", "residential", "living_street", "pedestrian", "road"}

# Tags that mark a lift or piste as out of use if they are "yes". On a road only the piste: ones count for a piste:
# the others can mean the road
OUT_OF_USE_KEYS = ("abandoned", "disused", "proposed", "construction", "removed")
PISTE_OUT_OF_USE_KEYS = ("piste:abandoned", "piste:disused", "piste:proposed")
# "closed" is left out: it may be for a day only
PISTE_OUT_OF_USE_STATUS = {"abandoned", "disused", "proposed", "planned"}

# Lifts and pistes are confirmed only if the file holds at least this share of each that is not gone
MIN_SHARE = 0.8


class RelationLabels:
    """The names and numbers that piste relations give their ways, for those that have neither."""

    def __init__(self):
        self.ways = {}  # way OSM id -> (name, ref, grades of its relations); None if their labels differ
        self.relations = 0
        self.labelled = set()

    def add(self, way_ids, name, ref, grade):
        self.relations += 1
        new = (name, ref, (grade,))
        for way_id in way_ids:
            stored = self.ways.setdefault(way_id, new)
            if stored is None or stored is new:
                continue
            if _plain_label(*stored[:2]) != _plain_label(name, ref):
                self.ways[way_id] = None
            elif grade not in stored[2]:
                self.ways[way_id] = (*stored[:2], stored[2] + (grade,))

    def apply(self, way_id, defaults):
        """Put the relation's name and number into ``defaults`` of a downhill piste that has neither."""
        label = self.ways.get(way_id)
        if label is None or defaults["piste_type"] != "downhill" or defaults["name"] or defaults["ref"]:
            return
        name, ref, grades = label
        if defaults["piste_difficulty"] and defaults["piste_difficulty"] not in grades:
            return
        defaults.update(name=name, ref=ref)
        self.labelled.add(way_id)


class OSMHandler(osmium.SimpleHandler):
    """Collects the items of one pass over the file and writes them in batches.

    The subclasses below define one osmium callback each. osmium reads only the kinds it has a callback for, and
    assembles areas (which needs node locations) as soon as an area callback exists.
    """

    def __init__(self, scope):
        osmium.SimpleHandler.__init__(self)
        self.scope = scope
        self.nodes = [] if scope[0] else None
        self.ways = [] if scope[1] else None
        self.relations = [] if scope[2] else None
        self.areas = [] if scope[3] else None
        self.batch_size = OSM_IMPORT_BATCH
        self.processed_count = 0
        self.progress = None
        # OSM ids of the lifts and pistes in the file, confirmed when all ways are written
        self.lift_ids = array("q")
        self.piste_ids = array("q")
        self.relation_labels = RelationLabels()

    def add(self, item):
        batch = getattr(self, self.kind)
        batch.append(item)
        if len(batch) >= self.batch_size:
            self.flush()

    def flush(self):
        """Write the collected items, even if there are none, and start a new batch."""
        self.process()
        self.processed_count += len(getattr(self, self.kind))
        setattr(self, self.kind, [])
        if self.progress:
            self.progress(self.kind, self.processed_count)


class NodeHandler(OSMHandler):
    kind = "nodes"

    def node(self, n):
        self.add({"osm_id": n.id, "geom": f"POINT({n.location.lon} {n.location.lat})", "tags": dict(n.tags)})

    def process(self):
        process_nodes(self)


class RelationLabelHandler(OSMHandler):
    """Reads the labels of piste relations ahead of the ways; writes nothing."""

    def __init__(self):
        super().__init__((False, False, False, False))

    def relation(self, r):
        if not _labels_its_ways(r.tags):
            return
        label = _piste_defaults(dict(r.tags))
        if label["name"] or label["ref"]:
            way_ids = [member.ref for member in r.members if member.type == "w"]
            self.relation_labels.add(way_ids, label["name"], label["ref"], label["piste_difficulty"])


class WayHandler(OSMHandler):
    kind = "ways"

    def way(self, w):
        self.add({"osm_id": w.id, "nodes": [n.ref for n in w.nodes], "tags": dict(w.tags)})

    def process(self):
        process_ways(self)


class RelationHandler(OSMHandler):
    kind = "relations"

    def relation(self, r):
        if "site" in r.tags and r.tags["site"] == "piste":
            self.add(
                {
                    "osm_id": r.id,
                    "name": r.tags.get("name"),
                    "url": r.tags.get("url"),
                    "wikipedia": r.tags.get("wikipedia"),
                    "member_ids": [member.ref for member in r.members if member.type == "w"],
                }
            )

    def process(self):
        process_relations(self)


class AreaHandler(OSMHandler):
    kind = "areas"

    def area(self, a):
        if "landuse" in a.tags and a.tags["landuse"] == "winter_sports":
            self.add(
                {
                    "osm_id": a.orig_id(),
                    "from_way": a.from_way(),
                    "geom": wkbfab.create_multipolygon(a),
                    "name": a.tags.get("name"),
                    "tags": dict(a.tags),
                }
            )

    def process(self):
        process_areas(self)


def duration_to_minutes(value):
    """Parse an OSM duration (minutes, mm:ss or hh:mm:ss) into whole minutes, at least 1; None if it is none of them."""
    try:
        value = value.strip()
        if re.fullmatch(r"\d+(\.\d+)?", value):
            minutes = float(value)
        elif re.fullmatch(r"\d+(:\d+){1,2}", value):
            parts = [int(part) for part in value.split(":")]
            hours, mins, seconds = parts if len(parts) == 3 else [0, *parts]
            minutes = hours * 60 + mins + seconds / 60
        else:
            return None
        return max(1, math.floor(minutes + 0.5))  # round half up
    except SoftTimeLimitExceeded:
        raise
    except Exception:
        return None


def ele_to_float(ele):
    """Parse an OSM elevation such as "1234.56m" into a float; None if it isn't a number."""
    try:
        # format 1234.56m
        ele = ele.replace("m", "")
        return float(ele)
    except SoftTimeLimitExceeded:
        raise
    except Exception:
        return None


def str_to_int(s):
    """Parse an OSM tag value as an int; None if it isn't one."""
    try:
        return int(s)
    except SoftTimeLimitExceeded:
        raise
    except Exception:
        return None


def process_nodes(handler):
    """Insert new nodes and update those with a changed position or tags, one statement per chunk.

    Unchanged rows are not written, so their modified_on and verified_on keep the time of the last change.
    """
    chunk_size = 1000
    logger.debug(f"Starting to process nodes with chunk size {chunk_size}")
    now = timezone.now()
    table = connection.ops.quote_name(Node._meta.db_table)
    sql = f"""
        INSERT INTO {table} AS stored (osm_id, geom, tags, created_on, modified_on, verified_on)
        SELECT osm_id, ST_GeomFromText(wkt, 4326), tags::jsonb, %s, %s, %s
        FROM unnest(%s::bigint[], %s::text[], %s::text[]) AS new (osm_id, wkt, tags)
        ON CONFLICT (osm_id) DO UPDATE SET
            geom = EXCLUDED.geom,
            tags = EXCLUDED.tags,
            modified_on = EXCLUDED.modified_on,
            verified_on = EXCLUDED.verified_on
        WHERE stored.geom IS DISTINCT FROM EXCLUDED.geom OR stored.tags IS DISTINCT FROM EXCLUDED.tags
    """
    for i, chunk in enumerate(chunks(handler.nodes, chunk_size)):
        try:
            osm_ids = [node["osm_id"] for node in chunk]
            points = [node["geom"] for node in chunk]
            tags = [json.dumps(node.get("tags", {})) for node in chunk]
            # Atomic inside try: a failed chunk leaves the connection usable for the next one
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(sql, [now, now, now, osm_ids, points, tags])
            logger.debug(f"Processed {min((i + 1) * chunk_size, len(handler.nodes))} / {len(handler.nodes)} nodes")
        except SoftTimeLimitExceeded:
            raise
        except Exception as e:
            logger.error(f"Error processing chunk {i} of nodes: {e}")
    logger.debug("Finished processing nodes")


def chunks(lst, n):
    """Yield successive n-sized chunks from lst."""
    for i in range(0, len(lst), n):
        yield lst[i : i + n]


def fetch_nodes_in_batches(node_ids, batch_size=1000):
    nodes_dict = {}
    for chunk in chunks(list(node_ids), batch_size):
        nodes = Node.objects.filter(osm_id__in=chunk)
        nodes_dict.update({node.osm_id: node for node in nodes})
    return nodes_dict


def create_stations_from_way_endpoints(aerialway, way_obj, verification_time=None):
    """
    Create station nodes for an aerialway using its first and last way nodes.

    Used when OSM data does not include explicit station nodes (aerialway=station)
    for an aerial way. The first and last nodes of the way are used as the
    bottom and top station locations. Elevation tags are used to determine which
    end is the bottom (lower) and which is the top (higher); when elevation is
    unavailable the first node in sequence is treated as the bottom station.

    Args:
        aerialway: The Aerialway model instance to associate stations with.
        way_obj: The Way model instance.
        verification_time: Optional datetime for the verified_on field.

    Returns:
        list: The two Station objects [bottom_station, top_station], or an empty
              list when the way has fewer than two nodes.
    """

    if aerialway.aerialway in LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES:
        logger.info(
            f"Aerialway {way_obj.osm_id} has type '{aerialway.aerialway}' which is excluded from station creation"
        )
        return []

    if verification_time is None:
        verification_time = timezone.now()

    ordered_nodes = way_obj.nodes.order_by("waynode__sequence")
    if ordered_nodes.count() < 2:
        logger.warning(f"Way {way_obj.osm_id} has fewer than 2 nodes, cannot create endpoint stations")
        return []

    first_node = ordered_nodes.first()
    last_node = ordered_nodes.last()

    if first_node == last_node:
        logger.warning(
            f"Way {way_obj.osm_id} has the same start and end node, cannot create distinct bottom and top stations"
        )
        return []

    first_ele = ele_to_float(first_node.tags.get("ele"))
    last_ele = ele_to_float(last_node.tags.get("ele"))

    # Determine bottom/top by elevation when available; fall back to way order.
    if first_ele is not None and last_ele is not None:
        if first_ele <= last_ele:
            bottom_node, top_node = first_node, last_node
            bottom_ele, top_ele = first_ele, last_ele
        else:
            bottom_node, top_node = last_node, first_node
            bottom_ele, top_ele = last_ele, first_ele
    else:
        bottom_node, top_node = first_node, last_node
        bottom_ele = first_ele
        top_ele = last_ele

    aerialway_name = aerialway.name or f"Aerialway {way_obj.osm_id}"

    bottom_station, _ = Station.objects.update_or_create(
        node=bottom_node,
        defaults={
            "name": bottom_node.tags.get("name") or f"{aerialway_name} Bottom",
            "altitude": bottom_ele,
            "station": "bottom",
            "verified_on": verification_time,
        },
    )

    top_station, _ = Station.objects.update_or_create(
        node=top_node,
        defaults={
            "name": top_node.tags.get("name") or f"{aerialway_name} Top",
            "altitude": top_ele,
            "station": "top",
            "verified_on": verification_time,
        },
    )

    stations = [bottom_station, top_station]
    aerialway.station_nodes.set(stations)
    aerialway.bottom_station = bottom_station
    aerialway.top_station = top_station
    aerialway.save()

    logger.info(
        f"Created endpoint stations for aerialway {way_obj.osm_id}: "
        f"bottom node={bottom_node.osm_id}, top node={top_node.osm_id}"
    )
    return stations


def _upsert(model, objs, key, defaults):
    """Insert the objects, or update the ``defaults`` fields and modified_on of the rows that exist; set their pks."""
    model.objects.bulk_create(
        objs, update_conflicts=True, unique_fields=[key], update_fields=[*defaults, "modified_on"]
    )


def _lift_defaults(osm_id, tags):
    return {
        "aerialway": tags.get("aerialway"),
        "aerialway_bubble": tags.get("bubble") == "yes",
        "aerialway_capacity": str_to_int(tags.get("aerialway:capacity")),
        "aerialway_duration": duration_to_minutes(tags.get("aerialway:duration")),
        "aerialway_heating": "yes" in (tags.get("aerialway:heating"), tags.get("heating")),
        "aerialway_occupancy": str_to_int(tags.get("aerialway:occupancy")),
        "name": tags["name"][0:255] if "name" in tags else f"Unnamed aerialway {osm_id}",
    }


def _first_tag(tags, *keys):
    """The first of these tags that says something, cut to the length of the column; None if none does."""
    return next((tags[key].strip()[0:255] for key in keys if tags.get(key, "").strip()), None)


def _piste_type(value):
    """The type to store for ``piste:type``: of a list such as "downhill;sled", the use that readers look for."""
    if value and ";" in value:
        parts = {part.strip().lower() for part in value.split(";")}
        for use in ("downhill", "connection"):
            if use in parts:
                return use
    return value


def _labels_its_ways(tags):
    """Whether a relation with these tags is one downhill piste, whose label its ways may take.

    Not a tour or a hiking route: those run over many pistes.
    """
    if tags.get("type") == "multipolygon" or tags.get("site") == "piste":
        return False
    route = tags.get("route")
    if route not in ("piste", "ski") and (route is not None or tags.get("type") != "route"):
        return False
    value = tags.get("piste:type")
    if _piste_type(value) != "downhill" or {part.strip().lower() for part in value.split(";")} & {"skitour", "hike"}:
        return False
    return bool(tags.get("piste:difficulty", "").strip())


def _plain_label(name, ref):
    """A label as it is compared: without case and spaces."""
    return tuple("".join((value or "").split()).casefold() for value in (name, ref))


def _piste_defaults(tags):
    # The piste: tags are used exactly where the piste differs from the road or path it is drawn on
    name_keys = ("piste:name",) if tags.get("highway") in STREET_HIGHWAYS else ("piste:name", "name")
    name = _first_tag(tags, *name_keys)
    ref = _first_tag(tags, *(("piste:ref",) if tags.get("highway") in STREET_HIGHWAYS else ("piste:ref", "ref")))
    if ref is None and name and re.fullmatch(r"\s*[0-9]+ ?[a-zA-Z]?\s*", name):
        ref = name  # the name stays too, for pages that show only that
    return {
        "lit": tags.get("lit") == "yes",
        "name": name,
        "oneway": tags.get("oneway") == "yes",
        "piste_difficulty": tags.get("piste:difficulty"),
        "piste_grooming": tags.get("piste:grooming"),
        "piste_type": _piste_type(tags.get("piste:type")),
        "ref": ref,
    }


def _without_kept_lifts(lift_ways):
    """Leave out the ways of an excluded type whose stored lift has another: type, name and stations stay for old days."""
    excluded = {
        way["osm_id"]: way["tags"]["aerialway"]
        for way in lift_ways
        if way["tags"]["aerialway"] in LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES
    }
    if not excluded:
        return lift_ways
    stored = Aerialway.objects.filter(way__osm_id__in=excluded).values_list("way__osm_id", "aerialway")
    kept = {osm_id for osm_id, stored_type in stored if stored_type != excluded[osm_id]}
    return [way for way in lift_ways if way["osm_id"] not in kept]


def _stored_lift_names(lift_ways):
    """{way OSM id: name} of the stored lifts whose way has lost its name but not changed its type."""
    unnamed = {
        way["osm_id"]: way["tags"].get("aerialway") for way in lift_ways if not way["tags"].get("name", "").strip()
    }
    if not unnamed:
        return {}
    stored = Aerialway.objects.filter(way__osm_id__in=unnamed).values_list("way__osm_id", "aerialway", "name")
    return {osm_id: name for osm_id, kind, name in stored if name and kind == unnamed[osm_id]}


def _write_lifts(lift_ways, ways_dict, nodes_dict, verification_time):
    """Write the lifts of a batch with their stations. ``nodes_dict`` maps a node's OSM id to its (pk, tags)."""
    lift_ways = _without_kept_lifts(lift_ways)
    if not lift_ways:
        return

    # A station can belong to several lifts, but an upsert may touch each row only once
    stations = {}  # by node pk
    station_node_ids = {}  # way OSM id -> pks of its station nodes
    for way in lift_ways:
        nodes = sorted(nodes_dict[ref] for ref in set(way["nodes"]) if ref in nodes_dict)
        station_node_ids[way["osm_id"]] = []
        for node_id, tags in nodes:
            if tags.get("aerialway") != "station":
                continue
            station_node_ids[way["osm_id"]].append(node_id)
            stations[node_id] = Station(
                node_id=node_id,
                name=tags.get("name"),
                altitude=ele_to_float(tags.get("ele")),
                station=tags.get("aerialway:station"),
                verified_on=verification_time,
            )
    _upsert(Station, list(stations.values()), "node", ["name", "altitude", "station", "verified_on"])

    kept_names = _stored_lift_names(lift_ways)
    lifts = []
    links = set()  # wanted (way OSM id, station pk)
    for way in lift_ways:
        osm_id = way["osm_id"]
        # By pk, so that the oldest station is taken if several have the same tag
        own = sorted((stations[node_id] for node_id in station_node_ids[osm_id]), key=lambda station: station.pk)
        links.update((osm_id, station.pk) for station in own)
        defaults = {
            **_lift_defaults(osm_id, way.get("tags", {})),
            "bottom_station": next((station for station in own if station.station == "bottom"), None),
            "top_station": next((station for station in own if station.station == "top"), None),
        }
        if osm_id in kept_names:
            defaults["name"] = kept_names[osm_id]
        lifts.append(Aerialway(way=ways_dict[osm_id], **defaults))
    _upsert(Aerialway, lifts, "way", defaults)

    through = Aerialway.station_nodes.through
    lift_ids = {lift.way.osm_id: lift.pk for lift in lifts}
    wanted = {(lift_ids[osm_id], station_id) for osm_id, station_id in links}
    stored = through.objects.filter(aerialway__in=lift_ids.values()).values_list("id", "aerialway_id", "station_id")
    unwanted = [link_id for link_id, *link in stored if tuple(link) not in wanted]
    through.objects.filter(id__in=unwanted).delete()
    through.objects.bulk_create(
        [through(aerialway_id=lift_id, station_id=station_id) for lift_id, station_id in sorted(wanted)],
        ignore_conflicts=True,
    )

    # If no station nodes found in OSM data, create stations from way endpoints
    without_stations = [lift.pk for lift in lifts if not station_node_ids[lift.way.osm_id]]
    if without_stations:
        # Read them back: the objects above lack the stored fields the import does not set, and the helper saves all
        stored_lifts = Aerialway.objects.select_related("way").in_bulk(without_stations)
        for lift_id in without_stations:
            lift = stored_lifts[lift_id]
            create_stations_from_way_endpoints(lift, lift.way, verification_time)
            logger.info(f"Created endpoint stations for aerialway without station nodes: {lift.way.osm_id}")


def _keep_stored_labels(rows):
    """Where a tag is gone, keep the label and grade of a stored piste; ``rows`` holds (way pk, tags, defaults).

    Days show both, and parts of a piste are joined by them. Only for a piste of the same type, never a "freeride"
    grade, which hides a piste from the counts, and no label on a street, where the stored one may be the road's.
    """
    lacking = {
        way_id: (tags, defaults)
        for way_id, tags, defaults in rows
        if not (defaults["name"] or defaults["ref"]) or not defaults["piste_difficulty"]
    }
    if not lacking:
        return
    stored = Piste.objects.filter(way__in=lacking).values_list(
        "way_id", "piste_type", "name", "ref", "piste_difficulty"
    )
    for way_id, piste_type, name, ref, difficulty in stored:
        tags, defaults = lacking[way_id]
        if _piste_type(piste_type) != defaults["piste_type"]:
            continue
        # Name and number go together: if the map gives one of them, both come from the map
        if not (defaults["name"] or defaults["ref"]) and tags.get("highway") not in STREET_HIGHWAYS:
            defaults.update(name=name, ref=ref)
        if not defaults["piste_difficulty"] and difficulty != "freeride":
            defaults["piste_difficulty"] = difficulty


def _write_pistes(piste_ways, ways_dict, nodes_dict, relation_labels):
    """Write the pistes of a batch, with the line of those that have none yet."""
    rows = []
    for way in piste_ways:
        if len({ref for ref in way["nodes"] if ref in nodes_dict}) < 2:
            # TODO: add support for polygons
            logger.warning(f"Piste {way['osm_id']} has the same start and end node, probably a polygon - not supported")
            continue
        tags = way.get("tags", {})
        defaults = _piste_defaults(tags)
        # Before the stored labels: the order is the way's own, the relation's, the stored one
        relation_labels.apply(way["osm_id"], defaults)
        rows.append((way["osm_id"], tags, defaults))
    if not rows:
        return
    _keep_stored_labels([(ways_dict[osm_id].pk, tags, defaults) for osm_id, tags, defaults in rows])
    pistes = [Piste(way=ways_dict[osm_id], **defaults) for osm_id, _, defaults in rows]
    _upsert(Piste, pistes, "way", rows[0][2])

    # The database knows which pistes lack a line: the new ones, and stored ones that never got one
    without_line = list(Piste.objects.filter(id__in=[piste.pk for piste in pistes], geom__isnull=True))
    if not without_line:
        return
    way_nodes = {}
    for way_id, node_id, geom in (
        WayNode.objects.filter(way__in=[piste.way_id for piste in without_line])
        .order_by("sequence")
        .values_list("way_id", "node_id", "node__geom")
    ):
        way_nodes.setdefault(way_id, []).append((node_id, geom.coords))
    for piste in without_line:
        node_ids, points = zip(*way_nodes[piste.way_id])
        # As Piste.update_geometry() and Piste.save() do it: a closed way is an area and has no length
        piste.geom = LineString(points, srid=4326)
        piste.geom_updated_on = timezone.now()
        piste.length = None if len(node_ids) > 2 and node_ids[0] == node_ids[-1] else line_length_m(piste.geom)
    Piste.objects.bulk_update(without_line, ["geom", "geom_updated_on", "length"])


def _piste_out_of_use(tags):
    keys = PISTE_OUT_OF_USE_KEYS if "highway" in tags else PISTE_OUT_OF_USE_KEYS + OUT_OF_USE_KEYS
    return tags.get("piste:status") in PISTE_OUT_OF_USE_STATUS or any(tags.get(key) == "yes" for key in keys)


def _lifts_and_pistes(ways):
    """The ways that are lifts and those that are pistes, without the ones out of use.

    Those are neither written nor confirmed: a stored row keeps what it had and is gone (``osm.history``).
    """
    lift_ways, piste_ways = [], []
    for way in ways:
        tags = way.get("tags", {})
        if "aerialway" in tags:
            if not any(tags.get(key) == "yes" for key in OUT_OF_USE_KEYS):
                lift_ways.append(way)
        elif "piste:type" in tags and not _piste_out_of_use(tags):
            piste_ways.append(way)
    return lift_ways, piste_ways


def _write_lifts_and_pistes(ways, ways_dict, nodes_dict, verification_time, relation_labels):
    lift_ways, piste_ways = _lifts_and_pistes(ways)
    with transaction.atomic():
        _write_lifts(lift_ways, ways_dict, nodes_dict, verification_time)
        _write_pistes(piste_ways, ways_dict, nodes_dict, relation_labels)


def process_ways(handler):
    """Write ways with their node lists, lifts, stations and pistes, using a fixed number of queries per chunk."""
    chunk_size = 1000
    logger.debug(f"Starting to process way with chunk size {chunk_size}")
    verification_time = timezone.now()

    for i, chunk in enumerate(chunks(handler.ways, chunk_size)):
        try:
            # Create Way objects without assigning nodes
            way_objs = [
                Way(osm_id=way["osm_id"], tags=way.get("tags", {}), verified_on=verification_time) for way in chunk
            ]
            Way.objects.bulk_create(
                way_objs,
                batch_size=chunk_size,
                update_conflicts=True,
                update_fields=["tags", "verified_on"],
                unique_fields=["osm_id"],
            )

            logger.debug(f"Created {len(way_objs)} ways")

            # Fetch the created ways to update nodes
            osm_ids = [way["osm_id"] for way in chunk]
            ways = Way.objects.filter(osm_id__in=osm_ids)
            ways_dict = {way.osm_id: way for way in ways}

            # Fetch all nodes required in this chunk, without their geometry
            node_ids = {node_id for way in chunk for node_id in way["nodes"]}
            nodes = Node.objects.filter(osm_id__in=node_ids).values_list("id", "osm_id", "tags")
            nodes_dict = {osm_id: (node_id, tags) for node_id, osm_id, tags in nodes}

            with transaction.atomic():
                # Stored (node OSM id, sequence) list per way; a closed way repeats a node, so a list, not a dict
                stored = {}
                for way_id, node_osm_id, sequence in (
                    WayNode.objects.filter(way__in=ways_dict.values())
                    .order_by("sequence")
                    .values_list("way_id", "node__osm_id", "sequence")
                ):
                    stored.setdefault(way_id, []).append((node_osm_id, sequence))

                changed_way_ids = []
                way_nodes_to_create = []
                for way_data in chunk:
                    way = ways_dict[way_data["osm_id"]]
                    wanted = [
                        (node_id, sequence)
                        for sequence, node_id in enumerate(way_data["nodes"])
                        if node_id in nodes_dict  # Ensure node exists
                    ]
                    if stored.get(way.id, []) == wanted:
                        continue
                    changed_way_ids.append(way.id)
                    way_nodes_to_create.extend(
                        WayNode(way=way, node_id=nodes_dict[node_id][0], sequence=sequence)
                        for node_id, sequence in wanted
                    )

                if changed_way_ids:
                    WayNode.objects.filter(way_id__in=changed_way_ids).delete()
                    WayNode.objects.bulk_create(way_nodes_to_create, batch_size=chunk_size)
                    logger.info(f"Replaced the node list of {len(changed_way_ids)} ways")

            logger.debug(f"Processed {min((i + 1) * chunk_size, len(handler.ways))} / {len(handler.ways)} ways")
        except SoftTimeLimitExceeded:
            raise
        except Exception as e:
            logger.error(f"Error processing chunk {i} of ways: {e}")
            raise e

        try:
            _write_lifts_and_pistes(chunk, ways_dict, nodes_dict, verification_time, handler.relation_labels)
        except SoftTimeLimitExceeded:
            raise
        except Exception as e:
            logger.warning(f"Writing the lifts and pistes of chunk {i} way by way after {type(e).__name__}")
            for way in chunk:
                try:
                    _write_lifts_and_pistes([way], ways_dict, nodes_dict, verification_time, handler.relation_labels)
                except SoftTimeLimitExceeded:
                    raise
                except Exception as e:
                    logger.error(f"Error processing way {way['osm_id']} with tags {way.get('tags', {})}: {e}")

        # Also a way that could not be written is in the file, so its stored row is confirmed with the others
        lift_ways, piste_ways = _lifts_and_pistes(chunk)
        handler.lift_ids.extend(
            way["osm_id"]
            for way in lift_ways
            if way["tags"]["aerialway"] not in LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES
        )
        handler.piste_ids.extend(way["osm_id"] for way in piste_ways)

    # After the loop above, so that pistes it has just retagged as downhill are included
    marked = mark_outdated_pistes(Piste.objects.filter(way__osm_id__in=[way["osm_id"] for way in handler.ways]))
    logger.debug(f"Marked {marked} pistes with changed geometry")

    logger.debug("Finished processing ways")


def confirm_lifts_and_pistes(handler):
    """Date the lifts and pistes of the file, all at once and only after all its ways are written.

    Rows that are not confirmed keep their date and so are gone (``osm.history``). A file that holds much less than
    what is stored, of either kind, confirms nothing. Returns whether it confirmed.
    """
    lift_ids, piste_ids = list(handler.lift_ids), list(handler.piste_ids)
    if not lift_ids and not piste_ids:
        logger.error("No lifts or pistes confirmed: the file holds none")
        return False
    with transaction.atomic():
        # Read here and not from the cache: the decision is about the rows as they are now
        limit = history.compute_cutoff()
        shares = []  # (held, stored) of the lifts and of the pistes that are not gone
        for rows, osm_ids in (
            (Aerialway.objects.exclude(aerialway__in=LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES), lift_ids),
            (Piste.objects.all(), piste_ids),
        ):
            living = rows.filter(verified_on__isnull=False)
            if limit is not None:
                living = living.filter(verified_on__gte=limit)
            shares.append((living.filter(way__osm_id__in=osm_ids).count(), living.count()))
        if any(held < stored * MIN_SHARE for held, stored in shares):
            (lifts_held, lifts), (pistes_held, pistes) = shares
            logger.error(
                f"No lifts or pistes confirmed: the file holds {lifts_held} of the {lifts} lifts "
                f"and {pistes_held} of the {pistes} pistes that are not gone"
            )
            return False

        now = timezone.now()
        with connection.cursor() as cursor:
            for model, osm_ids in ((Aerialway, lift_ids), (Piste, piste_ids)):
                table = connection.ops.quote_name(model._meta.db_table)
                way_table = connection.ops.quote_name(Way._meta.db_table)
                cursor.execute(
                    f"UPDATE {table} AS stored SET verified_on = %s FROM {way_table} AS way "
                    "WHERE way.id = stored.way_id AND way.osm_id IN (SELECT unnest(%s::bigint[]))",
                    [now, osm_ids],
                )
        # What is still undated was not in this file: the first import that saw it is the last we know of
        for model in (Aerialway, Piste):
            model.objects.filter(way__isnull=False, verified_on__isnull=True).update(verified_on=F("created_on"))
    logger.info(f"Confirmed the {len(lift_ids)} lifts and {len(piste_ids)} pistes of the file")
    return True


def process_areas(handler):
    logger.debug("Starting to process areas")
    verification_time = timezone.now()
    for area_data in handler.areas:
        try:
            with transaction.atomic():
                name = area_data["name"] or f"Unnamed area {area_data['osm_id']}"
                # OSM numbers ways and relations separately, and a stored area without a way is from a relation
                if area_data["from_way"] and SkiArea.objects.filter(osm_id=area_data["osm_id"], way=None).exists():
                    logger.warning(f"Way {area_data['osm_id']} has the number of a relation's ski area, not stored")
                    continue
                way = Way.objects.filter(osm_id=area_data["osm_id"]).first()
                if way is None:
                    logger.info(f"Way {area_data['osm_id']} for area {name} does not exist")
                    way = Way.objects.create(
                        osm_id=area_data["osm_id"], tags=area_data.get("tags", {}), verified_on=verification_time
                    )
                    logger.info(
                        f"Created way {area_data['osm_id']} for area {name} with tags {area_data.get('tags', {})}"
                    )

                _, created = SkiAreaBoundary.objects.update_or_create(
                    way=way,
                    defaults={
                        "geom": area_data["geom"],
                        "name": area_data["name"] or f"Unnamed area {area_data['osm_id']}",
                    },
                )
                logger.debug(f"{'Created' if created else 'Updated'} ski area boundary: {area_data['osm_id']}")

                _, created = SkiArea.objects.update_or_create(
                    osm_id=way.osm_id,
                    defaults={
                        "way": way,
                        "geom": area_data["geom"],
                        "name": area_data["name"] or f"Unnamed area {area_data['osm_id']}",
                        "tags": area_data.get("tags", {}),
                        "verified_on": verification_time,
                    },
                )
                logger.debug(f"{'Created' if created else 'Updated'} ski area: {area_data['osm_id']}")

                # Associate aerialway and pistes with this ski area boundary
                # TODO

        except SoftTimeLimitExceeded:
            raise
        except Exception as e:
            logger.error(f"Error processing area {area_data['osm_id']}: {e}")

    logger.debug("Finished processing areas")


def process_relations(handler):
    logger.debug("Starting to process relations")
    verification_time = timezone.now()
    for relation_data in handler.relations:
        try:
            with transaction.atomic():
                ski_area, created = SkiArea.objects.update_or_create(
                    osm_id=relation_data["osm_id"],
                    defaults={
                        "name": relation_data["name"] or f"Unnamed relation {relation_data['osm_id']}",
                        "url": relation_data["url"],
                        "wikipedia": relation_data["wikipedia"],
                        "tags": relation_data.get("tags", {}),
                        "verified_on": verification_time,
                    },
                )
                if relation_data["name"] is None:
                    logger.warning(f"Relation {relation_data['osm_id']} has no name")
                logger.debug(f"{'Created' if created else 'Updated'} ski area: {relation_data['osm_id']}")

                # Associate ways with this ski area
                for way_id in relation_data["member_ids"]:
                    way = Way.objects.filter(osm_id=way_id).first()
                    if way:
                        ski_area.ways.add(way)
                    else:
                        logger.warning(f"Way {way_id} does not exist for ski area {relation_data['osm_id']}")
        except SoftTimeLimitExceeded:
            raise
        except Exception as e:
            logger.error(f"Error processing relation {relation_data['osm_id']}, {relation_data}: {e}")
    logger.debug("Finished processing relations")


def delete_orphan_nodes(dry_run=False):
    """
    Delete nodes that are not referenced by any ways or stations.

    Args:
        dry_run (bool): If True, only count orphan nodes without deleting them.
                       If False, actually delete the orphan nodes.

    Returns:
        int: Number of orphan nodes found (and deleted if not dry_run).
    """

    # Find nodes that have no associated ways and no associated station
    orphan_nodes = Node.objects.filter(
        ways__isnull=True, station__isnull=True  # No ways reference this node  # No station references this node
    )

    orphan_count = orphan_nodes.count()

    if dry_run:
        logger.info(f"Found {orphan_count} orphan nodes (dry run - not deleting)")
        return orphan_count

    if orphan_count == 0:
        logger.info("No orphan nodes found")
        return 0

    # Use transaction to ensure atomicity
    with transaction.atomic():
        deleted_count, _ = orphan_nodes.delete()
        logger.info(f"Deleted {deleted_count} orphan nodes")

    return deleted_count


def delete_orphan_nodes_batch(batch_size=1000, dry_run=False):
    """
    Delete orphan nodes in batches to avoid memory issues with large datasets.

    Args:
        batch_size (int): Number of nodes to process in each batch.
        dry_run (bool): If True, only count orphan nodes without deleting them.

    Returns:
        int: Total number of orphan nodes found (and deleted if not dry_run).
    """

    total_deleted = 0

    while True:
        # Find orphan nodes in batches
        orphan_node_ids = list(
            Node.objects.filter(ways__isnull=True, station__isnull=True).values_list("id", flat=True)[:batch_size]
        )

        if not orphan_node_ids:
            break

        if dry_run:
            total_deleted += len(orphan_node_ids)
            logger.info(f"Found batch of {len(orphan_node_ids)} orphan nodes (dry run)")
            # In dry run, we break after first batch to avoid infinite loop
            break
        else:
            with transaction.atomic():
                deleted_count, _ = Node.objects.filter(id__in=orphan_node_ids).delete()
                total_deleted += deleted_count
                logger.info(f"Deleted batch of {deleted_count} orphan nodes")

    if dry_run:
        # For dry run, count all orphan nodes
        total_orphans = Node.objects.filter(ways__isnull=True, station__isnull=True).count()
        logger.info(f"Total orphan nodes found: {total_orphans} (dry run - not deleting)")
        return total_orphans
    else:
        logger.info(f"Total orphan nodes deleted: {total_deleted}")
        return total_deleted


def _read_relation_labels(file_path):
    """The labels of the file's piste relations, and the seconds that took."""
    started = time.time()
    reader = RelationLabelHandler()
    reader.apply_file(file_path)
    return reader.relation_labels, time.time() - started


def _run_pass(handler_class, file_path, progress, refused=None, **apply_options):
    """Read the file once for one kind of item; return how many were handed on."""
    kind = handler_class.kind
    handler = handler_class(tuple(kind == name for name in ("nodes", "ways", "relations", "areas")))
    handler.progress = progress
    if kind == "ways":
        # Relations come after the ways in the file, so their labels are read ahead in a pass of their own
        handler.relation_labels, label_seconds = _read_relation_labels(file_path)
    started = time.time()
    handler.apply_file(file_path, **apply_options)
    handler.flush()
    if kind == "ways":
        if not confirm_lifts_and_pistes(handler) and refused:
            refused()
        # Only now are all ways written; earlier, nodes of later ways would still look like orphans
        delete_orphan_nodes_batch()
        labels = handler.relation_labels
        logger.info(
            f"Read {labels.relations} piste relations with a label in {label_seconds:.1f} seconds, "
            f"{len(labels.labelled)} ways labelled by them"
        )
    peak_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024  # KiB on Linux
    logger.info(
        f"Processed {handler.processed_count} {kind} in {time.time() - started:.1f} seconds, peak RSS {peak_mib:.0f} MiB"
    )
    return handler.processed_count


def parse_osm_file(file_path, scope, progress=None, refused=None):
    """Import the enabled scopes (nodes, ways, relations, areas), one pass each; return the number of items per kind.

    ``progress(kind, count)``, if given, is called after each batch with the items of that pass done so far.
    ``refused()``, if given, is called if the lifts and pistes of the file were not confirmed.
    """
    logger.info(f"Starting to parse OSM file: {file_path}")
    logger.info(
        f"{'parsing' if scope[0] else 'skipping'} nodes, {'parsing' if scope[1] else 'skipping'} ways, {'parsing' if scope[2] else 'skipping'} relations"
    )
    start_time = time.time()
    counts = {"nodes": 0, "ways": 0, "relations": 0, "areas": 0}

    try:
        # The order matters: ways need their nodes in the database, relations and areas need their ways
        if scope[0]:
            counts["nodes"] = _run_pass(NodeHandler, file_path, progress)

        if scope[1]:
            counts["ways"] = _run_pass(WayHandler, file_path, progress, refused=refused)
            if progress:
                # The last batch reported before the orphan nodes were deleted, which can take long as well
                progress("ways", counts["ways"])

        if scope[2]:
            counts["relations"] = _run_pass(RelationHandler, file_path, progress)

        if scope[3]:
            # Only area geometries need node locations. The index is on disk so it does not count against memory.
            with tempfile.TemporaryDirectory() as directory:
                index = f"sparse_file_array,{os.path.join(directory, 'locations')}"
                counts["areas"] = _run_pass(AreaHandler, file_path, progress, locations=True, idx=index)
    finally:
        # Node and way changes can move stations or lifts, so cached lift graphs are stale. Bump once here so a
        # failure after earlier steps have committed still invalidates them.
        # Relations and areas change what is on a map, but not the lift topology.
        if scope[0] or scope[1]:
            topology.bump()
        else:
            topology.bump_map()

    total_duration = time.time() - start_time
    logger.info(f"Finished parsing OSM file: {file_path} in {total_duration:.4f} seconds: {counts}")
    return counts
