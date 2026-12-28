"""Correcting a day's rides over the API: what is read, what a change writes, and changes at the same moment."""

import json
import random
import threading
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from itertools import count
from unittest.mock import ANY, patch

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, Point
from django.core.cache import cache
from django.db import connection, connections, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from activities import summary_mail, tasks, ride_edits
from activities.activity_parser import process_track
from activities.ingest.track import Track, TrackPoint
from activities.models import Activity, ActivityBadge, Badge, Lap, LiftRide, PisteRide, RideCorrection
from activities.utils import completeness_cache
from core.models import UserProfile
from osm import piste_groups, topology
from osm.nearby import gone_parts
from osm.models import Aerialway, Node, Piste, Station, Way, WayNode

from .support import make_activity, make_lap
from .test_areas import make_covered_area, make_lift, make_pass, make_piste


def utc(day, hour, minute=0, second=0, month=1, year=2026):
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)


class Days:
    """A morning in Tokyo, from 08:30: two runs, at 09:00 and 09:30, each of five minutes."""

    def build(self):
        cache.clear()
        self.user = User.objects.create_user("u")
        UserProfile.objects.create(user=self.user, timezone="Europe/Zurich")
        self.area = make_covered_area()
        self.lift = make_lift(self.area)
        self.other_lift = make_lift(self.area, "gondola")
        self.ways = [make_piste(self.area) for _ in range(3)]
        for way in self.ways:
            way.name, way.piste_difficulty = "Long run", "easy"
            way.save()
        self.side = make_piste(self.area)
        self.activity, self.laps = self.day("Asia/Tokyo", utc(14, 23, 30), utc(15, 0), utc(15, 0, 30))
        self.ride = self.lift_ride(self.laps[0], utc(14, 23, 40))
        self.pistes = [PisteRide.objects.create(lap=self.laps[0], piste=way, timestamp=utc(15, 0)) for way in self.ways]
        self.side_ride = PisteRide.objects.create(lap=self.laps[0], piste=self.side, timestamp=utc(15, 0, 1))

    def day(self, zone, start, *runs, user=None):
        activity = make_activity(
            user or self.user, timezone=zone, start_time=start, ski_area=self.area, processed_on=utc(15, 12)
        )
        laps = [make_lap(activity, index) for index, _ in enumerate(runs, 1)]
        for lap, begin in zip(laps, runs):
            lap.start_time, lap.end_time = begin, begin + timedelta(minutes=5)
            lap.save()
        return activity, laps

    def lift_ride(self, lap, at, lift=None):
        return LiftRide.objects.create(lap=lap, aerialway=lift or self.lift, uphill=True, timestamp=at)

    def url(self, path="", activity=None):
        return f"/api/v1/days/{(activity or self.activity).pk}{path}"

    def enable(self):
        enabled = override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({self.user.pk}))
        enabled.enable()
        self.addCleanup(enabled.disable)
        self.client.force_login(self.user)

    def revision(self, activity=None):
        return ride_edits.revision(Activity.objects.get(pk=(activity or self.activity).pk))

    def body(self, **fields):
        body = {
            "run_id": self.laps[1].pk,
            "lift_id": self.other_lift.pk,
            "time": "09:20",
            "uphill": True,
            "revision": self.revision(),
        }
        return {**body, **fields}

    def add(self, client=None, activity=None, **fields):
        client = client or self.client
        url = self.url("/rides/lifts", activity)
        return client.post(url, json.dumps(self.body(**fields)), content_type="application/json")

    def change(self, ride, client=None, **fields):
        client = client or self.client
        body = {"revision": self.revision(), **fields}
        return client.patch(self.url(f"/rides/lifts/{ride.pk}"), json.dumps(body), content_type="application/json")

    def remove(self, ride, client=None, revision=None):
        client = client or self.client
        return client.delete(self.url(f"/rides/lifts/{ride.pk}?revision={revision or self.revision()}"))

    def remove_piste(self, piste, client=None, revision=None, run=None):
        client = client or self.client
        path = f"/runs/{(run or self.laps[0]).pk}/pistes/{piste.pk}?revision={revision or self.revision()}"
        return client.delete(self.url(path))

    def old_add(self, client=None, lap=None, time_of_day="09:20", activity_lap=None):
        client = client or self.client
        lap = lap or self.laps[1]
        body = {"aerialway": self.other_lift.pk, "lap": lap.pk, "timestamp": time_of_day, "uphill": True}
        return client.post("/api/lift-ride/", json.dumps(body), content_type="application/json")

    def state(self):
        activity = Activity.objects.get(pk=self.activity.pk)
        return (
            list(LiftRide.objects.order_by("pk").values_list("pk", "lap", "aerialway", "timestamp", "uphill")),
            list(PisteRide.objects.order_by("pk").values_list("pk", flat=True)),
            RideCorrection.objects.count(),
            (activity.manually_modified, activity.num_lift_rides, activity.version),
            sorted(ActivityBadge.objects.values_list("activity", "badge__natural_key")),
        )


class RideTestCase(Days, TestCase):
    def setUp(self):
        self.build()
        self.enable()

    def get(self, path="/rides", status=200, activity=None):
        response = self.client.get(self.url(path, activity))
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def assert_error(self, response, status, code):
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (status, code))


class Reading(RideTestCase):
    def test_runs_with_their_rides(self):
        data = self.get()
        self.assertEqual(data["revision"], "1-0")
        first, second = data["runs"]
        self.assertEqual(
            (first["id"], first["from"], first["until"], first["add_at"]),
            (self.laps[0].pk, "2026-01-14T23:30:00Z", "2026-01-15T00:05:00Z", "2026-01-14T23:45:00Z"),
        )
        # When the recording has the run, whatever was ridden before it, and also for a run without a lift
        self.assertEqual(
            [run["started_at"] for run in data["runs"]],
            [lap.start_time.strftime("%Y-%m-%dT%H:%M:%SZ") for lap in self.laps],
        )
        self.assertNotEqual(second["started_at"], second["from"])
        self.assertEqual(first["start"], {"lat": 46.0, "lon": 7.0})
        self.assertEqual(
            first["lifts"],
            [
                {
                    "ride_id": self.ride.pk,
                    "lift_id": self.lift.pk,
                    "name": "chair_lift",
                    "type": "chair_lift",
                    "at": "2026-01-14T23:40:00Z",
                    "uphill": True,
                    "corrected": False,
                }
            ],
        )
        long, side = first["pistes"]
        self.assertEqual(long["piste_ids"], sorted(way.pk for way in self.ways))
        self.assertEqual(sorted(long["ride_ids"]), sorted(ride.pk for ride in self.pistes))
        self.assertEqual((side["ride_ids"], long["name"]), ([self.side_ride.pk], "Long run"))
        # A run without rides is listed; a lift would be added at its start
        self.assertEqual((second["lifts"], second["pistes"]), ([], []))
        self.assertEqual((second["from"], second["add_at"]), ("2026-01-15T00:05:00Z", "2026-01-15T00:05:00Z"))

    def test_add_at_is_at_most_the_start_of_the_run(self):
        LiftRide.objects.filter(pk=self.ride.pk).update(timestamp=utc(14, 23, 58))
        self.assertEqual(self.get()["runs"][0]["add_at"], "2026-01-15T00:00:00Z")

    def test_add_at_without_a_duration_is_a_minute_later(self):
        Aerialway.objects.filter(pk=self.lift.pk).update(aerialway_duration=None)
        self.assertEqual(self.get()["runs"][0]["add_at"], "2026-01-14T23:41:00Z")

    def test_queries_do_not_grow_with_the_runs(self):
        def queries():
            with CaptureQueriesContext(connection) as captured:
                self.get()
            return len(captured)

        queries()  # fills the caches
        before = queries()
        for index in range(3, 9):
            lap = make_lap(self.activity, index)
            self.lift_ride(lap, utc(15, 1), self.other_lift)
            PisteRide.objects.create(lap=lap, piste=self.ways[0], timestamp=utc(15, 1))
        self.assertEqual(queries(), before)

    def station(self, lift, lon, lat=46.0):
        node = Node.objects.create(osm_id=10**12 + Node.objects.count(), geom=Point(lon, lat, srid=4326))
        lift.station_nodes.add(Station.objects.create(node=node))

    def test_nearby_lifts(self):
        UserProfile.objects.filter(user=self.user).update(excluded_lift_types=["rope_tow"])

        def lift(kind, lon, name=None):
            way = Way.objects.create(osm_id=10**12 + Way.objects.count())
            made = Aerialway.objects.create(way=way, aerialway=kind, name=name)
            self.station(made, lon)
            return made

        # The runs start at 7.0 E; a degree of longitude is 77 km there
        near = lift("t-bar", 7.001, "Unnamed aerialway 12")
        left_out = lift("rope_tow", 7.002, "Tow")
        edge = lift("chair_lift", 7.128, "Edge")  # 9.9 km
        lift("chair_lift", 7.131, "Too far")  # 10.1 km
        lift("goods", 7.001, "Goods")
        self.station(edge, 7.5)  # its nearer station counts

        self.lift.station_nodes.clear()
        self.other_lift.station_nodes.clear()

        found = self.get(f"/runs/{self.laps[0].pk}/lifts")

        ids = [item["id"] for item in found]
        self.assertEqual(ids, [near.pk, left_out.pk, edge.pk])
        metres = [item["metres"] for item in found]
        self.assertEqual(metres, sorted(metres))
        self.assertEqual(found[0], {"id": near.pk, "name": None, "type": "t-bar", "metres": metres[0], "counts": True})
        self.assertEqual((found[1]["name"], found[1]["counts"]), ("Tow", False))
        self.assertTrue(9800 < metres[-1] <= 10000, metres)

    def test_a_lift_drawn_again_is_offered_once(self):
        def lift(name, seen, created):
            way = Way.objects.create(osm_id=10**8 + Way.objects.count())
            made = Aerialway.objects.create(way=way, aerialway="chair_lift", name=name)
            for sequence, lon in enumerate((7.001, 7.005)):
                node = Node.objects.create(osm_id=10**8 + Node.objects.count(), geom=Point(lon, 46.0, srid=4326))
                WayNode.objects.create(way=way, node=node, sequence=sequence)
                made.station_nodes.add(Station.objects.create(node=node))
            Aerialway.objects.filter(pk=made.pk).update(verified_on=seen, created_on=created)
            return made

        def names():
            topology.bump()
            return [item["name"] for item in self.get(f"/runs/{self.laps[0].pk}/lifts")]

        self.lift.station_nodes.clear()
        self.other_lift.station_nodes.clear()
        Aerialway.objects.update(verified_on=utc(1, 0))
        old = lift("Old", utc(1, 0, month=12, year=2025), utc(1, 0, year=2024))
        again = lift("Again", utc(1, 0), utc(10, 0, month=12, year=2025))

        self.assertEqual(names(), ["Again"])
        # Ridden on the day, it stays
        self.lift_ride(self.laps[0], utc(14, 23, 41), old)
        self.assertEqual(names(), ["Old", "Again"])
        self.assertTrue(again.pk)


