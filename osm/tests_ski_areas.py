"""Ski areas over several imports: a relation can get a boundary later, and a way can have a relation's number."""

import os
import tempfile
from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.test import TestCase

from activities.area_moves import move_days
from activities.models import Activity
from cost.models import TicketPrice
from osm import osm_parser, topology
from osm.same_areas import gone_outline_q, outline_cutoff
from osm.models import Piste, SkiArea, SkiAreaBoundary, SkiAreaNetwork, SkiAreaNetworkMember, Way, WayNode

ALL = (True, True, True, True)
AREAS_ONLY = (False, False, False, True)
AREA = 1234
NAME = "Example Valley"
PISTE = {"piste:type": "downhill"}
WINTER = {"landuse": "winter_sports", "name": NAME}
SITE = {"type": "site", "site": "piste", "name": NAME}
MULTIPOLYGON = {"type": "multipolygon", "name": NAME, "landuse": "winter_sports"}
CORNERS = {1: (7.00, 46.00), 2: (7.02, 46.00), 3: (7.02, 46.02), 4: (7.00, 46.02)}
# Two ways that together are the outline
HALVES = {10: ([1, 2, 3], PISTE), 11: ([3, 4, 1], PISTE)}


def tag_xml(tags):
    return "".join(f'<tag k="{key}" v="{value}"/>' for key, value in tags.items())


def import_map(ways, relation=None, scope=ALL):
    """Import a made-up file; ``ways`` maps a number to (node numbers, tags), ``relation`` holds the tags of AREA."""
    nodes = "".join(f'<node id="{i}" version="1" lat="{lat}" lon="{lon}"/>' for i, (lon, lat) in CORNERS.items())
    body = "".join(
        f'<way id="{way}" version="1">{"".join(f"<nd ref={chr(34)}{ref}{chr(34)}/>" for ref in refs)}'
        f"{tag_xml(tags)}</way>"
        for way, (refs, tags) in sorted(ways.items())
    )
    if relation:
        members = "".join(f'<member type="way" ref="{way}" role="outer"/>' for way in HALVES)
        body += f'<relation id="{AREA}" version="1">{members}{tag_xml(relation)}</relation>'
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "invented.osm")
        with open(path, "w") as file:
            file.write(f'<?xml version="1.0" encoding="UTF-8"?><osm version="0.6">{nodes}{body}</osm>')
        osm_parser.parse_osm_file(path, scope)


def row_counts():
    models = (Way, WayNode, Piste, SkiArea, SkiAreaBoundary, SkiArea.ways.through)
    return {model.__name__: model.objects.count() for model in models}


def area_way_numbers(area):
    return sorted(area.ways.values_list("osm_id", flat=True))


class RelationGetsBoundaryTests(TestCase):
    def assert_area_with_boundary(self, pk):
        area = SkiArea.objects.get()
        self.assertEqual((area.pk, area.osm_id, area.way.osm_id), (pk, AREA, AREA))
        self.assertIsNotNone(area.geom)
        self.assertEqual(area_way_numbers(area), [10, 11])

    def test_site_relation_that_becomes_a_multipolygon(self):
        import_map(HALVES, SITE)
        area = SkiArea.objects.get()
        self.assertEqual((area.way, area.geom), (None, None))

        with self.assertNoLogs("osm", "ERROR"):
            import_map(HALVES, MULTIPOLYGON)

        self.assert_area_with_boundary(area.pk)

    def test_relation_with_both_tags(self):
        both = {**MULTIPOLYGON, "site": "piste"}
        with self.assertNoLogs("osm", "ERROR"):
            import_map(HALVES, both)

        self.assert_area_with_boundary(SkiArea.objects.get().pk)

        before = row_counts()
        with self.assertNoLogs("osm", "ERROR"):
            import_map(HALVES, both)
        self.assertEqual(row_counts(), before)

    def test_a_third_import_changes_no_row_count(self):
        import_map(HALVES, SITE)
        import_map(HALVES, MULTIPOLYGON)
        before = row_counts()

        with self.assertNoLogs("osm", "ERROR"):
            import_map(HALVES, MULTIPOLYGON)

        self.assertEqual(row_counts(), before)

    def test_days_prices_and_networks_stay_on_the_area(self):
        import_map(HALVES, SITE)
        area = SkiArea.objects.get()
        SkiArea.objects.filter(pk=area.pk).update(daypass_price=60, seasonpass_price=700, country="CH")
        user = User.objects.create_user("skier")
        start = datetime(2026, 1, 10, 9, tzinfo=dt_timezone.utc)
        day = Activity.objects.create(
            user=user,
            name="Day",
            ski_area=area,
            timestamp=start,
            start_time=start,
            total_elapsed_time=timedelta(hours=1),
            total_timer_time=timedelta(hours=1),
            total_distance=1000,
            start_position=Point(7.01, 46.01),
            sport_profile_name="ski",
        )
        price = TicketPrice.objects.create(
            skiarea=area, price=65, valid_from=date(2025, 12, 1), valid_until=date(2026, 4, 30)
        )
        network = SkiAreaNetwork.objects.create(name="Example Network")
        member = SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area)

        import_map(HALVES, MULTIPOLYGON)

        self.assert_area_with_boundary(area.pk)
        for row in (day, price, member):
            row.refresh_from_db()
        self.assertEqual((day.ski_area_id, price.skiarea_id, member.member_id), (area.pk,) * 3)
        area.refresh_from_db()
        self.assertEqual((area.daypass_price.amount, area.seasonpass_price.amount, area.country), (60, 700, "CH"))
        self.assertEqual(price.price.amount, 65)


