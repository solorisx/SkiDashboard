"""The trips API over HTTP: figures per ski day, renaming and the plan limit."""

from datetime import timedelta

from django.contrib.auth.models import User
from django.test import Client, TransactionTestCase, override_settings
from django.utils import timezone

from activities.delete_day import delete_day
from activities.models import Activity, Trip
from activities.trips import recluster_user_trips, rename_trip
from core.models import UserProfile
from core.tests_account_deletion import Worker, after, blocked_backends

from .support import make_activity, make_area
from .test_days import DaysTestCase, on


class TripsTestCase(DaysTestCase):
    def make_day(self, start, area=None, **fields):
        return make_activity(self.user, start_time=start, timestamp=start, ski_area=area, **fields)

    def cluster(self):
        recluster_user_trips(self.user.pk)

    def only_trip(self):
        self.cluster()
        return Trip.objects.get(user=self.user)

    def trip(self, trip, status=200):
        return self.get(f"/trips/{trip.pk}", status)

    def rename(self, trip_id, body, status=200, client=None):
        response = (client or self.client).patch(f"/api/v1/trips/{trip_id}", body, content_type="application/json")
        self.assertEqual(response.status_code, status, response.content)
        return response.json()


class Figures(TripsTestCase):
    def test_two_recordings_on_a_date_are_one_day(self):
        area = make_area("Fictive North")
        first = self.make_day(on(2026, 1, 10, 8), area, total_descent=1000)
        second = self.make_day(on(2026, 1, 10, 13), area, total_descent=500)
        trip = self.only_trip()

        [row] = self.get("/trips")
        page = self.trip(trip)

        expected = {
            "id": trip.pk,
            "name": None,
            "areas": [{"id": area.pk, "name": "Fictive North"}],
            "start": "2026-01-10",
            "end": "2026-01-10",
            "season": "2025-2026",
            "days": 1,
            "descent": 1500,
        }
        self.assertEqual(row, expected)
        self.assertEqual({key: page[key] for key in row}, row)
        self.assertEqual([ride["id"] for ride in page["rides"]], [second.pk, first.pk])
        self.assertEqual(self.day(first)["trip"], {key: expected[key] for key in ("id", "name", "areas", "days")})

    def test_days_are_local_dates_and_areas_stand_in_the_order_visited(self):
        north, south = make_area("Fictive North"), make_area("Fictive South")
        # 23:30 UTC is already the next day in Zurich; 22:00 UTC the evening before is not
        self.make_day(on(2026, 1, 11, 23, 30), north)
        self.make_day(on(2026, 1, 10, 8), south)
        self.make_day(on(2026, 1, 12, 9), south)
        self.make_day(on(2026, 1, 12, 10))  # no area
        self.cluster()

        [row] = self.get("/trips")

        self.assertEqual((row["start"], row["end"], row["days"]), ("2026-01-10", "2026-01-12", 2))
        self.assertEqual([area["name"] for area in row["areas"]], ["Fictive South", "Fictive North"])
        self.assertIsNone(row["descent"])

    def test_new_is_what_was_new_on_its_days_and_a_lift_counts_once(self):
        self.ride(on(2026, 1, 10), "tbar_laps")
        self.ride(on(2026, 1, 11), "gondola_and_chair")
        self.ride(on(2026, 1, 12), "gondola_and_chair")
        trip = self.only_trip()

        page = self.trip(trip)

        rows = page["rides"]
        for kind in ("lifts", "pistes"):
            self.assertEqual(page["new"][kind], sum(row["new"][kind] for row in rows), kind)
        self.assertEqual([row["new"]["lifts"] for row in rows], [0, 2, 1])
        self.assertEqual(page["new"]["lifts"], 3)
        self.assertEqual(page["lift_rides"], sum(row["lift_rides"] for row in rows))
        self.assertEqual(page["descent"], sum(row["descent"] or 0 for row in rows))
        listed = {row["id"]: row for row in self.get("/days")["items"]}
        self.assertEqual(rows, [listed[row["id"]] for row in rows])

    def test_newest_trip_first_and_what_has_no_trip(self):
        old = self.make_day(on(2026, 1, 1))
        new = self.make_day(on(2026, 2, 1))
        self.cluster()
        empty = Trip.objects.create(
            user=self.user, name="Empty", start_date="2026-03-01", end_date="2026-03-02", name_modified=True
        )
        alone = self.make_day(on(2026, 3, 1))

        self.assertEqual([row["start"] for row in self.get("/trips")], ["2026-02-01", "2026-01-01"])
        self.trip(empty, 404)
        self.rename(empty.pk, {"name": "Changed"}, 404)
        self.assertEqual(Trip.objects.get(pk=empty.pk).name, "Empty")
        self.assertIsNone(self.day(alone)["trip"])
        self.assertEqual(self.day(old)["trip"]["days"], 1)
        self.assertEqual(self.day(new)["trip"]["areas"], [])
        for trip_id in (0, 10**9, 10**30):
            self.get(f"/trips/{trip_id}", 404)