class Writing(RideTestCase):
    def test_add(self):
        response = self.add()
        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()
        ride = LiftRide.objects.get(pk=data["ride_id"])
        self.assertEqual((ride.lap_id, ride.aerialway_id, ride.uphill), (self.laps[1].pk, self.other_lift.pk, True))
        self.assertEqual(ride.timestamp, utc(15, 0, 20))
        row = RideCorrection.objects.get()
        self.assertEqual((row.kind, row.ride_id), ("lift_add", ride.pk))
        activity = Activity.objects.get(pk=self.activity.pk)
        self.assertEqual((activity.manually_modified, activity.num_lift_rides), (True, 2))
        self.assertEqual(data["revision"], f"1-{row.pk}")
        self.assertEqual([x["corrected"] for run in data["runs"] for x in run["lifts"]], [False, True])

    def test_change(self):
        response = self.change(self.ride, lift_id=self.other_lift.pk, time="08:45:30", uphill=False)
        self.assertEqual(response.status_code, 200, response.content)
        ride = LiftRide.objects.get(pk=self.ride.pk)
        self.assertEqual(
            (ride.aerialway_id, ride.timestamp, ride.uphill), (self.other_lift.pk, utc(14, 23, 45, 30), False)
        )
        self.assertEqual(RideCorrection.objects.get().kind, "lift_edit")
        self.assertTrue(response.json()["runs"][0]["lifts"][0]["corrected"])

    def test_change_of_nothing_but_one_field(self):
        self.assertEqual(self.change(self.ride, uphill=False, lift_id=None).status_code, 200)
        ride = LiftRide.objects.get(pk=self.ride.pk)
        self.assertEqual((ride.aerialway_id, ride.timestamp, ride.uphill), (self.lift.pk, utc(14, 23, 40), False))

    def test_remove(self):
        response = self.remove(self.ride)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(LiftRide.objects.filter(pk=self.ride.pk).exists())
        self.assertEqual(RideCorrection.objects.get().kind, "lift_delete")
        activity = Activity.objects.get(pk=self.activity.pk)
        self.assertEqual((activity.manually_modified, activity.num_lift_rides), (True, 0))

    def test_remove_a_piste_of_three_ways(self):
        response = self.remove_piste(self.ways[1])
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(list(PisteRide.objects.values_list("pk", flat=True)), [self.side_ride.pk])
        rows = RideCorrection.objects.values_list("kind", "ride_id")
        self.assertEqual(sorted(rows), sorted(("piste_delete", ride.pk) for ride in self.pistes))
        self.assertEqual([x["piste_ids"] for x in response.json()["runs"][0]["pistes"]], [[self.side.pk]])
        self.assertTrue(Activity.objects.get(pk=self.activity.pk).manually_modified)

    def test_remove_and_add_again(self):
        LiftRide.objects.filter(pk=self.ride.pk).update(timestamp=utc(14, 23, 40, 37))
        self.remove(self.ride)
        response = self.add(run_id=self.laps[0].pk, lift_id=self.lift.pk, time="08:40:37")
        self.assertEqual(response.status_code, 201, response.content)
        ride = LiftRide.objects.get(pk=response.json()["ride_id"])
        self.assertEqual((ride.lap_id, ride.timestamp), (self.laps[0].pk, utc(14, 23, 40, 37)))

    def writes(self):
        return {
            "add": self.add,
            "change": lambda: self.change(self.ride, uphill=False),
            "remove": lambda: self.remove(self.ride),
            "remove piste": lambda: self.remove_piste(self.ways[0]),
        }

    def test_all_or_nothing(self):
        before = self.state()
        for step in ("record", "assign_badges", "schedule_badge_refresh"):
            for name, write in self.writes().items():
                with self.subTest(step=step, write=name), patch(f"activities.ride_edits.{step}") as broken:
                    broken.side_effect = RuntimeError
                    with self.assertLogs("api.errors", "ERROR"):
                        self.assertEqual(write().status_code, 500)
                    self.assertEqual(self.state(), before)

    def test_badges_follow_every_write(self):
        for name, write in self.writes().items():
            with self.subTest(name), transaction.atomic():
                with patch("activities.tasks.refresh_badges_task.delay") as refresh:
                    with patch("activities.ride_edits.assign_badges") as assign:
                        with self.captureOnCommitCallbacks(execute=True):
                            self.assertLess(write().status_code, 300)
                self.assertEqual(assign.call_args.args[0].pk, self.activity.pk)
                [(user_id, changes)] = [call.args for call in refresh.call_args_list]
                self.assertEqual(user_id, self.user.pk)
                # In the second place the rides that the day had before the write
                self.assertIn(
                    [self.activity.start_time.isoformat(), ANY, [self.area.pk, -(2 * self.area.pk + 1)]],
                    changes,
                )
                transaction.set_rollback(True)

    def test_area_totals_and_next_right_after_a_write(self):
        def seen():
            day = self.client.get(self.url()).json()
            totals = self.client.get("/api/v1/areas/totals", {"season": "2025-2026"}).json()
            nearby = self.client.get("/api/v1/areas/next", {"date": "2026-01-20", "season": "2025-2026"}).json()
            return day["area_lifts"], day["new"]["lifts"], totals["lifts"], [a["lifts"] for a in nearby["areas"]]

        make_pass(self.user, skiarea=self.area)
        half, whole = {"ridden": 1, "total": 2}, {"ridden": 2, "total": 2}
        self.assertEqual(seen(), ({**half, "new": 1, "today": 1}, 1, half, [half]))
        with patch("activities.tasks.refresh_badges_task.delay", side_effect=tasks.refresh_badges_task):
            with self.captureOnCommitCallbacks(execute=True):
                self.add()
        self.assertEqual(seen()[:3], ({**whole, "new": 2, "today": 2}, 2, whole))
        badges = set(ActivityBadge.objects.filter(activity=self.activity).values_list("badge__natural_key", flat=True))
        self.assertIn(f"AREA:{self.area.osm_id}:LIFTS:100", badges)


class AfterTheLastRun(RideTestCase):
    """The second run ends at 00:35:17 UTC, 09:35:17 there, and the lift back up is taken from its end."""

    def setUp(self):
        super().setUp()
        self.end = utc(15, 0, 35, 17)
        Lap.objects.filter(pk=self.laps[1].pk).update(end_time=self.end)
        Activity.objects.filter(pk=self.activity.pk).update(total_elapsed_time=timedelta(hours=2))
        self.last = self.lift_ride(self.laps[1], self.end, self.other_lift)

    def stored(self):
        return LiftRide.objects.get(pk=self.last.pk)

    def day_runs(self):
        return [[lift["lift_id"] for lift in run["lifts"]] for run in self.get("")["runs"]]

    def test_it_is_not_where_a_lift_is_added(self):
        run = self.get()["runs"][1]
        self.assertEqual(run["add_at"], run["from"])

    def test_the_same_minute_keeps_the_seconds(self):
        for change in ({"time": "09:35"}, {"time": "09:35", "lift_id": self.lift.pk}):
            with self.subTest(change=change):
                self.assertEqual(self.change(self.last, **change).status_code, 200)
                self.assertEqual(self.stored().timestamp, self.end)
        self.assertEqual(self.day_runs(), [[self.lift.pk], [self.lift.pk]])

    def test_the_old_page_saving_it_unchanged_keeps_the_seconds(self):
        body = {"aerialway": self.other_lift.pk, "lap": self.laps[1].pk, "timestamp": "09:35", "uphill": True}
        response = self.client.patch(f"/api/lift-ride/{self.last.pk}/", json.dumps(body), "application/json")

        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.stored().timestamp, self.end)

    def test_another_time_after_the_run_is_taken(self):
        self.assertEqual(self.change(self.last, time="09:50").status_code, 200)
        self.assertEqual(self.stored().timestamp, utc(15, 0, 50))

    def test_remove_and_add_again(self):
        self.assertEqual(self.remove(self.last).status_code, 200)
        self.assertFalse(LiftRide.objects.filter(pk=self.last.pk).exists())

        response = self.add(time="09:35:17")

        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(LiftRide.objects.get(pk=response.json()["ride_id"]).timestamp, self.end)
        self.assertEqual(self.day_runs(), [[self.lift.pk], [self.other_lift.pk]])

    def test_only_the_last_run_reaches_to_the_end_of_the_recording(self):
        self.assert_error(self.add(run_id=self.laps[0].pk, time="09:20"), 422, "outside_run")


class Times(RideTestCase):
    def test_places_far_from_utc(self):
        cases = (
            # A morning in Tokyo is on the UTC day before
            ("Asia/Tokyo", utc(14, 23, 30), utc(15, 0), "08:45", utc(14, 23, 45)),
            # An evening in Vancouver is on the UTC day after
            ("America/Vancouver", utc(16, 1), utc(16, 1, 30), "17:10", utc(16, 1, 10)),
            # A run past midnight: a time on either side
            ("Europe/Zurich", utc(15, 22, 40), utc(15, 23, 5), "23:50", utc(15, 22, 50)),
            ("Europe/Zurich", utc(15, 22, 40), utc(15, 23, 5), "00:02", utc(15, 23, 2)),
        )
        for zone, start, run, time_of_day, instant in cases:
            with self.subTest(zone=zone, time=time_of_day):
                activity, [lap] = self.day(zone, start, run)
                response = self.add(activity=activity, run_id=lap.pk, time=time_of_day, revision="1-0")
                self.assertEqual(response.status_code, 201, response.content)
                self.assertEqual(LiftRide.objects.get(pk=response.json()["ride_id"]).timestamp, instant)

    def test_the_old_page_takes_the_local_date(self):
        for zone, start, time_of_day, instant in (
            ("Asia/Tokyo", utc(14, 23, 30), "10:00", utc(15, 1)),
            ("Pacific/Auckland", utc(14, 20), "10:00", utc(14, 21)),
            ("America/Vancouver", utc(16, 1), "18:00", utc(16, 2)),
        ):
            with self.subTest(zone):
                _, [lap] = self.day(zone, start, start + timedelta(minutes=30))
                self.assertEqual(self.old_add(lap=lap, time_of_day=time_of_day).status_code, 201)
                self.assertEqual(LiftRide.objects.latest("pk").timestamp, instant)

    def test_outside_the_run(self):
        before = self.state()
        # The second run lasts from 09:05 to 09:35
        for time_of_day in ("09:04:59", "09:35:01", "03:00", "23:00"):
            with self.subTest(time_of_day):
                self.assert_error(self.add(time=time_of_day), 422, "outside_run")
        self.assert_error(self.change(self.ride, time="09:06"), 422, "outside_run")
        self.assertEqual(self.state(), before)
        for time_of_day in ("09:05", "09:35"):
            self.assertEqual(self.add(time=time_of_day).status_code, 201, time_of_day)

    def test_from_counts_by_its_minute(self):
        self.laps[0].end_time = utc(15, 0, 5, 40)
        self.laps[0].save()
        self.assertEqual(self.add(time="09:05:01").status_code, 201)


