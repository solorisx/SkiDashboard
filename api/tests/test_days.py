"""The days API over HTTP, on parsed synthetic ski days."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon
from django.core.cache import cache
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from activities.sources import ensure_source
from activities.activity_parser import process_track
from activities.badges import BADGE_CONFIGS, is_retired
from activities.days import area_lifts, day_rides
from activities.models import Activity, ActivityBadge, Badge, IgnoredSource, Lap, LiftRide, PisteRide
from activities.ride_edits import Busy
from activities.tests.regression import resort, tracks
from api.base import Scope
from core.models import UserProfile
from core.premium import get_current_season_label, grant_premium
from cost.models import SeasonPass
from osm import history
from osm.models import Aerialway, Node, Piste, SkiArea, Station, Way, WayNode

from .support import make_activity, make_area, make_lap
from .test_areas import make_covered_area, make_lift, make_piste, ride, piste_groups_queued


class DaysTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cache.clear()
        resort.build_resort()
        cls.user = User.objects.create_user("u")
        UserProfile.objects.create(user=cls.user, timezone="Europe/Zurich")

    def setUp(self):
        cache.clear()
        self.client.force_login(self.user)
        enabled = override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({self.user.pk}))
        enabled.enable()
        self.addCleanup(enabled.disable)

    def ride(self, start, name):
        """Parse the synthetic day ``name`` as if it had started at ``start``."""
        track = tracks.day(name)
        shift = start - tracks.START
        points = [replace(point, time=point.time + shift) for point in track.points]
        track = replace(track, external_id=f"{start.isoformat()} {name}", points=points)
        return process_track(self.user, track, notify=False, notify_admin=False)

    def get(self, url, status=200, **params):
        response = self.client.get(f"/api/v1{url}", params)
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def day(self, activity, status=200):
        return self.get(f"/days/{activity.pk}", status)

    def queries(self, url):
        with CaptureQueriesContext(connection) as captured:
            self.get(url)
        return len(captured)


def on(year, month, day, hour=8, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


def summary(data):
    """[(lift names, piste names)] of the runs."""
    return [([x["name"] for x in r["lifts"]], [x["name"] for x in r["pistes"]]) for r in data["runs"]]


def flags(data, flag="is_new_ever"):
    return [([x[flag] for x in r["lifts"]], [x[flag] for x in r["pistes"]]) for r in data["runs"]]


class ParsedDays(DaysTestCase):
    def test_one_day(self):
        activity = self.ride(on(2026, 1, 15), "gondola_and_chair")
        area = SkiArea.objects.get(name="Fictive Peak")
        SeasonPass.objects.create(
            user=self.user, skiarea=area, valid_from="2025-11-01", valid_until="2026-04-30", price=100
        )
        ActivityBadge.objects.filter(activity=activity).delete()
        for key, name, rarity in (("AREA:1:b", "Bronze one", "bronze"), ("AREA:1:g", "Gold one", "gold")):
            badge = Badge.objects.create(natural_key=key, name=name, rarity=rarity)
            ActivityBadge.objects.create(activity=activity, badge=badge)

        data = self.day(activity)

        self.assertEqual(
            summary(data),
            [(["Alpha Gondola"], ["Ridge Traverse"]), (["Bravo East"], ["Bravo Red", "Bravo Blue"])],
        )
        self.assertEqual(flags(data), [([True], [True]), ([True], [True, True])])
        self.assertEqual(flags(data, "is_new_season"), flags(data))
        self.assertTrue(all(lift["recorded"] for run in data["runs"] for lift in run["lifts"]))
        self.assertEqual(data["new"], {"lifts": 2, "pistes": 3})
        self.assertEqual(data["new_in_season"], {"lifts": 2, "pistes": 3})
        self.assertEqual(
            (data["date"], data["season"], data["time_zone"]), ("2026-01-15", "2025-2026", "Europe/Zurich")
        )
        self.assertEqual(data["area"], {"id": area.pk, "name": "Fictive Peak"})
        self.assertEqual(data["other_areas"], [])
        self.assertEqual(data["lift_rides"], 2)
        self.assertEqual(
            [(badge["name"], badge["rarity"]) for badge in data["badges"]],
            [("Gold one", "gold"), ("Bronze one", "bronze")],
        )
        self.assertEqual(data["season_pass"], "Fictive Peak")
        self.assertEqual((data["processed"], data["corrected"], data["strava_url"]), (True, False, None))
        self.assertIsNone(data["uncovered_start"])
        self.assertLess(data["started_at"], data["ended_at"])
        self.assertLess(data["runs"][0]["started_at"], data["runs"][1]["started_at"])
        self.assertNotRegex(str(data), "speed|heart|calories")

        row = self.get("/days")["items"][0]
        self.assertEqual(row, {key: data[key] for key in row})
        self.assertEqual(
            set(row), {"id", "date", "season", "area", "processed", "lift_rides", "descent", "new", "device"}
        )

        lines = self.get(f"/days/{activity.pk}/map")
        self.assertEqual(len(lines["track"]), 1)
        self.assertEqual(
            {x["id"] for x in lines["lifts"]}, set(LiftRide.objects.values_list("aerialway_id", flat=True))
        )
        self.assertEqual({x["id"] for x in lines["pistes"]}, set(PisteRide.objects.values_list("piste_id", flat=True)))
        self.assertTrue(all(len(x["coordinates"]) >= 2 for x in lines["lifts"] + lines["pistes"]))
        self.assertEqual({x["difficulty"] for x in lines["pistes"]}, {None})  # the resort's ways have none

    def test_the_map_gives_each_way_its_own_grade(self):
        activity = self.ride(on(2026, 1, 15), "gondola_and_chair")
        Piste.objects.filter(name="Bravo Red").update(piste_difficulty="advanced")
        Piste.objects.filter(name="Bravo Blue").update(piste_difficulty="easy")
        ids = dict(Piste.objects.values_list("name", "pk"))

        grades = {x["id"]: x["difficulty"] for x in self.get(f"/days/{activity.pk}/map")["pistes"]}

        self.assertEqual((grades[ids["Bravo Red"]], grades[ids["Bravo Blue"]]), ("advanced", "easy"))

    def test_two_areas(self):
        activity = self.ride(on(2026, 1, 15), "two_areas")
        data = self.day(activity)
        self.assertEqual(data["area"]["name"], "Fictive Peak")
        self.assertEqual([x["name"] for x in data["other_areas"]], ["Fictive Far"])
        self.assertEqual(len(self.get(f"/days/{activity.pk}/map")["track"]), 2)

    def test_of_nested_areas_the_smallest(self):
        far = SkiArea.objects.get(name="Fictive Far")
        around = MultiPolygon(far.geom.envelope.buffer(0.005), srid=4326)
        SkiArea.objects.create(osm_id=1, name="Around Far", geom=around)
        activity = self.ride(on(2026, 1, 15), "two_areas")
        self.assertEqual([x["name"] for x in self.day(activity)["other_areas"]], ["Fictive Far"])

    def test_older_day_imported_later_takes_over(self):
        newer = self.ride(on(2026, 1, 20), "gondola_and_chair")
        self.assertEqual(self.day(newer)["new"], {"lifts": 2, "pistes": 3})
        older = self.ride(on(2025, 1, 20), "gondola_and_chair")
        data = self.day(newer)
        self.assertEqual(data["new"], {"lifts": 0, "pistes": 0})
        self.assertEqual(data["new_in_season"], {"lifts": 2, "pistes": 3})
        self.assertEqual(self.day(older)["new"], {"lifts": 2, "pistes": 3})

    def test_copied_lift_and_recut_piste_are_not_new(self):
        self.ride(on(2026, 1, 20), "same_lift_twice")
        old = Aerialway.objects.get(name="Alpha Gondola")
        way = Way.objects.create(osm_id=1)
        for way_node in WayNode.objects.filter(way=old.way):
            WayNode.objects.create(way=way, node=way_node.node, sequence=way_node.sequence)
        copy = Aerialway.objects.create(
            way=way,
            aerialway="gondola",
            name=old.name,
            bottom_station=old.bottom_station,
            top_station=old.top_station,
        )
        copy.station_nodes.set(old.station_nodes.all())
        upper = Piste.objects.get(name="Alpha Upper")
        # A second way over part of it: what was ridden before stays more than half of the piste
        Piste.objects.create(
            way=Way.objects.create(osm_id=2),
            name=upper.name,
            piste_type="downhill",
            geom=LineString(upper.geom.coords[:2], srid=4326),
        )
        later = self.ride(on(2026, 1, 25), "same_lift_twice")
        self.assertGreater(PisteRide.objects.filter(lap__activity=later, piste__name=upper.name).count(), 2)
        self.assertEqual(self.day(later)["new"], {"lifts": 0, "pistes": 0})

    def test_a_chain_without_gps_is_not_recorded(self):
        lift = Aerialway.objects.get(name="Echo Chair")
        for point, value in (("echo_bottom", "bottom"), ("echo_top", "top")):
            lon, lat = resort.lonlat(*resort.xy(point))
            node = next(n for n in Node.objects.all() if abs(n.geom.x - lon) < 1e-7 and abs(n.geom.y - lat) < 1e-7)
            lift.station_nodes.add(Station.objects.create(node=node, name=point, station=value, altitude=0))
        legs = [tracks.pause(), tracks.run("Bravo Red"), tracks.pause(), tracks.gap(290)]
        legs += [tracks.pause(), tracks.run("Echo Run"), tracks.pause()]
        tracks.DAYS["chain"] = legs
        self.addCleanup(tracks.DAYS.pop, "chain")
        activity = self.ride(on(2026, 1, 15), "chain")
        data = self.day(activity)
        lifts = [(x["name"], x["recorded"]) for run in data["runs"] for x in run["lifts"]]
        self.assertEqual(lifts, [("Bravo East", False), ("Bravo East", False), ("Echo Chair", False)])

        # The first one brought the skier to the first run: of the twins that end there, the one with the lower id
        east = Aerialway.objects.get(name="Bravo East")
        self.assertLess(east.pk, Aerialway.objects.get(name="Bravo West").pk)
        first = {"lift_id": east.pk, "name": "Bravo East", "type": "chair_lift", "recorded": False}
        self.assertEqual(data["runs"][0]["lifts"], [{**first, "is_new_ever": True, "is_new_season": True}])
        self.assertEqual(data["runs"][0]["started_at"], data["started_at"])
        ride = LiftRide.objects.filter(lap__activity=activity).order_by("timestamp").first()
        self.assertEqual(ride.timestamp, activity.start_time)
        # Nothing is added to the day for it
        self.assertEqual(data["distance"], sum(Lap.objects.values_list("total_distance", flat=True)))
        length = datetime.fromisoformat(data["ended_at"]) - datetime.fromisoformat(data["started_at"])
        self.assertEqual(length, activity.total_elapsed_time)

    def test_lifts_before_the_first_and_after_the_last_run(self):
        down = tracks.run("Alpha Upper"), tracks.run("Alpha Valley")
        legs = [tracks.pause(), *down, tracks.pause(), tracks.lift("Alpha Gondola"), tracks.pause()]
        tracks.DAYS["edges"] = legs
        self.addCleanup(tracks.DAYS.pop, "edges")
        activity = self.ride(on(2026, 1, 15), "edges")

        data = self.day(activity)

        pistes = ["Alpha Upper", "Alpha Valley"]
        self.assertEqual(summary(data), [(["Alpha Gondola"], pistes), (["Alpha Gondola"], [])])
        self.assertEqual([x["recorded"] for run in data["runs"] for x in run["lifts"]], [False, True])
        self.assertEqual(flags(data), [([True], [True, True]), ([False], [])])
        self.assertEqual((data["lift_rides"], data["new"]["lifts"]), (2, 1))
        self.assertEqual(data["runs"][0]["started_at"], data["started_at"])
        self.assertGreater(data["runs"][1]["started_at"], data["runs"][0]["started_at"])
        lap = Lap.objects.get(activity=activity)
        self.assertEqual(datetime.fromisoformat(data["runs"][1]["started_at"]), lap.end_time)
        self.assertEqual(data["distance"], lap.total_distance)

    def test_excluded_lift_type(self):
        UserProfile.objects.filter(user=self.user).update(excluded_lift_types=["chair_lift"])
        data = self.day(self.ride(on(2026, 1, 15), "gondola_and_chair"))
        self.assertEqual(summary(data)[1][0], ["Bravo East"])
        self.assertEqual(flags(data)[1][0], [False])
        self.assertEqual(data["new"]["lifts"], 1)

    def test_local_date_and_season_just_after_midnight(self):
        # 00:30 on 1 July in Zurich, still 30 June in UTC
        activity = self.ride(on(2026, 6, 30, 22, 30), "tbar_laps")
        data = self.day(activity)
        self.assertEqual((data["date"], data["season"]), ("2026-07-01", "2026-2027"))
        self.assertEqual(data["new_in_season"]["lifts"], 1)
        self.assertEqual(self.get("/days", season="2026-2027")["count"], 1)
        self.assertEqual(self.get("/days", season="2025-2026")["count"], 0)

    def test_one_season_for_label_bounds_and_access(self):
        # The profile is ahead of the track: 1 July in Auckland, still 30 June in Zurich
        UserProfile.objects.filter(user=self.user).update(timezone="Pacific/Auckland")
        year = int(get_current_season_label(User.objects.get(pk=self.user.pk))[:4])
        activity = self.ride(on(year, 6, 30, 13), "tbar_laps")
        label = f"{year}-{year + 1}"
        for enabled in (False, True):
            with self.subTest(premium=enabled), override_settings(PREMIUM_ENABLED=enabled):
                data = self.day(activity)
                self.assertEqual((data["date"], data["season"]), (f"{year}-06-30", label))
                self.assertEqual(data["new_in_season"]["lifts"], 1)
                self.assertEqual([row["id"] for row in self.get("/days", season=label)["items"]], [activity.pk])

    def test_from_polar_is_the_canonical_source(self):
        polar, copied, plain = (make_activity(self.user, start_time=on(2026, 1, day)) for day in (1, 2, 3))
        ensure_source(polar, "polar", "invented-1", canonical=True)
        ensure_source(copied, "strava", "7", canonical=True)
        ensure_source(copied, "polar", "invented-2")
        self.assertEqual([self.day(day)["from_polar"] for day in (polar, copied, plain)], [True, False, False])
        # No query of its own
        self.assertEqual(self.queries(f"/days/{polar.pk}"), self.queries(f"/days/{plain.pk}"))

    def test_days_without_lifts_unprocessed_uncovered_and_corrected(self):
        area = SkiArea.objects.get(name="Fictive Peak")
        without_lifts = make_activity(self.user, start_time=on(2026, 1, 1), ski_area=area, processed_on=on(2026, 1, 1))
        unprocessed = make_activity(self.user, start_time=on(2026, 1, 2))
        uncovered = make_activity(self.user, start_time=on(2026, 1, 3), processed_on=on(2026, 1, 3))
        corrected = make_activity(
            self.user, start_time=on(2026, 1, 4), manually_modified=True, strava_id=123, processed_on=on(2026, 1, 4)
        )
        LiftRide.objects.create(
            lap=make_lap(corrected), aerialway=Aerialway.objects.first(), timestamp=corrected.start_time
        )

        data = self.day(without_lifts)
        self.assertEqual((data["runs"], data["lift_rides"], data["uncovered_start"]), ([], 0, None))
        self.assertEqual(self.get(f"/days/{without_lifts.pk}/map"), {"track": [], "lifts": [], "pistes": []})
        data = self.day(unprocessed)
        self.assertEqual((data["processed"], data["uncovered_start"], data["area"]), (False, None, None))
        data = self.day(uncovered)
        self.assertEqual(data["uncovered_start"], {"lat": 46.0, "lon": 7.0})
        data = self.day(corrected)
        self.assertEqual((data["corrected"], data["uncovered_start"]), (True, None))
        self.assertEqual(data["strava_url"], "https://www.strava.com/activities/123")
        self.assertEqual(
            [x["id"] for x in self.get("/days")["items"]],
            [corrected.pk, uncovered.pk, unprocessed.pk, without_lifts.pk],
        )
        self.assertEqual([x["id"] for x in self.get("/days", area_id=area.pk)["items"]], [without_lifts.pk])
        self.assertEqual([x["id"] for x in self.get("/days", page_size=1, page=2)["items"]], [uncovered.pk])

    def test_a_short_piece_is_not_listed_and_still_drawn(self):
        activity = self.ride(on(2026, 1, 15), "gondola_and_chair")
        lap = activity.laps.order_by("lap_index").first()
        geom = Piste.objects.get(name="Ridge Traverse").geom
        way = Way.objects.create(osm_id=3)
        piece = Piste.objects.create(way=way, geom=geom, piste_type="downhill")
        Piste.objects.filter(pk=piece.pk).update(length=150)
        PisteRide.objects.create(lap=lap, piste=piece, timestamp=lap.start_time)

        pistes = self.day(activity)["runs"][0]["pistes"]

        self.assertEqual({x["name"]: x["listed"] for x in pistes}, {"Ridge Traverse": True, None: False})
        self.assertIn(piece.pk, {x["id"] for x in self.get(f"/days/{activity.pk}/map")["pistes"]})
        rides = self.get(f"/days/{activity.pk}/rides")["runs"][0]["pistes"]
        self.assertIn([piece.pk], [x["piste_ids"] for x in rides])

    def test_device_in_the_list_and_on_the_day(self):
        activity = make_activity(self.user, device_name="garmin edge_530", processed_on=on(2026, 1, 10))
        unknown = make_activity(self.user, start_time=on(2026, 1, 9), device_name="StravaGPX")
        theirs = make_activity(User.objects.create_user("o"), device_name="Their Watch")

        rows = self.get("/days", season="2025-2026")["items"]

        self.assertEqual(
            [(row["id"], row["device"]) for row in rows], [(activity.pk, "Garmin edge 530"), (unknown.pk, None)]
        )
        self.assertEqual(self.day(activity)["device"], "Garmin edge 530")
        self.assertIsNone(self.day(unknown)["device"])
        activity.refresh_from_db()
        self.assertEqual(activity.device_name, "garmin edge_530")
        self.day(theirs, 404)

    def test_other_users_day_is_not_found(self):
        theirs = make_activity(User.objects.create_user("o"))
        for url in (f"/days/{theirs.pk}", f"/days/{theirs.pk}/map"):
            self.get(url, 404)
        self.get("/days", 404, season="2025")


class SeasonLimit(DaysTestCase):
    def setUp(self):
        super().setUp()
        year = int(get_current_season_label(self.user)[:4])
        self.old = self.ride(on(year - 1, 9, 1), "gondola_and_chair")
        self.now = self.ride(on(year, 9, 1), "gondola_and_chair")

    def ids(self, **params):
        return [row["id"] for row in self.get("/days", **params)["items"]]

    def test_nothing_is_limited_with_premium_off(self):
        self.assertEqual(self.ids(), [self.now.pk, self.old.pk])
        self.day(self.old)
        self.get(f"/days/{self.old.pk}/map")

    @override_settings(PREMIUM_ENABLED=True)
    def test_limited_to_the_current_season(self):
        self.assertEqual(self.ids(), [self.now.pk])
        for url, params in (
            (f"/days/{self.old.pk}", {}),
            (f"/days/{self.old.pk}/map", {}),
            ("/days", {"season": self.label(self.old)}),
        ):
            self.assertEqual(self.get(url, 403, **params)["error"]["code"], "plan_limit")
        # The flags still know the older season
        data = self.day(self.now)
        self.assertEqual(data["new"], {"lifts": 0, "pistes": 0})
        self.assertEqual(data["new_in_season"], {"lifts": 2, "pistes": 3})

    @override_settings(PREMIUM_ENABLED=True)
    def test_premium_member_sees_everything(self):
        grant_premium(self.user, source="test")
        self.assertEqual(self.ids(), [self.now.pk, self.old.pk])
        self.day(self.old)

    def label(self, activity):
        year = Activity.objects.get(pk=activity.pk).start_time.year
        return f"{year}-{year + 1}"


class Figures(DaysTestCase):
    def test_distance_and_longest_run_come_from_the_laps(self):
        activity = self.ride(on(2026, 1, 15), "gondola_and_chair")
        ridden = list(activity.laps.values_list("total_distance", flat=True))
        # A lap without rides is skied distance, but no run
        make_lap(activity, index=99)
        Lap.objects.filter(activity=activity, lap_index=99).update(total_distance=50_000)
        # Days imported before 2.0 have the lifts in the stored total
        Activity.objects.filter(pk=activity.pk).update(total_distance=999_999)
        data = self.day(activity)
        self.assertAlmostEqual(data["distance"], sum(ridden) + 50_000, places=0)
        self.assertAlmostEqual(data["longest_run"], max(ridden), places=0)
        self.assertEqual((data["season_day"], data["descent"]), (1, self.get("/days")["items"][0]["descent"]))
        self.assertGreater(data["descent"], 0)

    def test_without_laps(self):
        data = self.day(make_activity(self.user, processed_on=on(2026, 1, 1)))
        self.assertEqual((data["distance"], data["longest_run"], data["area_lifts"]), (None, None, None))

    def test_season_day(self):
        previous = make_activity(self.user, start_time=on(2025, 6, 1))
        first = make_activity(self.user, start_time=on(2025, 12, 1))
        # 00:30 and 09:00 in Zurich on 2 December: two recordings, one ski day
        night = make_activity(self.user, start_time=on(2025, 12, 1, 23, 30))
        morning = make_activity(self.user, start_time=on(2025, 12, 2))
        later = make_activity(self.user, start_time=on(2026, 3, 1))
        # Two recordings of an earlier day, 00:30 and 09:00 on 15 November in Zurich: two UTC dates, one ski day
        make_activity(self.user, start_time=on(2025, 11, 14, 23, 30))
        make_activity(self.user, start_time=on(2025, 11, 15, 8))
        make_activity(User.objects.create_user("o"), start_time=on(2025, 11, 1))
        found = [self.day(a)["season_day"] for a in (previous, first, night, morning, later)]
        self.assertEqual(found, [1, 2, 3, 3, 4])

    def area_lifts(self, activity):
        """The day's figure, checked against the area's row of GET /areas."""
        found = self.day(activity)["area_lifts"]
        rows = {row["id"]: row["lifts"] for row in self.get("/areas")}
        self.assertEqual({key: found[key] for key in ("ridden", "total")}, rows[activity.ski_area_id])
        return found

    def test_area_lifts_are_those_ridden_by_now(self):
        activity = self.ride(on(2026, 1, 15), "tbar_laps")
        before = self.area_lifts(activity)
        self.assertLess(before["ridden"], before["total"])
        # Ridden on a later day
        self.ride(on(2026, 1, 20), "gondola_and_chair")
        after = self.area_lifts(activity)
        self.assertEqual((after["total"], after["ridden"]), (before["total"], before["ridden"] + 2))

        UserProfile.objects.filter(user=self.user).update(excluded_lift_types=["chair_lift"])
        excluded = self.area_lifts(activity)
        self.assertLess(excluded["total"], after["total"])
        self.assertLess(excluded["ridden"], after["ridden"])

    def new_lifts(self, activity):
        return self.area_lifts(activity)["new"]

    def today_lifts(self, activity):
        found = self.area_lifts(activity)
        self.assertLessEqual(found["new"], found["today"])
        self.assertLessEqual(found["today"], found["ridden"])
        return found["today"]

    def test_area_lifts_of_the_day_count_each_lift_once(self):
        activity = self.ride(on(2026, 1, 15), "tbar_laps")
        rides = LiftRide.objects.filter(lap__activity=activity)
        self.assertGreater(rides.count(), 1)
        self.assertEqual(rides.values("aerialway").distinct().count(), 1)
        self.assertEqual(self.today_lifts(activity), 1)
        # A later day doesn't change an old one, and ridden before is ridden on this day too
        again = self.ride(on(2026, 1, 20), "tbar_laps")
        self.ride(on(2026, 1, 25), "gondola_and_chair")
        self.assertEqual((self.today_lifts(activity), self.today_lifts(again)), (1, 1))
        self.assertEqual(self.area_lifts(again)["new"], 0)

    def test_area_lifts_of_the_day_leave_out_other_areas(self):
        activity = self.ride(on(2026, 1, 15), "two_areas")
        area = SkiArea.objects.get(pk=activity.ski_area_id)
        rides = LiftRide.objects.filter(lap__activity=activity)
        ridden = set(rides.values_list("aerialway", flat=True))
        inside = ridden & set(Aerialway.objects.filter(way__in=area.ways.all()).values_list("pk", flat=True))
        self.assertLess(len(inside), len(ridden))
        self.assertEqual(self.today_lifts(activity), len(inside))

    def test_area_lifts_of_the_day_leave_out_excluded_types(self):
        activity = self.ride(on(2026, 1, 15), "gondola_and_chair")
        self.assertEqual(self.today_lifts(activity), 2)
        UserProfile.objects.filter(user=self.user).update(excluded_lift_types=["chair_lift"])
        self.assertEqual(self.today_lifts(activity), 1)

    def test_area_lifts_of_the_day_need_no_query_of_their_own(self):
        activity = self.ride(on(2026, 1, 15), "gondola_and_chair")
        scope = Scope(self.user)
        area_lifts(scope, self.user, activity.ski_area_id, [])  # fills the cache of the area's lifts
        rides = day_rides(scope, self.user, [activity.pk])[activity.pk].values()
        with CaptureQueriesContext(connection) as without:
            area_lifts(scope, self.user, activity.ski_area_id, [])
        with CaptureQueriesContext(connection) as with_rides:
            self.assertEqual(area_lifts(scope, self.user, activity.ski_area_id, rides)["today"], 2)
        self.assertEqual(len(with_rides), len(without))

    def test_area_lifts_are_the_lifts_of_the_areas_list(self):
        activity = self.ride(on(2026, 1, 15), "gondola_and_chair")
        self.ride(on(2026, 1, 16), "tbar_laps")
        day = self.day(activity)
        listed = next(a for a in self.get("/areas") if a["id"] == day["area"]["id"])
        self.assertEqual({k: day["area_lifts"][k] for k in ("ridden", "total")}, listed["lifts"])

    def test_new_area_lifts_are_those_first_ridden_on_the_day(self):
        first = self.ride(on(2026, 1, 10), "tbar_laps")
        self.assertEqual(self.new_lifts(first), self.day(first)["new"]["lifts"])
        self.assertEqual(self.new_lifts(first), 1)
        second = self.ride(on(2026, 1, 15), "gondola_and_chair")
        self.assertEqual(self.new_lifts(second), 2)
        # Ridden before
        third = self.ride(on(2026, 1, 20), "gondola_and_chair")
        self.assertEqual(self.new_lifts(third), 0)
        # An old day keeps its own count, next to today's total
        self.assertEqual(self.area_lifts(first), self.area_lifts(third) | {"new": 1, "today": 1})

    def test_new_area_lifts_are_new_ever_not_only_in_the_season(self):
        self.ride(on(2025, 1, 10), "gondola_and_chair")
        again = self.ride(on(2026, 1, 10), "gondola_and_chair")
        self.assertEqual(self.day(again)["new_in_season"]["lifts"], 2)
        self.assertEqual(self.new_lifts(again), 0)

    def test_new_area_lifts_leave_out_other_areas(self):
        activity = self.ride(on(2026, 1, 15), "two_areas")
        area = SkiArea.objects.get(pk=activity.ski_area_id)
        ridden = LiftRide.objects.filter(lap__activity=activity).values_list("aerialway", flat=True)
        outside = set(ridden) - set(Aerialway.objects.filter(way__in=area.ways.all()).values_list("pk", flat=True))
        self.assertTrue(outside)
        self.assertEqual(self.new_lifts(activity), self.day(activity)["new"]["lifts"] - len(outside))

    def test_new_area_lifts_leave_out_excluded_types(self):
        activity = self.ride(on(2026, 1, 15), "gondola_and_chair")
        self.assertEqual(self.new_lifts(activity), 2)
        UserProfile.objects.filter(user=self.user).update(excluded_lift_types=["chair_lift"])
        self.assertEqual(self.new_lifts(activity), 1)

    def test_no_area_lifts_without_area_lifts_or_full_plan(self):
        activity = self.ride(on(2026, 1, 15), "gondola_and_chair")
        with override_settings(PREMIUM_ENABLED=True):
            year = int(get_current_season_label(self.user)[:4])
            current = self.ride(on(year, 9, 1), "gondola_and_chair")
            self.assertIsNone(self.day(current)["area_lifts"])
        self.assertIsNotNone(self.day(activity)["area_lifts"])

        for change in ({"ski_area": None}, {"ski_area": make_area()}):
            with self.subTest(change=change):
                Activity.objects.filter(pk=activity.pk).update(**change)
                self.assertIsNone(self.day(activity)["area_lifts"])


class BadgeTexts(DaysTestCase):
    def badge(self, activity, natural_key, description="Stored text", rarity="bronze", name=None):
        badge, _ = Badge.objects.update_or_create(
            natural_key=natural_key,
            defaults={"name": name or natural_key, "description": description, "rarity": rarity},
        )
        ActivityBadge.objects.create(activity=activity, badge=badge)

    def texts(self, activity):
        return {badge["name"]: badge["description"] for badge in self.day(activity)["badges"]}

    def test_the_text_of_the_code_before_the_stored_one(self):
        activity = make_activity(self.user)
        for key in BADGE_CONFIGS:
            self.badge(activity, key, description="An older text")

        kept = {key: config["description"] for key, config in BADGE_CONFIGS.items() if not is_retired(key)}
        self.assertEqual(len(kept), 1)
        self.assertEqual(self.texts(activity), kept)

    def test_the_stored_text_of_a_badge_the_code_does_not_list(self):
        activity = make_activity(self.user)
        self.badge(activity, "AREA:1:1", description="  Once upon a time!\n", name="gone")
        self.badge(activity, "AREA:1:2", description="", name="empty")
        self.badge(activity, "AREA:1:3", description="  \n ", name="spaces")

        self.assertEqual(self.texts(activity), {"gone": "Once upon a time!", "empty": "", "spaces": ""})

    def test_retired_and_unknown_keys_are_not_shown(self):
        activity = make_activity(self.user)
        for key in ("LIFTS_5_DAY", "STREAK_GENERAL_7D", "COMPLETENESS_100", "NOBODY_KNOWS_IT", "AREA:1:LIFTS:25"):
            self.badge(activity, key)

        self.assertEqual(list(self.texts(activity)), ["AREA:1:LIFTS:25"])

    def test_the_family_and_area_of_a_badge(self):
        activity = self.ride(on(2026, 1, 10), "gondola_and_chair")
        ActivityBadge.objects.filter(activity=activity).delete()
        near = make_covered_area("Neighbour")
        self.badge(activity, "NETWORK:1:HALF", rarity="legendary", name="pass")
        self.badge(activity, f"AREA:{near.osm_id}:LIFTS:75", rarity="gold", name="next door")
        self.badge(activity, f"AREA:{near.osm_id}:BLACK", rarity="silver", name="black")
        self.badge(activity, "AREA:1:PISTES:50", name="gone area")
        self.badge(activity, "FIRST_SKI_AREA", name="visit")

        badges = self.day(activity)["badges"]
        found = {badge["name"]: (badge["family"], badge["area"]) for badge in badges}
        self.assertEqual(
            {badge["name"]: badge["step"] for badge in badges},
            {"pass": None, "next door": 75, "black": None, "gone area": 50, "visit": None},
        )
        self.assertEqual({badge["place"] for badge in badges}, {None})

        next_door = {"id": near.pk, "name": "Neighbour"}
        self.assertEqual(
            found,
            {
                "pass": ("network_half", None),
                "next door": ("lifts", next_door),
                "black": ("black", next_door),
                "gone area": ("pistes", None),
                "visit": ("visit", self.day(activity)["area"]),
            },
        )
        self.assertIsNotNone(self.day(activity)["area"])

    def test_rarest_first_and_no_query_per_badge(self):
        activity = make_activity(self.user)
        self.badge(activity, "AREA:1:LIFTS:25")
        self.day(activity)  # the first request fills the caches
        one = self.queries(f"/days/{activity.pk}")
        for n, rarity in enumerate(("gold", "legendary", "silver", "platinum", "gold", "bronze", "silver")):
            self.badge(activity, f"AREA:1:x{n}", rarity=rarity, name=f"x{n}")

        self.assertEqual(
            [badge["name"] for badge in self.day(activity)["badges"]],
            ["x1", "x3", "x0", "x4", "x2", "x6", "AREA:1:LIFTS:25", "x5"],
        )
        self.assertEqual(self.queries(f"/days/{activity.pk}"), one)


class Queries(DaysTestCase):
    def setUp(self):
        super().setUp()
        piste_groups_queued()

    def test_a_day_is_the_same_for_one_and_ten_days_in_the_season(self):
        activity = self.ride(on(2026, 1, 20), "gondola_and_chair")
        self.day(activity)  # the lines of the area are read once per map version
        one = self.queries(f"/days/{activity.pk}")
        for day in range(1, 10):
            self.ride(on(2026, 1, day), "gondola_and_chair")
        self.assertEqual(self.day(activity)["season_day"], 10)
        self.assertEqual(self.queries(f"/days/{activity.pk}"), one)

    def test_same_for_one_and_ten_days(self):
        self.ride(on(2026, 1, 1), "gondola_and_chair")
        Activity.objects.update(device_name="garmin fr745")
        one = self.queries("/days")
        for day in range(2, 11):
            self.ride(on(2026, 1, day), "gondola_and_chair")
        Activity.objects.update(device_name="garmin fr745")
        self.assertEqual(self.queries("/days"), one)

    def test_same_for_one_and_twenty_rides(self):
        activity = self.ride(on(2026, 1, 1), "gondola_and_chair")
        lift_ride = LiftRide.objects.filter(lap__activity=activity).first()
        piste_ride = PisteRide.objects.filter(lap=lift_ride.lap).first()
        LiftRide.objects.filter(lap__activity=activity).exclude(pk=lift_ride.pk).delete()
        PisteRide.objects.filter(lap__activity=activity).exclude(pk=piste_ride.pk).delete()
        urls = (f"/days/{activity.pk}", f"/days/{activity.pk}/map")
        self.day(activity)  # the lines of the area are read once per map version
        few = [self.queries(url) for url in urls]
        lifts, pistes = list(Aerialway.objects.all()), list(Piste.objects.all())
        for n in range(19):
            LiftRide.objects.create(lap=lift_ride.lap, aerialway=lifts[n % len(lifts)], timestamp=lift_ride.timestamp)
            PisteRide.objects.create(lap=lift_ride.lap, piste=pistes[n % len(pistes)], timestamp=lift_ride.timestamp)
        self.assertEqual([self.queries(url) for url in urls], few)


class LineDays(DaysTestCase):
    """``GET /days`` of one lift or piste."""

    def setUp(self):
        super().setUp()
        self.area = make_covered_area("Lines")
        self.other = User.objects.create_user("other")
        self.days = 0
        piste_groups_queued()

    def day_on(self, *lines, start=None, user=None, **fields):
        """A day with one ride per line, on a date of its own unless ``start`` says otherwise."""
        self.days += 1
        return ride(
            user or self.user, self.area, lines, start or on(2026, 1, 1) + timedelta(days=self.days), **fields
        ).pk

    def way(self, name="Blue", difficulty="easy", kind="downhill", **fields):
        piste = make_piste(self.area, kind)
        Piste.objects.filter(pk=piste.pk).update(name=name, piste_difficulty=difficulty, **fields)
        return piste

    def ids(self, **params):
        data = self.get("/days", **params)
        self.assertEqual(data["count"], len(data["items"]))
        return [row["id"] for row in data["items"]]

    def test_a_lift(self):
        lift, another = make_lift(self.area), make_lift(self.area)
        thrice = self.day_on(lift, lift, lift)
        self.day_on(another)
        self.day_on(lift, user=self.other)
        before = self.day_on(lift, start=on(2024, 2, 1))
        elsewhere = self.day_on(lift)
        Activity.objects.filter(pk=elsewhere).update(ski_area=make_area("Away"))

        self.assertEqual(self.ids(lift_id=lift.pk), [elsewhere, thrice, before])
        self.assertEqual(self.ids(lift_id=lift.pk, season="2025-2026"), [elsewhere, thrice])
        self.assertEqual(self.ids(lift_id=lift.pk, area_id=self.area.pk), [thrice, before])
        self.assertEqual(self.ids(lift_id=lift.pk, season="2025-2026", area_id=self.area.pk), [thrice])
        pages = [self.get("/days", lift_id=lift.pk, page=page, page_size=2) for page in (1, 2)]
        self.assertEqual([page["count"] for page in pages], [3, 3])
        self.assertEqual([[row["id"] for row in page["items"]] for page in pages], [[elsewhere, thrice], [before]])

    @override_settings(PREMIUM_ENABLED=True)
    def test_under_a_plan_limit_only_this_season(self):
        lift = make_lift(self.area)
        self.day_on(lift, start=on(2024, 2, 1))
        now = self.day_on(lift, start=datetime.now(timezone.utc))
        self.assertEqual(self.ids(lift_id=lift.pk), [now])

    def test_a_piste_by_any_of_its_ways(self):
        first, second = self.way(), self.way()
        link = self.way(kind="connection")
        red = self.way("Red", "intermediate")
        on_first = self.day_on(first, first)
        on_second = self.day_on(second)
        self.day_on(link)
        self.day_on(red)
        self.day_on(first, user=self.other)
        both = self.day_on(first, second, link)

        for way in (first, second, link):
            self.assertEqual(self.ids(piste_id=way.pk), [both, on_second, on_first])
        self.assertEqual(self.ids(piste_id=first.pk, lift_id=make_lift(self.area).pk), [])

    def test_only_counted_rides_on_a_piste(self):
        counted = self.way()
        day = self.day_on(counted)
        for fields in ({"length": 100}, {"piste_grooming": "backcountry"}):
            self.day_on(self.way(**fields))
        self.assertEqual(self.ids(piste_id=counted.pk), [day])
        freeride = self.way("Wild", "freeride")
        self.day_on(freeride)
        self.assertEqual(self.ids(piste_id=freeride.pk), [])

    def test_unknown_ids(self):
        self.day_on(make_lift(self.area), self.way())
        for name in ("lift_id", "piste_id"):
            for value in (0, -1, 10**9, 10**30):
                with self.subTest(name=name, value=value):
                    self.assertEqual(self.ids(**{name: value}), [])
            self.get("/days", 422, **{name: "x"})

    def test_queries_do_not_grow_with_the_days(self):
        lift, piste = make_lift(self.area), self.way()
        self.day_on(lift, piste)
        urls = [f"/days?lift_id={lift.pk}", f"/days?piste_id={piste.pk}"]
        history.cutoff()  # read once, then cached: as in every request but the first after an import
        one = [self.queries(url) for url in urls]
        for _ in range(49):
            self.day_on(lift, piste)
        self.assertEqual(self.get("/days", piste_id=piste.pk)["count"], 50)
        self.assertEqual([self.queries(url) for url in urls], one)


class DeleteADay(DaysTestCase):
    def setUp(self):
        super().setUp()
        task = mock.patch("activities.tasks.recalculate_completeness_task")
        self.task = task.start()
        self.addCleanup(task.stop)
        self.activity = make_activity(self.user, strava_id=42)

    def delete(self, pk, client=None):
        return (client or self.client).delete(f"/api/v1/days/{pk}")

    def left(self):
        return (Activity.objects.count(), IgnoredSource.objects.count())

    def test_deletes_the_day_and_notes_its_strava_id(self):
        self.assertEqual(self.delete(self.activity.pk).status_code, 204)

        self.assertEqual(Activity.objects.count(), 0)
        self.assertEqual(list(IgnoredSource.objects.values_list("user", "external_id")), [(self.user.pk, "42")])
        self.task.delay.assert_called_once_with(user_id=self.user.pk, skiarea_id=self.activity.ski_area_id)
        self.assertEqual(self.delete(self.activity.pk).status_code, 404)

    def test_a_busy_day_is_409_with_a_code(self):
        with mock.patch("api.days.delete_day", side_effect=Busy):
            response = self.delete(self.activity.pk)

        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "day_busy"))

    def test_another_users_or_a_missing_day_is_not_found_and_nothing_changes(self):
        other = make_activity(User.objects.create_user("b"), strava_id=43)

        for pk in (other.pk, other.pk + 1000):
            self.assertEqual(self.delete(pk).status_code, 404)

        self.assertEqual(self.left(), (2, 0))
        self.task.delay.assert_not_called()

    def test_a_day_outside_the_plan_can_be_deleted(self):
        with override_settings(PREMIUM_ENABLED=True):
            self.day(self.activity, 403)
            self.assertEqual(self.delete(self.activity.pk).status_code, 204)

    def test_needs_the_csrf_token_and_a_sign_in(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(self.delete(self.activity.pk, client).status_code, 403)
        self.assertEqual(self.delete(self.activity.pk, Client()).status_code, 401)
        self.assertEqual(self.left(), (1, 0))

    def test_a_queue_that_is_down_is_still_204_and_logs_the_type_only(self):
        self.task.delay.side_effect = ConnectionError("redis://secret@host")

        with self.assertLogs("activities.delete_day", "ERROR") as logs:
            self.assertEqual(self.delete(self.activity.pk).status_code, 204)

        self.assertEqual(self.left(), (0, 1))
        self.assertIn("ConnectionError", logs.output[0])
        self.assertNotIn("secret", logs.output[0])


class PisteCheckOfADay(DaysTestCase):
    def setUp(self):
        super().setUp()
        self.activity = self.ride(on(2026, 1, 15), "gondola_and_chair")
        User.objects.filter(pk=self.user.pk).update(is_staff=True)
        self.url = f"/days/{self.activity.pk}/piste-check"

    def test_counted_are_the_pistes_listed_on_the_day(self):
        data = self.get(self.url)

        listed = {
            (item["name"], item["ref"]) for run in self.day(self.activity)["runs"] for item in run["pistes"]
            if item["listed"]
        }  # fmt: skip
        self.assertTrue(listed)
        self.assertEqual({(p["name"], p["ref"]) for p in data["pistes"] if p["counted"]}, listed)
        self.assertEqual([p for p in data["pistes"] if p["counted"] != (p["reason"] is None)], [])
        self.assertEqual((data["limits"]["metres"], data["limits"]["share"]), (50, 0.8))

    def test_a_lap_added_by_hand_has_no_figures(self):
        piste = Piste.objects.get(name="Ridge Traverse")
        body = {
            "time": "11:00",  # in Zurich; the recording ends long before
            "lifts": [Aerialway.objects.get(name="Alpha Gondola").pk],
            "pistes": [{"piste_ids": [piste.pk]}],
            "revision": self.get(f"/days/{self.activity.pk}/rides")["revision"],
        }
        Activity.objects.filter(pk=self.activity.pk).update(processed_on=on(2026, 1, 15, 12))
        response = self.client.post(f"/api/v1/days/{self.activity.pk}/laps", body, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)

        [way] = [way for p in self.get(self.url)["pistes"] for way in p["ways"] if way["id"] == piste.pk]

        self.assertEqual(way["runs"][-1], {
            "started_at": "2026-01-15T10:00:00Z", "share": None, "along": None, "reason": None, "beside": None,
        })  # fmt: skip

    def test_only_for_staff_on_their_own_days(self):
        other = User.objects.create_user("other")
        theirs = make_activity(other)
        self.assertEqual(self.get(f"/days/{theirs.pk}/piste-check", 404), self.get("/days/0/piste-check", 404))
        self.assertEqual(Client().get(f"/api/v1{self.url}").status_code, 401)
        self.assertTrue(self.get("/me")["flags"]["staff"])

        User.objects.filter(pk=self.user.pk).update(is_staff=False)

        self.get(self.url, 404)
        self.assertFalse(self.get("/me")["flags"]["staff"])


class AddedLapOfAParsedDay(DaysTestCase):
    def setUp(self):
        super().setUp()
        self.activity = self.ride(on(2026, 1, 15), "gondola_and_chair")
        Activity.objects.filter(pk=self.activity.pk).update(processed_on=on(2026, 1, 15, 12))
        lift = Aerialway.objects.get(name="Alpha Gondola")
        piste = Piste.objects.get(name="Ridge Traverse")
        self.before = self.day(self.activity)
        body = {
            "time": "11:00",  # in Zurich; the recording starts at 09:00 and ends long before
            "lifts": [lift.pk],
            "pistes": [{"piste_ids": [piste.pk]}],
            "revision": self.get(f"/days/{self.activity.pk}/rides")["revision"],
        }
        url = f"/api/v1/days/{self.activity.pk}/laps"
        response = self.client.post(url, body, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)

    def parse_again(self, **kwargs):
        track = tracks.day("gondola_and_chair")
        activity = Activity.objects.get(pk=self.activity.pk)
        shift = activity.start_time - tracks.START
        points = [replace(point, time=point.time + shift) for point in track.points]
        track = replace(track, external_id=f"{activity.start_time.isoformat()} gondola_and_chair", points=points)
        process_track(self.user, track, activity=activity, notify=False, notify_admin=False, **kwargs)

    def test_it_is_an_entry_of_its_own_and_no_recorded_one(self):
        data = self.day(self.activity)
        self.assertEqual(data["runs"][:2], self.before["runs"])
        added = data["runs"][2]
        self.assertEqual(summary(data)[2], (["Alpha Gondola"], ["Ridge Traverse"]))
        self.assertEqual(added["started_at"], "2026-01-15T10:00:00Z")
        self.assertFalse(added["lifts"][0]["recorded"])
        for key in ("distance", "longest_run", "descent", "started_at", "ended_at"):
            self.assertEqual(data[key], self.before[key], key)
        self.assertEqual(data["lift_rides"], self.before["lift_rides"] + 1)

    def test_an_automatic_parse_keeps_it_and_a_forced_one_drops_it(self):
        with_it = self.day(self.activity)
        self.parse_again()
        self.assertEqual(self.day(self.activity), with_it)
        self.parse_again(force=True)
        self.assertEqual(summary(self.day(self.activity)), summary(self.before))
        self.assertEqual(self.get(f"/days/{self.activity.pk}/rides")["laps"], [])
