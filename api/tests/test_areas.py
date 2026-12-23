"""The areas list and the ridden set over HTTP, on invented areas."""

from datetime import date, datetime, timedelta, timezone
from itertools import count

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon, Point, Polygon
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from activities.models import LiftRide, PisteRide
from core.models import UserProfile
from cost.models import SeasonPass
from osm.models import Aerialway, Node, Piste, SkiArea, SkiAreaNetwork, SkiAreaNetworkMember, Station, Way, WayNode

from .support import NOON, make_activity, make_lap

_ids = count(8_000_000_001)
_places = count()


def make_covered_area(name="Alp", **fields):
    """A square area of its own, so that no line of another area is inside."""
    x = 7.0 + next(_places) * 0.2
    geom = MultiPolygon(Polygon.from_bbox((x, 46.0, x + 0.1, 46.1)), srid=4326)
    return SkiArea.objects.create(osm_id=next(_ids), name=name, geom=geom, **fields)


def _corner(area):
    return area.geom.extent[0], area.geom.extent[1]


def make_lift(area, kind="chair_lift", stations=True):
    x, y = _corner(area)
    way = Way.objects.create(osm_id=next(_ids))
    nodes = [Node.objects.create(osm_id=next(_ids), geom=Point(x + d, y + d, srid=4326)) for d in (0.01, 0.02)]
    for sequence, node in enumerate(nodes):
        WayNode.objects.create(way=way, node=node, sequence=sequence)
    lift = Aerialway.objects.create(way=way, aerialway=kind, name=kind, aerialway_duration=5)
    if stations:
        lift.station_nodes.add(*[Station.objects.create(node=node) for node in nodes])
    return lift


def make_piste(area, kind="downhill"):
    x, y = _corner(area)
    way = Way.objects.create(osm_id=next(_ids))
    geom = LineString((x + 0.02, y + 0.02), (x + 0.03, y + 0.03), srid=4326)
    return Piste.objects.create(way=way, geom=geom, piste_type=kind)


def ride(user, area, lines, start=NOON, **fields):
    """One activity assigned to ``area`` with one ride on each of the lines."""
    activity = make_activity(user, start_time=start, ski_area=area, **fields)
    lap = make_lap(activity)
    for line in lines:
        if isinstance(line, Aerialway):
            LiftRide.objects.create(lap=lap, aerialway=line, timestamp=start)
        else:
            PisteRide.objects.create(lap=lap, piste=line, timestamp=start)
    return activity


def make_pass(user, valid_from=date(2025, 11, 1), valid_until=date(2100, 4, 30), **covered):
    return SeasonPass.objects.create(user=user, valid_from=valid_from, valid_until=valid_until, price=100, **covered)


def at(year, month, day, hour=12, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


class AreasTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("u")
        self.other = User.objects.create_user("o")
        self.client.force_login(self.user)
        enabled = override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset({self.user.pk}))
        enabled.enable()
        self.addCleanup(enabled.disable)

    def get(self, url, status=200, **params):
        response = self.client.get(url, params)
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def ridden(self, area, **params):
        return self.get(f"/api/v1/areas/{area.pk}/ridden", **params)

    def areas(self, **params):
        return self.get("/api/v1/areas", **params)

    def names(self, **params):
        return [area["name"] for area in self.areas(**params)]

    def exclude(self, *kinds):
        # update() rather than save(), which would queue recalculation tasks
        UserProfile.objects.get_or_create(user=self.user)
        UserProfile.objects.filter(user=self.user).update(excluded_lift_types=list(kinds))