class Renaming(TripsTestCase):
    def setUp(self):
        super().setUp()
        self.first = self.make_day(on(2026, 1, 10))
        self.second = self.make_day(on(2026, 1, 11))
        self.renamed = self.only_trip()

    def name(self):
        [row] = self.get("/trips")
        return row["name"]

    def test_the_name_survives_reclustering_a_new_day_and_a_deleted_day(self):
        data = self.rename(self.renamed.pk, {"name": "  Week with friends \n"})
        self.assertEqual((data["name"], data["days"]), ("Week with friends", 2))
        self.assertEqual(data, self.trip(self.renamed))
        self.assertEqual(self.day(self.first)["trip"]["name"], "Week with friends")

        self.cluster()
        self.assertEqual(self.name(), "Week with friends")
        self.make_day(on(2026, 1, 12))
        self.cluster()
        self.assertEqual(self.name(), "Week with friends")
        with self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(delete_day(self.user, self.second.pk))
        self.cluster()
        self.assertEqual(self.name(), "Week with friends")

    def test_null_gives_the_automatic_name_which_follows_new_days(self):
        self.rename(self.renamed.pk, {"name": "Mine"})

        self.assertIsNone(self.rename(self.renamed.pk, {"name": None})["name"])
        trip = Trip.objects.get(pk=self.renamed.pk)
        self.assertEqual((trip.name, trip.name_modified), (trip.auto_name, False))
        self.make_day(on(2026, 1, 12))
        self.cluster()
        self.assertEqual(Trip.objects.get(pk=trip.pk).name, "Ski Trip – Jan 10-12, 2026")

    def test_null_for_a_trip_without_a_stored_automatic_name(self):
        area = make_area("Fictive North")
        Activity.objects.filter(user=self.user).update(ski_area=area)
        Trip.objects.filter(pk=self.renamed.pk).update(name="Mine", auto_name="", name_modified=True)

        self.rename(self.renamed.pk, {"name": None})

        self.assertEqual(Trip.objects.get(pk=self.renamed.pk).name, "Fictive North – Jan 10-11, 2026")

    def test_the_automatic_name_uses_only_the_trips_own_days(self):
        Activity.objects.filter(user=self.user).update(ski_area=make_area("Fictive North"))
        self.make_day(on(2026, 3, 1), make_area("Fictive South"))
        self.cluster()
        Trip.objects.filter(pk=self.renamed.pk).update(name="Mine", auto_name="", name_modified=True)

        self.rename(self.renamed.pk, {"name": None})

        self.assertEqual(Trip.objects.get(pk=self.renamed.pk).name, "Fictive North – Jan 10-11, 2026")

    def test_names_that_are_refused(self):
        self.rename(self.renamed.pk, {"name": "Kept"})
        before = Trip.objects.filter(pk=self.renamed.pk).values()[0]
        bodies = [
            {},
            {"name": ""},
            {"name": " \t\n "},
            {"name": "x" * 201},
            {"name": "a\x00b"},
            {"name": "a\x1fb"},
            {"name": "a\tb"},
            {"name": "a\x85b"},
            {"name": "\u200b"},
            {"name": "\ufeff \u200b"},
            {"name": "\u3164"},
            {"name": "\u2800\ufe0f"},
            {"name": "\ud800"},
            {"name": 5},
            {"name": "ok", "name_modified": False},
        ]
        for body in bodies:
            with self.subTest(body=body):
                self.rename(self.renamed.pk, body, 422)
        self.assertEqual(Trip.objects.filter(pk=self.renamed.pk).values()[0], before)
        self.assertEqual(self.rename(self.renamed.pk, {"name": f" {'x' * 200} "})["name"], "x" * 200)
        # An invisible character beside visible ones stays, as in a joined emoji
        joined = "\U0001f468\u200d\U0001f469 2026"
        self.assertEqual(self.rename(self.renamed.pk, {"name": joined})["name"], joined)

    def test_another_users_trip_is_not_found(self):
        other = User.objects.create_user("o")
        theirs_day = make_activity(other)
        recluster_user_trips(other.pk)
        theirs = Trip.objects.get(user=other)

        self.trip(theirs, 404)
        self.rename(theirs.pk, {"name": "Taken"}, 404)
        self.rename(theirs.pk, {"name": None}, 404)

        self.assertEqual(Trip.objects.filter(pk=theirs.pk, name_modified=False).count(), 1)
        self.assertNotIn(theirs.pk, [row["id"] for row in self.get("/trips")])
        self.assertEqual(Activity.objects.get(pk=theirs_day.pk).trip_id, theirs.pk)

        # The write function filters by the user itself
        self.assertFalse(rename_trip(self.user, theirs.pk, "Taken"))
        # Nor does a day of one's own that points at the trip open it
        Activity.objects.filter(pk=self.first.pk).update(trip=theirs)
        self.trip(theirs, 404)
        self.rename(theirs.pk, {"name": "Taken"}, 404)
        self.assertIsNone(self.day(self.first)["trip"])
        self.assertEqual(Trip.objects.get(pk=theirs.pk).name, theirs.name)

    def test_a_patch_without_the_csrf_token_is_refused(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)

        data = self.rename(self.renamed.pk, {"name": "Taken"}, 403, client)

        self.assertEqual(data["error"]["code"], "csrf_failed")
        self.assertIsNone(self.name())


