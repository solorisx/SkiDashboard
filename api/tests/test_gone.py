"""Lifts and pistes that are gone from OSM: not in totals and maps, still on the days they were ridden."""

import gzip
import json
from datetime import datetime, timedelta, timezone
from itertools import count
from unittest.mock import ANY, patch

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon, Point, Polygon
from django.core.cache import cache
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from activities.models import Activity, LiftRide, PisteRide
from core.views import _covered_areas
from osm import area_map, history, piste_groups, topology
from osm.models import Aerialway, Piste, Way
from osm.nearby import lifts_near

from .test_areas import AreasTestCase, _corner, at, counts, make_covered_area, make_lift, make_piste, ride

LATEST = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)  # of the last complete import
LAST_SEEN = datetime(2026, 3, 1, 12, tzinfo=timezone.utc)  # of what is gone
_ids = count(8_500_000_001)


def import_without(*gone, seen=LAST_SEEN):
    """As a complete import leaves the database: ``gone`` was not in the file."""
    for model in (Aerialway, Piste):
        model.objects.update(verified_on=LATEST)
        model.objects.filter(pk__in=[line.pk for line in gone if isinstance(line, model)]).update(verified_on=seen)
    topology.bump()


def run(area, name, start, end, **fields):
    """A piste from ``start`` to ``end``, in steps of 0.001 degrees (about 100 m) from the area's corner."""
    x, y = _corner(area)
    geom = LineString(*[(x + 0.02 + dx / 1000, y + 0.02 + dy / 1000) for dx, dy in (start, end)], srid=4326)
    way = Way.objects.create(osm_id=next(_ids))
    return Piste.objects.create(way=way, geom=geom, name=name, **{"piste_type": "downhill", **fields})


class GoneTestCase(AreasTestCase):
    def setUp(self):
        super().setUp()
        self.area = make_covered_area()

    def row(self, **params):
        (row,) = self.areas(**params)
        return {**row, "pistes": counts(row["pistes"])}

    def document(self):
        body, etag = area_map.document(self.area.pk)
        return json.loads(gzip.decompress(body)), etag

    def drawn(self, kind):
        return {feature["id"] for feature in self.document()[0][kind]["features"]}

    def day(self, activity):
        return self.get(f"/api/v1/days/{activity.pk}")