class Refusals(RideTestCase):
    def test_ids_that_are_not_of_the_day(self):
        other, [other_lap] = self.day("Asia/Tokyo", utc(20, 23, 30), utc(21, 0))
        other_ride = self.lift_ride(other_lap, utc(20, 23, 40))
        stranger = User.objects.create_user("v")
        foreign, [foreign_lap] = self.day("Asia/Tokyo", utc(22, 23, 30), utc(23, 0), user=stranger)
        foreign_ride = self.lift_ride(foreign_lap, utc(22, 23, 40))
        missing = Lap(pk=10**9)
        before = self.state()
        # A stale revision, and then a day that is not parsed: still 404
        for revision, processed_on in (("9-9", utc(15, 12)), ("1-0", None)):
            Activity.objects.filter(pk=self.activity.pk).update(processed_on=processed_on)
            for lap in (other_lap, foreign_lap, missing):
                for response in (
                    self.add(run_id=lap.pk, revision=revision),
                    self.remove_piste(self.ways[0], run=lap, revision=revision),
                    self.client.get(self.url(f"/runs/{lap.pk}/lifts")),
                ):
                    self.assert_error(response, 404, "not_found")
            for ride in (other_ride, foreign_ride, LiftRide(pk=10**9), LiftRide(pk=2**70)):
                self.assert_error(self.change(ride, revision=revision, uphill=False), 404, "not_found")
                self.assert_error(self.remove(ride, revision=revision), 404, "not_found")
            for huge in (10**9, 2**70):
                self.assert_error(self.add(lift_id=huge, revision=revision), 404, "not_found")
                self.assert_error(self.remove_piste(Aerialway(pk=huge), revision=revision), 404, "not_found")
            self.assert_error(self.change(self.ride, lift_id=10**9, revision=revision), 404, "not_found")
            elsewhere = make_piste(self.area)
            # Apart, or it would be part of the unnamed piste on the run
            Piste.objects.filter(pk=elsewhere.pk).update(geom=LineString((20, 30), (20, 30.001), srid=4326))
            self.assert_error(self.remove_piste(elsewhere, revision=revision), 404, "not_found")
            for activity in (foreign, Activity(pk=10**9)):
                self.assert_error(self.add(activity=activity, revision=revision), 404, "not_found")
        self.assertEqual(self.state(), before)

    def test_a_day_that_is_not_parsed(self):
        Activity.objects.filter(pk=self.activity.pk).update(processed_on=None)
        before = self.state()
        self.assert_error(self.add(), 409, "day_busy")
        self.assert_error(self.change(self.ride, uphill=False), 409, "day_busy")
        self.assert_error(self.remove(self.ride), 409, "day_busy")
        self.assert_error(self.remove_piste(self.ways[0]), 409, "day_busy")
        self.assertEqual(self.state(), before)

    def test_bad_fields(self):
        before = self.state()
        for fields in (
            {"time": "9:20"},
            {"time": "24:00"},
            {"time": "09:20:00.5"},
            {"uphill": "true"},
            {"run_id": None},
            {"revision": None},
            {"extra": 1},
        ):
            with self.subTest(fields):
                self.assert_error(self.add(**fields), 422, "validation_error")
        self.assert_error(self.change(self.ride, extra=1), 422, "validation_error")
        self.assert_error(self.client.delete(self.url(f"/rides/lifts/{self.ride.pk}")), 422, "validation_error")
        self.assertEqual(self.state(), before)

    def test_one_of_two_writes_with_one_revision(self):
        self.assertEqual(self.add(revision="1-0").status_code, 201)
        self.assert_error(self.add(revision="1-0"), 409, "day_changed")
        self.assert_error(self.change(self.ride, revision="1-0", uphill=False), 409, "day_changed")
        self.assert_error(self.remove(self.ride, revision="1-0"), 409, "day_changed")
        self.assert_error(self.remove_piste(self.ways[0], revision="1-0"), 409, "day_changed")
        self.assertEqual(RideCorrection.objects.count(), 1)

    def test_after_an_edit_on_the_old_page(self):
        seen = self.revision()
        self.assertEqual(self.old_add().status_code, 201)
        self.assert_error(self.add(revision=seen), 409, "day_changed")

    def test_after_a_forced_parse(self):
        seen = self.revision()
        points = [
            TrackPoint(lat=46.0 + i * 0.0001, lon=7.0, time=utc(14, 23, 30) + timedelta(seconds=10 * i), altitude=1500)
            for i in range(30)
        ]
        track = Track(provider="file", external_id="again", points=points)
        process_track(self.user, track, activity=self.activity, force=True, notify=False, notify_admin=False)
        # The runs and rides of before are gone
        self.assert_error(self.add(revision=seen), 404, "not_found")
        self.assert_error(self.remove(self.ride, revision=seen), 404, "not_found")
        lap = make_lap(self.activity, 1)
        self.assert_error(self.add(run_id=lap.pk, revision=seen), 409, "day_changed")
        self.assertEqual(RideCorrection.objects.count(), 0)

    def test_who_is_asking(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        before = self.state()
        calls = (
            lambda c: self.add(client=c),
            lambda c: self.change(self.ride, client=c, uphill=False),
            lambda c: self.remove(self.ride, client=c),
            lambda c: self.remove_piste(self.ways[0], client=c),
        )
        reads = (
            lambda c: c.get(self.url("/rides")),
            lambda c: c.get(self.url(f"/runs/{self.laps[0].pk}/lifts")),
        )
        for call in calls:
            self.assert_error(call(client), 403, "csrf_failed")
        for call in (*calls, *reads):
            self.assert_error(call(Client()), 401, "not_authenticated")
        with override_settings(NEW_CLIENT_USER_IDS=frozenset()):
            for call in (*calls, *reads):
                self.assert_error(call(self.client), 404, "not_found")
        with override_settings(PREMIUM_ENABLED=True):
            Activity.objects.filter(pk=self.activity.pk).update(start_time=utc(15, 0, year=2020))
            for call in (*calls, *reads):
                self.assert_error(call(self.client), 403, "plan_limit")
        self.assertEqual(self.state(), before)


class PisteWays(Days):
    """A run that goes 1100 m north from (20, 30), and pistes drawn around it, in degrees east and north of there."""

    def build(self):
        super().build()
        self.run = self.laps[1]
        self.run.geom = LineString((20, 30), (20, 30.01), srid=4326)
        self.run.start_position = Point(20, 30)
        self.run.save()

    def way(self, name, start, end, ref=None, difficulty="easy", kind="downhill", **fields):
        way = Way.objects.create(osm_id=next(self.numbers))
        geom = LineString((20 + start[0], 30 + start[1]), (20 + end[0], 30 + end[1]), srid=4326)
        return Piste.objects.create(
            way=way, geom=geom, name=name, ref=ref, piste_difficulty=difficulty, piste_type=kind, **fields
        )

    def chain(self, name, count, east=0.0, **fields):
        step = 0.01 / count if count < 8 else 0.00125
        return [self.way(name, (east, i * step), (east, (i + 1) * step), **fields) for i in range(count)]

    def near(self, run=None):
        response = self.client.get(self.url(f"/runs/{(run or self.run).pk}/pistes"))
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def add_piste(self, ways, client=None, revision=None, run=None, activity=None):
        body = {
            "run_id": (run or self.run).pk,
            "piste_ids": [way.pk for way in ways],
            "revision": revision or self.revision(),
        }
        url = self.url("/rides/pistes", activity)
        return (client or self.client).post(url, json.dumps(body), content_type="application/json")

    def swap(self, piste, ways, client=None, revision=None, run=None, activity=None):
        body = {"piste_ids": [way.pk for way in ways], "revision": revision or self.revision()}
        url = self.url(f"/runs/{(run or self.run).pk}/pistes/{piste.pk}", activity)
        return (client or self.client).put(url, json.dumps(body), content_type="application/json")

    def get_rides(self):
        response = self.client.get(self.url("/rides"))
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def on_run(self, run=None):
        """[(way, seconds after the start of the run)] of the piste rides."""
        run = run or self.run
        rides = PisteRide.objects.filter(lap=run).order_by("timestamp", "id")
        return [(ride.piste_id, (ride.timestamp - run.start_time).total_seconds()) for ride in rides]


class PisteTestCase(PisteWays, TestCase):
    numbers = count(10**8)

    def setUp(self):
        self.build()
        self.enable()

    def assert_code(self, response, status, code):
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (status, code), response.content)


