"""The areas list and the ridden set over HTTP, on invented areas."""

import json
import random
from datetime import date, datetime, timedelta, timezone
from itertools import count
from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon, Point, Polygon
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from activities.models import Activity, Lap, LiftRide, PisteRide
from core.models import UserProfile
from cost.models import SeasonPass
from osm import area_map as area_maps
from osm import history, piste_groups, tests_area_map, tests_piste_groups, topology
from osm.models import Aerialway, Node, Piste, SkiArea, SkiAreaNetwork, SkiAreaNetworkMember, Station, Way, WayNode

from .support import NOON, make_activity, make_lap

_ids = count(8_000_000_001)
_places = count()


def make_covered_area(name="Alp", **fields):
    """A square area of its own, so that no line of another area is inside."""
    # Round again, or late in the whole suite it is past 180°. Never at 7.0, where ``make_lap`` starts its runs
    x = 7.2 + next(_places) % 800 * 0.2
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


def make_twin(area, name="Alp", lifts=3):
    """``area`` once more, as OSM often has it: without a boundary, with its lifts as members."""
    twin = SkiArea.objects.create(osm_id=next(_ids), name=name)
    twin.ways.add(*[make_lift(area).way for _ in range(lifts)])
    return twin


def make_piste(area, kind="downhill"):
    x, y = _corner(area)
    way = Way.objects.create(osm_id=next(_ids))
    geom = LineString((x + 0.02, y + 0.02), (x + 0.03, y + 0.03), srid=4326)
    return Piste.objects.create(way=way, geom=geom, piste_type=kind)


def name_apart(*pistes):
    """Unnamed pistes that touch are one: these are to be several."""
    for piste in pistes:
        Piste.objects.filter(pk=piste.pk).update(name=f"Piste {piste.pk}")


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


def whole(piste, first, started=None, share=100):
    """A line of ``pistes`` of ``/ridden``."""
    return {"id": piste.pk, "share": share, "started": started or first, "first_ridden": first}


def make_pass(user, valid_from=date(2025, 11, 1), valid_until=date(2100, 4, 30), **covered):
    return SeasonPass.objects.create(user=user, valid_from=valid_from, valid_until=valid_until, price=100, **covered)


