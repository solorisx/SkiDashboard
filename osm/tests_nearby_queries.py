"""What the lists of what is near a place cost."""

import json
from datetime import date
from unittest import mock

from django.contrib.gis.geos import Point
from django.db import connection
from django.test import TransactionTestCase
from django.utils import timezone

from osm import history, nearby
from osm.models import Aerialway, Node, Station, Way, WayNode

DAY = date(2026, 1, 10)


def make_lift(osm_id, lon):
    way = Way.objects.create(osm_id=osm_id)
    lift = Aerialway.objects.create(way=way, aerialway="chair_lift")
    for end, name in enumerate(("first", "last")):
        node = Node.objects.create(osm_id=osm_id * 10 + end, geom=Point(lon, 46 + end / 1000))
        WayNode.objects.create(way=way, node=node, sequence=end)
        station = Station.objects.create(node=node, name=name)
        Aerialway.station_nodes.through.objects.create(aerialway=lift, station=station)


class GoneLiftsQueryTests(TransactionTestCase):
    def test_the_ends_are_read_of_the_lifts_in_the_box_only(self):
        for i in range(40):
            make_lift(100 + i, 7 + i)
        history_sql = []

        def watch(execute, sql, params, many, context):
            if Aerialway._meta.db_table in sql and "ST_MakeEnvelope" in sql:
                history_sql.append((sql, params))
            return execute(sql, params, many, context)

        with mock.patch.object(history, "cutoff", return_value=timezone.now()), connection.execute_wrapper(watch):
            history.absent_lifts(DAY, (6.9, 45.9, 7.1, 46.1))
        ((sql, params),) = history_sql

        with connection.cursor() as cursor:
            cursor.execute("ANALYZE")
            cursor.execute(sql.replace("SELECT", "EXPLAIN (ANALYZE, FORMAT JSON) SELECT", 1), params)
            cursor.nextset()
            plan = cursor.fetchone()[0]
        plan = json.loads(plan) if isinstance(plan, str) else plan

        def loops(node):
            yield node.get("Actual Loops", 0) if node.get("Relation Name") == WayNode._meta.db_table else 0
            for child in node.get("Plans", []):
                yield from loops(child)

        # One lift of forty is in the box: its first and its last node
        self.assertEqual(sum(loops(plan[0]["Plan"])), 2)


class PisteQueriesJitTests(TransactionTestCase):
    """Without an outer test transaction, so the setting has to end with each query's own."""

    def test_jit_is_off_for_them_only(self):
        def jit():
            with connection.cursor() as cursor:
                cursor.execute("SHOW jit")
                return cursor.fetchone()[0]

        during = {}

        def watch(execute, sql, params, many, context):
            for name in ("PISTES_NEAR_SQL", "PISTES_FROM_SQL", "GONE_PARTS_SQL"):
                if sql == getattr(nearby, name):
                    during[name] = jit()
            return execute(sql, params, many, context)

        before = jit()
        here = Point(7, 46, srid=4326)
        # A map that was confirmed once, so that there can be gone ways
        with mock.patch.object(history, "cutoff", return_value=timezone.now()), connection.execute_wrapper(watch):
            nearby.pistes_near(None, here, DAY, (20, 0.8))
            nearby.gone_parts(None, here, ["Run"], [], DAY, (20, 0.8))

        self.assertEqual(during, {"PISTES_NEAR_SQL": "off", "GONE_PARTS_SQL": "off"})
        self.assertEqual((before, jit()), ("on", "on"))