class NearbyPistes(PisteTestCase):
    def test_a_followed_piste_comes_before_a_crossed_one(self):
        crossed = self.way("Across", (-0.004, 0.005), (0.004, 0.005))  # its middle is on the run
        beside = self.way("Beside", (0.001, 0), (0.001, 0.01))  # 96 m away all along
        away = self.way("Far", (0.006, 0), (0.006, 0.01))  # 580 m: not near
        sled = self.way("Sled", (0, 0), (0, 0.01), kind="sled")
        route = self.way("Route", (0, 0), (0, 0.01), difficulty="freeride")
        found = self.near()
        self.assertEqual([x["name"] for x in found], ["Beside", "Across"])
        self.assertEqual(found[0]["piste_ids"], [beside.pk])
        self.assertEqual((found[0]["difficulty"], found[0]["metres"]), ("easy", 96))
        self.assertGreater(found[1]["metres"], 300)
        self.assertNotIn(away.pk, [i for x in found for i in x["piste_ids"]])
        self.assertTrue(crossed.pk and sled.pk and route.pk)

    def test_a_piste_in_two_grades_is_offered_once_in_the_longest_parts(self):
        short = self.way("Twice", (0.001, 0), (0.001, 0.003), difficulty="advanced")
        long = self.way("Twice", (0.001, 0.003), (0.001, 0.01))
        (found,) = self.near()
        self.assertEqual((found["piste_ids"], found["difficulty"]), ([short.pk, long.pk], "easy"))
        # A longer part that doesn't count names the grade, as on the area's page
        self.way("Twice", (0.001, 0.01), (0.001, 0.03), difficulty="intermediate", kind="connection")
        (found,) = self.near()
        self.assertEqual((found["piste_ids"], found["difficulty"]), ([short.pk, long.pk], "intermediate"))

    def test_a_piste_of_two_names_takes_that_of_its_longest_way(self):
        ways = [self.way("Top Part", (0.001, 0), (0.001, 0.003)), self.way("Bottom", (0.001, 0.003), (0.001, 0.01))]
        Piste.objects.filter(pk__in=[way.pk for way in ways]).update(ref="5")
        Piste.objects.filter(pk=ways[1].pk).update(length=ways[0].length + 500)
        (found,) = self.near()
        self.assertEqual((found["piste_ids"], found["name"], found["ref"]), ([way.pk for way in ways], "Bottom", "5"))

    def test_without_a_line_it_is_near_the_start(self):
        Lap.objects.filter(pk=self.run.pk).update(geom=None)
        self.way("Near", (0.015, 0), (0.015, 0.001))  # 1.4 km from the start
        self.way("Far", (0.025, 0), (0.025, 0.001))  # 2.4 km
        self.assertEqual([x["name"] for x in self.near()], ["Near"])

    def test_names(self):
        one = self.way("Twin", (0, 0), (0, 0.002))
        two = self.way("Twin", (0.001, 0.008), (0.001, 0.01), difficulty="advanced")
        nameless = self.chain(None, 2, east=0.002)
        long = self.chain("Long", 20, east=0.003)
        found = {tuple(x["piste_ids"]): (x["name"], x["ref"]) for x in self.near()}
        # Another grade is another piste; unnamed ways that touch are one
        self.assertEqual(
            found,
            {
                (one.pk,): ("Twin", None),
                (two.pk,): ("Twin", None),
                (nameless[0].pk, nameless[1].pk): (None, None),
                tuple(way.pk for way in long): ("Long", None),
            },
        )

    def test_all_ways_of_a_piste_also_those_further_away(self):
        ways = self.chain("Down", 3)
        ways.append(self.way("Down", (0, 0.01), (0.02, 0.01)))  # leads away, 1.9 km
        ways.append(self.way("Down", (0.02, 0.01), (0.03, 0.01)))  # not near at all
        [found] = self.near()
        self.assertEqual(found["piste_ids"], [way.pk for way in ways])

    def test_400_pistes(self):
        for i in range(400):
            self.way(f"Run {i}", (0.00001 * i, 0), (0.00001 * i, 0.002))
        piste_groups.build()
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(len(self.near()), 400)
        self.assertLess(len(queries), 30)

    def gone(self, piste, seen):
        type(piste).objects.filter(pk=piste.pk).update(verified_on=seen)

    def test_all_ways_of_a_gone_piste(self):
        self.gone(self.lift, utc(1, 0))
        ways = [self.way("Old", (0, 0), (0, 0.01)), self.way("Old", (0, 0.01), (0.02, 0.01))]
        ways.append(self.way("Old", (0.02, 0.01), (0.03, 0.01)))  # 2.9 km from the run
        for way in ways:
            self.gone(way, utc(1, 0, month=12, year=2025))
        topology.bump()
        [found] = self.near()
        self.assertEqual(found["piste_ids"], [way.pk for way in ways])
        self.assertEqual(self.add_piste(ways).status_code, 201)

    def test_a_gone_way_the_user_rode_joins_but_is_not_offered(self):
        self.gone(self.lift, utc(1, 0))
        # Two parts near the run, more than 2 km apart; only a gone way joins them
        low = self.way("Long", (0.001, 0), (0.001, 0.001))
        high = self.way("Long", (0.001, 0.03), (0.001, 0.031))
        away = self.way("Long", (0.015, 0.001), (0.015, 0.029))
        self.gone(away, utc(1, 0, year=2020))  # long before the day: only its rider's history holds it
        Lap.objects.filter(pk=self.run.pk).update(geom=LineString((20, 30), (20, 30.031), srid=4326))
        topology.bump()
        self.assertEqual(sorted(x["piste_ids"] for x in self.near()), [[low.pk], [high.pk]])
        PisteRide.objects.create(lap=self.run, piste=away, timestamp=self.run.start_time)
        self.assertEqual([x["piste_ids"] for x in self.near()], [[low.pk, high.pk]])

    def test_gone_ways_elsewhere_are_not_looked_at(self):
        self.gone(self.lift, utc(1, 0))
        near = self.chain("1", 2)
        far = [self.way("1", (0.5 + i * 0.01, 0), (0.5 + i * 0.01, 0.01)) for i in range(20)]  # from 48 km
        for way in (*near, *far):
            self.gone(way, utc(1, 0, month=12, year=2025))
        topology.bump()
        redrawn = (40, 0.6)
        found = gone_parts(self.run.geom, self.run.start_position, ["1"], [], self.run.start_time.date(), redrawn)
        self.assertEqual(sorted(found), [way.pk for way in near])

    def test_a_piste_drawn_again_is_offered_once(self):
        self.gone(self.lift, utc(1, 0))
        old = self.way("Old", (0, 0), (0, 0.01))
        self.gone(old, utc(1, 0, month=12, year=2025))
        new = self.way("Drawn again", (0.0003, 0), (0.0003, 0.01))  # 29 m beside it
        self.gone(new, utc(1, 0))
        for created, names in (
            (utc(1, 0, year=2024), ["Old", "Drawn again"]),  # both were in the map
            (utc(10, 0, month=12, year=2025), ["Drawn again"]),
        ):
            Piste.objects.filter(pk=new.pk).update(created_on=created)
            topology.bump()
            self.assertEqual([x["name"] for x in self.near()], names, created)
        # Ridden on the day, it stays
        PisteRide.objects.create(lap=self.laps[0], piste=old, timestamp=utc(15, 0))
        self.assertEqual([x["name"] for x in self.near()], ["Old", "Drawn again"])

    def test_a_piste_that_is_gone(self):
        seen = utc(1, 0, month=1, year=2025)  # more than 180 days before the day
        gone = self.way("Old", (0, 0), (0, 0.01))
        new = self.way("New", (0.003, 0), (0.003, 0.01))
        Piste.objects.filter(pk=gone.pk).update(verified_on=seen)
        Piste.objects.filter(pk=new.pk).update(verified_on=utc(1, 0))
        self.lift.__class__.objects.update(verified_on=utc(1, 0))
        topology.bump()
        self.assertEqual([x["name"] for x in self.near()], ["New"])
        # Seen shortly before the day: it was there then
        Piste.objects.filter(pk=gone.pk).update(verified_on=utc(1, 0, month=10, year=2025))
        self.assertEqual([x["name"] for x in self.near()], ["Old", "New"])
        # A ride of the day keeps it
        Piste.objects.filter(pk=gone.pk).update(verified_on=seen)
        PisteRide.objects.create(lap=self.laps[0], piste=gone, timestamp=utc(15, 0))
        self.assertEqual([x["name"] for x in self.near()], ["Old", "New"])


