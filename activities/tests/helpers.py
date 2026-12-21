"""Builders shared by the activity tests."""

from datetime import timedelta

from django.contrib.gis.geos import Point

from activities.models import Activity, Lap, LiftRide


def make_activity(user, when, strava_id):
    return Activity.objects.create(
        user=user,
        name="Ski day",
        strava_id=strava_id,
        timestamp=when,
        start_time=when,
        total_elapsed_time=timedelta(hours=5),
        total_timer_time=timedelta(hours=4),
        total_distance=30000,
        total_descent=4000,
        start_position=Point(7.1, 46.5, srid=4326),
        sport_profile_name="AlpineSki",
    )


def make_lift_ride(activity, aerialway, when):
    lap = Lap.objects.create(
        activity=activity,
        timestamp=when,
        start_time=when,
        start_position=Point(7.1, 46.5, srid=4326),
        end_position=Point(7.1, 46.5, srid=4326),
        total_elapsed_time=timedelta(minutes=5),
        total_timer_time=timedelta(minutes=5),
        total_distance=1000,
    )
    return LiftRide.objects.create(lap=lap, aerialway=aerialway, uphill=True, timestamp=when)