def at(year, month, day, hour=12, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


def counts(figures):
    """A figure of ``lifts`` or ``pistes`` without the share of the length (``LengthShare`` checks that)."""
    return {key: value for key, value in figures.items() if key != "share"}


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
        found = self.ridden(area)
        self.assertEqual(found["lifts"], [{"id": lift.pk, "first_ridden": "2026-01-05", "rides": 2}])
        self.assertEqual(found["pistes"], [whole(piste, "2026-01-05")])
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
        self.assertEqual(self.ridden(area)["pistes"], [])
        self.assertEqual(counts(self.areas()[0]["pistes"]), {"ridden": 0, "total": 0})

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


class SkiDaysInAnArea(AreasTestCase):
    def setUp(self):
        super().setUp()
        self.area, self.next_door = make_covered_area("Here"), make_covered_area("There")
        self.lift = make_lift(self.area)

    def skied(self, when, area=None, user=None):
        return ride(user or self.user, area or self.area, [self.lift], when)

    def count(self, **params):
        return self.ridden(self.area, **params)["days"]

    def rows(self, **params):
        return self.get("/api/v1/days", area_id=self.area.pk, **params)["count"]

    def on_the_season_page(self, season):
        areas = self.get("/api/v1/recap", season=season)["areas"]
        return next((area["days"] for area in areas if area["id"] == self.area.pk), 0)

    def test_two_recordings_of_a_date_are_one_day_and_two_rows(self):
        self.skied(at(2026, 1, 10, 9))
        self.skied(at(2026, 1, 10, 14))
        self.assertEqual((self.count(), self.rows()), (1, 2))

    def test_a_day_at_the_edge_counts_in_the_season_of_the_seasons(self):
        # 1 July in Zurich, still 30 June in UTC
        UserProfile.objects.update_or_create(user=self.user, defaults={"timezone": "Europe/Zurich"})
        self.skied(at(2025, 6, 30, 22, 30))
        self.assertEqual(self.get("/api/v1/seasons")["seasons"], ["2025-2026"])
        self.assertEqual([self.count(season=s) for s in ("2024-2025", "2025-2026")], [0, 1])
        self.assertEqual([self.rows(season=s) for s in ("2024-2025", "2025-2026")], [0, 1])

    def test_each_period_and_the_season_page_agree(self):
        for when in (at(2024, 12, 1), at(2024, 12, 2), at(2026, 1, 10)):
            self.skied(when)
        self.assertEqual(self.count(), 3)
        for season, expected in (("2024-2025", 2), ("2025-2026", 1), ("2020-2021", 0)):
            self.assertEqual((self.count(season=season), self.on_the_season_page(season)), (expected, expected), season)
        self.get(f"/api/v1/areas/{self.area.pk}/ridden", 404, season="2025")

    def test_only_own_days_assigned_to_the_area(self):
        # A ride on this area's lift, but the day is next door's
        self.skied(at(2026, 1, 10), self.next_door)
        self.skied(at(2026, 1, 11), user=self.other)
        found = self.ridden(self.area)
        self.assertEqual((found["days"], [line["id"] for line in found["lifts"]]), (0, [self.lift.pk]))
        self.assertEqual(self.rows(), 0)
        self.skied(at(2026, 1, 12))
        self.assertEqual((self.count(), self.rows()), (1, 1))

    @override_settings(PREMIUM_ENABLED=True)
    def test_a_limited_plan_counts_this_season_only(self):
        today = date.today()
        start = today.year if today.month >= 7 else today.year - 1
        self.skied(at(start - 1, 8, 1))
        self.skied(at(start, 7, 1))
        self.assertEqual(self.count(season=f"{start}-{start + 1}"), 1)
        for season in ("", f"{start - 1}-{start}"):
            self.get(f"/api/v1/areas/{self.area.pk}/ridden", 403, season=season)
        # Whatever is asked, the list has this season
        self.assertEqual(self.rows(), 1)


class CrossedAreas(AreasTestCase):
    """Days count for one area but can cross into the next."""

    def setUp(self):
        super().setUp()
        self.here, self.there = make_covered_area("Here"), make_covered_area("There")
        self.own, self.over = make_lift(self.here), make_lift(self.there, kind="t-bar")

    def rows(self, **params):
        return {area["name"]: (area["lifts"]["ridden"], area["last_visit"]) for area in self.areas(**params)}

    def test_an_area_ridden_from_next_door_is_listed_with_its_last_day_there(self):
        ride(self.user, self.here, [self.own, self.over], at(2026, 1, 5))
        ride(self.user, self.here, [self.over], at(2026, 1, 7))
        ride(self.user, self.here, [self.own], at(2026, 1, 9))
        ride(self.other, self.here, [self.over], at(2026, 1, 11))
        self.assertEqual(self.rows(), {"Here": (1, "2026-01-09"), "There": (1, "2026-01-07")})
        self.assertEqual(self.names(), ["Here", "There"])
        # Its page agrees on the line, and counts no day of its own
        found = self.ridden(self.there)
        self.assertEqual(([line["id"] for line in found["lifts"]], found["days"]), ([self.over.pk], 0))

    def test_a_piste_alone_and_the_totals(self):
        piste = make_piste(self.there)
        ride(self.user, self.here, [self.own, piste], at(2026, 1, 5))
        (row,) = [area for area in self.areas() if area["name"] == "There"]
        self.assertEqual((row["lifts"]["ridden"], row["pistes"]["ridden"], row["last_visit"]), (0, 1, "2026-01-05"))
        totals = self.get("/api/v1/areas/totals")
        self.assertEqual(
            (totals["lifts"], counts(totals["pistes"])), ({"ridden": 1, "total": 2}, {"ridden": 1, "total": 1})
        )

    def test_a_shared_line_alone_brings_in_no_area(self):
        twin = SkiArea.objects.create(osm_id=next(_ids), name="Twin", geom=self.here.geom)
        ride(self.user, self.here, [self.own, make_piste(self.here)], at(2026, 1, 5))
        self.assertEqual(self.names(), ["Here"])
        self.assertEqual(self.ridden(twin)["days"], 0)
        self.assertEqual(self.get("/api/v1/areas/totals")["lifts"], {"ridden": 1, "total": 1})
        # Listed for a pass it has no day either: its lines are all those of an area with a day
        SeasonPass.objects.create(
            user=self.user, skiarea=twin, price=1, valid_from=date(2020, 1, 1), valid_until=date(2099, 1, 1)
        )
        self.assertEqual({a["name"]: a["last_visit"] for a in self.areas()}, {"Here": "2026-01-05", "Twin": None})

    def test_a_piste_that_runs_on_from_a_listed_area_is_shared(self):
        x, y = _corner(self.here)
        next_to = SkiArea.objects.create(
            osm_id=next(_ids), name="Beside", geom=MultiPolygon(Polygon.from_bbox((x + 0.1, y, x + 0.2, y + 0.1)))
        )
        ways = [make_piste(self.here), make_piste(next_to)]
        for way, ends in zip(ways, ((0.098, 0.0999), (0.1001, 0.102))):
            geom = LineString(*((x + end, y + 0.05) for end in ends), srid=4326)
            Piste.objects.filter(pk=way.pk).update(name="Long Run", geom=geom)
        ride(self.user, self.here, ways, at(2026, 1, 5))
        self.assertEqual(self.names(), ["Here"])
        self.assertEqual(len(self.ridden(next_to)["pistes"]), 1)

    def test_a_day_of_an_outline_the_app_does_not_cover_explains_no_line(self):
        outline = SkiArea.objects.create(osm_id=next(_ids), name="Unnamed ski area", geom=self.there.geom)
        ride(self.user, outline, [self.over], at(2026, 1, 5))
        self.assertEqual(self.rows(), {"There": (1, "2026-01-05")})

    def test_a_piste_brings_in_an_area_only_over_half_and_the_latest_line_dates_it(self):
        x, y = _corner(self.there)
        short, long = make_piste(self.there), make_piste(self.there)
        for way, start, end in ((short, 0.02, 0.022), (long, 0.022, 0.027)):
            geom = LineString((x + start, y + 0.05), (x + end, y + 0.05), srid=4326)
            Piste.objects.filter(pk=way.pk).update(name="Long Run", geom=geom, length=abs(end - start) * 77_000)
        ride(self.user, self.here, [self.own, short], at(2026, 1, 5))
        self.assertEqual(self.names(), ["Here"])
        ride(self.user, self.here, [long], at(2026, 1, 3))
        self.assertEqual(self.names(), ["Here", "There"])
        # Two lines there on different days
        self.assertEqual(self.rows()["There"], (0, "2026-01-05"))

    def test_each_season_by_its_own_rides(self):
        ride(self.user, self.here, [self.over], at(2025, 1, 5))
        ride(self.user, self.here, [self.own], at(2026, 1, 5))
        self.assertEqual(set(self.rows(season="2024-2025")), {"Here", "There"})
        self.assertEqual(self.rows(season="2025-2026"), {"Here": (1, "2026-01-05")})
        self.assertEqual(self.rows()["There"], (1, "2025-01-05"))

    def test_a_lift_of_an_excluded_type_brings_in_no_area(self):
        ride(self.user, self.here, [self.own, self.over], at(2026, 1, 5))
        self.exclude("t-bar")
        self.assertEqual(self.names(), ["Here"])

    def test_an_area_the_app_no_longer_covers(self):
        ride(self.user, self.here, [self.own, self.over], at(2026, 1, 5))
        SkiArea.objects.filter(pk=self.there.pk).update(name="Unnamed ski area")
        self.assertEqual(self.names(), ["Here"])

    def test_search_is_unchanged(self):
        ride(self.user, self.here, [self.own, self.over], at(2026, 1, 5))
        (row,) = self.areas(q="There")
        self.assertEqual((row["lifts"]["ridden"], row["last_visit"]), (1, None))

    def test_an_area_on_a_pass_has_the_day_it_was_crossed_into(self):
        SeasonPass.objects.create(
            user=self.user, skiarea=self.there, price=1, valid_from=date(2020, 1, 1), valid_until=date(2099, 1, 1)
        )
        ride(self.user, self.here, [self.own], at(2026, 1, 5))
        self.assertEqual(self.rows()["There"], (0, None))
        ride(self.user, self.here, [self.over], at(2026, 1, 3))
        self.assertEqual(self.rows()["There"], (1, "2026-01-03"))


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
                "pistes": {"ridden": 0, "total": 0, "share": None},
                "last_visit": "2026-01-10",
                "on_pass": False,
            },
        )
        self.assertEqual((found[1]["last_visit"], found[1]["on_pass"], found[1]["country"]), (None, True, None))
        # A season takes the passes that overlap it
        self.assertEqual(self.names(season="2024-2025"), ["Old pass"])

    def test_country_is_sent_in_capitals(self):
        small, none, empty = [make_covered_area(name) for name in ("Ab", "Bc", "Cd")]
        # update() stores the letters as they are; create() would turn them into capitals
        for area, country in ((small, "ch"), (none, None), (empty, "")):
            SkiArea.objects.filter(pk=area.pk).update(country=country)
            make_pass(self.user, skiarea=area)

        self.assertEqual([a["country"] for a in self.areas()], ["CH", None, None])
        self.assertEqual([a["country"] for a in self.areas(q="Ab")], ["CH"])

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
        ride(self.user, area, [second, third], at(2026, 1, 10))
        ride(self.other, area, [first, third], at(2026, 1, 10))
        self.assertEqual(counts(self.areas()[0]["pistes"]), {"ridden": 1, "total": 1})
        self.assertEqual([(x["id"], x["share"]) for x in self.ridden(area)["pistes"]], [(first.pk, 66)])
        self.assertEqual(counts(self.areas(season="2025-2026")[0]["pistes"]), {"ridden": 1, "total": 1})
        # A ride in another area doesn't count in this one
        neighbour = make_covered_area("Next")
        ride(self.user, neighbour, [make_piste(neighbour)], at(2026, 1, 9))
        self.assertEqual([counts(a["pistes"]) for a in self.areas()], [{"ridden": 1, "total": 1}] * 2)

    def test_a_connection_way_alone_does_not_ride_a_piste(self):
        area = make_covered_area()
        way, link = make_piste(area), make_piste(area, "connection")
        Piste.objects.filter(pk__in=[way.pk, link.pk]).update(name="Run")
        ride(self.user, area, [link])
        self.assertEqual(counts(self.areas()[0]["pistes"]), {"ridden": 0, "total": 1})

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
        for q in ("z", "  z  ", "%", "z" * 101, "a\x00"):
            self.assertEqual(self.get("/api/v1/areas", 422, q=q)["error"]["code"], "validation_error")
        self.assertEqual(self.areas(q="z" * 100), [])
        # The length is that of the text without the spaces around it
        self.assertEqual(self.areas(q=f"  {'z' * 100}  "), [])

    def test_search_ignores_accents_case_and_spaces(self):
        for name in [
            "Les 3 Vallées",
            "Åre",
            "Ålesund",
            "Tromsø",
            "Łódź Hill",
            "Đinh",
            "Ærø",
            "L’Alpe d´Huez",
            "Sarıkamış",
            "Val d’Œuf",
        ]:
            make_covered_area(name)
        for q in ["vallees", " Vallées ", "VALLEES", "vallée"]:
            self.assertEqual(self.names(q=q), ["Les 3 Vallées"], q)
        self.assertEqual(self.names(q="are"), ["Åre"])
        for q, found in [
            ("tromso", "Tromsø"),
            ("lodz", "Łódź Hill"),
            ("dinh", "Đinh"),
            ("aero", "Ærø"),
            ("sarikamis", "Sarıkamış"),
            ("oeuf", "Val d’Œuf"),
        ]:
            self.assertEqual(self.names(q=q), [found], q)
        for q in ["l'alpe d'huez", "L’ALPE D`HUEZ", "l‘alpe dʼhuez"]:
            self.assertEqual(self.names(q=q), ["L’Alpe d´Huez"], q)
        # A plain text also finds a plain name when it is typed with an accent
        make_covered_area("Arena")
        self.assertEqual(self.names(q="aréna"), ["Arena"])

    def test_search_of_spaces_or_accents(self):
        make_covered_area("Alp")
        self.assertEqual(self.names(q="     "), [])
        # Nothing is left to look for
        self.assertEqual(self.names(q="\u0301\u0301"), [])

    def test_search_order(self):
        for name in ["Zz Glacier", "Aaberg", "Abergen", "Berg Zwei", "Alt-Berg", "Bergün", "Über Berg", "Oberg"]:
            make_covered_area(name)
        self.assertEqual(
            self.names(q="berg"),
            # begins with it; a word begins with it; the rest. By name inside, accents aside
            ["Berg Zwei", "Bergün", "Alt-Berg", "Über Berg", "Aaberg", "Abergen", "Oberg"],
        )

    def test_search_order_by_name_ignores_accents(self):
        # As stored, "Zug" comes before "Über": the names are compared without their accents
        for name in ["Berg Zug", "Berg Über"]:
            make_covered_area(name)
        self.assertEqual(self.names(q="berg"), ["Berg Über", "Berg Zug"])

    def test_search_limit(self):
        for number in range(26):
            make_covered_area(f"Peak {number:02}")
        self.assertEqual(self.names(q="peak"), [f"Peak {number:02}" for number in range(25)])


