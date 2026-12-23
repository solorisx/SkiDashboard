from django.contrib.auth.models import User
from activities.activity_parser import sync_strava_activity
from activities.models import Activity, Lap

import logging

logger = logging.getLogger("SkiingDashboard")


def test_strava():
    user = User.objects.get(username="admin")
    sync_strava_activity(user, 13450947648, update=True)


def print_activities():
    user = User.objects.get(username="admin")
    for activity in Activity.objects.filter(user=user):
        logger.debug(f"Activity {activity.id}")
        logger.debug(f"  {activity.get_strava_url()}")
        logger.debug(activity.ski_area.name if activity.ski_area else "Unknown ski area")
        laps = Lap.objects.filter(activity=activity)
        for lap in laps:
            logger.debug(f"Lap {lap.lap_index}: {lap.total_distance} m")
            for lift_ride in lap.lift_rides.all():
                logger.debug(f"  Lift: {lift_ride.name}")
                logger.debug(lift_ride.get_osm_url())


def test_strava_activity(activity_id):
    user = User.objects.get(username="admin")
    sync_strava_activity(user, activity_id, update=False)