class PisteWrites(PisteTestCase):
    def test_add(self):
        ways = self.chain("Down", 3)
        response = self.add_piste(ways[::-1])
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.on_run(), [(way.pk, i) for i, way in enumerate(ways)])
        rows = RideCorrection.objects.order_by("pk")
        self.assertEqual([(row.kind, row.before) for row in rows], [("piste_add", None)] * 3)
        self.assertEqual([row.after["piste"] for row in rows], [way.pk for way in ways])
        self.assertEqual(rows[0].after["lap_index"], 2)
        activity = Activity.objects.get(pk=self.activity.pk)
        self.assertTrue(activity.manually_modified)
        data = response.json()
        self.assertEqual(data["runs"][1]["pistes"][0]["piste_ids"], [way.pk for way in ways])
        self.assertEqual(data["revision"], f"1-{rows.last().pk}")

    def test_a_run_shorter_than_its_ways(self):
        start = self.run.start_time
        Lap.objects.filter(pk=self.run.pk).update(end_time=start + timedelta(seconds=1))
        ways = self.chain("Down", 3)
        self.assertEqual(self.add_piste(ways).status_code, 201)
        self.assertEqual(self.on_run(), [(ways[0].pk, 0), (ways[1].pk, 1), (ways[2].pk, 1)])

    def test_ways_on_the_run_already_are_skipped(self):
        ways = self.chain("Down", 3)
        PisteRide.objects.create(lap=self.run, piste=ways[1], timestamp=self.run.start_time)
        self.assertEqual(self.add_piste(ways).status_code, 201)
        self.assertEqual(sorted(way for way, _ in self.on_run()), [way.pk for way in ways])
        self.assertEqual(RideCorrection.objects.count(), 2)
        before = self.state()
        self.assert_code(self.add_piste(ways[:2]), 422, "already_in_run")
        self.assertEqual(self.state(), before)

    def test_it_counts_as_ridden_at_once(self):
        def seen():
            day = self.client.get(self.url()).json()
            added = [x["piste_ids"] for run in day["runs"][1:] for x in run["pistes"]]
            totals = self.client.get("/api/v1/areas/totals", {"season": "2025-2026"}).json()
            ridden = self.client.get(f"/api/v1/areas/{self.area.pk}/ridden").json()["pistes"]
            nearby = self.client.get("/api/v1/areas/next", {"date": "2026-01-20", "season": "2025-2026"}).json()
            return (
                (day["new"]["pistes"], added),
                (totals["pistes"]["ridden"], len(ridden), [area["pistes"]["ridden"] for area in nearby["areas"]]),
            )

        make_pass(self.user, skiarea=self.area)
        way = self.ways[0]
        piste = Piste.objects.create(
            way=Way.objects.create(osm_id=next(self.numbers)),
            geom=way.geom,
            name="Extra",
            piste_type="downhill",
            piste_difficulty="advanced",  # of the same grade, the unnamed ways it lies on would be its parts
        )
        (new, _), (ridden, listed, ahead) = seen()
        self.assertEqual(self.add_piste([piste]).status_code, 201)
        self.assertEqual(seen(), ((new + 1, [[piste.pk]]), (ridden + 1, listed + 1, [ahead[0] + 1])))

    def test_swap(self):
        ways, other = self.chain("Down", 3), self.chain("Other", 2, east=0.001)
        PisteRide.objects.create(lap=self.run, piste=ways[0], timestamp=self.run.start_time + timedelta(seconds=40))
        PisteRide.objects.create(lap=self.run, piste=ways[1], timestamp=self.run.start_time + timedelta(seconds=90))
        first = list(PisteRide.objects.filter(lap=self.run).order_by("pk").values_list("pk", flat=True))
        response = self.swap(ways[1], other)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.on_run(), [(other[0].pk, 40), (other[1].pk, 41)])
        rows = RideCorrection.objects.order_by("pk")
        self.assertEqual([(row.kind, row.ride_id) for row in rows], [("piste_edit", pk) for pk in first])
        self.assertEqual([row.before["piste"] for row in rows], [ways[0].pk, ways[1].pk])
        self.assertEqual([row.after["piste"] for row in rows], [way.pk for way in other])
        self.assertTrue(Activity.objects.get(pk=self.activity.pk).manually_modified)

    def test_swap_for_more_and_for_fewer_ways(self):
        ways, other = self.chain("Down", 3), self.chain("Other", 1, east=0.001)
        self.assertEqual(self.add_piste(other).status_code, 201)
        self.assertEqual(self.swap(other[0], ways).status_code, 200)
        self.assertEqual(self.on_run(), [(way.pk, i) for i, way in enumerate(ways)])
        self.assertEqual(self.swap(ways[2], other).status_code, 200)
        self.assertEqual(self.on_run(), [(other[0].pk, 0)])
        kinds = list(RideCorrection.objects.order_by("pk").values_list("kind", flat=True))
        self.assertEqual(
            kinds, ["piste_add", "piste_edit", "piste_add", "piste_add", "piste_edit"] + ["piste_delete"] * 2
        )

    def test_swap_for_what_is_there(self):
        ways, other = self.chain("Down", 3), self.chain("Other", 2, east=0.001)
        self.assertEqual(self.add_piste(ways).status_code, 201)
        self.assertEqual(self.add_piste(other).status_code, 201)
        before = self.state()
        self.assert_code(self.swap(ways[0], ways), 422, "already_in_run")
        self.assert_code(self.swap(ways[0], other), 422, "already_in_run")
        self.assertEqual(self.state(), before)
        # Some of its own ways: how an addition to a piste is taken back
        self.assertEqual(self.swap(ways[0], ways[:1]).status_code, 200)
        self.assertEqual(sorted(way for way, _ in self.on_run()), sorted(way.pk for way in [ways[0], *other]))

    def test_the_unlabelled_part_goes_with_its_piste(self):
        ways = [self.way("Down", (0, 0), (0, 0.004)), self.way(None, (0, 0.004), (0, 0.006))]
        other = self.chain("Other", 1, east=0.001)
        [found] = [x for x in self.near() if x["name"] == "Down"]
        self.assertEqual(found["piste_ids"], [way.pk for way in ways])
        self.assertEqual(self.add_piste(ways).status_code, 201)
        self.assertEqual(self.swap(ways[1], other).status_code, 200)
        self.assertEqual([way for way, _ in self.on_run()], [other[0].pk])
        self.assertEqual(self.swap(other[0], ways).status_code, 200)
        self.assertEqual(self.remove_piste(ways[0], run=self.run).status_code, 200)
        self.assertEqual(self.on_run(), [])

    def test_undo_of_a_removal_restores_the_same_ways(self):
        ways = self.chain("Down", 3)
        for way in ways[:2]:
            PisteRide.objects.create(lap=self.run, piste=way, timestamp=self.run.start_time)
        self.assertEqual(self.remove_piste(ways[0], run=self.run).status_code, 200)
        self.assertEqual(self.add_piste(ways[:2]).status_code, 201)
        self.assertEqual([way for way, _ in self.on_run()], [ways[0].pk, ways[1].pk])

    def test_what_cannot_be_added(self):
        down = self.way("Down", (0, 0), (0, 0.01))
        for name, ways in {
            "two pistes": [down, self.way("Other", (0, 0), (0, 0.01))],
            "two unnamed apart": [self.way(None, (0, 0), (0, 0.01)), self.way(None, (0.001, 0), (0.001, 0.01))],
            "a connection": [self.way("Link", (0, 0), (0, 0.01), kind="connection")],
            "a freeride route": [self.way("Route", (0, 0), (0, 0.01), difficulty="freeride")],
            "backcountry": [self.way("Tour", (0, 0), (0, 0.01), piste_grooming="backcountry")],
            "a lift track": [self.way("Sled", (0, 0), (0, 0.01), kind="sled")],
        }.items():
            with self.subTest(name):
                before = self.state()
                self.assert_code(self.add_piste(ways), 422, "not_one_piste")
                self.assert_code(self.swap(self.side, ways, run=self.laps[0]), 422, "not_one_piste")
                self.assertEqual(self.state(), before)

    def test_what_was_taken_off_a_run_can_be_put_back_on_it(self):
        link = self.way("Link", (0, 0), (0, 0.01), kind="connection")
        route = self.way("Route", (0.001, 0), (0.001, 0.01), difficulty="freeride")
        PisteRide.objects.create(lap=self.run, piste=link, timestamp=self.run.start_time)
        self.assertEqual(self.remove_piste(link, run=self.run).status_code, 200)
        # Only on the run it was on
        self.assert_code(self.add_piste([link], run=self.laps[0]), 422, "not_one_piste")
        self.assertEqual(self.add_piste([link]).status_code, 201)
        other = self.way("Down", (0.002, 0), (0.002, 0.01))
        PisteRide.objects.create(lap=self.run, piste=route, timestamp=self.run.start_time)
        self.assertEqual(self.swap(route, [other]).status_code, 200)
        self.assertEqual(self.swap(other, [route]).status_code, 200)

    def test_ids(self):
        ways = self.chain("Down", 2)
        missing = Piste(pk=10**9)
        before = self.state()
        for bad in (missing, Piste(pk=2**70)):
            self.assert_code(self.add_piste([ways[0], bad], revision="9-9"), 404, "not_found")
            self.assert_code(self.swap(self.side, [bad], run=self.laps[0], revision="9-9"), 404, "not_found")
            self.assert_code(self.swap(bad, ways, run=self.laps[0], revision="9-9"), 404, "not_found")
        stranger = User.objects.create_user("v")
        foreign, [foreign_lap] = self.day("Asia/Tokyo", utc(22, 23, 30), utc(23, 0), user=stranger)
        PisteRide.objects.create(lap=foreign_lap, piste=self.side, timestamp=utc(23, 0))
        before = self.state()
        for lap in (foreign_lap, Lap(pk=10**9)):
            self.assert_code(self.add_piste(ways, run=lap), 404, "not_found")
            self.assert_code(self.swap(self.side, ways, run=lap), 404, "not_found")
            self.assert_code(self.client.get(self.url(f"/runs/{lap.pk}/pistes")), 404, "not_found")
        self.assert_code(self.add_piste(ways, activity=foreign, run=foreign_lap), 404, "not_found")
        self.assert_code(self.swap(self.side, ways, activity=foreign, run=foreign_lap), 404, "not_found")
        for count_ in (0, 101):
            self.assert_code(self.add_piste(ways[:1] * count_), 422, "validation_error")
        self.assertEqual(self.state(), before)

    def test_refusals(self):
        ways = self.chain("Down", 2)
        calls = (
            lambda c: self.add_piste(ways, client=c),
            lambda c: self.swap(self.side, ways, client=c, run=self.laps[0]),
        )
        read = lambda c: c.get(self.url(f"/runs/{self.run.pk}/pistes"))
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        before = self.state()
        for call in calls:
            self.assert_code(call(client), 403, "csrf_failed")
        for call in (*calls, read):
            self.assert_code(call(Client()), 401, "not_authenticated")
        with override_settings(PREMIUM_ENABLED=True):
            Activity.objects.filter(pk=self.activity.pk).update(start_time=utc(15, 0, year=2020))
            for call in (*calls, read):
                self.assert_code(call(self.client), 403, "plan_limit")
        Activity.objects.filter(pk=self.activity.pk).update(start_time=utc(14, 23, 30), processed_on=None)
        for call in calls:
            self.assert_code(call(self.client), 409, "day_busy")
        self.assertEqual(self.state(), before)

    def test_a_parse_after_a_piste_write_keeps_the_correction(self):
        self.assertEqual(self.add_piste(self.chain("Down", 2)).status_code, 201)
        before = self.state()
        points = [
            TrackPoint(lat=46.0 + i * 0.0001, lon=7.0, time=utc(14, 23, 30) + timedelta(seconds=10 * i), altitude=1500)
            for i in range(30)
        ]
        track = Track(provider="file", external_id="again", points=points)
        process_track(self.user, track, activity=self.activity, notify=False, notify_admin=False)
        self.assertEqual(self.state(), before)
        # A forced parse replaces the rides; what was corrected stays on record
        process_track(self.user, track, activity=self.activity, force=True, notify=False, notify_admin=False)
        self.assertEqual(list(RideCorrection.objects.values_list("kind", flat=True)), ["piste_add"] * 2)

    def test_random_writes_and_their_undo(self):
        """The inverse writes that the screen sends (``pisteUndo`` in the client) give the ways of before."""
        downs = {name: self.chain(name, 3, east=east) for east, name in enumerate(("Down", "Other", "Third"))}
        extra = [
            self.way("Down", (0, 0.01), (0, 0.012), kind="connection"),
            self.way("Down", (0, 0.012), (0, 0.0125)),  # under 100 m: not offered
            self.way("Other", (1, 0.01), (1, 0.012), kind="connection"),
        ]
        ways = [way for group in downs.values() for way in group] + extra
        by_id = {way.pk: way for way in ways}
        dice = random.Random(389)

        def items():
            (run,) = [run for run in self.get_rides()["runs"] if run["id"] == self.run.pk]
            return [item["piste_ids"] for item in run["pistes"]]

        def ridden():
            return sorted(way for way, _ in self.on_run())

        def item_with(way):
            return next(item for item in items() if way in item)

        def send(response):
            self.assertLess(response.status_code, 300, response.content)

        undone = Counter()
        for step in range(60):
            if step % 12 == 0:
                PisteRide.objects.filter(lap=self.run).delete()
                for way in dice.sample(ways, dice.randint(0, 5)):
                    PisteRide.objects.create(lap=self.run, piste=way, timestamp=self.run.start_time)
            had, before = items(), ridden()
            chosen = dice.choice(list(downs.values()))
            kind = dice.choice(["add", "swap", "remove"] if had else ["add"])
            old = dice.choice(had) if had else []
            if kind == "remove":
                send(self.remove_piste(by_id[old[0]], run=self.run))
                send(self.add_piste([by_id[way] for way in old]))
            else:
                if kind == "add":
                    response = self.add_piste(chosen)
                else:
                    response = self.swap(by_id[old[0]], chosen)
                if response.status_code == 422:
                    self.assertEqual(ridden(), before)
                    continue
                send(response)
                now = item_with(chosen[0].pk)
                kept = [way for way in now if way in before]
                if kind == "add" and not kept:
                    send(self.remove_piste(chosen[0], run=self.run))
                elif kind == "add":
                    send(self.swap(chosen[0], [by_id[way] for way in kept]))
                elif set(kept) <= set(old):
                    send(self.swap(chosen[0], [by_id[way] for way in old]))
                else:
                    continue  # no Undo offered
            self.assertEqual(ridden(), before, (step, kind))
            undone[kind] += 1
        self.assertGreater(min(undone[kind] for kind in ("add", "swap", "remove")), 5, undone)

    def test_one_of_two_writes_with_one_revision(self):
        ways, other = self.chain("Down", 2), self.chain("Other", 1, east=0.001)
        self.assertEqual(self.add_piste(ways, revision="1-0").status_code, 201)
        self.assert_code(self.add_piste(other, revision="1-0"), 409, "day_changed")
        self.assert_code(self.swap(ways[0], other, revision="1-0"), 409, "day_changed")
        self.assertEqual(RideCorrection.objects.count(), 2)

    def test_all_or_nothing(self):
        ways, other = self.chain("Down", 2), self.chain("Other", 2, east=0.001)
        self.assertEqual(self.add_piste(ways).status_code, 201)
        before = self.state()
        for step in ("record", "assign_badges", "schedule_badge_refresh"):
            for write in (lambda: self.add_piste(other), lambda: self.swap(ways[0], other)):
                with self.subTest(step=step), patch(f"activities.ride_edits.{step}") as broken:
                    broken.side_effect = RuntimeError
                    with self.assertLogs("api.errors", "ERROR"):
                        self.assertEqual(write().status_code, 500)
                    self.assertEqual(self.state(), before)

    def test_badges_follow(self):
        ways, other = self.chain("Down", 2), self.chain("Other", 2, east=0.001)
        self.assertEqual(self.add_piste(ways).status_code, 201)
        for write in (lambda: self.add_piste(other), lambda: self.swap(ways[0], other)):
            with transaction.atomic():
                with patch("activities.ride_edits.schedule_badge_refresh") as refresh:
                    with patch("activities.ride_edits.assign_badges") as assign:
                        self.assertLess(write().status_code, 300)
                self.assertEqual((assign.call_count, refresh.call_count), (1, 1))
                transaction.set_rollback(True)