class Totals(GoneTestCase):
    def setUp(self):
        super().setUp()
        self.lifts = [make_lift(self.area) for _ in range(10)]
        self.pistes = [make_piste(self.area) for _ in range(10)]
        for n, piste in enumerate(self.pistes):
            piste.name = f"Run {n}"
            piste.save()
        # An old lift and an old piste, both ridden, and one living of each
        self.gone_lift, self.gone_piste = self.lifts[0], self.pistes[0]
        lines = [*self.lifts[:2], *self.pistes[:2]]
        self.activity = ride(self.user, self.area, lines, at(2026, 1, 10))

    def test_totals_maps_and_lists_leave_out_what_is_gone(self):
        import_without(self.gone_lift, self.gone_piste)
        nine = {"ridden": 1, "total": 9}
        self.assertEqual((self.row()["lifts"], self.row()["pistes"]), (nine, nine))
        totals = self.get("/api/v1/areas/totals")
        self.assertEqual((totals["lifts"], counts(totals["pistes"])), (nine, nine))
        (next_area,) = self.get("/api/v1/areas/next", date="2026-12-24")["areas"]
        self.assertEqual((next_area["lifts"], next_area["pistes"]), (nine, nine))
        found = self.ridden(self.area)
        self.assertEqual([line["id"] for line in found["lifts"]], [self.lifts[1].pk])
        self.assertEqual([line["id"] for line in found["pistes"]], [self.pistes[1].pk])
        self.assertEqual(self.drawn("lifts"), {lift.pk for lift in self.lifts[1:]})
        self.assertEqual(self.drawn("pistes"), {piste.pk for piste in self.pistes[1:]})

    def test_the_day_keeps_both(self):
        import_without(self.gone_lift, self.gone_piste)
        day = self.day(self.activity)
        (entry,) = day["runs"]
        self.assertEqual([lift["lift_id"] for lift in entry["lifts"]], [self.gone_lift.pk, self.lifts[1].pk])
        self.assertEqual({p for item in entry["pistes"] for p in item["piste_ids"]}, {p.pk for p in self.pistes[:2]})
        self.assertEqual(day["area_lifts"], {"ridden": 1, "total": 9, "new": 1, "today": 1})
        lines = self.get(f"/api/v1/days/{self.activity.pk}/map")
        self.assertEqual({line["id"] for line in lines["lifts"]}, {self.gone_lift.pk, self.lifts[1].pk})
        self.assertEqual({line["id"] for line in lines["pistes"]}, {piste.pk for piste in self.pistes[:2]})

    def test_statistics_by_lift_and_piste_keep_the_days(self):
        import_without(self.gone_lift, self.gone_piste)
        for params in ({"lift_id": self.gone_lift.pk}, {"piste_id": self.gone_piste.pk}):
            rows = self.get("/api/v1/days", **params)["items"]
            self.assertEqual([row["id"] for row in rows], [self.activity.pk], params)

    def test_a_row_without_a_date_is_not_gone(self):
        import_without(self.gone_lift, self.gone_piste)
        Aerialway.objects.filter(pk=self.lifts[2].pk).update(verified_on=None)
        Piste.objects.filter(pk=self.pistes[2].pk).update(verified_on=None)
        topology.bump()
        self.assertEqual((self.row()["lifts"]["total"], self.row()["pistes"]["total"]), (9, 9))
        self.assertIn(self.lifts[2].pk, self.drawn("lifts"))
        self.assertIn(self.pistes[2].pk, self.drawn("pistes"))
        self.assertIn(self.lifts[2].pk, [found[0] for found in lifts_near(self.near(), LAST_SEEN.date())])

    def near(self):
        x, y = _corner(self.area)
        return Point(x + 0.01, y + 0.01, srid=4326)

    def test_without_a_cutoff_all_count(self):
        ten = {"ridden": 2, "total": 10}
        # No date, one date for all, and an import that stopped early: most rows are old, so none is gone
        for label in ("undated", "complete", "partial"):
            with self.subTest(label):
                if label == "complete":
                    import_without()
                if label == "partial":
                    Aerialway.objects.exclude(pk=self.lifts[0].pk).update(verified_on=LAST_SEEN)
                    Piste.objects.exclude(pk=self.pistes[0].pk).update(verified_on=LAST_SEEN)
                    topology.bump()
                self.assertFalse(Aerialway.objects.filter(history.gone_q()).exists())
                self.assertEqual((self.row()["lifts"], self.row()["pistes"]), (ten, ten))
                self.assertEqual((len(self.drawn("lifts")), len(self.drawn("pistes"))), (10, 10))
                self.assertEqual(self.day(self.activity)["area_lifts"]["total"], 10)

    def test_the_map_changes_with_an_import(self):
        import_without()
        before, etag = self.document()
        stored = cache.get(f"areamap:{self.area.pk}")["format"]
        import_without(self.gone_lift, self.gone_piste)
        after, new_etag = self.document()
        self.assertNotEqual(new_etag, etag)
        self.assertEqual(cache.get(f"areamap:{self.area.pk}")["format"], stored)
        self.assertEqual(len(after["lifts"]["features"]), len(before["lifts"]["features"]) - 1)

    def test_the_cutoff_is_read_once_per_request(self):
        other = make_covered_area("Beta")
        ride(self.user, other, [make_lift(other), make_piste(other)], at(2026, 1, 11))
        import_without(self.gone_lift, self.gone_piste)
        urls = (
            "/api/v1/areas",
            "/api/v1/areas/totals",
            "/api/v1/areas/next?date=2026-12-24",
            f"/api/v1/areas/{self.area.pk}/ridden",
            f"/api/v1/areas/{self.area.pk}/map",
            "/api/v1/days",
            f"/api/v1/days/{self.activity.pk}",
        )
        for url in urls:
            cache.clear()
            with self.subTest(url), patch.object(history, "cutoff", wraps=history.cutoff) as read:
                self.get(url)
                self.assertEqual(read.call_count, 1)

    def test_no_other_query_than_without_a_cutoff(self):
        urls = (
            "/api/v1/areas",
            "/api/v1/areas/totals",
            f"/api/v1/areas/{self.area.pk}/ridden",
            f"/api/v1/areas/{self.area.pk}/map",
            "/api/v1/days",
            f"/api/v1/days/{self.activity.pk}",
        )
        locmem = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "gone"}}
        with override_settings(CACHES=locmem):
            self.assertIsNone(history.cutoff())  # no line has a date yet
            before = {url: self.count_queries(url) for url in urls}
            import_without(self.gone_lift, self.gone_piste)
            self.assertIsNotNone(history.cutoff())
            for url in urls:
                # With a cutoff the grouping also asks which of its ways are gone (a query and three statements around
                # it), and the area pages first read the gone ways that the user rode. The list and its totals also look
                # for the areas of lines that are ridden and in none of theirs, as gone ones are
                extra = 4 + ("/areas" in url and not url.endswith("/map")) + url.endswith(("/areas", "/areas/totals"))
                self.assertEqual(self.count_queries(url), before[url] + extra, url)

    def count_queries(self, url):
        cache.clear()
        history.cutoff()  # its own queries are the one read that is added
        with CaptureQueriesContext(connection) as context:
            self.get(url)
        return len(context.captured_queries)