class Ridden(AreasTestCase):
    def test_first_date_and_count(self):
        area, neighbour = make_covered_area(), make_covered_area("Next")
        lift, piste = make_lift(area), make_piste(area)
        ride(self.user, area, [lift, piste], at(2026, 2, 3))
        # An older day, imported later, and assigned to the neighbouring area
        ride(self.user, neighbour, [lift, piste], at(2026, 1, 5))
        ride(self.other, area, [lift, piste], at(2025, 12, 1))
        expected = {"first_ridden": "2026-01-05", "rides": 2}
        found = self.ridden(area)
        self.assertEqual(found["lifts"], [{"id": lift.pk, **expected}])
        self.assertEqual(found["pistes"], [{"id": piste.pk, **expected}])
        row = self.areas()
        self.assertEqual([r["name"] for r in row], ["Alp", "Next"])
        self.assertEqual(row[0]["lifts"], {"ridden": 1, "total": 1})

    def test_first_date_is_local(self):
        area = make_covered_area()
        lift = make_lift(area)
        ride(self.user, area, [lift], at(2026, 1, 9, 23, 30), timezone="Europe/Zurich")
        self.assertEqual(self.ridden(area)["lifts"][0]["first_ridden"], "2026-01-10")
        self.assertEqual(self.areas()[0]["last_visit"], "2026-01-10")

    def test_excluded_lift_types(self):
        area = make_covered_area()
        chair, carpet = make_lift(area), make_lift(area, "magic_carpet")
        ride(self.user, area, [chair, carpet])
        map_url = f"/api/v1/areas/{area.pk}/map"
        before = self.client.get(map_url).content
        self.exclude()
        self.assertEqual([x["id"] for x in self.ridden(area)["lifts"]], [chair.pk, carpet.pk])
        self.assertEqual(self.areas()[0]["lifts"], {"ridden": 2, "total": 2})
        self.exclude("chair_lift")
        found = self.ridden(area)
        self.assertEqual([x["id"] for x in found["lifts"]], [carpet.pk])
        self.assertEqual(found["excluded_lift_types"], ["chair_lift"])
        self.assertEqual(self.areas()[0]["lifts"], {"ridden": 1, "total": 1})
        cache.clear()
        self.assertEqual(self.client.get(map_url).content, before)

    def test_pistes_that_are_not_counted(self):
        area = make_covered_area()
        link = make_piste(area, "connection")
        ride(self.user, area, [link])
        self.assertEqual([x["id"] for x in self.ridden(area)["pistes"]], [link.pk])
        self.assertEqual(self.areas()[0]["pistes"], {"ridden": 0, "total": 0})

    def test_lift_without_stations_is_not_part_of_the_area(self):
        area = make_covered_area()
        lift = make_lift(area, stations=False)
        ride(self.other, area, [lift])
        self.assertEqual(self.ridden(area)["lifts"], [])
        make_pass(self.user, skiarea=area)
        self.assertEqual(self.areas()[0]["lifts"], {"ridden": 0, "total": 0})

    def test_not_covered(self):
        plain = SkiArea.objects.create(osm_id=1, name="No boundary")
        unnamed = make_covered_area("Unnamed area")
        for pk in (plain.pk, unnamed.pk, 10**9, 10**30):
            self.get(f"/api/v1/areas/{pk}/ridden", 404)


class Season(AreasTestCase):
    def setUp(self):
        super().setUp()
        self.area = make_covered_area()
        self.lift = make_lift(self.area)
        # Without a profile, seasons start on 1 July in the site's time zone (UTC)
        ride(self.user, self.area, [self.lift], at(2025, 6, 30, 23, 59))
        ride(self.user, self.area, [self.lift], at(2025, 7, 1, 0, 0))
        ride(self.user, self.area, [self.lift], at(2026, 6, 30, 23, 59))

    def test_bounds(self):
        for season, first, rides in (("2024-2025", "2025-06-30", 1), ("2025-2026", "2025-07-01", 2)):
            found = self.ridden(self.area, season=season)["lifts"]
            self.assertEqual(found, [{"id": self.lift.pk, "first_ridden": first, "rides": rides}])
        self.assertEqual(self.ridden(self.area, season="")["lifts"][0]["rides"], 3)
        self.assertEqual(self.ridden(self.area, season="2020-2021")["lifts"], [])
        self.assertEqual(self.areas(season="2020-2021"), [])
        self.assertEqual(self.areas(season="2024-2025")[0]["last_visit"], "2025-06-30")

    def test_malformed(self):
        for season in ("2025", "2025-2027", "x"):
            self.get(f"/api/v1/areas/{self.area.pk}/ridden", 404, season=season)
            self.get("/api/v1/areas", 404, season=season)

    def test_nothing_is_limited_without_premium_enforcement(self):
        with override_settings(PREMIUM_ENABLED=False):
            for season in ("", "2024-2025"):
                self.ridden(self.area, season=season)
                self.areas(season=season)

    @override_settings(PREMIUM_ENABLED=True)
    def test_plan_limit(self):
        for season in ("", "2024-2025"):
            for url in ("/api/v1/areas", f"/api/v1/areas/{self.area.pk}/ridden"):
                error = self.get(url, 403, season=season)["error"]
                self.assertEqual(error["code"], "plan_limit")
        today = date.today()
        start = today.year if today.month >= 7 else today.year - 1
        self.areas(season=f"{start}-{start + 1}")