def of(ridden, total):
    return {"ridden": ridden, "total": total}


class Totals(AreasTestCase):
    def totals(self, **params):
        found = self.get("/api/v1/areas/totals", **params)
        return {**found, "pistes": counts(found["pistes"])}

    def passes(self, **params):
        return {found["name"]: found for found in self.totals(**params)["passes"]}

    def network(self, name, *areas, **fields):
        network = SkiAreaNetwork.objects.create(name=name)
        for area in areas:
            SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area, **fields)
        return network

    def twin(self, area, name, east=0.0, north=0.0):
        """Another area over the same ground, and some degrees further east and north."""
        x1, y1, x2, y2 = area.geom.extent
        geom = MultiPolygon(Polygon.from_bbox((x1, y1, x2 + east, y2 + north)), srid=4326)
        return SkiArea.objects.create(osm_id=next(_ids), name=name, geom=geom)

    def test_a_line_in_two_areas_counts_once(self):
        area = make_covered_area()
        twin = self.twin(area, "Twin")
        lift, _ = make_lift(area), make_lift(area)
        piste, other = make_piste(area), make_piste(area)
        name_apart(piste, other)
        ride(self.user, area, [lift, piste])
        make_pass(self.user, skiarea_network=self.network("Net", area, twin))
        self.assertEqual([row["lifts"] for row in self.areas()], [of(1, 2)] * 2)
        found = self.totals()
        self.assertEqual((found["lifts"], found["pistes"]), (of(1, 2), of(1, 2)))
        [only] = found["passes"]
        self.assertEqual((only["lifts"], only["pistes"]), (of(1, 2), of(1, 2)))
        self.assertEqual(only["area_ids"], [area.pk, twin.pk])

    def test_piste_groups_of_two_areas_that_share_a_way_are_one(self):
        wide = make_covered_area("Wide")
        narrow = self.twin(wide, "Narrow", east=-0.05)
        x, y = _corner(wide)
        # The lowest way of the piste lies only in the wide area, so its two groups have different ids
        outside, inside = make_piste(wide), make_piste(wide)
        for piste, ends in (
            (outside, ((x + 0.07, y + 0.02), (x + 0.055, y + 0.025))),
            (inside, ((x + 0.055, y + 0.025), (x + 0.04, y + 0.03))),
        ):
            piste.geom = LineString(*ends, srid=4326)
            piste.save()
        Piste.objects.filter(pk__in=[outside.pk, inside.pk]).update(name="Run")
        Piste.objects.filter(pk=inside.pk).update(length=2 * outside.length)
        # The same name far away is another piste
        other = make_covered_area("Other")
        Piste.objects.filter(pk=make_piste(other).pk).update(name="Run")
        ride(self.user, wide, [inside])
        for covered in (wide, narrow, other):
            make_pass(self.user, skiarea=covered)
        rows = {row["name"]: counts(row["pistes"]) for row in self.areas()}
        self.assertEqual(rows, {"Wide": of(1, 1), "Narrow": of(1, 1), "Other": of(0, 1)})
        self.assertEqual(self.totals()["pistes"], of(1, 2))

    def test_parts_joined_only_outside_an_area_are_one_piste_there(self):
        area = make_covered_area()
        wide = self.twin(area, "Wide", north=0.05)
        x, y = _corner(area)
        first, second, bridge = make_piste(area), make_piste(area), make_piste(area)
        # Two ways further apart than one piste may be cut, and one north of the narrow area that reaches both
        for piste, line in (
            (first, ((x + 0.01, y + 0.09), (x + 0.02, y + 0.099))),
            (second, ((x + 0.08, y + 0.099), (x + 0.09, y + 0.09))),
            (bridge, ((x + 0.02, y + 0.101), (x + 0.08, y + 0.101))),
        ):
            piste.geom = LineString(*line, srid=4326)
            piste.save()
        Piste.objects.filter(pk__in=[first.pk, second.pk, bridge.pk]).update(name="Run")
        make_pass(self.user, skiarea=area)
        make_pass(self.user, skiarea=wide)
        self.assertEqual(self.passes()["Alp"]["pistes"], of(0, 1))  # as in its row
        self.assertEqual(self.passes()["Wide"]["pistes"], of(0, 1))
        self.assertEqual(self.totals()["pistes"], of(0, 1))

    def test_one_area_on_one_pass_matches_its_row(self):
        area = make_covered_area()
        lines = [make_lift(area), make_lift(area), make_piste(area), make_piste(area)]
        name_apart(*lines[2:])
        ride(self.user, area, lines[1:3])
        make_pass(self.user, skiarea=area)
        [row], found = self.areas(), self.totals()
        figures = {"lifts": row["lifts"], "pistes": counts(row["pistes"])}
        self.assertEqual(figures, {"lifts": of(1, 2), "pistes": of(1, 2)})
        self.assertEqual(found, {**figures, "passes": [{"name": "Alp", "area_ids": [area.pk], **figures}]})

    def test_passes(self):
        shared, first, second, former = [make_covered_area(name) for name in ("Shared", "A", "B", "Former")]
        for area in (shared, first, second, former):
            make_lift(area)
        one = self.network("one", shared, first)
        SkiAreaNetworkMember.objects.create(ski_area_network=one, member=former, valid_to=date(2025, 10, 1))
        two = self.network("Two", shared, second)
        make_pass(self.user, skiarea_network=two)
        make_pass(self.user, skiarea_network=one)
        make_pass(self.user, date(2025, 12, 1), date(2099, 4, 30), skiarea_network=one)
        make_pass(self.user, date(2024, 11, 1), date(2025, 4, 30), skiarea=former)
        uncovered = SkiArea.objects.create(osm_id=4, name="No boundary")
        make_pass(self.user, skiarea_network=self.network("Zed", uncovered))
        make_pass(self.user, skiarea_network=self.network("All left", former, valid_to=date(2025, 1, 1)))
        found = self.totals()
        self.assertEqual(
            [(p["name"], p["area_ids"], p["lifts"]) for p in found["passes"]],
            [
                ("All left", [], of(0, 0)),
                ("one", [shared.pk, first.pk], of(0, 2)),
                ("Two", [shared.pk, second.pk], of(0, 2)),
                ("Zed", [], of(0, 0)),
            ],
        )
        self.assertEqual(found["lifts"], of(0, 3))

    def test_no_pass(self):
        area = make_covered_area()
        lift = make_lift(area)
        ride(self.user, area, [lift])
        self.assertEqual(self.totals(), {"lifts": of(1, 1), "pistes": of(0, 0), "passes": []})

    def test_nothing_at_all(self):
        self.assertEqual(self.totals(), {"lifts": of(0, 0), "pistes": of(0, 0), "passes": []})

    def test_season_and_excluded_lift_types(self):
        area = make_covered_area()
        chair, carpet = make_lift(area), make_lift(area, "magic_carpet")
        ride(self.user, area, [chair], at(2025, 1, 10))
        ride(self.user, area, [carpet], at(2026, 1, 10))
        make_pass(self.user, date(2024, 11, 1), date(2025, 4, 30), skiarea=area)
        self.exclude()
        self.assertEqual(self.totals()["lifts"], of(2, 2))
        self.assertEqual(self.totals()["passes"], [])  # expired
        season = self.totals(season="2024-2025")
        self.assertEqual((season["lifts"], season["passes"][0]["lifts"]), (of(1, 2), of(1, 2)))
        self.assertEqual(self.totals(season="2020-2021"), {"lifts": of(0, 0), "pistes": of(0, 0), "passes": []})
        self.exclude("magic_carpet")
        self.assertEqual(self.totals()["lifts"], of(1, 1))
        for bad in ("2025", "x"):
            self.get("/api/v1/areas/totals", 404, season=bad)

    @override_settings(PREMIUM_ENABLED=True)
    def test_plan_limit(self):
        for season in ("", "2024-2025"):
            self.assertEqual(self.get("/api/v1/areas/totals", 403, season=season)["error"]["code"], "plan_limit")
        today = date.today()
        start = today.year if today.month >= 7 else today.year - 1
        self.totals(season=f"{start}-{start + 1}")

    def test_the_other_user_never_shows(self):
        mine, theirs = make_covered_area("Mine"), make_covered_area("Theirs")
        lifts = [make_lift(mine), make_lift(theirs)]
        make_pass(self.user, skiarea=mine)
        make_pass(self.other, skiarea=theirs)
        make_pass(self.other, skiarea_network=self.network("Their net", mine, theirs))
        ride(self.other, mine, lifts)
        expected = {"lifts": of(0, 1), "pistes": of(0, 0)}
        self.assertEqual(self.totals(), {**expected, "passes": [{"name": "Mine", "area_ids": [mine.pk], **expected}]})