class WayWithRelationNumberTests(TestCase):
    NEXT = 1235

    def setUp(self):
        import_map(HALVES, SITE)
        self.before = SkiArea.objects.values().get()

    def assert_kept_and_next_stored(self):
        self.assertEqual(SkiArea.objects.values().get(osm_id=AREA), self.before)
        self.assertEqual(SkiArea.objects.get(osm_id=self.NEXT).way.osm_id, self.NEXT)

    def closed_ways(self):
        ring = [1, 2, 3, 4, 1]
        return {AREA: (ring, {**WINTER, "name": "Another place"}), self.NEXT: (ring, WINTER)}

    def test_nothing_is_written(self):
        with self.assertLogs("osm", "WARNING") as logs:
            import_map(self.closed_ways(), scope=AREAS_ONLY)

        self.assert_kept_and_next_stored()
        self.assertFalse(Way.objects.filter(osm_id=AREA).exists())
        self.assertFalse(SkiAreaBoundary.objects.filter(way__osm_id=AREA).exists())
        self.assertEqual([record.levelname for record in logs.records], ["WARNING"])
        self.assertIn(str(AREA), logs.output[0])
        self.assertNotIn("Another place", logs.output[0])

    def test_full_import(self):
        with self.assertNoLogs("osm", "ERROR"):
            import_map({**HALVES, **self.closed_ways()})

        self.assert_kept_and_next_stored()
        self.assertFalse(SkiAreaBoundary.objects.filter(way__osm_id=AREA).exists())


class ClosedWayAreaTests(TestCase):
    def test_a_stored_way_area_is_updated(self):
        ring = [1, 2, 3, 4, 1]
        import_map({20: (ring, WINTER)})
        pk = SkiArea.objects.get().pk

        import_map({20: (ring, {**WINTER, "name": "New name"})})

        area = SkiArea.objects.get()
        self.assertEqual((area.pk, area.name, area.way.osm_id), (pk, "New name", 20))
        self.assertEqual(SkiAreaBoundary.objects.get().name, "New name")


