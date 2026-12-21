"""Staff activity map view renders for activities with lift rides and for activities without a track."""

import json
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, Point
from django.test import TestCase
from django.urls import reverse

from activities.models import Lap, LiftRide
from activities.tests.test_dashboard import make_activity
from core.models import UserProfile
from osm.models import Aerialway

WHEN = datetime(2026, 2, 10, 10, tzinfo=dt_timezone.utc)
TRACK = LineString((7.10, 46.50), (7.11, 46.51), srid=4326)


class ActivityMapViewTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user("staff", "staff@example.com", "pw", is_staff=True)
        self.user = User.objects.create_user("owner", "owner@example.com", "pw")
        for u in (self.staff, self.user):
            UserProfile.objects.create(user=u, profile_confirmed=True)
        self.activity = make_activity(self.user, WHEN, 2001)
        self.url = reverse("activity_map_view", args=[self.activity.id])

    def make_lap(self):
        return Lap.objects.create(
            activity=self.activity,
            geom=TRACK,
            lap_index=1,
            timestamp=WHEN,
            start_time=WHEN,
            start_position=Point(7.10, 46.50, srid=4326),
            end_position=Point(7.11, 46.51, srid=4326),
            total_elapsed_time=timedelta(minutes=10),
            total_timer_time=timedelta(minutes=10),
            total_distance=1500,
        )

    def test_lift_ride_is_rendered_with_its_type(self):
        self.activity.geom = TRACK
        self.activity.save()
        lift = Aerialway.objects.create(aerialway="chair_lift", name="Test Lift", geom=TRACK)
        LiftRide.objects.create(lap=self.make_lap(), aerialway=lift, timestamp=WHEN)
        self.client.force_login(self.staff)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        features = json.loads(response.context["lift_rides_geojson"])["features"]
        self.assertEqual([f["properties"]["type"] for f in features], ["chair_lift"])

    def test_activity_without_track_but_with_lap_geometry(self):
        self.assertIsNone(self.activity.geom)
        self.make_lap()
        self.client.force_login(self.staff)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(json.loads(response.context["buffered_track"]))

    def test_non_staff_is_redirected_to_admin_login(self):
        self.client.force_login(self.user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("admin:login")))