class HalfOfThePiste(AreasTestCase):
    def two_ways(self, area, first=500, second=500, name="Run"):
        ways = [make_piste(area), make_piste(area)]
        for way, metres in zip(ways, (first, second)):
            Piste.objects.filter(pk=way.pk).update(name=name, length=metres)
        return ways

    def figures(self, area, **params):
        """Ridden pistes by the areas list, the totals and the next areas, which have to agree."""
        rows = {row["id"]: counts(row["pistes"]) for row in self.areas(**params)}
        totals = counts(self.get("/api/v1/areas/totals", **params)["pistes"])
        found = self.get("/api/v1/areas/next", date=DAY.isoformat(), **params)["areas"]
        self.assertEqual({row["id"]: row["pistes"] for row in found}, rows)
        self.assertEqual(totals, rows[area.pk])
        return rows[area.pk]["ridden"]

    def area(self):
        area = make_covered_area()
        make_lift(area)  # without a lift /areas/next leaves the area out
        make_pass(self.user, date(2024, 11, 1), skiarea=area)
        return area

    def lines(self, area, **params):
        return self.ridden(area, **params)["pistes"]

    def assert_consistent(self, area, **params):
        dated = sum(line["first_ridden"] is not None for line in self.lines(area, **params))
        self.assertEqual(dated, self.figures(area, **params))
        return dated

    def test_up_to_half_and_over(self):
        area = self.area()
        first, second = self.two_ways(area, 300, 700)
        ride(self.user, area, [first], at(2026, 1, 3))
        self.assertEqual(self.lines(area), [whole(first, None, "2026-01-03", 30)])
        self.assertEqual(self.assert_consistent(area), 0)
        ride(self.user, area, [second], at(2026, 1, 5))
        self.assertEqual(self.lines(area), [whole(first, "2026-01-05", "2026-01-03")])
        self.assertEqual(self.assert_consistent(area), 1)

    def test_share_is_rounded_down_and_at_least_one(self):
        area = self.area()
        for metres, share in ((29, 29), (50, 50), (0.5, 1)):
            with self.subTest(metres=metres):
                PisteRide.objects.all().delete()
                Piste.objects.all().delete()
                # Lengths above 100 m, so that both ways count
                first, _ = self.two_ways(area, 1000 * metres, 1000 * (100 - metres))
                topology.bump_map()  # as whatever changes pistes does: the lines of an area are kept
                ride(self.user, area, [first])
                self.assertEqual([x["share"] for x in self.lines(area)], [share])

    def test_halves_in_two_seasons(self):
        area = self.area()
        first, second = self.two_ways(area)
        ride(self.user, area, [first], at(2025, 1, 10))
        ride(self.user, area, [second], at(2026, 1, 10))
        self.assertEqual(self.lines(area), [whole(first, "2026-01-10", "2025-01-10")])
        self.assertEqual(self.assert_consistent(area), 1)
        for season, day in (("2024-2025", "2025-01-10"), ("2025-2026", "2026-01-10")):
            with self.subTest(season):
                self.assertEqual(self.lines(area, season=season), [whole(first, None, day, 50)])
                self.assertEqual(self.assert_consistent(area, season=season), 0)

    def test_each_users_own_half(self):
        area = self.area()
        first, second = self.two_ways(area)
        ride(self.user, area, [first])
        ride(self.other, area, [second])
        self.assertEqual([(x["share"], x["first_ridden"]) for x in self.lines(area)], [(50, None)])
        self.assertEqual(self.assert_consistent(area), 0)

    def test_a_part_outside_the_area(self):
        area = self.area()
        x, y = _corner(area)
        inside, outside = self.two_ways(area, 400, 600)
        for piste, ends in ((inside, (0.08, 0.099)), (outside, (0.101, 0.12))):
            Piste.objects.filter(pk=piste.pk).update(geom=LineString(*((x + d, y + 0.02) for d in ends), srid=4326))
        activity = ride(self.user, area, [outside])
        self.assertEqual(self.lines(area), [whole(inside, "2026-01-10", share=60)])
        self.assertEqual(self.assert_consistent(area), 1)
        self.assertEqual(counts(self.areas()[0]["pistes"]), {"ridden": 1, "total": 1})
        self.assertEqual(self.get(f"/api/v1/days/{activity.pk}")["new"]["pistes"], 1)

    def test_a_long_piste_without_a_name_counts_as_ridden_and_is_new(self):
        area = self.area()
        inside, far = self.two_ways(area, 600, 400, name=None)
        x, y = _corner(area)
        Piste.objects.filter(pk=far.pk).update(geom=LineString((x + 0.06, y + 0.06), (x + 0.07, y + 0.07), srid=4326))
        activity = ride(self.user, area, [inside])
        self.assertEqual(self.lines(area), [whole(inside, "2026-01-10")])
        self.assertEqual(counts(self.areas()[0]["pistes"]), {"ridden": 1, "total": 2})
        day = self.get(f"/api/v1/days/{activity.pk}")
        (row,) = self.get("/api/v1/days")["items"]
        for found in (day, row):
            self.assertEqual(found["new"], {"lifts": 0, "pistes": 1})
        self.assertEqual(day["new_in_season"], {"lifts": 0, "pistes": 1})
        self.assertEqual([x["piste_ids"] for x in day["runs"][0]["pistes"]], [[inside.pk]])

    def test_an_unlabelled_end_is_part_of_the_piste(self):
        from .test_gone import import_without  # which imports from here

        area = self.area()
        x, y = _corner(area)
        ways = [make_piste(area), make_piste(area), make_piste(area)]
        for way, (south, north), name, metres in zip(
            ways, ((20, 23), (23, 24), (24, 25)), ("Red 4", None, None), (300, 150, 120)
        ):
            line = LineString((x + 0.05, y + south / 1000), (x + 0.05, y + north / 1000), srid=4326)
            Piste.objects.filter(pk=way.pk).update(geom=line, name=name, length=metres)
        activity = ride(self.user, area, ways[1:])
        self.assertEqual(self.lines(area), [whole(ways[0], None, started="2026-01-10", share=47)])
        self.assertEqual(counts(self.areas()[0]["pistes"]), {"ridden": 0, "total": 1})
        self.assert_consistent(area)
        PisteRide.objects.create(lap=Lap.objects.get(activity=activity), piste=ways[0], timestamp=activity.start_time)
        self.assertEqual(self.lines(area), [whole(ways[0], "2026-01-10")])
        self.assertEqual(counts(self.areas()[0]["pistes"]), {"ridden": 1, "total": 1})
        day = self.get(f"/api/v1/days/{activity.pk}")
        self.assertEqual([x["name"] for x in day["runs"][0]["pistes"]], ["Red 4"])
        self.assertEqual(day["new"]["pistes"], 1)
        # The same once something is gone from the map, which takes the area page another way
        PisteRide.objects.filter(piste=ways[0]).delete()
        # And two ways without a label that are a group of their own
        alone = [make_piste(area), make_piste(area)]
        for way, south in zip(alone, (40, 41)):
            line = LineString((x + 0.07, y + south / 1000), (x + 0.07, y + (south + 1) / 1000), srid=4326)
            Piste.objects.filter(pk=way.pk).update(geom=line, length=200)
        ride(self.user, area, alone[:1])
        import_without(make_piste(make_covered_area("Elsewhere")))
        cache.clear()
        self.assertEqual(
            self.lines(area),
            [whole(way, None, started="2026-01-10", share=share) for way, share in ((ways[0], 47), (alone[0], 50))],
        )

    # Holds for pistes with a name or number: the others count in the totals and are never new
    def test_new_pistes_of_all_days_are_the_ridden_ones(self):
        area = self.area()
        runs = [self.two_ways(area, name=f"Run {number}") for number in range(3)]
        days = [
            ride(self.user, area, [runs[0][0], runs[1][0], runs[1][1]], at(2026, 1, 3)),
            ride(self.user, area, [runs[0][1], runs[2][0]], at(2026, 1, 4)),
            ride(self.user, area, [*runs[0], *runs[1]], at(2026, 1, 5)),
        ]
        new = [self.get(f"/api/v1/days/{day.pk}")["new"]["pistes"] for day in days]
        self.assertEqual(new, [1, 1, 0])
        self.assertEqual((self.figures(area), sum(new)), (2, 2))
        self.assertEqual(self.assert_consistent(area), 2)