class WholePistes(GoneTestCase):
    def setUp(self):
        super().setUp()
        make_lift(self.area)  # the cutoff is read from the lifts

    def test_a_piste_drawn_as_two_others(self):
        blue = run(self.area, "Blue Run", (0, 0), (0, 20))
        upper = run(self.area, "Upper Blue Run", (0, 10), (0, 20))
        lower = run(self.area, "Lower Blue Run", (0, 0), (0, 10))
        ride(self.user, self.area, [blue], at(2026, 1, 5))
        ride(self.user, self.area, [upper, lower], at(2026, 12, 5))
        import_without(blue)
        self.assertEqual(self.row()["pistes"], {"ridden": 2, "total": 2})
        self.assertEqual([line["id"] for line in self.ridden(self.area)["pistes"]], [upper.pk, lower.pk])

    def test_a_gone_part_does_not_lower_the_share(self):
        living = run(self.area, "Blue Run", (0, 0), (0, 10))
        gone = run(self.area, "Blue Run", (0, 10), (0, 40))
        activity = ride(self.user, self.area, [living], at(2026, 12, 5))
        import_without(gone)
        (line,) = self.ridden(self.area)["pistes"]
        self.assertEqual((line["share"], line["first_ridden"]), (100, "2026-12-05"))
        self.assertEqual(self.row()["pistes"], {"ridden": 1, "total": 1})
        self.assertEqual(self.day(activity)["new"]["pistes"], 1)

    def test_a_ridden_gone_part_counts(self):
        living = run(self.area, "Blue Run", (0, 0), (0, 10))
        gone = run(self.area, "Blue Run", (0, 10), (0, 40))
        ride(self.user, self.area, [gone], at(2026, 1, 5))
        later = ride(self.user, self.area, [living], at(2026, 12, 5))
        import_without(gone)
        # Three quarters were ridden before, on the part that is gone: the piste is not new
        self.assertEqual(self.day(later)["new"]["pistes"], 0)
        (line,) = self.ridden(self.area)["pistes"]
        self.assertEqual(line, {"id": living.pk, "share": 100, "started": "2026-01-05", "first_ridden": "2026-01-05"})
        self.assertEqual(self.row()["pistes"], {"ridden": 1, "total": 1})

    def test_a_gone_part_of_an_earlier_season_does_not_lower_this_one(self):
        living = run(self.area, "Blue Run", (0, 0), (0, 10))
        gone = run(self.area, "Blue Run", (0, 10), (0, 40))
        ride(self.user, self.area, [gone], at(2025, 1, 5))
        later = ride(self.user, self.area, [living], at(2026, 12, 5))
        import_without(gone, seen=at(2025, 3, 1))
        day = self.day(later)
        self.assertEqual((day["new"]["pistes"], day["new_in_season"]["pistes"]), (0, 1))
        (line,) = self.ridden(self.area, season="2026-2027")["pistes"]
        self.assertEqual((line["share"], line["first_ridden"]), (100, "2026-12-05"))

    def test_only_the_gone_part_ridden(self):
        living = run(self.area, "Blue Run", (0, 0), (0, 30))
        gone = run(self.area, "Blue Run", (0, 30), (0, 40))
        ride(self.user, self.area, [gone], at(2026, 1, 5))
        import_without(gone)
        (line,) = self.ridden(self.area)["pistes"]
        self.assertEqual((line["id"], line["share"], line["first_ridden"]), (living.pk, 25, None))
        self.assertEqual(self.row()["pistes"], {"ridden": 0, "total": 1})

    def test_the_parts_of_a_removed_piste_stay_one(self):
        first = run(self.area, "Old Run", (0, 0), (0, 10))
        second = run(self.area, "Old Run", (0, 10), (0, 20))
        activity = ride(self.user, self.area, [first, second], at(2026, 1, 5))
        import_without(first, second)
        (entry,) = self.day(activity)["runs"]
        self.assertEqual([item["piste_ids"] for item in entry["pistes"]], [[first.pk, second.pk]])

    def test_a_gone_way_chains_no_living_ones(self):
        # 3 km apart, so only the way between them joins them
        low = run(self.area, "Long Run", (0, 0), (0, 5))
        high = run(self.area, "Long Run", (0, 35), (0, 40))
        between = run(self.area, "Long Run", (0, 5), (0, 35))
        activity = ride(self.user, self.area, [low, high], at(2026, 12, 5))
        self.assertEqual(len(self.day(activity)["runs"][0]["pistes"]), 1)
        import_without(between)
        self.assertEqual(len(self.day(activity)["runs"][0]["pistes"]), 2)
        self.assertEqual(self.row()["pistes"], {"ridden": 2, "total": 2})

    def two_pistes_with_a_gone_way_between(self):
        # 3 km apart, so only the way between them joins them
        low = run(self.area, "Long Run", (0, 0), (0, 5))
        high = run(self.area, "Long Run", (0, 35), (0, 40))
        between = run(self.area, "Long Run", (0, 5), (0, 35))
        return low, high, between

    def test_deleting_one_of_two_pistes_keeps_the_other(self):
        low, high, between = self.two_pistes_with_a_gone_way_between()
        activity = ride(self.user, self.area, [low, high], at(2026, 12, 5))
        Activity.objects.filter(pk=activity.pk).update(processed_on=at(2026, 12, 6))
        import_without(between)
        (entry,) = self.get(f"/api/v1/days/{activity.pk}/rides")["runs"]
        self.assertEqual([item["piste_ids"] for item in entry["pistes"]], [[low.pk], [high.pk]])
        revision = self.get(f"/api/v1/days/{activity.pk}/rides")["revision"]
        url = f"/api/v1/days/{activity.pk}/runs/{entry['id']}/pistes/{low.pk}?revision={revision}"
        self.assertEqual(self.client.delete(url).status_code, 200)
        self.assertEqual(list(PisteRide.objects.values_list("piste", flat=True)), [high.pk])

    def test_a_piste_joined_by_a_way_of_another_day_is_deleted_as_one(self):
        low, high, between = self.two_pistes_with_a_gone_way_between()
        ride(self.user, self.area, [between], at(2026, 1, 5))
        activity = ride(self.user, self.area, [low, high], at(2026, 12, 5))
        Activity.objects.filter(pk=activity.pk).update(processed_on=at(2026, 12, 6))
        import_without(between)
        (entry,) = self.get(f"/api/v1/days/{activity.pk}/rides")["runs"]
        self.assertEqual([item["piste_ids"] for item in entry["pistes"]], [[low.pk, high.pk]])
        revision = self.get(f"/api/v1/days/{activity.pk}/rides")["revision"]
        url = f"/api/v1/days/{activity.pk}/runs/{entry['id']}/pistes/{high.pk}?revision={revision}"
        self.assertEqual(self.client.delete(url).status_code, 200)
        self.assertEqual(list(PisteRide.objects.values_list("piste", flat=True)), [between.pk])

    def test_the_days_of_a_piste_as_the_day_page_joins_it(self):
        low, high, between = self.two_pistes_with_a_gone_way_between()
        lower = ride(self.user, self.area, [low], at(2026, 12, 5))
        upper = ride(self.user, self.area, [high], at(2026, 12, 6))
        other = run(self.area, "Side Run", (30, 0), (30, 5))
        side = ride(self.user, self.area, [other], at(2026, 1, 4))
        import_without(between, other)

        def listed(piste):
            return [row["id"] for row in self.get("/api/v1/days", piste_id=piste.pk)["items"]]

        self.assertEqual((listed(low), listed(high)), ([lower.pk], [upper.pk]))
        old = ride(self.user, self.area, [between], at(2026, 1, 5))
        self.assertEqual(listed(low), [upper.pk, lower.pk, old.pk])
        self.assertEqual(listed(between), [upper.pk, lower.pk, old.pk])
        self.assertEqual(listed(other), [side.pk])


