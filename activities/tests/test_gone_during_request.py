"""A day, trip or account that goes while a request runs: a refusal, not a server error."""

import json
from contextlib import contextmanager
from datetime import date
from unittest import mock

from django.contrib.auth.models import User
from django.db import DatabaseError, connection
from django.test import TestCase
from django.urls import reverse

from activities.ingest import uploads
from activities.ingest.uploads import MSG_NO_ACCOUNT, REJECTED, BulkDetails, store_upload
from activities.models import Activity, PisteRide, Trip, UploadedFile

from .test_ingest_uploads import make_gpx
from .test_ride_api_ownership import RideApiFixtureMixin


@contextmanager
def after_first_read(table, go):
    """Run ``go`` once, right after the first SELECT from ``table``."""
    done = []

    def wrapper(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if not done and sql.startswith("SELECT") and f'FROM "{table}"' in sql:
            done.append(True)
            go()
        return result

    with connection.execute_wrapper(wrapper):
        yield
    assert done, f"nothing read {table}"


class RideOfAGoneDayTests(RideApiFixtureMixin, TestCase):
    def setUp(self):
        self.client.force_login(self.alice)

    def assert_answers_like_a_foreign_ride(self, table, request, foreign, ride):
        expected = request(foreign)
        with after_first_read(table, lambda: Activity.objects.filter(pk=self.alice_act_1.pk).delete()):
            response = request(ride)
        self.assertEqual((response.status_code, response.json()), (404, expected.json()))
        self.assertEqual(expected.status_code, 404)

    def test_delete_of_a_lift_ride(self):
        self.assert_answers_like_a_foreign_ride(
            "activities_liftride",
            lambda ride: self.client.delete(reverse("lift_ride_api", args=[ride.pk])),
            self.bob_ride,
            self.alice_ride,
        )

    def patch_answers_like_a_foreign_ride(self, body):
        self.assert_answers_like_a_foreign_ride(
            "activities_liftride",
            lambda ride: self.client.patch(
                reverse("lift_ride_api", args=[ride.pk]), json.dumps(body), content_type="application/json"
            ),
            self.bob_ride,
            self.alice_ride,
        )

    def test_patch_of_a_lift_ride(self):
        self.patch_answers_like_a_foreign_ride({"uphill": "false"})

    def test_patch_that_moves_a_lift_ride(self):
        self.patch_answers_like_a_foreign_ride({"lap": self.alice_lap_1b.pk})

    def test_delete_of_a_piste_ride(self):
        ride = PisteRide.objects.create(lap=self.alice_lap_1a, piste=self.piste, timestamp=self.alice_lap_1a.timestamp)
        self.assert_answers_like_a_foreign_ride(
            "activities_pisteride",
            lambda ride: self.client.delete(reverse("piste_ride_api", args=[ride.pk])),
            self.bob_piste_ride,
            ride,
        )


class RenameGoneTests(RideApiFixtureMixin, TestCase):
    def setUp(self):
        self.client.force_login(self.alice)
        self.trip = Trip.objects.create(
            user=self.alice, name="Old", start_date=date(2026, 1, 1), end_date=date(2026, 1, 1)
        )

    def rename_day(self, pk):
        url = reverse("activity_api", args=[pk])
        return self.client.patch(url, json.dumps({"name": "New"}), content_type="application/json")

    def rename_trip(self, pk):
        url = reverse("rename_trip", args=[pk])
        return self.client.post(url, json.dumps({"name": "New"}), content_type="application/json")

    def test_a_foreign_and_a_missing_day(self):
        for pk in (self.bob_act.pk, 10**9):
            with self.subTest(pk=pk):
                response = self.rename_day(pk)
                self.assertEqual(
                    (response.status_code, response.json()), (404, {"success": False, "error": "Activity not found"})
                )
        self.assertFalse(Activity.objects.filter(name="New").exists())

    def test_a_day_that_goes_before_the_save(self):
        count = Activity.objects.count()
        pk = self.alice_act_1.pk
        with after_first_read("activities_activity", lambda: Activity.objects.filter(pk=pk).delete()):
            response = self.rename_day(pk)
        self.assertEqual(
            (response.status_code, response.json()), (404, {"success": False, "error": "Activity not found"})
        )
        self.assertFalse(Activity.objects.filter(pk=pk).exists())
        self.assertEqual(Activity.objects.count(), count - 1)

    def test_a_trip_that_goes_before_the_save(self):
        with after_first_read("activities_trip", lambda: Trip.objects.filter(pk=self.trip.pk).delete()):
            response = self.rename_trip(self.trip.pk)
        self.assertEqual((response.status_code, response.json()), (404, {"error": "Trip not found"}))
        self.assertFalse(Trip.objects.filter(user=self.alice).exists())

    def test_another_database_error_is_still_a_server_error(self):
        self.client.raise_request_exception = False
        for model, rename, pk in (
            (Activity, self.rename_day, self.alice_act_1.pk),
            (Trip, self.rename_trip, self.trip.pk),
        ):
            with self.subTest(model=model.__name__):
                with mock.patch.object(model, "save", side_effect=DatabaseError("broken")):
                    with self.assertLogs("django.request", "ERROR"):
                        response = rename(pk)
                self.assertEqual(response.status_code, 500)


class UploadAfterAccountDeletionTests(TestCase):
    def test_refused_and_nothing_stored_or_queued(self):
        user = User.objects.create_user("skier", "skier@example.com", "pw")
        User.objects.filter(pk=user.pk).delete()

        for bulk in (None, BulkDetails(strava_id=5, title="Day", sport_type="AlpineSki")):
            with self.subTest(bulk=bulk is not None):
                with mock.patch.object(uploads, "_queue_import") as queue:
                    with self.captureOnCommitCallbacks(execute=True) as callbacks:
                        result = store_upload(user, "day.gpx", make_gpx(), bulk=bulk)

                self.assertEqual((result.status, result.message), (REJECTED, MSG_NO_ACCOUNT))
                self.assertFalse(UploadedFile.objects.exists())
                self.assertEqual(callbacks, [])
                queue.assert_not_called()
