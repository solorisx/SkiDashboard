"""The activity detail page, lift statistics and available pistes run a constant number of queries."""

from datetime import datetime, timedelta, timezone as dt_timezone

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon, Point, Polygon
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities.models import Activity, ActivityBadge, Badge, LiftRide, PisteRide
from activities.tests.test_activity_detail_page import make_activity, make_lap
from activities.utils.completeness import get_available_pistes_in_ski_area
from activities.utils.seasons import get_seasons
from core.models import UserProfile
from core.premium import grant_premium
from osm.models import Aerialway, Node, Piste, SkiArea, Way, WayNode
from osm.geodesy import line_length_m

START = datetime(2025, 1, 15, 12, 0, tzinfo=dt_timezone.utc)
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "query-counts"}}


def make_user(username):
    user = User.objects.create_user(username, f"{username}@example.com", "pw")
    UserProfile.objects.create(user=user, profile_confirmed=True)
    return user


def make_area(osm_id=1, name="Test Area"):
    square = Polygon.from_bbox((7.0, 46.0, 8.0, 47.0))
    square.srid = 4326
    return SkiArea.objects.create(osm_id=osm_id, name=name, geom=MultiPolygon(square, srid=4326))


def make_piste(osm_id, closed=False):
    """A downhill piste with real way nodes; ``closed`` makes it an area."""
    lon = 7.1 + osm_id * 0.0001
    points = [(lon, 46.5), (lon, 46.51), (lon + 0.01, 46.52)]
    way = Way.objects.create(osm_id=osm_id)
    nodes = [Node.objects.create(osm_id=osm_id * 10 + i, geom=Point(p, srid=4326)) for i, p in enumerate(points)]
    if closed:
        nodes.append(nodes[0])
        points.append(points[0])
    for sequence, node in enumerate(nodes):
        WayNode.objects.create(way=way, node=node, sequence=sequence)
    return Piste.objects.create(
        way=way,
        geom=LineString(points, srid=4326),
        name=f"Piste {osm_id}",
        piste_type="downhill",
        piste_difficulty="easy",
    )


def make_lift(osm_id, area):
    way = Way.objects.create(osm_id=osm_id)
    area.ways.add(way)
    return Aerialway.objects.create(aerialway="chair_lift", name=f"Lift {osm_id}", way=way)


class QueryCountBase(TestCase):
    def setUp(self):
        cache.clear()

    def count_queries(self, func):
        cache.clear()
        with CaptureQueriesContext(connection) as context:
            result = func()
        return len(context.captured_queries), result


@override_settings(CACHES=LOCMEM)
class ActivityDetailQueryCountTests(QueryCountBase):
    @classmethod
    def setUpTestData(cls):
        cls.user = make_user("dora")
        cls.area = make_area()
        cls.badges = [
            Badge.objects.create(natural_key=f"AREA:1:qc-{i}", name=f"Badge {i}", description="d", rarity="gold")
            for i in range(3)
        ]
        cls.small = cls.make_day(1, rides=1, first_osm_id=1000)
        cls.big = cls.make_day(2, rides=10, first_osm_id=2000)

    @classmethod
    def make_day(cls, strava_id, rides, first_osm_id):
        activity = make_activity(cls.user, strava_id)
        Activity.objects.filter(pk=activity.pk).update(ski_area=cls.area)
        for index in range(rides):
            when = START + timedelta(minutes=10 * index)
            lap = make_lap(activity, index + 1, when)
            LiftRide.objects.create(lap=lap, aerialway=make_lift(first_osm_id + index, cls.area), timestamp=when)
            PisteRide.objects.create(lap=lap, piste=make_piste(first_osm_id + 100 + index), timestamp=when)
        for badge in cls.badges:
            ActivityBadge.objects.create(activity=activity, badge=badge, achieved_on=START)
        return activity

    def get(self, activity):
        response = self.client.get(reverse("activity_detail", args=[activity.id]))
        self.assertEqual(response.status_code, 200)
        return response

    def test_query_count_does_not_grow_with_rides(self):
        self.client.force_login(self.user)
        small, _ = self.count_queries(lambda: self.get(self.small))
        big, response = self.count_queries(lambda: self.get(self.big))
        self.assertEqual(len(response.context["lift_rides"]), 10)
        self.assertEqual(len(response.context["piste_rides"]), 10)
        self.assertEqual(len(response.context["badges"]), 3)
        self.assertEqual(small, big)
        self.assertLessEqual(big, 23)  # lifts gone from the map are one of them, the footer's credit another

    def test_piste_list_and_lengths(self):
        self.client.force_login(self.user)
        lap = self.small.laps.get()
        area_piste = make_piste(3000, closed=True)
        self.assertIsNone(area_piste.length)
        PisteRide.objects.create(lap=lap, piste=area_piste, timestamp=START + timedelta(minutes=1))
        short = make_piste(3001)
        short.geom = LineString((7.1, 46.5), (7.1, 46.501), srid=4326)  # about 110 m: hidden
        short.save()
        PisteRide.objects.create(lap=lap, piste=short, timestamp=START + timedelta(minutes=2))

        rides = self.get(self.small).context["piste_rides"]

        self.assertEqual([r.piste.name for r in rides], ["Piste 1100", "Piste 3000"])
        for ride in rides:
            self.assertEqual(ride.length_meters, int(line_length_m(ride.piste.geom)))


