"""The correction log (ADR-0011): one row per manual ride edit."""

import csv
import io
import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import connection, transaction
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities import ride_edits
from activities.activity_parser import process_track
from activities.ingest.track import Track, TrackPoint
from activities.corrections import record
from activities.models import Activity, Lap, LiftRide, PisteRide, RideCorrection
from osm.models import Aerialway, Way

from .test_ride_api_ownership import RideApiFixtureMixin

PARSED = datetime(2025, 1, 16, 8, 0, tzinfo=dt_timezone.utc)


class CorrectionFixtureMixin(RideApiFixtureMixin):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.way_lift = Aerialway.objects.create(
            way=Way.objects.create(osm_id=777), aerialway="gondola", name="Mapped lift"
        )
        cls.alice_piste_ride = PisteRide.objects.create(
            lap=cls.alice_lap_1a, piste=cls.piste, timestamp=cls.fixed_start
        )
        Activity.objects.filter(pk=cls.alice_act_1.pk).update(version=3, processed_on=PARSED)

    def post(self, **overrides):
        body = {"aerialway": self.way_lift.id, "lap": self.alice_lap_1a.id, "timestamp": "10:00", "uphill": "true"}
        body.update(overrides)
        return self.client.post("/api/lift-ride/", json.dumps(body), content_type="application/json")

    def delete_lift(self, ride):
        return self.client.delete(f"/api/lift-ride/{ride.pk}/")

    def delete_piste(self, ride):
        return self.client.delete(f"/api/piste-ride/{ride.pk}/")

    def flag(self, activity=None):
        return Activity.objects.get(pk=(activity or self.alice_act_1).pk).manually_modified

    def assert_row(self, kind, ride_id):
        row = RideCorrection.objects.get()
        self.assertEqual((row.kind, row.ride_id, row.activity_id), (kind, ride_id, self.alice_act_1.pk))
        self.assertEqual((row.activity_version, row.parsed_on), (3, PARSED))
        self.assertTrue(self.flag())
        return row