class AreaPageParts(GoneTestCase):
    """Which ways the area page searches the parts of, with a gone way in the database."""

    def setUp(self):
        super().setUp()
        make_lift(self.area)  # the cutoff is read from the lifts

    def line(self, **params):
        (line,) = self.ridden(self.area, **params)["pistes"]
        return line

    def test_other_areas_pistes_are_not_searched(self):
        other = make_covered_area("Beta")
        here = run(self.area, "Blue Run", (0, 0), (0, 10))
        there = run(other, "Far Run", (0, 0), (0, 10))
        gone_there = run(other, "Far Run", (0, 10), (0, 20))
        ride(self.user, self.area, [here, there, gone_there], at(2026, 1, 5))
        import_without(gone_there)
        with patch.object(piste_groups, "lookup", wraps=piste_groups.lookup) as parts:
            self.assertEqual(self.line()["id"], here.pk)
        (call,) = parts.call_args_list
        # The area's ways and the gone ones that the user rode; not what was ridden elsewhere
        self.assertEqual(set(call.args[0]), {here.pk, gone_there.pk})

    def test_a_gone_part_with_only_the_number_counts(self):
        living = run(self.area, "Blue Run", (0, 0), (0, 10), ref="7")
        gone = run(self.area, "", (0, 10), (0, 40), ref=" 7")
        ride(self.user, self.area, [gone], at(2026, 1, 5))
        ride(self.user, self.area, [living], at(2026, 12, 5))
        import_without(gone)
        self.assertEqual((self.line()["share"], self.line()["started"]), (100, "2026-01-05"))

    def test_a_gone_way_of_another_season_does_not_count(self):
        living = run(self.area, "Blue Run", (0, 0), (0, 10))
        gone = run(self.area, "Blue Run", (0, 10), (0, 40))
        ride(self.user, self.area, [gone], at(2026, 1, 5))
        ride(self.user, self.area, [living], at(2026, 12, 5))
        import_without(gone)
        line = self.line(season="2026-2027")
        self.assertEqual((line["share"], line["started"]), (100, "2026-12-05"))
        self.assertEqual(self.line(season="2025-2026")["started"], "2026-01-05")

    def test_a_gone_way_of_another_season_joins_for_every_season(self):
        # 3 km apart, so only the way between them joins them: as on the day's page, in every season
        low = run(self.area, "Long Run", (0, 0), (0, 5))
        high = run(self.area, "Long Run", (0, 35), (0, 40))
        between = run(self.area, "Long Run", (0, 5), (0, 35))
        ride(self.user, self.area, [between], at(2026, 1, 5))
        ride(self.user, self.area, [low], at(2026, 12, 5))
        import_without(between)
        # Half of what counts in the season, on both of the two pieces that the map draws
        found = self.ridden(self.area, season="2026-2027")["pistes"]
        self.assertEqual([(line["id"], line["share"]) for line in found], [(low.pk, 49), (high.pk, 49)])
        self.assertEqual([line["id"] for line in self.ridden(self.area)["pistes"]], [low.pk, high.pk])

    def test_which_gone_ways_that_do_not_count_join(self):
        # 3 km apart, so only a way between them could join them
        low = run(self.area, "Long Run", (0, 0), (0, 5))
        high = run(self.area, "Long Run", (0, 35), (0, 40))
        for fields, joined in (
            ({"piste_type": "sled"}, False),
            ({"piste_difficulty": "freeride"}, False),  # another grade
            ({"piste_grooming": "backcountry"}, True),  # by its name, as on the day's page and as a living one
        ):
            with self.subTest(fields=fields):
                other = run(self.area, "Long Run", (0, 5), (0, 35), **fields)
                ride(self.user, self.area, [other], at(2026, 1, 5))
                ride(self.user, self.area, [low], at(2026, 12, 5))
                import_without(other)
                found = [line["id"] for line in self.ridden(self.area)["pistes"]]
                self.assertEqual(found, [low.pk, high.pk] if joined else [low.pk])
                Activity.objects.all().delete()  # with its rides
                other.delete()

    def test_another_users_gone_way_changes_nothing(self):
        living = run(self.area, "Blue Run", (0, 0), (0, 10))
        gone = run(self.area, "Blue Run", (0, 10), (0, 40))
        ride(self.user, self.area, [living], at(2026, 12, 5))
        import_without(gone)
        before = self.ridden(self.area)
        ride(User.objects.create_user("other"), self.area, [gone, living], at(2026, 1, 5))
        with patch.object(piste_groups, "lookup", wraps=piste_groups.lookup) as parts:
            self.assertEqual(self.ridden(self.area), before)
        self.assertEqual(set(parts.call_args.args[0]), {living.pk})

    def test_a_way_without_a_label_has_its_own_share(self):
        bare = run(self.area, "", (0, 0), (0, 10))
        named = run(self.area, "Blue Run", (20, 0), (20, 10))
        gone = run(self.area, "", (0, 10), (0, 40))
        ride(self.user, self.area, [bare, gone], at(2026, 1, 5))
        import_without(gone)
        found = self.ridden(self.area)["pistes"]
        self.assertEqual([(line["id"], line["share"]) for line in found], [(bare.pk, 100)])
        self.assertNotIn(named.pk, [line["id"] for line in found])

    def test_a_ride_on_a_part_outside_the_area_counts(self):
        inside = run(self.area, "Blue Run", (0, 0), (0, 10))
        x, y = _corner(self.area)
        top = self.area.geom.extent[3]
        # A part that starts where the inside one ends, with the boundary moved between them
        self.area.geom = MultiPolygon(Polygon.from_bbox((x, y, self.area.geom.extent[2], y + 0.0301)), srid=4326)
        self.area.save()
        outside = run(self.area, "Blue Run", (0, 11), (0, 31))
        self.assertLess(self.area.geom.extent[3], top)
        other = run(self.area, "Blue Run", (20, 40), (20, 50))  # any gone way, for the cutoff
        ride(self.user, self.area, [outside], at(2026, 12, 5))
        import_without(other)
        line = self.line()
        self.assertEqual((line["id"], line["share"]), (inside.pk, 66))

    def test_nothing_to_show(self):
        gone = run(self.area, "Blue Run", (0, 0), (0, 10))
        import_without(gone)
        self.assertEqual(
            self.ridden(self.area),
            {"lifts": [], "pistes": [], "piste_share": None, "excluded_lift_types": ANY, "days": 0},
        )
        run(self.area, "Blue Run", (0, 10), (0, 20))
        import_without(gone)
        self.assertEqual(self.ridden(self.area)["pistes"], [])
        ride(self.user, self.area, [gone], at(2026, 1, 5))
        self.assertEqual(len(self.ridden(self.area)["pistes"]), 1)
        empty = make_covered_area("Empty")
        self.assertEqual(self.ridden(empty)["pistes"], [])