class Areas(AreasTestCase):
    def test_visited_and_passes(self):
        visited = make_covered_area("Visited", country="CH")
        owned, member, expired, former, dated = [
            make_covered_area(name) for name in ("Own pass", "Member", "Old pass", "Former member", "Another")
        ]
        uncovered = SkiArea.objects.create(osm_id=2, name="Uncovered")
        lift = make_lift(visited)
        ride(self.user, visited, [lift], at(2026, 1, 10))
        ride(self.user, uncovered, [], at(2026, 1, 11))
        ride(self.other, expired, [], at(2026, 1, 12))
        make_pass(self.user, skiarea=owned)
        make_pass(self.other, skiarea=former)
        make_pass(self.user, date(2024, 11, 1), date(2025, 4, 30), skiarea=expired)
        network = SkiAreaNetwork.objects.create(name="Net")
        for area, left in ((member, None), (former, date(2025, 10, 1)), (dated, date(2100, 1, 1))):
            SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area, valid_to=left)
        make_pass(self.user, skiarea_network=network)

        found = self.areas()
        self.assertEqual([a["name"] for a in found], ["Visited", "Another", "Member", "Own pass"])
        self.assertEqual(
            found[0],
            {
                "id": visited.pk,
                "name": "Visited",
                "country": "CH",
                "lifts": {"ridden": 1, "total": 1},
                "pistes": {"ridden": 0, "total": 0},
                "last_visit": "2026-01-10",
                "on_pass": False,
            },
        )
        self.assertEqual((found[1]["last_visit"], found[1]["on_pass"], found[1]["country"]), (None, True, None))
        # A season takes the passes that overlap it
        self.assertEqual(self.names(season="2024-2025"), ["Old pass"])

    def test_pass_without_a_season_follows_today(self):
        today = date.today()
        network = SkiAreaNetwork.objects.create(name="Net")
        day = timedelta(days=1)
        for name, joined, left in (
            ("Left yesterday", None, today - day),
            ("Leaves today", None, today),
            ("Leaves tomorrow", None, today + day),
            ("Joins next month", today + 30 * day, None),
            ("Joins after the pass", today + 400 * day, None),
        ):
            SkiAreaNetworkMember.objects.create(
                ski_area_network=network, member=make_covered_area(name), valid_from=joined, valid_to=left
            )
        make_pass(self.user, today - 60 * day, today + 90 * day, skiarea_network=network)
        self.assertEqual(self.names(), ["Joins next month", "Leaves today", "Leaves tomorrow"])
        # A season asks what the pass covered during it, not what it covers now
        year = today.year if today.month >= 7 else today.year - 1
        self.assertIn("Left yesterday", self.names(season=f"{year}-{year + 1}"))

    def test_whole_pistes(self):
        area = make_covered_area()
        first, second, third = [make_piste(area) for _ in range(3)]  # over one another, each counted
        Piste.objects.filter(pk__in=[first.pk, second.pk, third.pk]).update(name="Run")
        ride(self.user, area, [second], at(2026, 1, 10))
        ride(self.other, area, [first, third], at(2026, 1, 10))
        self.assertEqual(self.areas()[0]["pistes"], {"ridden": 1, "total": 1})
        self.assertEqual([x["id"] for x in self.ridden(area)["pistes"]], [second.pk])
        self.assertEqual(self.areas(season="2025-2026")[0]["pistes"], {"ridden": 1, "total": 1})
        # A ride in another area doesn't count in this one
        neighbour = make_covered_area("Next")
        ride(self.user, neighbour, [make_piste(neighbour)], at(2026, 1, 9))
        self.assertEqual([a["pistes"] for a in self.areas()], [{"ridden": 1, "total": 1}] * 2)

    def test_a_connection_way_alone_does_not_ride_a_piste(self):
        area = make_covered_area()
        way, link = make_piste(area), make_piste(area, "connection")
        Piste.objects.filter(pk__in=[way.pk, link.pk]).update(name="Run")
        ride(self.user, area, [link])
        self.assertEqual(self.areas()[0]["pistes"], {"ridden": 0, "total": 1})

    def test_newest_visit_first(self):
        for name, day in (("B", 3), ("A", 3), ("C", 5)):
            ride(self.user, make_covered_area(name), [], at(2026, 1, day))
        self.assertEqual(self.names(), ["C", "A", "B"])

    def test_search(self):
        for name in ("Zermatt", "100% Snow", "a_b", "axb"):
            make_covered_area(name)
        SkiArea.objects.create(osm_id=3, name="Zermatt without boundary")
        self.assertEqual(self.names(q="zERM"), ["Zermatt"])
        self.assertEqual(self.names(q="0%"), ["100% Snow"])
        self.assertEqual(self.names(q="%%"), [])
        self.assertEqual(self.names(q="a_"), ["a_b"])
        self.assertEqual(self.names(q=""), [])
        for q in ("z", "z" * 101, "a\x00"):
            self.assertEqual(self.get("/api/v1/areas", 422, q=q)["error"]["code"], "validation_error")
        self.assertEqual(self.areas(q="z" * 100), [])

    def test_search_limit(self):
        for number in range(26):
            make_covered_area(f"Peak {number:02}")
        self.assertEqual(self.names(q="peak"), [f"Peak {number:02}" for number in range(25)])


class QueryCounts(AreasTestCase):
    def queries(self, url, **params):
        with CaptureQueriesContext(connection) as captured:
            self.get(url, **params)
        return len(captured)

    def add_area(self, rides):
        area = make_covered_area()
        lines = [make_lift(area), make_piste(area)]
        make_pass(self.user, skiarea=area)
        for number in range(rides):
            ride(self.user, area, lines, NOON - timedelta(days=number))
        return area

    def all_counts(self, area):
        return [
            self.queries("/api/v1/areas"),
            self.queries("/api/v1/areas", q="alp"),
            self.queries("/api/v1/areas", season="2025-2026"),
            self.queries(f"/api/v1/areas/{area.pk}/ridden"),
        ]

    def test_independent_of_the_number_of_areas_and_rides(self):
        area = self.add_area(1)
        one = self.all_counts(area)
        for _ in range(4):
            self.add_area(1)
        self.assertEqual(self.all_counts(area), one)
        for number in range(1, 20):
            ride(self.user, area, list(Aerialway.objects.all()) + list(Piste.objects.all()), at(2025, 12, number))
        self.assertEqual(self.all_counts(area), one)
