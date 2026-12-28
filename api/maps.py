"""Map data, the same for every user."""

import gzip
from typing import Literal

from django.http import Http404, HttpResponse
from django.utils.cache import get_conditional_response
from ninja import Schema

from core.map_tiles import get_map_tile_config
from osm import area_map as area_maps

from .base import ScopedRouter, accepts_gzip, shared_data
from .days import PlaceOut

router = ScopedRouter()

Position = list[float]  # longitude, latitude


class LineStringOut(Schema):
    type: Literal["LineString"]
    coordinates: list[Position]


class MultiPolygonOut(Schema):
    type: Literal["MultiPolygon"]
    coordinates: list[list[list[Position]]]


class LiftProperties(Schema):
    name: str | None
    type: str
    osm_way: int | None  # OpenStreetMap's id of the way


class LiftFeature(Schema):
    type: Literal["Feature"]
    id: int
    geometry: LineStringOut
    properties: LiftProperties


class LiftCollection(Schema):
    type: Literal["FeatureCollection"]
    features: list[LiftFeature]


class PisteProperties(Schema):
    name: str | None
    ref: str | None
    difficulty: str | None
    counted: bool
    piste: int  # the same for all ways of one piste: the lowest way id among them
    piste_difficulty: str | None  # the grade shown for the whole piste; ``difficulty`` is this way's
    osm_way: int | None
    # Of the whole piste, only if it has no name and number (``osm.piste_places``); absent else
    place: PlaceOut | None = None
    length: int | None = None


class PisteFeature(Schema):
    type: Literal["Feature"]
    id: int
    geometry: LineStringOut
    properties: PisteProperties


class PisteCollection(Schema):
    type: Literal["FeatureCollection"]
    features: list[PisteFeature]


class AreaMapOut(Schema):
    id: int
    name: str
    attribution: str
    boundary: MultiPolygonOut
    lifts: LiftCollection
    pistes: PisteCollection


class MapConfigOut(Schema):
    url: str
    attribution: str
    subdomains: str
    max_zoom: int
    apikey: str
    referrer_policy: str


@router.get("/areas/{area_id}/map", response=AreaMapOut)
@shared_data("geometry of a covered ski area")
def area_map(request, area_id: int):
    found = area_maps.document(area_id)
    if found is None:
        raise Http404
    body, etag = found  # the body is stored gzipped
    gzipped = accepts_gzip(request)
    if gzipped:
        etag = f"W/{etag}"  # weak: the bytes differ from the uncompressed answer (RFC 9110 §8.8.1)
    response = HttpResponse(content_type="application/json", headers={"ETag": etag})
    response["Cache-Control"] = "private, no-cache"
    response["Vary"] = "Accept-Encoding"
    conditional = get_conditional_response(request, etag=etag, response=response)
    if conditional is not response:
        return conditional  # 304 or 412: no body needed
    if gzipped:
        response.content = body
        response["Content-Encoding"] = "gzip"
    else:
        response.content = gzip.decompress(body)
    return response


@router.get("/map-config", response=MapConfigOut)
@shared_data("base layer settings of the site")
def map_config(request):
    config = get_map_tile_config()
    return {
        "url": config["url"],
        "attribution": config["attribution"],
        "subdomains": config["subdomains"],
        "max_zoom": config["maxZoom"],
        "apikey": config["apikey"],
        "referrer_policy": config["referrerPolicy"],
    }