class CoverageList(GoneTestCase):
    def test_gone_lifts_are_not_counted(self):
        lifts = [make_lift(self.area) for _ in range(3)]

        def count():
            cache.clear()
            (area,) = _covered_areas()
            return area["lift_count"]

        import_without()
        self.assertEqual(count(), 3)
        import_without(lifts[0])
        self.assertEqual(count(), 2)


class OfferedLifts(GoneTestCase):
    def setUp(self):
        super().setUp()
        self.living, self.gone = make_lift(self.area), make_lift(self.area)
        # Side by side on one line, and both in the map before: neither was drawn in place of the other
        Aerialway.objects.update(created_on=at(2025, 1, 1))

    def offered(self, activity):
        lap = activity.laps.get()
        return [lift["id"] for lift in self.get(f"/api/v1/days/{activity.pk}/runs/{lap.pk}/lifts")]

    def activity(self, start, lifts=()):
        activity = ride(self.user, self.area, lifts, start)
        Activity.objects.filter(pk=activity.pk).update(processed_on=start)  # else it is still being imported
        activity.laps.update(start_position=Point(*[c + 0.01 for c in _corner(self.area)], srid=4326))
        return activity

    def test_by_the_day(self):
        import_without(self.gone)
        both, living = [self.living.pk, self.gone.pk], [self.living.pk]
        self.assertEqual(self.offered(self.activity(at(2026, 1, 10))), both)
        self.assertEqual(self.offered(self.activity(LAST_SEEN + timedelta(days=180))), both)
        self.assertEqual(self.offered(self.activity(LAST_SEEN + timedelta(days=181))), living)
        self.assertEqual(self.offered(self.activity(at(2026, 12, 5))), living)

    def test_a_lift_of_the_day_is_offered_and_can_be_corrected(self):
        activity = self.activity(at(2026, 12, 5), [self.gone])
        import_without(self.gone)
        self.assertEqual(self.offered(activity), [self.living.pk, self.gone.pk])
        lift_ride = LiftRide.objects.get(lap__activity=activity)
        url = f"/api/v1/days/{activity.pk}/rides/lifts/{lift_ride.pk}"
        revision = self.get(f"/api/v1/days/{activity.pk}/rides")["revision"]
        response = self.client.patch(
            url, json.dumps({"uphill": False, "revision": revision}), content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        response = self.client.delete(f"{url}?revision={response.json()['revision']}")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(LiftRide.objects.exists())

    def test_without_a_cutoff_all_are_offered(self):
        self.assertEqual(self.offered(self.activity(at(2026, 12, 5))), [self.living.pk, self.gone.pk])


class LengthShareWithGoneWays(GoneTestCase):
    def setUp(self):
        super().setUp()
        make_lift(self.area)  # the cutoff is read from the lifts

    def share(self, **params):
        share = self.ridden(self.area, **params)["piste_share"]
        (row,) = self.areas(**params)
        self.assertEqual(row["pistes"]["share"], share)
        self.assertEqual(self.get("/api/v1/areas/totals", **params)["pistes"]["share"], share)
        return share

    def test_a_gone_way_counts_on_both_sides_only_in_a_period_that_rode_it(self):
        living = run(self.area, "Blue Run", (0, 0), (0, 10))
        other = run(self.area, "Blue Run", (0, 10), (0, 20))
        gone = run(self.area, "Blue Run", (0, 20), (0, 40))
        ride(self.user, self.area, [gone], at(2025, 1, 5))
        ride(self.user, self.area, [living], at(2026, 1, 5))
        import_without(gone, seen=at(2025, 3, 1))
        metres = {way.pk: way.length for way in (living, other, gone)}
        both = metres[gone.pk] + metres[living.pk]
        self.assertEqual(self.share(), int(100 * both / sum(metres.values())))
        self.assertEqual(
            self.share(season="2025-2026"), int(100 * metres[living.pk] / (metres[living.pk] + metres[other.pk]))
        )