DAY = date(2026, 1, 10)
ONE = timedelta(days=1)


class Next(AreasTestCase):
    def next(self, day=DAY, **params):
        return self.get("/api/v1/areas/next", date=day.isoformat(), **params)

    def listed(self, day=DAY, **params):
        return [area["name"] for area in self.next(day, **params)["areas"]]

    def area(self, name="Alp"):
        area = make_covered_area(name)
        make_lift(area)
        return area

    def network(self, name, *areas, **fields):
        network = SkiAreaNetwork.objects.create(name=name)
        for area in areas:
            SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area, **fields)
        return network

    def test_first_and_last_day_of_a_pass(self):
        make_pass(self.user, date(2025, 12, 1), date(2026, 3, 31), skiarea=self.area())
        for day, covered in (
            (date(2025, 11, 30), False),
            (date(2025, 12, 1), True),
            (date(2026, 3, 31), True),
            (date(2026, 4, 1), False),
        ):
            with self.subTest(day):
                found = self.next(day)
                self.assertEqual((found["on_pass"], len(found["areas"])), (covered, int(covered)))

    def test_first_and_last_day_of_a_membership(self):
        first, last = date(2026, 1, 5), date(2026, 1, 20)
        network = self.network("Net", self.area(), valid_from=first, valid_to=last)
        make_pass(self.user, date(2025, 11, 1), date(2026, 4, 30), skiarea_network=network)
        for day, covered in ((first - ONE, False), (first, True), (last, True), (last + ONE, False)):
            with self.subTest(day):
                self.assertEqual(self.next(day)["on_pass"], covered)

    def test_a_member_that_left(self):
        network = self.network("Net", self.area("Former"), valid_to=DAY - ONE)
        SkiAreaNetworkMember.objects.create(ski_area_network=network, member=self.area("Member"))
        make_pass(self.user, date(2025, 11, 1), date(2026, 4, 30), skiarea_network=network)
        self.assertEqual(self.listed(), ["Member"])
        self.assertIn("Former", self.names(season="2025-2026"))

    def test_passes_of_an_area(self):
        shared, limited = self.area("alpha"), self.area("Limited")
        network = self.network("Net", shared)
        SkiAreaNetworkMember.objects.create(ski_area_network=network, member=limited, max_days=4)
        make_pass(self.user, skiarea_network=network)
        make_pass(self.user, date(2025, 12, 1), skiarea_network=network)
        make_pass(self.user, skiarea=shared)
        found = self.next()
        self.assertEqual(
            [(a["name"], a["passes"]) for a in found["areas"]],
            [
                ("alpha", [{"name": "alpha", "max_days": None}, {"name": "Net", "max_days": None}]),
                ("Limited", [{"name": "Net", "max_days": 4}]),
            ],
        )

    def test_a_network_named_like_an_area(self):
        area = self.area()
        make_pass(self.user, skiarea=area)
        make_pass(self.user, skiarea_network=self.network("Alp", area, max_days=4))
        self.assertEqual(self.next()["areas"][0]["passes"], [{"name": "Alp", "max_days": None}])

    def test_without_a_pass_on_the_day(self):
        visited, owned = self.area("Visited"), self.area("Owned")
        ride(self.user, visited, [])

        def check(upcoming):
            found = self.next()
            self.assertEqual((found["on_pass"], found["upcoming"]), (False, upcoming))
            self.assertEqual([(a["name"], a["passes"]) for a in found["areas"]], [("Visited", [])])

        check(None)
        make_pass(self.user, date(2024, 11, 1), DAY - ONE, skiarea=owned)
        check(None)
        make_pass(self.user, DAY + 30 * ONE, skiarea=owned)
        make_pass(self.user, DAY + ONE, skiarea_network=self.network("Soon", owned))
        make_pass(self.other, DAY + ONE, skiarea=visited)
        check({"name": "Soon", "valid_from": "2026-01-11"})

    def test_upcoming_while_another_pass_runs(self):
        make_pass(self.user, skiarea=self.area("Now"))
        make_pass(self.user, DAY + ONE, skiarea=self.area("Later"))
        found = self.next()
        self.assertEqual((found["on_pass"], self.listed()), (True, ["Now"]))
        self.assertEqual(found["upcoming"], {"name": "Later", "valid_from": "2026-01-11"})

    def test_on_a_pass_day_only_the_areas_of_the_pass_are_listed(self):
        ride(self.user, self.area("Visited"), [])
        make_pass(self.user, skiarea=self.area("Owned"))
        self.assertEqual(self.listed(), ["Owned"])

    def test_a_pass_on_its_first_day_is_not_upcoming(self):
        make_pass(self.user, DAY, skiarea=self.area())
        self.assertIsNone(self.next()["upcoming"])

    def test_a_pass_without_area_and_network(self):
        make_pass(self.user)
        make_pass(self.user, DAY + ONE)
        self.assertEqual(self.next(), {"on_pass": False, "areas": [], "upcoming": None, "unmapped": 0})
        make_pass(self.user, DAY + 2 * ONE, skiarea=self.area())
        self.assertEqual(self.next()["upcoming"], {"name": "Alp", "valid_from": "2026-01-12"})

    def test_no_days_in_a_membership_means_no_limit(self):
        area = self.area()
        make_pass(self.user, skiarea_network=self.network("Net", area, max_days=0))
        self.assertEqual(self.next()["areas"][0]["passes"], [{"name": "Net", "max_days": None}])
        # Joined with a limited pass of the same name, no limit still counts
        SkiAreaNetworkMember.objects.filter(member=area).update(max_days=4)
        make_pass(self.user, skiarea=area)
        SkiArea.objects.filter(pk=area.pk).update(name="Net")
        self.assertEqual(self.next()["areas"][0]["passes"], [{"name": "Net", "max_days": None}])
        SkiAreaNetworkMember.objects.filter(member=area).update(max_days=0)
        self.assertEqual(self.next()["areas"][0]["passes"], [{"name": "Net", "max_days": None}])

    def test_nothing_at_all(self):
        self.assertEqual(self.next(), {"on_pass": False, "areas": [], "upcoming": None, "unmapped": 0})

    def test_unmapped(self):
        uncovered = self.area("Unnamed area")  # not covered, although it has a lift
        carpet_only = make_covered_area("Carpet")
        make_lift(carpet_only, "magic_carpet")
        pistes_only = make_covered_area("Pistes")
        make_piste(pistes_only)
        areas = [self.area(), uncovered, carpet_only, pistes_only]
        make_pass(self.user, skiarea_network=self.network("Net", *areas))
        self.exclude("magic_carpet")
        found = self.next()
        self.assertEqual((self.listed(), found["unmapped"]), (["Alp"], 3))
        self.assertTrue(found["on_pass"])
        # The same areas as visited ones, without a pass on the day
        for area in areas:
            ride(self.user, area, [])
        found = self.next(date(2020, 1, 1))
        self.assertEqual(([a["name"] for a in found["areas"]], found["unmapped"]), (["Alp"], 3))
        self.exclude()
        self.assertEqual((self.listed(), self.next()["unmapped"]), (["Alp", "Carpet"], 2))

    def test_unmapped_counts_an_area_and_its_outline_once(self):
        listed, outline = make_covered_area("Listed"), make_covered_area("Carpet")
        twins = [make_twin(listed), make_twin(outline), make_twin(outline)]
        network = self.network("Net", listed, *twins)
        make_pass(self.user, skiarea_network=network)
        # The lifts of "Carpet" are magic carpets, which this user leaves out: it has nothing to list
        Aerialway.objects.filter(way__ski_areas__in=twins[1:]).update(aerialway="magic_carpet")
        self.exclude("magic_carpet")
        for members in ([], [outline]):
            with self.subTest(outline_on_the_pass=bool(members)):
                for area in members:
                    SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area)
                found = self.next()
                self.assertEqual(([a["name"] for a in found["areas"]], found["unmapped"]), (["Listed"], 1))

    def test_unmapped_after_a_listed_outline_that_is_gone(self):
        former = self.area("Former")
        twin = make_twin(former)
        outline = SkiArea.objects.create(osm_id=next(_ids), name="Outline", geom=former.geom)
        for area, when in ((former, at(2025, 1, 1)), (outline, at(2025, 12, 1))):
            SkiArea.objects.filter(pk=area.pk).update(verified_on=when)
        topology.bump_map()
        make_pass(self.user, skiarea_network=self.network("Net", former, twin))
        found = self.next()
        # The listed one is the same place as the twin
        self.assertEqual(([a["name"] for a in found["areas"]], found["unmapped"]), (["Former"], 0))

    def test_figures_match_the_areas_list(self):
        area, other = self.area(), self.area("Beta")
        lines = [make_lift(area), make_piste(area), make_piste(area), make_lift(other)]
        ride(self.user, area, lines[:2], at(2025, 1, 10))
        ride(self.user, other, lines[3:], at(2026, 1, 3))
        # Passes from 2024 on, so that the areas list holds both areas in either season
        make_pass(self.user, date(2024, 11, 1), skiarea=area)
        make_pass(self.user, date(2024, 11, 1), skiarea=other)
        for season in ("", "2024-2025", "2025-2026"):
            with self.subTest(season):
                rows = {r["id"]: r for r in self.areas(season=season)}
                found = self.next(season=season)
                # A season limits what was ridden, not which passes count
                self.assertEqual([a["id"] for a in found["areas"]], [area.pk, other.pk])
                for row in found["areas"]:
                    for key in ("lifts", "pistes", "last_visit"):
                        expected = rows[row["id"]][key]
                        self.assertEqual(row[key], counts(expected) if key == "pistes" else expected)

    def test_invalid_date(self):
        for params in ({}, {"date": ""}, {"date": "2026-13-01"}, {"date": "tomorrow"}):
            with self.subTest(params):
                error = self.get("/api/v1/areas/next", 422, **params)["error"]
                self.assertEqual(error["code"], "validation_error")
        self.next(season="2025-2026")
        self.get("/api/v1/areas/next", 404, date=DAY.isoformat(), season="x")

    @override_settings(PREMIUM_ENABLED=True)
    def test_plan_limit(self):
        for season in ("", "2024-2025"):
            error = self.get("/api/v1/areas/next", 403, date=DAY.isoformat(), season=season)["error"]
            self.assertEqual(error["code"], "plan_limit")
        today = date.today()
        start = today.year if today.month >= 7 else today.year - 1
        self.next(season=f"{start}-{start + 1}")


