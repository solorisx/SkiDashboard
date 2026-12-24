"""A fictional resort, built with the ORM. All coordinates are invented.

Positions are metres east (x) and north (y) of ``ORIGIN``; ``POINTS`` also give the altitude.
"""

import math
from itertools import count

from django.contrib.gis.geos import LineString, MultiPolygon, Polygon

from osm.models import Aerialway, Node, Piste, SkiArea, Station, Way, WayNode

ORIGIN = (7.5, 46.5)  # lon, lat
METRES_PER_DEG_LAT = 111_200.0
METRES_PER_DEG_LON = METRES_PER_DEG_LAT * math.cos(math.radians(ORIGIN[1]))

# name: (x, y, altitude)
POINTS = {
    "alpha_bottom": (200, 200, 1500),
    "alpha_mid": (600, 900, 1750),
    "alpha_top": (1000, 1600, 2000),
    "bravo_bottom": (1400, 300, 1550),
    "bravo_top": (1900, 1500, 1950),
    "charlie_bottom": (2400, 600, 1700),
    "charlie_top": (2600, 1400, 1900),
    "delta_bottom": (600, 2200, 1940),
    "delta_top": (850, 2500, 2000),
    "echo_bottom": (2200, 1800, 1800),
    "echo_top": (2500, 2700, 2150),
    "foxtrot_bottom": (6000, 500, 1400),
    "foxtrot_top": (6300, 1500, 1800),
}

# name: (aerialway type, [point names or (x, y) towers], [station points with their OSM station value])
LIFTS = {
    "Alpha Gondola": (
        "gondola",
        ["alpha_bottom", "alpha_mid", "alpha_top"],
        [("alpha_bottom", "bottom"), ("alpha_mid", "mid"), ("alpha_top", "top")],
    ),
    # The two Bravo chairs share both stations and bow 45 m to either side (90 m apart halfway)
    "Bravo East": (
        "chair_lift",
        ["bravo_bottom", (1692, 883), "bravo_top"],
        [("bravo_bottom", "bottom"), ("bravo_top", "top")],
    ),
    "Bravo West": (
        "chair_lift",
        ["bravo_bottom", (1608, 917), "bravo_top"],
        [("bravo_bottom", "bottom"), ("bravo_top", "top")],
    ),
    "Charlie T-Bar": (
        "t-bar",
        ["charlie_bottom", "charlie_top"],
        [("charlie_bottom", "bottom"), ("charlie_top", "top")],
    ),
    "Delta Platter": ("platter", ["delta_bottom", "delta_top"], [("delta_bottom", "bottom"), ("delta_top", "top")]),
    "Echo Chair": ("chair_lift", ["echo_bottom", "echo_top"], []),  # no Station rows
    "Foxtrot Chair": (
        "chair_lift",
        ["foxtrot_bottom", "foxtrot_top"],
        [("foxtrot_bottom", "bottom"), ("foxtrot_top", "top")],
    ),
}

# name: points from top to bottom
PISTES = {
    "Alpha Upper": ["alpha_top", (700, 1350), "alpha_mid"],
    "Alpha Valley": ["alpha_mid", (300, 600), "alpha_bottom"],
    "Ridge Traverse": ["alpha_top", (1200, 900), "bravo_bottom"],
    "Bravo Red": ["bravo_top", (2000, 900), (1750, 450), "bravo_bottom"],
    "Bravo Blue": ["bravo_top", (1965, 900), (1715, 450), "bravo_bottom"],  # 35 m west of Bravo Red
    "Charlie Liftline": [(2590, 1400), (2390, 600)],  # under the T-bar
    "Charlie Side": ["charlie_top", (2540, 1385), (2340, 585), "charlie_bottom"],  # 60 m beside it
    "Delta Nursery": ["delta_top", (680, 2400), "delta_bottom"],
    "Echo Run": ["echo_top", (2650, 2200), "echo_bottom"],
    "Foxtrot Run": ["foxtrot_top", (6450, 900), "foxtrot_bottom"],
}

# name: (x0, y0, x1, y1)
SKI_AREAS = {"Fictive Peak": (0, 0, 3000, 3000), "Fictive Far": (5500, 0, 7000, 2000)}