class CorrectionWriteTests(CorrectionFixtureMixin, TestCase):
    def test_add(self):
        self.assertEqual(self.post().status_code, 201)
        ride = LiftRide.objects.latest("id")
        row = self.assert_row("lift_add", ride.pk)
        self.assertIsNone(row.before)
        self.assertEqual(
            row.after,
            {
                "aerialway": self.way_lift.pk,
                "way": 777,
                "timestamp": ride.timestamp.isoformat(),
                "uphill": True,
                "lap_index": 1,
            },
        )

    def test_edit_shows_old_and_new(self):
        old_time = self.alice_ride.timestamp.isoformat()
        response = self.patch(
            self.alice_ride, {"aerialway": self.way_lift.id, "lap": self.alice_lap_1b.id, "uphill": "false"}
        )
        self.assertEqual(response.status_code, 204)
        row = self.assert_row("lift_edit", self.alice_ride.pk)
        self.assertEqual(
            row.before,
            {"aerialway": self.aerialway.pk, "way": None, "timestamp": old_time, "uphill": True, "lap_index": 1},
        )
        self.assertEqual(
            row.after,
            {"aerialway": self.way_lift.pk, "way": 777, "timestamp": old_time, "uphill": False, "lap_index": 2},
        )

    def test_edits_chain(self):
        self.patch(self.alice_ride, {"uphill": "false"})
        self.patch(self.alice_ride, {"uphill": "true"})
        first, second = RideCorrection.objects.order_by("pk")
        self.assertEqual(second.before, first.after)

    def test_delete_lift(self):
        self.assertEqual(self.delete_lift(self.alice_ride).status_code, 204)
        row = self.assert_row("lift_delete", self.alice_ride.pk)
        self.assertEqual(row.before["aerialway"], self.aerialway.pk)
        self.assertEqual((row.before["uphill"], row.before["lap_index"]), (True, 1))
        self.assertIsNone(row.after)

    def test_delete_piste(self):
        self.assertEqual(self.delete_piste(self.alice_piste_ride).status_code, 204)
        row = self.assert_row("piste_delete", self.alice_piste_ride.pk)
        self.assertEqual(
            row.before,
            {"piste": self.piste.pk, "way": 424242, "timestamp": self.fixed_start.isoformat(), "lap_index": 1},
        )
        self.assertIsNone(row.after)

    def test_activity_lock_allows_foreign_key_checks(self):
        requests = (
            ("add", self.post),
            ("edit", lambda: self.patch(self.alice_ride, {"uphill": "false"})),
            ("delete piste", lambda: self.delete_piste(self.alice_piste_ride)),
            ("delete lift", lambda: self.delete_lift(self.alice_ride)),
        )
        for name, request in requests:
            with self.subTest(name):
                with CaptureQueriesContext(connection) as queries:
                    self.assertLess(request().status_code, 300)
                locks = [q["sql"] for q in queries if " FOR " in q["sql"] and "UPDATE" in q["sql"].split(" FOR ")[-1]]
                # Badge rows aside, which the badge assignment locks itself
                locks = [lock for lock in locks if 'FROM "activities_badge"' not in lock]
                # The user, the activity, then the version of the user's cached results
                user, activity, cached = locks
                self.assertIn('FROM "auth_user"', user)
                self.assertIn('FROM "activities_activity"', activity)
                self.assertTrue(user.endswith("FOR NO KEY UPDATE") and activity.endswith("FOR NO KEY UPDATE"))
                self.assertIn('FROM "django_cache_table"', cached)

    def test_rejected_requests_write_nothing(self):
        requests = {
            "add bad time": lambda: self.post(timestamp="99:99"),
            "add missing field": lambda: self.post(uphill=""),
            "add unknown lift": lambda: self.post(aerialway=999999),
            "add foreign lap": lambda: self.post(lap=self.bob_lap.id),
            "edit bad uphill": lambda: self.patch(self.alice_ride, {"uphill": "maybe"}),
            "edit unknown lift": lambda: self.patch(self.alice_ride, {"aerialway": 999999}),
            "edit foreign lap": lambda: self.patch(self.alice_ride, {"lap": self.bob_lap.id}),
            "edit other activity lap": lambda: self.patch(self.alice_ride, {"lap": self.alice_lap_2.id}),
            "edit foreign ride": lambda: self.patch(self.bob_ride, {"uphill": "false"}),
            "delete foreign lift": lambda: self.delete_lift(self.bob_ride),
            "delete foreign piste": lambda: self.delete_piste(self.bob_piste_ride),
        }
        for name, request in requests.items():
            with self.subTest(name):
                self.assertIn(request().status_code, (400, 404))
                self.assertFalse(RideCorrection.objects.exists())
                self.assertFalse(self.flag())
                self.assertFalse(self.flag(self.bob_act))

    def assert_vanished(self, request, delete):
        """The object goes away between the first lookup and the activity lock."""
        lock = ride_edits._lock_activity

        def lock_then_delete(activity_id, user):
            activity = lock(activity_id, user)
            delete()
            return activity

        with patch("activities.ride_edits._lock_activity", lock_then_delete):
            self.assertEqual(request().status_code, 404)
        self.assertFalse(RideCorrection.objects.exists())
        self.assertFalse(self.flag())

    def test_add_target_lap_vanished(self):
        self.assert_vanished(self.post, self.alice_lap_1a.delete)

    def test_edit_target_lap_vanished(self):
        self.assert_vanished(
            lambda: self.patch(self.alice_ride, {"lap": self.alice_lap_1b.id}),
            lambda: Lap.objects.filter(pk=self.alice_lap_1b.pk).delete(),
        )

    def test_ride_vanished(self):
        lift = LiftRide.objects.filter(pk=self.alice_ride.pk)
        piste = PisteRide.objects.filter(pk=self.alice_piste_ride.pk)
        for name, request, delete in (
            ("edit", lambda: self.patch(self.alice_ride, {"uphill": "false"}), lift.delete),
            ("delete lift", lambda: self.delete_lift(self.alice_ride), lift.delete),
            ("delete piste", lambda: self.delete_piste(self.alice_piste_ride), piste.delete),
        ):
            with self.subTest(name):
                self.assert_vanished(request, delete)

    def test_failed_record_rolls_the_edit_back(self):
        requests = (
            self.post,
            lambda: self.patch(self.alice_ride, {"uphill": "false"}),
            lambda: self.delete_lift(self.alice_ride),
            lambda: self.delete_piste(self.alice_piste_ride),
        )

        def state():
            return (
                list(LiftRide.objects.values_list("pk", "lap_id", "uphill").order_by("pk")),
                list(PisteRide.objects.values_list("pk", flat=True).order_by("pk")),
                Activity.objects.values_list("manually_modified", "num_lift_rides").get(pk=self.alice_act_1.pk),
            )

        before = state()
        with patch("activities.ride_edits.record", side_effect=RuntimeError):
            for number, request in enumerate(requests):
                with self.subTest(number=number):
                    with self.assertRaises(RuntimeError):
                        request()
                    self.assertEqual(state(), before)

    def test_rows_stay_after_forced_reprocess(self):
        self.patch(self.alice_ride, {"uphill": "false"})
        start = self.fixed_start
        track = Track(
            provider="file",
            external_id="reprocess",
            points=[
                TrackPoint(lat=46.5 + i * 0.0001, lon=7.1, time=start + timedelta(seconds=10 * i), altitude=1500 + i)
                for i in range(30)
            ],
        )
        activity = process_track(self.alice, track, activity=self.alice_act_1, force=True, notify=False)
        self.assertEqual(activity.version, 4)
        self.assertFalse(activity.manually_modified)
        self.assertFalse(LiftRide.objects.filter(pk=self.alice_ride.pk).exists())
        self.assertEqual(RideCorrection.objects.get().activity_version, 3)

    def test_deletion_removes_the_rows(self):
        def reset_all():
            User.objects.filter(pk=self.alice.pk).update(is_staff=True)
            self.client.post(reverse("reset_all"))

        for name, delete in (
            ("activity", lambda: Activity.objects.get(pk=self.alice_act_1.pk).delete()),
            ("account", lambda: User.objects.get(pk=self.alice.pk).delete()),
            ("reset all", reset_all),
        ):
            with self.subTest(name), self._rolled_back():
                self.patch(self.alice_ride, {"uphill": "false"})
                self.assertEqual(RideCorrection.objects.count(), 1)
                delete()
                self.assertFalse(RideCorrection.objects.exists())

    @contextmanager
    def _rolled_back(self):
        with transaction.atomic():
            yield
            transaction.set_rollback(True)