def piste_groups_queued():
    """As if the grouping of pistes was queued already, so that every request of a test makes the same queries."""
    topology.map_version()  # made once
    cache.add(piste_groups.LOCK_KEY, 1)


class QueryCounts(AreasTestCase):
    def setUp(self):
        super().setUp()
        piste_groups_queued()

    def queries(self, url, **params):
        with CaptureQueriesContext(connection) as captured:
            self.get(url, **params)
        return len(captured)

    def add_area(self, rides):
        area = make_covered_area()
        lines = [make_lift(area), make_piste(area)]
        Piste.objects.filter(pk=lines[1].pk).update(name=f"Run {area.pk}")
        make_pass(self.user, skiarea=area)
        network = SkiAreaNetwork.objects.create(name=f"Net {area.pk}")
        SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area)
        make_pass(self.user, skiarea_network=network)
        for number in range(rides):
            ride(self.user, area, lines, NOON - timedelta(days=number))
        return area

    def all_counts(self, area):
        # The lines of an area are read and kept once per map version, by the warm-up after an import
        area_maps.members(SkiArea.objects.values_list("pk", flat=True))
        return [
            self.queries("/api/v1/areas"),
            self.queries("/api/v1/areas", q="alp"),
            self.queries("/api/v1/areas", season="2025-2026"),
            self.queries(f"/api/v1/areas/{area.pk}/ridden"),
            self.queries("/api/v1/areas/totals"),
            self.queries("/api/v1/areas/totals", season="2025-2026"),
            self.queries("/api/v1/areas/next", date="2026-01-10"),
            self.queries("/api/v1/areas/next", date="2020-01-01"),
            self.queries("/api/v1/days"),
        ]

    def test_independent_of_the_number_of_areas_and_rides(self):
        area = self.add_area(1)
        history.cutoff()  # read once, then cached: as in every request but the first after an import
        one = self.all_counts(area)
        for _ in range(4):
            self.add_area(1)
        self.assertEqual(self.all_counts(area), one)
        for number in range(1, 20):
            ride(self.user, area, list(Aerialway.objects.all()) + list(Piste.objects.all()), at(2025, 12, number))
        self.assertEqual(self.all_counts(area), one)


