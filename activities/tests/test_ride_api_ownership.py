"""Ownership regression tests for the lift-ride and piste-ride JSON APIs (activities/views/api.py)."""

import json
from datetime import datetime, timedelta, timezone as dt_timezone

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.test import TestCase
from django.utils import timezone

from activities.models import Activity, Lap, LiftRide, PisteRide
from core.models import UserProfile
from osm.models import Aerialway, Piste, Way


def make_activity(user, strava_id, tz="Europe/Zurich", start_time=None):
    now = start_time or timezone.now()
    return Activity.objects.create(
        user=user,
        name="Ski day",
        strava_id=strava_id,
        timestamp=now,
        start_time=now,
        timezone=tz,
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


class RideApiFixtureMixin:
    """Shared fixtures and helpers; has no tests of its own."""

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

        cls.fixed_start = datetime(2025, 1, 15, 12, 0, tzinfo=dt_timezone.utc)
        cls.zurich_act = make_activity(cls.alice, 9004, start_time=cls.fixed_start)
        cls.none_tz_act = make_activity(cls.alice, 9005, tz=None, start_time=cls.fixed_start)
        cls.empty_tz_act = make_activity(cls.alice, 9006, tz="", start_time=cls.fixed_start)
        cls.zurich_lap = make_lap(cls.zurich_act, 1)
        cls.none_tz_lap = make_lap(cls.none_tz_act, 1)
        cls.empty_tz_lap = make_lap(cls.empty_tz_act, 1)

        cls.aerialway = Aerialway.objects.create(aerialway="chair_lift", name="Test lift")
        cls.other_aerialway = Aerialway.objects.create(aerialway="gondola", name="Other lift")
        cls.piste = Piste.objects.create(way=Way.objects.create(osm_id=424242), name="Test piste")

        now = timezone.now()
        cls.alice_ride = LiftRide.objects.create(
            lap=cls.alice_lap_1a, aerialway=cls.aerialway, uphill=True, timestamp=now
        )
        cls.zurich_ride = LiftRide.objects.create(
            lap=cls.zurich_lap, aerialway=cls.aerialway, uphill=True, timestamp=cls.fixed_start
        )
        cls.none_tz_ride = LiftRide.objects.create(
            lap=cls.none_tz_lap, aerialway=cls.aerialway, uphill=True, timestamp=cls.fixed_start
        )
        cls.empty_tz_ride = LiftRide.objects.create(
            lap=cls.empty_tz_lap, aerialway=cls.aerialway, uphill=True, timestamp=cls.fixed_start
        )
        cls.bob_ride = LiftRide.objects.create(lap=cls.bob_lap, aerialway=cls.aerialway, uphill=True, timestamp=now)
        cls.bob_piste_ride = PisteRide.objects.create(lap=cls.bob_lap, piste=cls.piste, timestamp=now)

        for activity in Activity.objects.all():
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


class RideApiOwnershipTests(RideApiFixtureMixin, TestCase):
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


class LiftRideApiInputTests(RideApiFixtureMixin, TestCase):
    """Input validation for the lift-ride API."""

    BAD_IDS = ("abc", [1], {}, True, 1.5)
    BAD_TIMES = ("25:00", "10", "abc", 1000, ["10:00"], "24:00", "1:2", "01:2", "1:02", "\u0661\u0660:\u0660\u0660")

    def post(self, **overrides):
        body = {
            "aerialway": self.aerialway.id,
            "lap": self.alice_lap_1a.id,
            "timestamp": "10:00",
            "uphill": "true",
        }
        body.update(overrides)
        body = {k: v for k, v in body.items() if v is not ...}
        return self.client.post("/api/lift-ride/", json.dumps(body), content_type="application/json")

    def assert_error(self, resp, status=400):
        self.assertEqual(resp.status_code, status)
        self.assertTrue(resp.json()["error"])

    # --- POST ---------------------------------------------------------------

    def test_post_bad_ids_rejected(self):
        before = LiftRide.objects.count()
        for field in ("aerialway", "lap"):
            for bad in self.BAD_IDS:
                with self.subTest(field=field, value=bad):
                    self.assert_error(self.post(**{field: bad}))
                    self.assertEqual(LiftRide.objects.count(), before)

    def test_post_bad_timestamp_rejected(self):
        before = LiftRide.objects.count()
        for bad in self.BAD_TIMES:
            with self.subTest(value=bad):
                self.assert_error(self.post(timestamp=bad))
                self.assertEqual(LiftRide.objects.count(), before)

    def test_post_zero_padded_timestamp_accepted(self):
        for value, expected in (("09:05", (9, 5)), ("23:59", (23, 59))):
            with self.subTest(value=value):
                resp = self.post(timestamp=value, lap=self.none_tz_lap.id)
                self.assertEqual(resp.status_code, 201)
                ride = LiftRide.objects.filter(lap=self.none_tz_lap).latest("id")
                self.assertEqual(ride.timestamp, datetime(2025, 1, 15, *expected, tzinfo=dt_timezone.utc))

    def test_post_bad_uphill_rejected(self):
        before = LiftRide.objects.count()
        for bad in ("maybe", 1, 0, [1]):
            with self.subTest(value=bad):
                self.assert_error(self.post(uphill=bad))
                self.assertEqual(LiftRide.objects.count(), before)

    def test_post_without_timezone_stores_utc(self):
        for lap in (self.none_tz_lap, self.empty_tz_lap):
            with self.subTest(timezone=lap.activity.timezone):
                resp = self.post(lap=lap.id)
                self.assertEqual(resp.status_code, 201)
                ride = LiftRide.objects.filter(lap=lap).latest("id")
                self.assertEqual(ride.timestamp, datetime(2025, 1, 15, 10, 0, tzinfo=dt_timezone.utc))

    def test_post_uphill_false_creates_downhill_ride(self):
        for value in (False, "false"):
            with self.subTest(value=value):
                resp = self.post(uphill=value, lap=self.alice_lap_1b.id)
                self.assertEqual(resp.status_code, 201)
                self.assertIs(LiftRide.objects.filter(lap=self.alice_lap_1b).latest("id").uphill, False)

    def test_post_missing_field_returns_json_error(self):
        before = LiftRide.objects.count()
        for field in ("aerialway", "lap", "timestamp", "uphill"):
            for blank in (..., None, ""):
                with self.subTest(field=field, blank=blank):
                    self.assert_error(self.post(**{field: blank}))
                    self.assertEqual(LiftRide.objects.count(), before)

    def test_post_out_of_range_ids_not_server_error(self):
        for field in ("aerialway", "lap"):
            with self.subTest(field=field):
                self.assertIn(self.post(**{field: 2**63}).status_code, (400, 404))

    # --- PATCH --------------------------------------------------------------

    def test_patch_bad_timestamp_rejected(self):
        for bad in self.BAD_TIMES:
            with self.subTest(value=bad):
                self.assert_error(self.patch(self.alice_ride, {"timestamp": bad}))
                self.assert_unchanged()

    def test_patch_zero_padded_timestamp_accepted(self):
        resp = self.patch(self.none_tz_ride, {"timestamp": "09:05"})
        self.assertEqual(resp.status_code, 204)
        self.none_tz_ride.refresh_from_db()
        self.assertEqual(self.none_tz_ride.timestamp, datetime(2025, 1, 15, 9, 5, tzinfo=dt_timezone.utc))

    def test_patch_timestamp_without_timezone_stores_utc(self):
        for ride in (self.none_tz_ride, self.empty_tz_ride):
            with self.subTest(timezone=ride.lap.activity.timezone):
                resp = self.patch(ride, {"timestamp": "10:00"})
                self.assertEqual(resp.status_code, 204)
                ride.refresh_from_db()
                self.assertEqual(ride.timestamp, datetime(2025, 1, 15, 10, 0, tzinfo=dt_timezone.utc))

    def test_patch_timestamp_with_timezone_converts_to_utc(self):
        resp = self.patch(self.zurich_ride, {"timestamp": "10:00"})
        self.assertEqual(resp.status_code, 204)
        self.zurich_ride.refresh_from_db()
        self.assertEqual(self.zurich_ride.timestamp, datetime(2025, 1, 15, 9, 0, tzinfo=dt_timezone.utc))

    def test_patch_uphill_values(self):
        for value, expected in ((False, False), (True, True), ("false", False), ("FALSE", False), ("true", True)):
            with self.subTest(value=value):
                self.assertEqual(self.patch(self.alice_ride, {"uphill": value}).status_code, 204)
                self.alice_ride.refresh_from_db()
                self.assertIs(self.alice_ride.uphill, expected)

    def test_patch_invalid_uphill_rejected(self):
        for bad in ("maybe", 0, 1, []):
            with self.subTest(value=bad):
                self.assert_error(self.patch(self.alice_ride, {"uphill": bad}))
                self.assert_unchanged()

    def test_patch_uphill_not_supplied_leaves_unchanged(self):
        for body in ({"aerialway": self.other_aerialway.id}, {"uphill": ""}, {"uphill": None}):
            with self.subTest(body=body):
                self.assertEqual(self.patch(self.alice_ride, body).status_code, 204)
                self.alice_ride.refresh_from_db()
                self.assertIs(self.alice_ride.uphill, True)

    def test_patch_out_of_range_ids_not_server_error(self):
        for field in ("aerialway", "lap"):
            with self.subTest(field=field):
                self.assertIn(self.patch(self.alice_ride, {field: 2**63}).status_code, (400, 404))

    def test_patch_rejected_request_writes_nothing(self):
        resp = self.patch(self.alice_ride, {"aerialway": self.other_aerialway.id, "timestamp": "abc"})
        self.assert_error(resp)
        self.assert_unchanged()
        resp = self.patch(self.alice_ride, {"aerialway": self.other_aerialway.id, "uphill": "maybe"})
        self.assert_error(resp)
        self.assert_unchanged()

    def test_patch_empty_ids_leave_unchanged(self):
        resp = self.patch(self.alice_ride, {"aerialway": "", "lap": "", "uphill": "false"})
        self.assertEqual(resp.status_code, 204)
        self.alice_ride.refresh_from_db()
        self.assertEqual(self.alice_ride.aerialway_id, self.aerialway.id)
        self.assertEqual(self.alice_ride.lap_id, self.alice_lap_1a.id)
        self.assertIs(self.alice_ride.uphill, False)

    def test_patch_invalid_ids_still_rejected(self):
        for field in ("aerialway", "lap"):
            for bad in (0, [], {}, True, 1.5, "abc"):
                with self.subTest(field=field, value=bad):
                    self.assert_error(self.patch(self.alice_ride, {field: bad}))
                    self.assert_unchanged()

    # --- messages -----------------------------------------------------------

    def test_error_messages_do_not_echo_input(self):
        marker = "zz-marker-77"
        cases = [
            ("POST", {"aerialway": marker}),
            ("POST", {"lap": marker}),
            ("POST", {"timestamp": marker}),
            ("POST", {"uphill": marker}),
            ("PATCH", {"aerialway": marker}),
            ("PATCH", {"lap": marker}),
            ("PATCH", {"timestamp": marker}),
            ("PATCH", {"uphill": marker}),
        ]
        for method, body in cases:
            with self.subTest(method=method, body=body):
                resp = self.post(**body) if method == "POST" else self.patch(self.alice_ride, body)
                self.assert_error(resp)
                self.assertNotIn(marker, resp.json()["error"])