class CorrectionsCsvTests(CorrectionFixtureMixin, TestCase):
    url = "/activities/admin/corrections.csv"

    def add_rows(self):
        self.patch(self.alice_ride, {"uphill": "false"})
        self.post()

    def make_staff(self):
        staff = User.objects.create_user("staff", "staff@example.com", "pw", is_staff=True)
        self.client.force_login(staff)

    def download(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        return response, b"".join(response.streaming_content).decode()

    def test_staff_only(self):
        for name, login in (("anonymous", self.client.logout), ("user", lambda: self.client.force_login(self.alice))):
            with self.subTest(name):
                login()
                response = self.client.get(self.url)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/login/", response["Location"])

    def test_content(self):
        self.add_rows()
        self.make_staff()
        self.assertEqual(reverse("corrections_csv"), self.url)
        response, text = self.download()
        self.assertEqual(response["Content-Type"], "text/csv")
        self.assertEqual(response["Content-Disposition"], 'attachment; filename="corrections.csv"')
        rows = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual(
            text.splitlines()[0],
            "id,created_at,kind,activity_id,ski_area_id,ride_id,activity_version,current_version,parsed_on,before,after",
        )
        self.assertEqual([row["kind"] for row in rows], ["lift_edit", "lift_add"])
        self.assertEqual((rows[0]["activity_version"], rows[0]["current_version"]), ("3", "3"))
        self.assertEqual(rows[1]["before"], "")
        self.assertIs(json.loads(rows[0]["after"])["uphill"], False)
        for private in ("alice", "@", "Ski day"):
            self.assertNotIn(private, text)

    def test_piste_kinds(self):
        for kind in (RideCorrection.Kind.PISTE_ADD, RideCorrection.Kind.PISTE_EDIT):
            record(self.alice_act_1, kind, 7, None, {"piste": self.piste.pk})
        self.make_staff()

        rows = list(csv.DictReader(io.StringIO(self.download()[1])))

        self.assertEqual([row["kind"] for row in rows], ["piste_add", "piste_edit"])

    def test_query_count_is_constant(self):
        self.make_staff()
        staff = User.objects.get(username="staff")

        def count_after_edits(edits):
            self.client.force_login(self.alice)
            for _ in range(edits):
                self.add_rows()
            self.client.force_login(staff)
            with CaptureQueriesContext(connection) as queries:
                self.download()
            return len(queries)

        self.assertEqual(count_after_edits(1), count_after_edits(3))