class WholeMap(AreasTestCase):
    """One grouping for the whole map: an area's edge changes nothing. Each case with and without the kept one.

    The ways run north, in metres from the area's south-west corner; the boundary is at -1112 m.
    """

    make_area = tests_area_map.WholePistes.make_area
    piste = tests_area_map.WholePistes.piste

    def setUp(self):
        super().setUp()
        self.days = 0
        # Here and not in ``each``: a failure inside its loop would leave the patch in place
        queue = patch.object(piste_groups, "_queue")
        queue.start()
        self.addCleanup(queue.stop)

    def each(self):
        """Once by the walk, once by the kept grouping."""
        for kept in (False, True):
            cache.clear()
            self.client.force_login(self.user)
            piste_groups._held = None
            with self.subTest(entry=kept):
                if kept:
                    piste_groups.build()
                yield kept

    def rode(self, area, *ways):
        self.days += 1
        return ride(self.user, area, ways, at(2026, 1, self.days))

    def on_map(self, area):
        """{way: piste} of the area's map document."""
        found = self.client.get(f"/api/v1/areas/{area.pk}/map")
        self.assertEqual(found.status_code, 200)
        features = json.loads(found.content)["pistes"]["features"]
        return {feature["id"]: feature["properties"]["piste"] for feature in features}

    def lines(self, area):
        return {line["id"]: line["share"] for line in self.ridden(area)["pistes"]}

    def figures(self, area):
        (row,) = [row for row in self.areas() if row["id"] == area.pk]
        return counts(row["pistes"])

    def total(self):
        return counts(self.get("/api/v1/areas/totals")["pistes"])

    def day(self, activity):
        """The ways of each piste on the day's page."""
        (run,) = self.get(f"/api/v1/days/{activity.pk}")["runs"]
        return sorted(item["piste_ids"] for item in run["pistes"])

    def test_an_unlabelled_way_at_the_edge_between_two_pistes_is_its_own(self):
        area = self.make_area()
        blue = self.piste(area, -1500, -1200, "Blue")  # outside
        bare = self.piste(area, -1200, -900, None)
        red = self.piste(area, -900, -600, "Red")
        activity = self.rode(area, bare)
        for _ in self.each():
            self.assertEqual(self.on_map(area), {bare.pk: bare.pk, red.pk: red.pk})
            self.assertEqual(self.lines(area), {bare.pk: 100})
            self.assertEqual(self.figures(area), of(1, 2))
            self.assertEqual(self.total(), of(1, 2))
            self.assertEqual(self.day(activity), [[bare.pk]])

        # A second area that holds Blue
        x, y = area.corner
        south = SkiArea.objects.create(
            osm_id=next(_ids),
            name="South",
            geom=MultiPolygon(Polygon.from_bbox((x - 0.01, y - 0.03, x + 0.01, y - 0.0115)), srid=4326),
        )
        self.rode(south, blue)
        for _ in self.each():
            self.assertEqual(self.total(), of(2, 3))
            self.assertEqual(self.figures(south), of(1, 1))

    def test_a_second_number_outside_the_area_keeps_two_pistes(self):
        area = self.make_area()
        upper = self.piste(area, -900, -700, "Upper", ref="5")
        lower = self.piste(area, -1100, -900, "Lower", ref="5")
        self.piste(area, -1500, -1200, "Lower", ref="6")  # outside
        activity = self.rode(area, upper)
        for _ in self.each():
            self.assertEqual(self.on_map(area), {upper.pk: upper.pk, lower.pk: lower.pk})
            self.assertEqual(self.lines(area), {upper.pk: 100})
            self.assertEqual(self.figures(area), of(1, 2))
            self.assertEqual(self.total(), of(1, 2))
            self.assertEqual(self.day(activity), [[upper.pk]])
        both = self.rode(area, upper, lower)
        for _ in self.each():
            self.assertEqual(self.day(both), [[upper.pk], [lower.pk]])

    def test_parts_joined_only_outside_have_the_lowest_id_inside(self):
        area = self.make_area()
        bridge = self.piste(area, -1500, -1200, "Long", east=1500)
        first = self.piste(area, -1100, -900, "Long")
        second = self.piste(area, -1100, -900, "Long", east=3000)
        activity = self.rode(area, first, second)
        self.assertLess(bridge.pk, first.pk)
        for _ in self.each():
            self.assertEqual(self.on_map(area), {first.pk: first.pk, second.pk: first.pk})
            self.assertEqual(self.lines(area), {first.pk: 57})  # of 700 m, the bridge's 300 m not ridden
            self.assertEqual(self.figures(area), of(1, 1))
            self.assertEqual(self.total(), of(1, 1))
            self.assertEqual(self.day(activity), [[first.pk, second.pk]])

    def test_a_piste_of_two_areas_that_share_no_way_counts_once(self):
        west, east = self.make_area(longitude=7.0), self.make_area(longitude=7.2)
        first = self.piste(west, 0, 200, "Over", east=14_000)
        second = self.piste(east, 0, 200, "Over", east=-100)
        self.rode(west, first)
        self.rode(east, second)
        for _ in self.each():
            self.assertEqual((self.on_map(west), self.on_map(east)), ({first.pk: first.pk}, {second.pk: second.pk}))
            self.assertEqual((self.figures(west), self.figures(east)), (of(1, 1), of(1, 1)))
            self.assertEqual(self.total(), of(1, 1))

    def test_the_grade_on_the_map_is_that_of_the_whole_piste(self):
        area = self.make_area()
        inside = self.piste(area, -1110, -900, "Long Run", piste_difficulty="easy")
        # Entirely outside, longer, and touching the way inside
        outside = self.piste(area, -1500, -1113, "Long Run", piste_difficulty="expert")
        self.assertGreater(outside.length, inside.length)
        for _ in self.each():
            document = json.loads(self.client.get(f"/api/v1/areas/{area.pk}/map").content)
            shown = {f["id"]: f["properties"]["piste_difficulty"] for f in document["pistes"]["features"]}
            self.assertEqual(shown, {inside.pk: "expert"})

    def test_random_ways_cut_by_the_edge_agree_on_day_map_page_and_totals(self):
        for seed in range(10):
            rng = random.Random(seed)
            Activity.objects.all().delete()
            Piste.objects.all().delete()
            self.days = 0
            area = self.make_area(longitude=7.0 + seed / 2)
            ways, made = {}, {}
            souths = {0: -3200, 2: -3200, 30: -3200}
            while len(ways) < 26:
                east = rng.choice((0, 0, 2, 30))
                south = souths[east] + rng.choice((0, 0, 1, 8, 40, 60, 2100))
                north = south + rng.choice((100, 300))
                souths[east] = north
                if -1150 < north < -1070:  # too near the boundary to say by hand on which side
                    continue
                data = {
                    "east": east,
                    "south": south,
                    "north": north,
                    "name": rng.choice((None, None, "Run", "run", "Far", "Far Funpark", "Top")),
                    "ref": rng.choice((None, None, "7", "7", "7 a", "8")),
                    "grade": rng.choice(("easy", "easy", "easy", "advanced", None)),
                    "grooming": rng.choice((None, None, None, None, "backcountry")),
                    "gone": rng.random() < 0.15,
                }
                way = self.piste(
                    area,
                    south,
                    north,
                    data["name"],
                    east=east,
                    ref=data["ref"],
                    piste_difficulty=data["grade"],
                    piste_grooming=data["grooming"],
                    verified_on=tests_piste_groups.GONE if data["gone"] else tests_piste_groups.LATEST,
                )
                ways[way.pk], made[way.pk] = data, way
            ridden = rng.sample(sorted(ways), 10)
            with self.subTest(seed=seed), tests_piste_groups.cutoff_at():
                self.agree(area, ways, made, ridden)

    def agree(self, area, ways, made, ridden):
        activity = self.rode(area, *[made[way] for way in ridden])
        rules = tests_piste_groups.Independent(ways)
        living = [way for way, data in ways.items() if not data["gone"]]
        # The user's gone ways are those ridden
        mine = rules.pistes([*living, *[way for way in ridden if ways[way]["gone"]]])
        maps = rules.pistes(living)
        inside = {way for way in living if ways[way]["north"] > -1112 and ways[way]["grooming"] is None}
        document = {way: min(w for w in group if w in inside) for group in maps for way in group if way in inside}
        counts = {way for way, data in ways.items() if data["north"] - data["south"] > 100 and data["grooming"] is None}
        total, done, lines, all_metres, rode_metres = 0, 0, {}, [], []
        for group in mine:
            counted = [way for way in group & counts if not ways[way]["gone"] or way in ridden]
            length = sum(made[way].length for way in counted)
            rode = sum(made[way].length for way in counted if way in ridden)
            here = [way for way in counted if way in inside]
            if here:
                total += 1
                done += rode > length / 2
                all_metres += [made[way].length for way in counted]
                rode_metres += [made[way].length for way in counted if way in ridden]
                if rode:
                    lines.update({document[way]: max(1, int(100 * rode / length)) for way in here})
        shown = []
        for group in mine:
            on_day = sorted(group & set(ridden))
            if not any(rules.label(way) for way in on_day):
                if not any(rules.label(way) for way in group):
                    on_day = [way for way in on_day if way in counts]
            if on_day:
                shown.append(on_day)
        share = None
        if total:
            rode, all_of = sum(rode_metres), sum(all_metres)
            full = len(rode_metres) == len(all_metres)
            share = 100 if full else 0 if not rode else min(99, max(1, int(100 * rode / all_of)))
        for _ in self.each():
            self.assertEqual(self.on_map(area), document)
            self.assertEqual(self.lines(area), lines)
            (row,) = [row for row in self.areas() if row["id"] == area.pk]
            self.assertEqual(row["pistes"]["share"], share)
            self.assertEqual(self.get("/api/v1/areas/totals")["pistes"]["share"], share)
            self.assertEqual(self.ridden(area)["piste_share"], share)
            self.assertEqual(self.figures(area), of(done, total))
            self.assertEqual(self.total(), of(done, total))
            self.assertEqual(self.day(activity), sorted(shown))


