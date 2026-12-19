"""Ownership regression tests for the lift-ride and piste-ride JSON APIs (core/views.py)."""

import json
from datetime import timedelta

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.test import TestCase
from django.utils import timezone

from activities.models import Activity, Lap, LiftRide, PisteRide
from core.models import UserProfile
from osm.models import Aerialway, Piste, Way


def make_activity(user, strava_id):
    now = timezone.now()
    return Activity.objects.create(
        user=user,
        name="Ski day",
        strava_id=strava_id,
        timestamp=now,
        start_time=now,
        timezone="Europe/Zurich",
        total_elapsed_time=timedelta(hours=1),
        total_timer_time=timedelta(hours=1),
        total_distance=1000,
        start_position=Point(7.1, 46.5, srid=4326),
        sport_profile_name="AlpineSki",
    )


def make_lap(activity, lap_index):
    now = timezone.now()
    return Lap.objects.create(
        activity=activity,
        lap_index=lap_index,
        timestamp=now,
        start_time=now,
        start_position=Point(7.1, 46.5, srid=4326),
        end_position=Point(7.2, 46.6, srid=4326),
        total_elapsed_time=timedelta(minutes=5),
        total_timer_time=timedelta(minutes=5),
        total_distance=500,
    )


class RideApiOwnershipTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = User.objects.create_user("alice", "alice@example.com", "pw")
        cls.bob = User.objects.create_user("bob", "bob@example.com", "pw")
        for user in (cls.alice, cls.bob):
            UserProfile.objects.create(user=user, profile_confirmed=True)

        cls.alice_act_1 = make_activity(cls.alice, 9001)
        cls.alice_act_2 = make_activity(cls.alice, 9002)
        cls.bob_act = make_activity(cls.bob, 9003)
        cls.alice_lap_1a = make_lap(cls.alice_act_1, 1)
        cls.alice_lap_1b = make_lap(cls.alice_act_1, 2)
        cls.alice_lap_2 = make_lap(cls.alice_act_2, 1)
        cls.bob_lap = make_lap(cls.bob_act, 1)

        cls.aerialway = Aerialway.objects.create(aerialway="chair_lift", name="Test lift")
        cls.piste = Piste.objects.create(way=Way.objects.create(osm_id=424242), name="Test piste")

        now = timezone.now()
        cls.alice_ride = LiftRide.objects.create(
            lap=cls.alice_lap_1a, aerialway=cls.aerialway, uphill=True, timestamp=now
        )
        cls.bob_ride = LiftRide.objects.create(lap=cls.bob_lap, aerialway=cls.aerialway, uphill=True, timestamp=now)
        cls.bob_piste_ride = PisteRide.objects.create(lap=cls.bob_lap, piste=cls.piste, timestamp=now)

        for activity in (cls.alice_act_1, cls.alice_act_2, cls.bob_act):
            activity.set_num_lift_rides()
            activity.manually_modified = False
            activity.save()

    def setUp(self):
        self.client.force_login(self.alice)
        self.snapshot = self._state()

    def _state(self):
        ride = LiftRide.objects.get(pk=self.alice_ride.pk)
        activities = {
            a.pk: (a.manually_modified, a.num_lift_rides)
            for a in Activity.objects.filter(pk__in=[self.alice_act_1.pk, self.alice_act_2.pk, self.bob_act.pk])
        }
        return (ride.lap_id, ride.aerialway_id, ride.timestamp, ride.uphill), activities

    def assert_unchanged(self):
        self.assertEqual(self._state(), self.snapshot)

    def patch(self, ride, body):
        payload = body if isinstance(body, str) else json.dumps(body)
        return self.client.patch(f"/api/lift-ride/{ride.pk}/", payload, content_type="application/json")

    # --- PATCH: lap reassignment -------------------------------------------------

    def test_patch_foreign_lap_rejected(self):
        resp = self.patch(self.alice_ride, {"lap": self.bob_lap.id})
        self.assertEqual(resp.status_code, 404)
        self.assertIn("error", resp.json())
        self.assert_unchanged()
        self.assertFalse(Activity.objects.get(pk=self.bob_act.pk).manually_modified)

    def test_patch_foreign_lap_with_other_valid_fields_writes_nothing(self):
        other = Aerialway.objects.create(aerialway="gondola", name="Other lift")
        resp = self.patch(
            self.alice_ride,
            {"lap": self.bob_lap.id, "uphill": "false", "aerialway": other.id, "timestamp": "10:00"},
        )
        self.assertEqual(resp.status_code, 404)
        self.assert_unchanged()

    def test_patch_lap_of_other_activity_same_user_rejected(self):
        resp = self.patch(self.alice_ride, {"lap": self.alice_lap_2.id})
        self.assertEqual(resp.status_code, 404)
        self.assert_unchanged()

    def test_patch_nonexistent_lap_rejected(self):
        resp = self.patch(self.alice_ride, {"lap": 999999})
        self.assertEqual(resp.status_code, 404)
        self.assert_unchanged()

    def test_foreign_and_missing_lap_responses_identical(self):
        foreign = self.patch(self.alice_ride, {"lap": self.bob_lap.id})
        missing = self.patch(self.alice_ride, {"lap": 999999})
        self.assertEqual(foreign.status_code, missing.status_code)
        self.assertEqual(foreign.json()["error"], missing.json()["error"])

    def test_patch_invalid_lap_values_rejected(self):
        for bad in ("abc", [1], {}, True, 1.5):
            with self.subTest(lap=bad):
                resp = self.patch(self.alice_ride, {"lap": bad, "uphill": "false"})
                self.assertEqual(resp.status_code, 400)
                self.assert_unchanged()

    def test_patch_invalid_aerialway_rejected(self):
        for bad in ("abc", [1]):
            with self.subTest(aerialway=bad):
                resp = self.patch(self.alice_ride, {"aerialway": bad})
                self.assertEqual(resp.status_code, 400)
                self.assert_unchanged()

    def test_patch_same_activity_lap_allowed(self):
        resp = self.patch(self.alice_ride, {"lap": self.alice_lap_1b.id})
        self.assertEqual(resp.status_code, 204)
        self.alice_ride.refresh_from_db()
        self.assertEqual(self.alice_ride.lap_id, self.alice_lap_1b.id)
        act = Activity.objects.get(pk=self.alice_act_1.pk)
        self.assertTrue(act.manually_modified)
        self.assertEqual(act.num_lift_rides, self.snapshot[1][self.alice_act_1.pk][1])

    def test_patch_other_users_ride_rejected(self):
        resp = self.patch(self.bob_ride, {"lap": self.alice_lap_1a.id})
        self.assertEqual(resp.status_code, 404)
        self.bob_ride.refresh_from_db()
        self.assertEqual(self.bob_ride.lap_id, self.bob_lap.id)

    # --- malformed requests ------------------------------------------------------

    def test_missing_id_rejected(self):
        self.assertEqual(self.client.patch("/api/lift-ride/", "{}", content_type="application/json").status_code, 400)
        self.assertEqual(self.client.delete("/api/lift-ride/").status_code, 400)

    def test_unparseable_body_rejected(self):
        resp = self.patch(self.alice_ride, "not json")
        self.assertEqual(resp.status_code, 400)
        self.assert_unchanged()
        resp = self.client.post("/api/lift-ride/", "not json", content_type="application/json")
        self.assertEqual(resp.status_code, 400)

    def test_non_object_body_rejected(self):
        for body in ("[]", '"not json"', "1", "null"):
            with self.subTest(body=body):
                self.assertEqual(self.patch(self.alice_ride, body).status_code, 400)
                resp = self.client.post("/api/lift-ride/", body, content_type="application/json")
                self.assertEqual(resp.status_code, 400)
        self.assert_unchanged()

    # --- regression: POST / DELETE ----------------------------------------------

    def test_post_foreign_lap_rejected(self):
        before = LiftRide.objects.filter(lap=self.bob_lap).count()
        resp = self.client.post(
            "/api/lift-ride/",
            json.dumps(
                {"lap": self.bob_lap.id, "aerialway": self.aerialway.id, "timestamp": "10:00", "uphill": "true"}
            ),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(LiftRide.objects.filter(lap=self.bob_lap).count(), before)

    def test_delete_other_users_lift_ride_rejected(self):
        resp = self.client.delete(f"/api/lift-ride/{self.bob_ride.pk}/")
        self.assertEqual(resp.status_code, 404)
        self.assertTrue(LiftRide.objects.filter(pk=self.bob_ride.pk).exists())

    def test_delete_other_users_piste_ride_rejected(self):
        resp = self.client.delete(f"/api/piste-ride/{self.bob_piste_ride.pk}/")
        self.assertEqual(resp.status_code, 404)
        self.assertTrue(PisteRide.objects.filter(pk=self.bob_piste_ride.pk).exists())