class AtOnce(Days, TransactionTestCase):
    """Parallel transactions on Postgres."""

    def setUp(self):
        self.build()
        self.enable()
        delay = patch("activities.tasks.refresh_badges_task.delay")
        delay.start()
        self.addCleanup(delay.stop)

    def waiting(self):
        with connection.cursor() as cursor:
            # pg_stat_activity is a snapshot per transaction: clear it to see new waiters
            cursor.execute("SELECT pg_stat_clear_snapshot()")
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
            return cursor.fetchone()[0]

    def wait_for(self, condition):
        deadline = time.monotonic() + 20
        while not condition():
            self.assertLess(time.monotonic(), deadline, "timed out")
            time.sleep(0.02)

    def thread(self, call):
        """``call`` with a client of its own, on a connection of its own. ``results`` gets what it returns.

        Make it before the test takes a lock: signing in writes to the user's row and stores a session.
        """
        client = Client()
        client.force_login(self.user)
        results = []

        def run():
            try:
                results.append(call(client))
            finally:
                connections.close_all()

        thread = threading.Thread(target=run, daemon=True)
        thread.results = results
        return thread

    def one_after_the_other(self, *calls):
        """Run the calls at once: each has read and waits when the next starts, the first before it has written."""
        requests = [{**self.body()} for _ in calls]
        threads = [self.thread(lambda client, call=call: call(client, requests[0]["revision"])) for call in calls]
        with transaction.atomic():
            with connection.cursor() as cursor:
                # Reads pass, writes wait
                cursor.execute("LOCK TABLE activities_ridecorrection IN EXCLUSIVE MODE")
            for number, thread in enumerate(threads, 1):
                thread.start()
                self.wait_for(lambda: self.waiting() >= number)
        for thread in threads:
            thread.join(20)
        return [thread.results[0] for thread in threads]

    def outcome(self, response):
        return response.status_code, response.json()["error"]["code"] if response.status_code >= 400 else None

    def test_two_corrections(self):
        writes = {
            "add": lambda c, seen: self.add(client=c, revision=seen),
            "change": lambda c, seen: self.change(self.ride, client=c, revision=seen, uphill=False),
            "remove": lambda c, seen: self.remove(self.ride, client=c, revision=seen),
            "remove piste": lambda c, seen: self.remove_piste(self.ways[0], client=c, revision=seen),
        }
        for name, write in writes.items():
            with self.subTest(name):
                LiftRide.objects.get_or_create(
                    pk=self.ride.pk,
                    defaults={
                        "lap": self.laps[0],
                        "aerialway": self.lift,
                        "uphill": True,
                        "timestamp": utc(14, 23, 40),
                    },
                )
                for ride in self.pistes:
                    ride.save()
                RideCorrection.objects.all().delete()
                first, second = self.one_after_the_other(write, write)
                self.assertLess(first.status_code, 300, first.content)
                self.assertEqual(self.outcome(second), (409, "day_changed"))
                self.assertEqual(RideCorrection.objects.count(), 3 if name == "remove piste" else 1)

    def test_the_old_page_first(self):
        old, new = self.one_after_the_other(
            lambda c, seen: self.old_add(client=c), lambda c, seen: self.add(client=c, revision=seen)
        )
        self.assertEqual(old.status_code, 201)
        self.assertEqual(self.outcome(new), (409, "day_changed"))
        self.assertEqual(RideCorrection.objects.count(), 1)

    def test_the_old_page_second(self):
        new, old = self.one_after_the_other(
            lambda c, seen: self.add(client=c, revision=seen), lambda c, seen: self.old_add(client=c)
        )
        self.assertEqual((new.status_code, old.status_code), (201, 201))
        self.assertEqual(Activity.objects.get(pk=self.activity.pk).num_lift_rides, 3)
        self.assertEqual(RideCorrection.objects.count(), 2)

    def parse(self, force):
        points = [
            TrackPoint(lat=46.0 + i * 0.0001, lon=7.0, time=utc(14, 23, 30) + timedelta(seconds=10 * i), altitude=1500)
            for i in range(30)
        ]
        track = Track(provider="file", external_id="again", points=points)
        activity = Activity.objects.get(pk=self.activity.pk)
        return process_track(self.user, track, activity=activity, force=force, notify=False, notify_admin=False)

    @contextmanager
    def held(self, take):
        """``take()`` runs in a transaction of another connection, which stays open until the block ends."""
        taken, release = threading.Event(), threading.Event()
        failed = []

        def hold():
            try:
                with transaction.atomic():
                    take()
                    taken.set()
                    release.wait(30)
            except Exception as error:
                failed.append(error)
                taken.set()
            finally:
                connections.close_all()

        thread = threading.Thread(target=hold, daemon=True)
        thread.start()
        self.assertTrue(taken.wait(20))
        try:
            yield release
        finally:
            release.set()
            thread.join(20)
        self.assertEqual(failed, [])

    def test_while_the_day_is_parsed_again(self):
        with self.held(lambda: self.parse(force=True)) as release:
            write = self.thread(lambda c: self.add(client=c, revision="1-0"))
            write.start()
            self.wait_for(lambda: self.waiting() >= 1)
            release.set()
            write.join(20)
        self.assertEqual(self.outcome(write.results[0]), (409, "day_changed"))
        self.assertEqual(RideCorrection.objects.count(), 0)

    def test_an_automatic_parse_waits_and_keeps_the_correction(self):
        parse = self.thread(lambda c: self.parse(force=False).version)
        write = self.thread(lambda c: self.add(client=c, revision="1-0"))
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("LOCK TABLE activities_ridecorrection IN EXCLUSIVE MODE")
            write.start()
            self.wait_for(lambda: self.waiting() >= 1)
            parse.start()
            self.wait_for(lambda: self.waiting() >= 2)
        write.join(20)
        parse.join(20)
        self.assertEqual((write.results[0].status_code, parse.results), (201, [1]))
        self.assertTrue(LiftRide.objects.filter(pk=write.results[0].json()["ride_id"]).exists())
        self.assertEqual(RideCorrection.objects.count(), 1)

    def assert_busy_in_time(self, take, *writes):
        before = self.state()
        threads = [self.thread(write) for write in writes]
        with self.held(take):
            for thread in threads:
                start = time.monotonic()
                thread.start()
                thread.join(15)
                self.assertFalse(thread.is_alive(), "still waiting")
                self.assertLess(time.monotonic() - start, 8)
                [response] = thread.results
                self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(self.state(), before)

    def busy_writes(self):
        return (
            lambda c: self.add(client=c, revision="1-0"),
            lambda c: self.remove_piste(self.ways[0], client=c, revision="1-0"),
            lambda c: self.old_add(client=c),
        )

    def test_the_day_is_locked(self):
        take = lambda: Activity.objects.select_for_update().get(pk=self.activity.pk)  # noqa: E731
        self.assert_busy_in_time(take, *self.busy_writes())

    def test_the_user_is_locked(self):
        take = lambda: User.objects.select_for_update().get(pk=self.user.pk)  # noqa: E731
        self.assert_busy_in_time(take, *self.busy_writes())

    def another_day_that_earns_a_badge(self):
        other, [lap] = self.day("Asia/Tokyo", utc(1, 23, 30), utc(2, 0))
        self.lift_ride(lap, utc(1, 23, 40))
        badge = Badge.objects.create(natural_key="AREA:1:LIFTS:100", name="All lifts")
        # A write whose badges put a row on another day: the area badges themselves come after the commit
        writes = patch(
            "activities.ride_edits.assign_badges",
            side_effect=lambda activity: ActivityBadge.objects.create(activity=other, badge=badge),
        )
        writes.start()
        self.addCleanup(writes.stop)
        return other

    def test_another_day_is_locked_when_a_badge_goes_to_it(self):
        """Foreign keys are checked at the commit: the wait, and its timeout, come there."""
        other = self.another_day_that_earns_a_badge()
        take = lambda: Activity.objects.select_for_update().get(pk=other.pk)  # noqa: E731
        self.assert_busy_in_time(take, lambda c: self.add(client=c, revision="1-0"))

    def test_deadlock_with_a_parse_of_another_day(self):
        other = self.another_day_that_earns_a_badge()
        before = self.state()
        write = self.thread(lambda c: self.add(client=c, revision="1-0"))
        with transaction.atomic():
            Activity.objects.select_for_update().get(pk=other.pk)
            write.start()
            self.wait_for(lambda: self.waiting() >= 1)
            # Waits for the day of the correction, which waits for this one
            Activity.objects.select_for_update().get(pk=self.activity.pk)
        write.join(20)
        self.assertEqual(self.outcome(write.results[0]), (409, "day_busy"))
        self.assertEqual(self.state(), before)

    def test_the_cache_of_the_user_is_locked(self):
        """An import of another day of the user holds the version of the user's cached results until its end."""
        completeness_cache.user_version(self.user.pk)
        take = lambda: completeness_cache.bump(self.user.pk)  # noqa: E731
        self.assert_busy_in_time(take, *self.busy_writes())


def tokyo(time_of_day):
    """The UTC instant of a time on the morning of the Tokyo day of ``Days``, as the API writes it."""
    hour, minute = time_of_day.split(":")
    return utc(15, int(hour) - 9, int(minute)) if int(hour) >= 9 else utc(14, int(hour) + 15, int(minute))


class AddedLapTestCase(RideTestCase):
    """The Tokyo morning, recorded from 08:30 to 10:00, with runs at 09:00 and 09:30."""

    def setUp(self):
        super().setUp()
        Activity.objects.filter(pk=self.activity.pk).update(total_elapsed_time=timedelta(minutes=90))
        self.new_way = make_piste(self.area)
        self.new_way.name = "Missed run"
        # Beside the others, so that it is a piste of its own
        x, y = self.new_way.geom.coords[0]
        self.new_way.geom = LineString((x, y + 0.005), (x + 0.01, y + 0.015), srid=4326)
        self.new_way.save()

    def lap_body(self, time="09:15", lifts=None, pistes=None, **fields):
        pistes = [[self.new_way]] if pistes is None else pistes
        return {
            "time": time,
            "lifts": [lift.pk for lift in (lifts or [self.other_lift])],
            "pistes": [{"piste_ids": [way.pk for way in ways]} for ways in pistes],
            "revision": fields.pop("revision", None) or self.revision(),
            **fields,
        }

    def post_lap(self, client=None, activity=None, **fields):
        client = client or self.client
        url = self.url("/laps", activity)
        return client.post(url, json.dumps(self.lap_body(**fields)), content_type="application/json")

    def put_lap(self, at, client=None, **fields):
        client = client or self.client
        return client.put(self.url(f"/laps/{at}"), json.dumps(self.lap_body(**fields)), content_type="application/json")

    def delete_lap(self, at, client=None, revision=None):
        client = client or self.client
        return client.delete(self.url(f"/laps/{at}?revision={revision or self.revision()}"))

    def added(self, **fields):
        response = self.post_lap(**fields)
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def at(self, time_of_day):
        return int(tokyo(time_of_day).timestamp())

    def entries(self, activity=None):
        """[(time it starts, lift ids, piste names)] of the day's page."""
        return [
            (
                datetime.fromisoformat(run["started_at"]),
                [lift["lift_id"] for lift in run["lifts"]],
                sorted(piste["name"] or "" for piste in run["pistes"]),
            )
            for run in self.get("", activity=activity)["runs"]
        ]