class LengthShare(AreasTestCase):
    """The ridden percentage of the length of the counted pistes, beside their count."""

    def ways(self, area, *lengths, name="Run"):
        ways = []
        for metres in lengths:
            way = make_piste(area)
            Piste.objects.filter(pk=way.pk).update(name=name, length=metres)
            ways.append(way)
        return ways

    def area(self):
        area = make_covered_area()
        make_pass(self.user, date(2024, 11, 1), skiarea=area)
        return area

    def shares(self, area, **params):
        """The share by the list, the totals and the area's page, which have to agree."""
        (row,) = [row for row in self.areas(**params) if row["id"] == area.pk]
        share = row["pistes"]["share"]
        self.assertEqual(self.get("/api/v1/areas/totals", **params)["pistes"]["share"], share)
        self.assertEqual(self.ridden(area, **params)["piste_share"], share)
        return share

    def count(self, area):
        (row,) = self.areas()
        return counts(row["pistes"])

    def test_ridden_twice_counts_once(self):
        area = self.area()
        long, _ = self.ways(area, 900, 300)
        ride(self.user, area, [long], at(2026, 1, 3))
        ride(self.user, area, [long, long], at(2026, 1, 4))
        self.assertEqual((self.shares(area), self.count(area)), (75, of(1, 1)))

    def test_a_part_up_to_half_adds_its_length(self):
        area = self.area()
        short, _ = self.ways(area, 300, 900)
        ride(self.user, area, [short])
        self.assertEqual((self.shares(area), self.count(area)), (25, of(0, 1)))

    def test_99_is_not_100_and_1_is_not_0(self):
        area = self.area()
        ways = self.ways(area, *[1000] * 200, 101)
        self.assertEqual(self.shares(area), 0)
        ride(self.user, area, ways[-1:])
        self.assertEqual(self.shares(area), 1)
        ride(self.user, area, ways[1:-1])
        self.assertEqual(self.shares(area), 99)  # 99.5 % ridden
        ride(self.user, area, ways[:1])
        self.assertEqual(self.shares(area), 100)

    def test_100_needs_every_way(self):
        area = self.area()
        long, _ = self.ways(area, 10**11, 101)  # as near to 100 as rounding can reach
        ride(self.user, area, [long])
        self.assertEqual(self.shares(area), 99)

    def test_without_a_counted_piste_there_is_none(self):
        area = self.area()
        (short,) = self.ways(area, 100)
        ride(self.user, area, [short])
        self.assertIsNone(self.shares(area))

    def test_connections_backcountry_and_freeride_are_not_in_it(self):
        area = self.area()
        run_way, _ = self.ways(area, 600, 400)
        others = self.ways(area, 5000, 5000, 5000, name="Other")
        for way, fields in zip(
            others,
            ({"piste_type": "connection"}, {"piste_grooming": "backcountry"}, {"piste_difficulty": "freeride"}),
        ):
            Piste.objects.filter(pk=way.pk).update(**fields)
        ride(self.user, area, [run_way, *others])
        self.assertEqual(self.shares(area), 60)

    def test_a_piste_in_two_areas_is_whole_in_each_and_once_in_the_totals(self):
        west = self.area()
        # Beside it, with a common edge
        x1, y1, x2, y2 = west.geom.extent
        geom = MultiPolygon(Polygon.from_bbox((x2, y1, x2 + 0.1, y2)), srid=4326)
        east = SkiArea.objects.create(osm_id=next(_ids), name="Beside", geom=geom)
        make_pass(self.user, date(2024, 11, 1), skiarea=east)
        # One piste with a way on each side of the edge, and one piste of its own on each side
        over_west, over_east, own_west, own_east = (self.ways(west, m)[0] for m in (200, 800, 300, 500))
        for way, start, end, name in (
            (over_west, x2 - 0.01, x2 - 0.001, "Over"),
            (over_east, x2 + 0.001, x2 + 0.01, "Over"),
            (own_west, x1 + 0.01, x1 + 0.02, "West"),
            (own_east, x2 + 0.05, x2 + 0.06, "East"),
        ):
            geom = LineString((start, y1 + 0.02), (end, y1 + 0.02), srid=4326)
            Piste.objects.filter(pk=way.pk).update(geom=geom, name=name)
        ride(self.user, west, [over_west])
        topology.bump_map()
        rows = {row["id"]: row["pistes"]["share"] for row in self.areas()}
        # Over is 200 of 1,000 m in each; beside it 300 m in the west and 500 m in the east
        self.assertEqual(rows, {west.pk: int(100 * 200 / 1300), east.pk: int(100 * 200 / 1500)})
        self.assertEqual(self.get("/api/v1/areas/totals")["pistes"]["share"], int(100 * 200 / 1800))
        self.assertEqual(self.ridden(east)["piste_share"], rows[east.pk])

    def test_halves_in_two_seasons(self):
        area = self.area()
        first, second = self.ways(area, 500, 500)
        ride(self.user, area, [first], at(2025, 1, 10))
        ride(self.user, area, [second], at(2026, 1, 10))
        self.assertEqual(self.shares(area), 100)
        self.assertEqual(self.shares(area, season="2024-2025"), 50)
        self.assertEqual(self.shares(area, season="2025-2026"), 50)

    def test_every_user_has_their_own(self):
        area = self.area()
        first, second = self.ways(area, 300, 700)
        ride(self.user, area, [first])
        ride(self.other, area, [second])
        self.assertEqual(self.shares(area), 30)

    def test_passes_and_next_areas_have_none(self):
        area = self.area()
        make_lift(area)
        first, _ = self.ways(area, 300, 700)
        ride(self.user, area, [first])
        (found,) = self.get("/api/v1/areas/totals")["passes"]
        (next_area,) = self.get("/api/v1/areas/next", date=DAY.isoformat())["areas"]
        self.assertNotIn("share", found["pistes"])
        self.assertNotIn("share", next_area["pistes"])