@override_settings(CACHES=LOCMEM)
class AvailablePistesQueryCountTests(QueryCountBase):
    @classmethod
    def setUpTestData(cls):
        cls.area = make_area()

    def available(self):
        return list(get_available_pistes_in_ski_area(self.area))

    def test_query_count_does_not_grow_with_pistes(self):
        line = make_piste(1000)
        make_piste(1001, closed=True)
        one, pistes = self.count_queries(self.available)
        self.assertEqual(pistes, [line])

        for osm_id in range(1002, 1011):
            make_piste(osm_id)
        ten, pistes = self.count_queries(self.available)
        self.assertEqual(len(pistes), 10)
        self.assertEqual(one, ten)
        self.assertLessEqual(ten, 8)  # one of them reads which pistes are gone from the map


@override_settings(CACHES=LOCMEM)
class LiftStatisticsQueryCountTests(QueryCountBase):
    @classmethod
    def setUpTestData(cls):
        cls.area = make_area()
        cls.users = {}
        for name, lifts, first_osm_id in (("one", 1, 1000), ("ten", 10, 2000)):
            user = make_user(name)
            grant_premium(user, source="test")
            lap = make_lap(make_activity(user, first_osm_id), 1, START)
            for index in range(lifts):
                LiftRide.objects.create(lap=lap, aerialway=make_lift(first_osm_id + index, cls.area), timestamp=START)
            cls.users[name] = user

    def assert_constant(self, url_name):
        counts = []
        for name, lifts in (("one", 1), ("ten", 10)):
            self.client.force_login(User.objects.get(pk=self.users[name].pk))
            count, response = self.count_queries(lambda: self.client.get(reverse(url_name)))
            self.assertEqual(response.status_code, 200)
            self.assertEqual([s["location_name"] for s in response.context["lift_stats"]], ["Test Area"] * lifts)
            counts.append(count)
        self.assertEqual(counts[0], counts[1])
        self.assertLessEqual(counts[1], 8)  # one of them is for the footer's credit

    def test_all_seasons(self):
        self.assert_constant("lift_ride_list_season_all")

    def test_all_years(self):
        self.assert_constant("lift_ride_list_all")


class GetLocationTests(TestCase):
    def test_way_in_several_areas_gives_lowest_pk_area(self):
        first = make_area(osm_id=20, name="First")
        second = make_area(osm_id=10, name="Second")
        lift = make_lift(1000, second)
        first.ways.add(lift.way)

        plain = Aerialway.objects.get(pk=lift.pk)
        prefetched = Aerialway.objects.select_related("way").prefetch_related("way__ski_areas").get(pk=lift.pk)

        self.assertEqual(plain.get_location, first)
        with self.assertNumQueries(0):
            self.assertEqual(prefetched.get_location, first)


class GetSeasonsQueryCountTests(TestCase):
    def test_one_query_for_fifty_activities(self):
        user = make_user("erin")
        for strava_id in range(1, 51):
            make_activity(user, strava_id)
        user = User.objects.get(pk=user.pk)
        with self.assertNumQueries(1):
            self.assertEqual(get_seasons(user), ["2024-2025"])