class AddedLaps(AddedLapTestCase):
    def test_before_the_start_in_a_gap_and_after_the_end(self):
        run_one = (tokyo("08:40"), [self.lift.pk], ["", "Long run"])
        lap = ([self.other_lift.pk], ["Missed run"])
        for time_of_day, place in (("08:10", 0), ("08:50", 0), ("09:15", 1), ("09:45", 1), ("10:30", 1)):
            with self.subTest(time=time_of_day):
                data = self.added(time=time_of_day)
                expected = [run_one]
                expected.insert(place, (tokyo(time_of_day), *lap))
                if time_of_day == "08:50":
                    # Later than the lift before the run: the run shows its own start
                    expected[1] = (tokyo("09:00"), *run_one[1:])
                self.assertEqual(self.entries(), expected)
                (added,) = data["laps"]
                self.assertEqual(added["at"], self.at(time_of_day))
                self.assertEqual([lift["lift_id"] for lift in added["lifts"]], [self.other_lift.pk])
                self.assertEqual([piste["name"] for piste in added["pistes"]], ["Missed run"])
                self.assertTrue(added["lifts"][0]["corrected"])
                # The runs don't hold its rides
                ids = [lift["ride_id"] for run in data["runs"] for lift in run["lifts"]]
                self.assertEqual(ids, [self.ride.pk])
                names = [piste["name"] for run in data["runs"] for piste in run["pistes"]]
                self.assertNotIn("Missed run", names)
                self.assertEqual(self.delete_lap(added["at"]).status_code, 200)

    def test_its_rides_lie_in_the_minute_lifts_first_and_are_logged(self):
        self.added(lifts=[self.lift, self.other_lift], pistes=[[self.new_way], [self.ways[0]]])
        minute = tokyo("09:15")
        lifts = LiftRide.objects.filter(lap=self.laps[1]).order_by("timestamp")
        pistes = PisteRide.objects.filter(lap=self.laps[1]).order_by("timestamp")
        self.assertEqual([ride.aerialway_id for ride in lifts], [self.lift.pk, self.other_lift.pk])
        self.assertEqual([ride.piste_id for ride in pistes], [self.new_way.pk, self.ways[0].pk])
        times = [ride.timestamp for ride in [*lifts, *pistes]]
        self.assertEqual(times, [minute + timedelta(seconds=15 * index) for index in range(4)])
        kinds = Counter(RideCorrection.objects.values_list("kind", flat=True))
        self.assertEqual(kinds, {"lift_add": 2, "piste_add": 2})
        self.assertEqual(Lap.objects.filter(activity=self.activity).count(), 2)

    def test_beside_a_lift_of_the_recording_in_the_same_gap(self):
        self.lift_ride(self.laps[1], tokyo("09:20"))
        run_one = (tokyo("08:40"), [self.lift.pk], ["", "Long run"])
        lap = ([self.other_lift.pk], ["Missed run"])
        data = self.added(time="09:15")
        self.assertEqual(self.entries(), [run_one, (tokyo("09:15"), *lap), (tokyo("09:20"), [self.lift.pk], [])])
        self.assertEqual(self.delete_lap(data["laps"][0]["at"]).status_code, 200)
        # Later than the recorded lift: the run can't stand after it with that lift's time
        self.added(time="09:25")
        self.assertEqual(self.entries(), [run_one, (tokyo("09:25"), *lap), (tokyo("09:30"), [self.lift.pk], [])])

    def test_two_in_one_gap_are_two_entries(self):
        self.added(time="09:20")
        data = self.added(time="09:10", lifts=[self.lift])
        self.assertEqual([lap["at"] for lap in data["laps"]], [self.at("09:10"), self.at("09:20")])
        self.assertEqual([start for start, *_ in self.entries()][1:], [tokyo("09:10"), tokyo("09:20")])

    def test_lifts_after_the_last_run_and_a_lap_after_them(self):
        self.lift_ride(self.laps[1], tokyo("09:50"))
        self.added(time="09:40")
        starts = [start for start, *_ in self.entries()]
        self.assertEqual(starts, [tokyo("08:40"), tokyo("09:40"), tokyo("09:50")])

    def test_a_day_without_an_added_lap_is_as_before(self):
        """Lifts outside the run without a piste, and pistes within it, make no lap."""
        self.lift_ride(self.laps[1], tokyo("09:20"))
        self.lift_ride(self.laps[1], tokyo("09:50"))
        # Also a piste outside the run that the user didn't add
        stray = PisteRide.objects.create(lap=self.laps[1], piste=self.new_way, timestamp=tokyo("09:20"))
        self.assertEqual(self.get()["laps"], [])
        stray.delete()
        self.assertEqual([len(run["lifts"]) for run in self.get()["runs"]], [1, 2])
        self.assertEqual(
            self.entries(),
            [
                (tokyo("08:40"), [self.lift.pk], ["", "Long run"]),
                (tokyo("09:20"), [self.lift.pk], []),
                (tokyo("09:50"), [self.lift.pk], []),
            ],
        )

    def test_without_pistes_the_lifts_stand_with_the_run(self):
        data = self.added(pistes=[])
        self.assertEqual(data["laps"], [])
        self.assertEqual([lift["at"] for lift in data["runs"][1]["lifts"]], ["2026-01-15T00:15:00Z"])
        self.assertEqual(self.entries()[1], (tokyo("09:15"), [self.other_lift.pk], []))
        self.assert_error(self.delete_lap(self.at("09:15")), 404, "not_found")

    def test_figures(self):
        def figures():
            day = self.get("")
            row = self.client.get("/api/v1/days").json()["items"][0]
            unchanged = {key: day[key] for key in ("descent", "distance", "longest_run", "started_at", "ended_at")}
            return day, row, unchanged, self.client.get(self.url("/map")).json()["track"]

        _, row, unchanged, track = figures()
        with patch.object(ride_edits, "assign_badges", wraps=ride_edits.assign_badges) as badges:
            self.added(time="08:10", lifts=[self.other_lift], pistes=[[self.new_way], self.ways])
        badges.assert_called_once()
        day, after_row, after_unchanged, after_track = figures()
        self.assertEqual((after_unchanged, after_track), (unchanged, track))
        self.assertEqual((after_row["lift_rides"], row["lift_rides"]), (2, 1))
        self.assertEqual(Activity.objects.get(pk=self.activity.pk).num_lift_rides, 2)
        self.assertEqual(day["new"]["lifts"], 2)
        self.assertEqual(day["area_lifts"]["ridden"], 2)
        # The piste that was skied first on the missed lap is new there, and no longer on the run
        lap, run = day["runs"][0], day["runs"][1]
        new = {piste["name"]: piste["is_new_ever"] for piste in lap["pistes"]}
        self.assertEqual(new, {"Missed run": True, "Long run": True})
        self.assertEqual([piste["is_new_ever"] for piste in run["pistes"] if piste["name"] == "Long run"], [False])
        self.assertIn("2 lift rides", summary_mail.build(Activity.objects.get(pk=self.activity.pk), "a@b.test").body)

    def test_a_piste_on_the_added_lap_and_swapped_on_the_run(self):
        self.change_the_piste_of_the_run("swap")

    def test_a_piste_on_the_added_lap_and_removed_from_the_run(self):
        self.change_the_piste_of_the_run("remove")

    def change_the_piste_of_the_run(self, change):
        data = self.added(time="08:10", pistes=[[self.ways[0]]])
        names = [sorted(entry[2]) for entry in self.entries()]
        self.assertEqual(names, [["Long run"], ["", "Long run"]])
        lap_rides = data["laps"][0]["pistes"][0]["ride_ids"]
        url = self.url(f"/runs/{self.laps[0].pk}/pistes/{self.ways[0].pk}")
        if change == "swap":
            body = {"piste_ids": [self.new_way.pk], "revision": self.revision()}
            response = self.client.put(url, json.dumps(body), content_type="application/json")
        else:
            response = self.client.delete(f"{url}?revision={self.revision()}")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["laps"][0]["pistes"][0]["ride_ids"], lap_rides)
        self.assertNotIn("Long run", [piste["name"] for piste in response.json()["runs"][0]["pistes"]])
        # The run has it no longer: it can be added to the run again, although the lap has it
        body = {"run_id": self.laps[0].pk, "piste_ids": [self.ways[0].pk], "revision": self.revision()}
        response = self.client.post(self.url("/rides/pistes"), json.dumps(body), content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        # Removing the lap leaves the run's
        response = self.delete_lap(self.at("08:10"))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("Long run", [piste["name"] for piste in response.json()["runs"][0]["pistes"]])
        self.assertEqual(response.json()["laps"], [])

    def pistes_stamped(self, *times):
        """The new piste's ways as rides of the second run at the times, logged as added to the run."""
        rides = [PisteRide.objects.create(lap=self.laps[1], piste=self.new_way, timestamp=at) for at in times]
        for ride in rides:
            RideCorrection.objects.create(activity=self.activity, kind="piste_add", ride_id=ride.pk, activity_version=1)
        return rides

    def test_a_swap_near_the_end_of_a_run_stays_within_it(self):
        ways = [make_piste(self.area) for _ in range(3)]
        x, y = ways[0].geom.coords[0]
        for way in ways:
            way.name, way.geom = "Three ways", LineString((x, y + 0.03), (x + 0.01, y + 0.04), srid=4326)
            way.save()
        end = tokyo("09:35")
        PisteRide.objects.create(lap=self.laps[1], piste=self.new_way, timestamp=end - timedelta(seconds=1))
        body = {"piste_ids": [way.pk for way in ways], "revision": self.revision()}
        url = self.url(f"/runs/{self.laps[1].pk}/pistes/{self.new_way.pk}")
        response = self.client.put(url, json.dumps(body), content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        times = list(PisteRide.objects.filter(piste__in=ways).values_list("timestamp", flat=True))
        self.assertEqual(sorted(times), [end - timedelta(seconds=1), end, end])
        self.assertEqual(response.json()["laps"], [])
        url = self.url(f"/runs/{self.laps[1].pk}/pistes/{ways[0].pk}?revision={self.revision()}")
        response = self.client.delete(url)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(PisteRide.objects.filter(piste__in=ways).exists())

    def test_ways_stored_past_the_end_of_a_run_are_the_runs(self):
        # The run's end at the end of a minute: what is past it can be in the next one
        Lap.objects.filter(pk=self.laps[1].pk).update(end_time=tokyo("09:35") + timedelta(seconds=59))
        for seconds in (59, 60):
            with self.subTest(seconds=seconds):
                end = tokyo("09:35") + timedelta(seconds=seconds)
                rides = self.pistes_stamped(end - timedelta(seconds=1), end, end + timedelta(seconds=1))
                data = self.get()
                self.assertEqual(data["laps"], [])
                self.assertEqual(data["runs"][1]["pistes"][0]["ride_ids"], [ride.pk for ride in rides])
                self.assertEqual(self.entries()[1][2], ["Missed run"])
                self.assert_error(self.delete_lap(self.at("09:36")), 404, "not_found")
                url = self.url(f"/runs/{self.laps[1].pk}/pistes/{self.new_way.pk}?revision={self.revision()}")
                self.assertEqual(self.client.delete(url).status_code, 200)
                self.assertFalse(PisteRide.objects.filter(piste=self.new_way).exists())

    def test_no_lift_goes_into_the_minute_of_an_added_lap(self):
        recorded = self.lift_ride(self.laps[1], tokyo("09:25"))
        self.added(time="09:15")
        before = self.state()
        self.assert_error(self.change(recorded, time="09:15"), 422, "no_room")
        self.assert_error(self.add(time="09:15"), 422, "no_room")
        response = self.old_add(time_of_day="09:15")
        self.assertEqual(response.status_code, 400, response.content)
        body = json.dumps({"timestamp": "09:15"})
        response = self.client.patch(f"/api/lift-ride/{recorded.pk}/", body, content_type="application/json")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(self.state(), before)
        # The lap's own lift can be changed where it is
        added = LiftRide.objects.get(lap=self.laps[1], aerialway=self.other_lift)
        response = self.change(added, lift_id=self.lift.pk, time="09:15")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([lift["lift_id"] for lift in response.json()["laps"][0]["lifts"]], [self.lift.pk])
        self.assertEqual(self.delete_lap(self.at("09:15")).status_code, 200)

    def test_the_run_swaps_to_a_piste_of_the_added_lap(self):
        self.added(time="09:15", pistes=[[self.new_way]])
        # The lap is stored on the second run: that run can still get the piste
        body = {"run_id": self.laps[1].pk, "piste_ids": [self.new_way.pk], "revision": self.revision()}
        response = self.client.post(self.url("/rides/pistes"), json.dumps(body), content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(len(response.json()["runs"][1]["pistes"]), 1)
        self.assertEqual(len(response.json()["laps"][0]["pistes"]), 1)

    def test_all_or_nothing(self):
        data = self.added(time="09:15")
        before = self.state()
        unrelated = [self.new_way, self.side]
        self.assert_error(self.post_lap(time="09:20", pistes=[[self.ways[0]], unrelated]), 422, "not_one_piste")
        at = data["laps"][0]["at"]
        self.assert_error(self.put_lap(at, time="09:20", pistes=[unrelated]), 422, "not_one_piste")
        self.assert_error(self.put_lap(at, time="09:02"), 422, "no_room")
        self.assertEqual(self.state(), before)

    def test_two_writes_with_one_revision(self):
        revision = self.revision()
        self.added(time="09:15", revision=revision)
        before = self.state()
        self.assert_error(self.post_lap(time="09:20", revision=revision), 409, "day_changed")
        self.assert_error(self.put_lap(self.at("09:15"), revision=revision), 409, "day_changed")
        self.assert_error(self.delete_lap(self.at("09:15"), revision=revision), 409, "day_changed")
        self.assertEqual(self.state(), before)

    def test_removed_and_added_again_or_changed_and_back(self):
        def shown():
            day = self.get("")
            day["badges"] = sorted(badge["name"] for badge in day["badges"])
            laps = [
                (lap["at"], [lift["lift_id"] for lift in lap["lifts"]], [p["piste_ids"] for p in lap["pistes"]])
                for lap in self.get()["laps"]
            ]
            return day, laps

        self.added(time="09:15")
        first = shown()
        self.assertEqual(self.delete_lap(self.at("09:15")).status_code, 200)
        self.assertNotEqual(shown(), first)
        self.added(time="09:15")
        self.assertEqual(shown(), first)

        response = self.put_lap(self.at("09:15"), time="08:10", lifts=[self.lift], pistes=[[self.ways[0]]])
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([lap["at"] for lap in response.json()["laps"]], [self.at("08:10")])
        self.assertEqual(self.put_lap(self.at("08:10"), time="09:15").status_code, 200)
        self.assertEqual(shown(), first)
        # The same minute again
        self.assertEqual(self.put_lap(self.at("09:15"), time="09:15").status_code, 200)
        self.assertEqual(shown(), first)

    def test_only_a_lap_added_by_hand_is_changed(self):
        self.added(time="09:15")
        at = self.at("09:15")
        # One of its rides is not from the log
        foreign = self.lift_ride(self.laps[1], tokyo("09:15") + timedelta(seconds=50))
        before = self.state()
        for minute in (at, at + 1, at + 60, self.at("09:00"), self.at("08:40"), 10**15, 253402300740):
            with self.subTest(at=minute):
                self.assert_error(self.put_lap(minute, time="09:20"), 404, "not_found")
                self.assert_error(self.delete_lap(minute), 404, "not_found")
        self.assertEqual(self.state(), before)
        foreign.delete()
        self.assertEqual(self.delete_lap(at).status_code, 200)

    def test_no_room(self):
        other, _ = self.day("Asia/Tokyo", utc(14, 22), utc(14, 22, 10))  # 07:00 to 08:00
        self.lift_ride(self.laps[1], tokyo("09:20") + timedelta(seconds=30))
        before = self.state()
        for time_of_day in (
            "09:00",
            "09:03",
            "09:05",  # the run ends at its first second
            "08:40",  # a lift ride
            "09:20",  # a ride later in the minute
            "07:30",  # another recording
            "08:00",  # its last minute
        ):
            with self.subTest(time=time_of_day):
                self.assert_error(self.post_lap(time=time_of_day), 422, "no_room")
        self.assertEqual(self.state(), before)
        for time_of_day in ("08:59", "09:06", "08:01"):
            with self.subTest(time=time_of_day):
                self.added(time=time_of_day)

    def test_a_piste_ride_alone_takes_the_minute(self):
        PisteRide.objects.create(lap=self.laps[1], piste=self.side, timestamp=tokyo("09:20"))
        self.assert_error(self.post_lap(time="09:20"), 422, "no_room")

    def test_a_day_without_a_run(self):
        empty, _ = self.day("Asia/Tokyo", utc(18, 0))
        self.assert_error(self.post_lap(activity=empty, time="10:00"), 422, "no_room")

    def test_other_time_zones_and_past_midnight(self):
        cases = (
            # zone, start of the recording (UTC), of the run, {time of day: instant}
            ("America/Vancouver", utc(20, 17), utc(20, 17, 30), {"08:00": utc(20, 16), "11:00": utc(20, 19)}),
            (
                "Europe/Zurich",  # 23:00 to 01:00
                utc(22, 22),
                utc(22, 22, 20),
                {"23:40": utc(22, 22, 40), "00:30": utc(22, 23, 30), "22:00": utc(22, 21), "01:30": utc(23, 0, 30)},
            ),
        )
        for zone, start, run, times in cases:
            activity, _ = self.day(zone, start, run)
            Activity.objects.filter(pk=activity.pk).update(total_elapsed_time=timedelta(hours=2))
            for time_of_day, instant in times.items():
                with self.subTest(zone=zone, time=time_of_day):
                    response = self.post_lap(activity=activity, time=time_of_day, revision=self.revision(activity))
                    self.assertEqual(response.status_code, 201, response.content)
                    self.assertIn(int(instant.timestamp()), [lap["at"] for lap in response.json()["laps"]])

    def test_input(self):
        for fields in (
            {"time": "9:15"},
            {"time": "09:15:00"},
            {"lifts": []},
            {"pistes": [[]]},
            {"pistes": [[self.new_way]] * 11},
        ):
            with self.subTest(fields=fields):
                body = {**self.lap_body(), **self.lap_body(**{k: v for k, v in fields.items() if k == "pistes"})}
                body.update({key: value for key, value in fields.items() if key != "pistes"})
                response = self.client.post(self.url("/laps"), json.dumps(body), content_type="application/json")
                self.assert_error(response, 422, "validation_error")
        four = self.lap_body(lifts=[self.lift] * 4)
        response = self.client.post(self.url("/laps"), json.dumps(four), content_type="application/json")
        self.assert_error(response, 422, "validation_error")
        for body in (
            {**self.lap_body(), "lifts": [10**9]},
            {**self.lap_body(), "pistes": [{"piste_ids": [10**9]}]},
        ):
            response = self.client.post(self.url("/laps"), json.dumps(body), content_type="application/json")
            self.assert_error(response, 404, "not_found")

    def test_who_may(self):
        self.added(time="09:15")
        at = self.at("09:15")
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        other = Client()
        stranger = User.objects.create_user("v")
        other.force_login(stranger)
        calls = (
            lambda client: self.post_lap(client, time="09:20"),
            lambda client: self.put_lap(at, client, time="09:20"),
            lambda client: self.delete_lap(at, client),
        )
        before = self.state()
        for call in calls:
            self.assert_error(call(csrf), 403, "csrf_failed")
            self.assert_error(call(Client()), 401, "not_authenticated")
            with override_settings(NEW_CLIENT_USER_IDS=frozenset({self.user.pk, stranger.pk})):
                self.assert_error(call(other), 404, "not_found")
        pistes = self.url(f"/lifts/{self.lift.pk}/pistes")
        self.assert_error(Client().get(pistes), 401, "not_authenticated")
        self.assert_error(self.client.get(self.url("/lifts/999999999/pistes")), 404, "not_found")
        with override_settings(PREMIUM_ENABLED=True):
            for call in calls:
                self.assert_error(call(self.client), 403, "plan_limit")
            self.assert_error(self.client.get(pistes), 403, "plan_limit")
        self.assertEqual(self.state(), before)

    def test_queries_do_not_grow_with_the_laps(self):
        def queries(path):
            with CaptureQueriesContext(connection) as captured:
                self.get(path)
            return len(captured)

        def both():
            queries("/rides"), queries("")  # fills the caches
            return queries("/rides"), queries("")

        self.added(time="09:15")
        before = both()
        for time_of_day in ("08:10", "09:20", "10:30"):
            self.added(time=time_of_day)
        self.assertEqual(both(), before)

    def test_pistes_of_a_lift(self):
        data = self.get(f"/lifts/{self.lift.pk}/pistes")
        # The lift arrives at its second station, where these start; nearest first
        self.assertIn([self.new_way.pk], [item["piste_ids"] for item in data])
        self.assertEqual(set(data[0]), {"piste_ids", "name", "ref", "difficulty", "place", "length", "metres"})
        self.assertEqual([item["metres"] for item in data], sorted(item["metres"] for item in data))
        self.assertEqual(data[0]["metres"], 0)
        x, y = self.lift.station_nodes.order_by("-pk").first().node.geom.coords
        way = Way.objects.create(osm_id=10**12)
        far = Piste.objects.create(
            way=way,
            geom=LineString((x, y + 0.01), (x, y + 0.015), srid=4326),  # 1.1 km from the top
            piste_type="downhill",
            name="Far",
        )
        Piste.objects.create(
            way=Way.objects.create(osm_id=10**12 + 1),
            geom=LineString((x, y + 0.03), (x, y + 0.035), srid=4326),  # 3.3 km
            piste_type="downhill",
            name="Too far",
        )
        data = self.get(f"/lifts/{self.lift.pk}/pistes")
        self.assertEqual(data[-1]["piste_ids"], [far.pk])
        self.assertTrue(1000 < data[-1]["metres"] < 1200, data[-1])
        self.assertNotIn("Too far", [item["name"] for item in data])
        self.lift.station_nodes.clear()
        self.assertEqual(self.get(f"/lifts/{self.lift.pk}/pistes"), [])