@override_settings(PREMIUM_ENABLED=True)
class PlanLimit(TripsTestCase):
    def test_only_days_of_the_current_season_count(self):
        now = timezone.now()
        start = now.replace(month=7, day=1, hour=8) - timedelta(days=365 if now.month < 7 else 0)
        old = self.make_day(start - timedelta(days=200), make_area("Long ago"), total_descent=7)
        # A trip across the season's start: one day before it, one after
        before = self.make_day(start - timedelta(days=1), make_area("Before"), total_descent=100)
        inside = self.make_day(start + timedelta(days=1), make_area("Inside"), total_descent=20)
        self.cluster()
        old_trip, trip = Trip.objects.filter(user=self.user).order_by("start_date")

        [row] = self.get("/trips")
        self.assertEqual((row["id"], row["days"], row["descent"]), (trip.pk, 1, 20))
        self.assertEqual([area["name"] for area in row["areas"]], ["Inside"])
        self.assertEqual([ride["id"] for ride in self.trip(trip)["rides"]], [inside.pk])
        self.assertEqual(self.day(inside)["trip"]["days"], 1)
        self.trip(old_trip, 404)
        self.rename(old_trip.pk, {"name": "Changed"}, 404)
        self.assertFalse(Trip.objects.get(pk=old_trip.pk).name_modified)
        self.day(old, 403)

        with override_settings(PREMIUM_ENABLED=False):
            self.assertEqual([row["days"] for row in self.get("/trips")], [2, 1])
            self.assertEqual(self.day(before)["trip"]["days"], 2)


