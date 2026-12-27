"""The /api/v1/ instance and its routers."""

from django.urls import path

from . import (
    areas,
    badges,
    client_errors,
    comparison,
    days,
    deleted_days,
    feedback,
    imports,
    maps,
    me,
    most_ridden,
    passes,
    polar,
    recap,
    rides,
    season,
    settings,
    strava,
    trips,
)
from .base import V1Api

api = V1Api()
api.add_router("", me.router)
api.add_router("", maps.router)
api.add_router("", areas.router)
api.add_router("", badges.router)
api.add_router("", most_ridden.router)
api.add_router("", days.router)
api.add_router("", season.router)
api.add_router("", recap.router)
api.add_router("", rides.router)
api.add_router("", passes.router)
api.add_router("", imports.router)
api.add_router("", strava.router)
api.add_router("", polar.router)
api.add_router("", client_errors.router)
api.add_router("", feedback.router)
api.add_router("", settings.router)
api.add_router("", deleted_days.router)
api.add_router("", trips.router)
api.add_router("", comparison.router)

urlpatterns = [path("", api.urls)]