class OutlineDatingTests(TestCase):
    """The outlines of a file are dated together after the areas pass."""

    RING = [1, 2, 3, 4, 1]
    LONG_AGO = datetime(2025, 1, 1, tzinfo=dt_timezone.utc)

    def setUp(self):
        cache.clear()
        self.ways = {number: (self.RING, {**WINTER, "name": f"Place {number}"}) for number in range(20, 26)}
        import_map(self.ways, scope=ALL)
        self.age()

    def age(self):
        SkiArea.objects.update(verified_on=self.LONG_AGO, created_on=self.LONG_AGO)
        topology.bump_map()

    def dates(self):
        return dict(SkiArea.objects.values_list("osm_id", "verified_on"))

    def gone(self):
        return sorted(SkiArea.objects.filter(gone_outline_q(outline_cutoff())).values_list("osm_id", flat=True))

    def without(self, *numbers):
        return {number: way for number, way in self.ways.items() if number not in numbers}

    def test_all_outlines_of_the_file_get_one_date(self):
        import_map(self.without(23), scope=ALL)

        dates = self.dates()
        self.assertEqual(len({dates[number] for number in self.without(23)}), 1)
        self.assertGreater(dates[20], self.LONG_AGO)
        self.assertEqual(dates[23], self.LONG_AGO)
        self.assertEqual(self.gone(), [23])

    def test_a_file_with_half_of_the_outlines_dates_nothing(self):
        with self.assertLogs("osm.osm_parser", "ERROR") as logs:
            import_map(self.without(22, 23, 24), scope=AREAS_ONLY)

        self.assertEqual(set(self.dates().values()), {self.LONG_AGO})
        self.assertEqual(self.gone(), [])
        self.assertEqual(len(logs.output), 1)
        self.assertIn("3 of the 6 outlines", logs.output[0])

    def test_new_outlines_do_not_make_up_for_missing_ones(self):
        ways = self.without(22, 23, 24)
        ways.update({number: (self.RING, WINTER) for number in range(30, 50)})

        with self.assertLogs("osm.osm_parser", "ERROR"):
            import_map(ways, scope=ALL)

        self.assertEqual(self.dates()[20], self.LONG_AGO)
        self.assertEqual(self.gone(), [])

    def test_new_outlines_do_not_make_up_while_nothing_counts_as_gone(self):
        # The former import stopped early: too few are recent for any to be gone
        SkiArea.objects.filter(osm_id=20).update(verified_on=self.LONG_AGO + timedelta(days=30))
        ways = self.without(22, 23, 24)
        ways.update({number: (self.RING, WINTER) for number in range(30, 50)})

        with self.assertLogs("osm.osm_parser", "ERROR"):
            import_map(ways, scope=ALL)

        self.assertEqual(self.dates()[21], self.LONG_AGO)

    def test_an_areas_pass_stopped_half_way_dates_nothing(self):
        real = osm_parser.process_areas

        def stopped(handler):
            if handler.processed_count:
                raise RuntimeError("stopped")
            real(handler)

        with (
            mock.patch.object(osm_parser, "OSM_IMPORT_BATCH", 2),
            mock.patch.object(osm_parser, "process_areas", stopped),
            self.assertRaises(RuntimeError),
        ):
            import_map(self.ways, scope=AREAS_ONLY)

        self.assertEqual(set(self.dates().values()), {self.LONG_AGO})
        self.assertEqual(self.gone(), [])

    def test_an_outline_that_cannot_be_stored_is_dated_too(self):
        real = SkiArea.objects.update_or_create

        def failing(**kwargs):
            if kwargs["osm_id"] == 23:
                raise ValueError("cannot store")
            return real(**kwargs)

        with mock.patch.object(SkiArea.objects, "update_or_create", failing), self.assertLogs("osm", "ERROR"):
            import_map(self.ways, scope=AREAS_ONLY)

        self.assertGreater(self.dates()[23], self.LONG_AGO)
        self.assertEqual(self.gone(), [])

    def test_an_outline_that_is_not_closed_stops_nothing_and_stays_as_stored(self):
        others = self.without(23)
        import_map({**HALVES, **others}, MULTIPOLYGON)
        stored = SkiArea.objects.get(osm_id=AREA).geom
        self.age()
        SkiArea.objects.filter(osm_id=25).delete()

        with self.assertLogs("osm.osm_parser", "WARNING") as logs:
            import_map({**HALVES, 11: ([3, 4], PISTE), **others}, MULTIPOLYGON)

        self.assertEqual(len(logs.output), 1)
        self.assertIn(str(AREA), logs.output[0])
        area = SkiArea.objects.get(osm_id=AREA)
        self.assertEqual(area.geom, stored)
        self.assertGreater(area.verified_on, self.LONG_AGO)
        self.assertTrue(SkiArea.objects.filter(osm_id=25, geom__isnull=False).exists())
        self.assertEqual(self.gone(), [23])

    def test_a_new_outline_that_is_not_closed_is_left_out(self):
        with self.assertLogs("osm.osm_parser", "WARNING"):
            import_map({**HALVES, 11: ([3, 4], PISTE), **self.ways}, MULTIPOLYGON)

        self.assertFalse(SkiArea.objects.filter(osm_id=AREA).exists())
        self.assertGreater(self.dates()[20], self.LONG_AGO)

    def test_a_site_relation_that_lost_its_outline_is_gone(self):
        SkiArea.objects.all().delete()
        others = {number: (self.RING, WINTER) for number in range(20, 25)}
        import_map({**HALVES, **others}, {**MULTIPOLYGON, "site": "piste"})
        self.age()

        import_map({**HALVES, **others}, SITE)

        self.assertEqual(self.gone(), [AREA])

    def test_a_second_import_of_the_same_file_moves_no_day(self):
        user = User.objects.create_user("skier")
        start = datetime(2026, 1, 10, 9, tzinfo=dt_timezone.utc)
        area = SkiArea.objects.get(osm_id=23)
        day = Activity.objects.create(
            user=user,
            name="Day",
            ski_area=area,
            timestamp=start,
            start_time=start,
            total_elapsed_time=timedelta(hours=1),
            total_timer_time=timedelta(hours=1),
            total_distance=1000,
            start_position=Point(7.01, 46.01),
            sport_profile_name="ski",
        )
        for _ in range(2):
            import_map(self.without(23), scope=ALL)
            move_days()

        day.refresh_from_db()
        self.assertEqual(day.ski_area_id, area.pk)
