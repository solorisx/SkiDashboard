"""Test-only endpoints, their URLconf (ROOT_URLCONF="api.tests.support") and data on the real models."""

from datetime import date, datetime, timedelta, timezone
from itertools import count

from django.contrib.gis.geos import Point
from django.urls import clear_url_caches, include, path
from ninja import Schema

from activities.models import Activity, Lap
from api.base import ScopedRouter, V1Api
from osm.models import SkiArea

urlpatterns = []
_osm_ids = count(1)
NOON = datetime(2026, 1, 10, 12, tzinfo=timezone.utc)


class Num(Schema):
    n: int


def build(*endpoints):
    """Mount test endpoints given as (method, path, response, function)."""
    api, router = V1Api("test-api"), ScopedRouter()
    for method, url, response, function in endpoints:
        getattr(router, method)(url, response=response)(function)
    api.add_router("", router)
    # The app's own URLs follow: Django's CSRF rejection renders a template that reverses them
    urlpatterns[:] = [path("api/v1/", api.urls), path("", include("core.urls"))]
    clear_url_caches()
    return api


def make_area(name="Z"):
    return SkiArea.objects.create(name=name, osm_id=next(_osm_ids))


def make_activity(user, **fields):
    values = {
        "name": "r",
        "timestamp": NOON,
        "start_time": NOON,
        "total_elapsed_time": timedelta(hours=1),
        "total_timer_time": timedelta(hours=1),
        "total_distance": 1000.0,
        "start_position": Point(7.0, 46.0),
        "sport_profile_name": "ski",
    }
    return Activity.objects.create(user=user, **{**values, **fields})


def make_lap(activity, index=1):
    return Lap.objects.create(
        activity=activity,
        lap_index=index,
        timestamp=NOON,
        start_time=NOON,
        start_position=Point(7.0, 46.0),
        end_position=Point(7.01, 46.01),
        total_elapsed_time=timedelta(minutes=5),
        total_timer_time=timedelta(minutes=5),
        total_distance=100.0,
    )


def trip_dates():
    return {"start_date": date(2026, 1, 10), "end_date": date(2026, 1, 11)}