def xy(point):
    """(x, y) of a point name or of an (x, y) pair."""
    return POINTS[point][:2] if isinstance(point, str) else point


def lonlat(x, y):
    return ORIGIN[0] + x / METRES_PER_DEG_LON, ORIGIN[1] + y / METRES_PER_DEG_LAT


def build_resort():
    """Create the resort. Lifts are created in ``LIFTS`` order and have no ``geom``, as in production."""
    osm_ids = count(9_000_000_001)
    nodes = {}

    def node(point):
        if point not in nodes:
            nodes[point] = Node.objects.create(osm_id=next(osm_ids), geom=f"SRID=4326;POINT({_wkt(*xy(point))})")
        return nodes[point]

    def way(points):
        way = Way.objects.create(osm_id=next(osm_ids))
        for sequence, point in enumerate(points):
            WayNode.objects.create(way=way, node=node(point), sequence=sequence)
        return way

    areas = []
    for name, (x0, y0, x1, y1) in SKI_AREAS.items():
        ring = [lonlat(x, y) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))]
        geom = MultiPolygon(Polygon(ring), srid=4326)
        areas.append(((x0, x1), SkiArea.objects.create(osm_id=next(osm_ids), name=name, geom=geom, country="CH")))

    def add_to_area(way, point):
        x = xy(point)[0]
        next(area for (x0, x1), area in areas if x0 <= x <= x1).ways.add(way)

    stations = {}
    for name, (kind, points, station_points) in LIFTS.items():
        lift_way = way(points)
        lift = Aerialway.objects.create(way=lift_way, aerialway=kind, name=name, aerialway_duration=5)
        for point, value in station_points:
            if point not in stations:
                stations[point] = Station.objects.create(
                    node=node(point), name=point, station=value, altitude=POINTS[point][2]
                )
            lift.station_nodes.add(stations[point])
            if value == "bottom":
                lift.bottom_station = stations[point]
            elif value == "top":
                lift.top_station = stations[point]
        lift.save()
        add_to_area(lift_way, points[0])

    for name, points in PISTES.items():
        piste_way = way(points)
        geom = LineString([lonlat(*xy(p)) for p in points], srid=4326)
        piste = Piste.objects.create(way=piste_way, name=name, geom=geom, piste_type="downhill")
        piste.generate_segments()
        add_to_area(piste_way, points[0])


# A gondola that goes 70 m down on the way, as (x, y, altitude), and the run back from its top. Not part of the
# resort, which the demo account and the measuring commands build too
DROP_LIFT = [(6850, 100, 1400), (6850, 600, 1700), (6850, 850, 1630), (6850, 1500, 2000)]
DROP_RUN = [DROP_LIFT[-1], (6650, 800, 1700), DROP_LIFT[0]]


def build_drop_lift():
    """Add the gondola of ``DROP_LIFT`` and its run to the resort."""
    osm_ids = count(9_100_000_001)

    def node(x, y):
        return Node.objects.create(osm_id=next(osm_ids), geom=f"SRID=4326;POINT({_wkt(x, y)})")

    way = Way.objects.create(osm_id=next(osm_ids))
    nodes = [node(x, y) for x, y, _ in DROP_LIFT]
    for sequence, each in enumerate(nodes):
        WayNode.objects.create(way=way, node=each, sequence=sequence)
    lift = Aerialway.objects.create(way=way, aerialway="gondola", name="Golf Gondola", aerialway_duration=5)
    for end, value in ((0, "bottom"), (-1, "top")):
        station = Station.objects.create(
            node=nodes[end], name=f"golf_{value}", station=value, altitude=DROP_LIFT[end][2]
        )
        lift.station_nodes.add(station)

    piste_way = Way.objects.create(osm_id=next(osm_ids))
    geom = LineString([lonlat(x, y) for x, y, _ in DROP_RUN], srid=4326)
    piste = Piste.objects.create(way=piste_way, name="Golf Run", geom=geom, piste_type="downhill")
    piste.generate_segments()
    area = SkiArea.objects.get(name="Fictive Far")
    area.ways.add(way, piste_way)


def _wkt(x, y):
    lon, lat = lonlat(x, y)
    return f"{lon} {lat}"