class Queries(TripsTestCase):
    def count(self, url):
        self.get(url)  # the first request fills the caches
        return self.queries(url)

    def test_the_list_is_the_same_for_one_and_a_hundred_trips(self):
        self.make_day(on(2020, 1, 1), make_area("A"))
        self.cluster()
        one = self.count("/trips")
        for n in range(1, 100):
            self.make_day(on(2020, 1, 1) + timedelta(days=10 * n), make_area(f"A{n}"))
        self.cluster()
        self.assertEqual(len(self.get("/trips")), 100)
        self.assertEqual(self.count("/trips"), one)

    def test_a_trip_is_the_same_for_one_and_twenty_days(self):
        self.ride(on(2026, 1, 1), "gondola_and_chair")
        trip = self.only_trip()
        one = self.count(f"/trips/{trip.pk}")
        for day in range(2, 21):
            self.ride(on(2026, 1, day), "gondola_and_chair")
        self.cluster()
        self.assertEqual(self.trip(trip)["days"], 20)
        self.assertEqual(self.count(f"/trips/{trip.pk}"), one)

    def test_the_trip_costs_the_day_page_at_most_two_queries(self):
        activity = self.ride(on(2026, 1, 1), "gondola_and_chair")
        Activity.objects.update(trip=None)
        without = self.count(f"/days/{activity.pk}")
        self.cluster()
        self.assertIsNotNone(self.day(activity)["trip"])
        self.assertLessEqual(self.count(f"/days/{activity.pk}") - without, 2)


class RenameWhileClustering(TransactionTestCase):
    """Two connections: a clustering writes back whole rows as it read them, the name included."""

    def setUp(self):
        self.user = User.objects.create_user("u")
        UserProfile.objects.create(user=self.user, timezone="Europe/Zurich")
        for day in (10, 11):
            make_activity(self.user, start_time=on(2026, 1, day), timestamp=on(2026, 1, day))
        recluster_user_trips(self.user.pk)
        self.trip = Trip.objects.get(user=self.user)
        # So that the next clustering writes the trip
        Trip.objects.filter(pk=self.trip.pk).update(end_date=self.trip.start_date)
        enabled = override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({self.user.pk}))
        enabled.enable()
        self.addCleanup(enabled.disable)

    def rename(self):
        client = Client()
        client.force_login(self.user)
        url = f"/api/v1/trips/{self.trip.pk}"
        return lambda: client.patch(url, {"name": "Mine"}, content_type="application/json").status_code

    def cluster(self):
        recluster_user_trips(self.user.pk)

    def overlap(self, first, pause, second):
        """``first`` stops after ``pause``; ``second`` runs until it ends or waits for a lock; then ``first`` goes on."""
        first, second = Worker(first, pause), Worker(second)
        first.thread.start()
        try:
            self.assertTrue(first.paused.wait(10), f"never reached the pause: {first.error!r}")
            second.thread.start()
            waited = False
            while second.thread.is_alive() and not waited:
                waited = bool(blocked_backends())
                second.thread.join(0.02)
        finally:
            first.release.set()
        for worker in (first, second):
            worker.thread.join(40)
            self.assertFalse(worker.thread.is_alive(), "a thread hangs")
        self.assertEqual([first.error, second.error], [None, None])
        self.assertTrue(waited, "the second did not wait")
        return first.result, second.result

    def assert_renamed(self):
        trip = Trip.objects.get(pk=self.trip.pk)
        self.assertEqual((trip.name, trip.name_modified), ("Mine", True))
        self.assertEqual(trip.end_date - trip.start_date, timedelta(days=1))

    def test_rename_while_a_clustering_runs(self):
        # The clustering has read the trips and not yet written them
        _, status = self.overlap(self.cluster, after('FROM "activities_trip"'), self.rename())
        self.assertEqual(status, 200)
        self.assert_renamed()

    def test_clustering_while_a_rename_runs(self):
        status, _ = self.overlap(self.rename(), after('UPDATE "activities_trip"'), self.cluster)
        self.assertEqual(status, 200)
        self.assert_renamed()
