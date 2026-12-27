"""Why a piste is not on a day: one invented piste per reason, with the figures of the parser."""

import json
from datetime import timedelta
from itertools import count
from unittest import mock

from django.contrib.gis.geos import LineString, Point
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext

from activities import activity_parser, piste_check
from activities.models import Lap, LiftRide, PisteRide, RideCorrection
from activities.ride_edits import add_piste, delete_piste
from api.base import Scope
from osm import history, piste_groups, topology
from osm.models import Aerialway, Node, Piste, Way, WayNode

from .regression.resort import lonlat
from .test_piste_matching import START, PisteCase, along

GONE_BEFORE = START - timedelta(days=30)


class PisteCheckTests(PisteCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        cache.add(piste_groups.LOCK_KEY, 1)  # as if the grouping of pistes was queued already
        self.osm_ids = count(5_000_000_001)  # never one of our own ids
        self.track = []  # (x, y) of the whole recording, with what belongs to no lap

    def lap(self, points, **kwargs):
        """A run of the recording, as ``PisteCase.lap``."""
        lap = super().lap(points, **kwargs)
        self.track += points
        return lap

    def way_beside_the_runs(self, points):
        """A part of the recording that is no run."""
        self.samples += points
        self.track += points

    def parse(self):
        line = LineString([lonlat(*p) for p in self.track], srid=4326)
        self.activity.geom = line
        self.activity.save()
        self.parser._set_history(self.activity, self.streams())
        self.match(self.streams())

    def check(self):
        self.activity.refresh_from_db()
        user = self.activity.user
        return piste_check.check(Scope(user), user, self.activity)

    def pistes(self):
        """{name: piste} of the answer."""
        found = self.check()["pistes"]
        self.assertEqual(len({piste["name"] for piste in found}), len(found))
        return {piste["name"]: piste for piste in found}

    def one(self, name, reason):
        """The first way of the piste ``name``, which has to be left out for ``reason``, and its first run."""
        piste = self.pistes()[name]
        self.assertEqual((piste["counted"], piste["reason"]), (reason is None, reason))
        way = piste["ways"][0]
        return way, way["runs"][0] if way["runs"] else None

    def down(self, length=1000, x=0):
        return self.lap(along((x, length), (x, 0)))

    def gone(self, piste, days):
        """The piste was last seen on the map this long before the day."""
        Piste.objects.filter(pk=piste.pk).update(verified_on=START - timedelta(days=days))
        patched = mock.patch.object(history, "cutoff", return_value=GONE_BEFORE)
        patched.start()
        self.addCleanup(patched.stop)

    def test_counted(self):
        self.piste("Blue", (0, 1000), (0, 0), ref="7", piste_difficulty="easy")
        lap = self.down()
        self.parse()

        way, run = self.one("Blue", None)
        piste = self.pistes()["Blue"]

        self.assertEqual((piste["ref"], piste["difficulty"]), ("7", "easy"))
        self.assertEqual(piste["piste_ids"], [way["id"]])
        self.assertEqual((run["started_at"], run["reason"], run["beside"]), (lap.start_time, None, None))
        self.assertAlmostEqual(run["share"], 1, places=3)
        self.assertGreater(run["along"], 0.99)
        self.assertAlmostEqual(way["metres"], 1000, delta=5)
        self.assertEqual((way["within_75"], way["within_100"]), (1, 1))
        self.assertLess(way["farthest"], 1)

    def test_a_way_has_the_number_of_openstreetmap_and_its_own_label(self):
        self.piste("Named", (0, 1000), (0, 0))
        self.piste("", (400, 1000), (400, 0), ref=" ", piste_type="sled")
        self.down()
        self.way_beside_the_runs(along((400, 0), (400, 1000)))
        self.parse()

        found = {way["id"]: way for piste in self.check()["pistes"] for way in piste["ways"]}

        for row in Piste.objects.select_related("way"):
            self.assertEqual(found[row.pk]["osm_way"], row.way.osm_id)
            self.assertNotIn(found[row.pk]["osm_way"], (row.pk, row.way_id))
        self.assertEqual(sorted((way["name"], way["ref"]) for way in found.values() if way["name"]), [("Named", None)])
        self.assertIn((None, None), [(way["name"], way["ref"]) for way in found.values()])

    def test_share(self):
        self.piste("Long", (0, 1000), (0, 0))
        self.lap(along((0, 1000), (0, 500)))
        self.parse()

        way, run = self.one("Long", "share")

        # 500 m along it and the 50 m past the end of the run
        self.assertAlmostEqual(run["share"], 0.55, places=2)
        self.assertAlmostEqual(way["together"], run["share"], places=6)
        [(start, end)] = way["spans"]
        self.assertAlmostEqual(start, 0, places=3)
        self.assertAlmostEqual(end - start, run["share"], places=6)
        [line] = way["covered"]
        for point, xy in ((line[0], (0, 1000)), (line[-1], (0, 450))):
            for a, b in zip(point, lonlat(*xy)):
                self.assertAlmostEqual(a, b, places=4)
        self.assertAlmostEqual(way["within_75"], 0.575, delta=0.011)
        self.assertAlmostEqual(way["within_100"], 0.6, delta=0.011)
        self.assertAlmostEqual(way["farthest"], 500, delta=3)
        self.assertEqual((run["along"], run["beside"]), (None, None))

    def test_a_little_beside_all_the_way(self):
        self.piste("Off", (0, 1000), (0, 0))
        self.down(x=60)
        self.parse()

        way = self.pistes()["Off"]["ways"][0] if self.pistes() else None
        self.assertIsNone(way)  # nowhere within 50 m

        self.lap(along((60, 1000), (60, 0)) + along((40, 0), (40, 200)))
        self.parse()
        way, run = self.one("Off", "share")
        self.assertLess(run["share"], 0.3)
        self.assertEqual((way["within_75"], way["within_100"]), (1, 1))

    def test_half_on_each_of_two_runs(self):
        self.piste("Long", (0, 1000), (0, 0))
        self.lap(along((0, 1000), (0, 500)))
        self.lap(along((0, 500), (0, 0)))
        self.parse()

        way, _ = self.one("Long", "share")

        self.assertEqual([round(run["share"], 2) for run in way["runs"]], [0.55, 0.55])
        self.assertAlmostEqual(way["together"], 1, places=3)
        self.assertEqual(len(way["spans"]), 1)

    def test_type(self):
        self.piste("Sled run", (0, 1000), (0, 0), piste_type="sled")
        self.piste("Deep snow", (10, 1000), (10, 0), piste_difficulty="freeride")
        self.piste("Tour", (20, 1000), (20, 0), piste_grooming="backcountry")
        self.down()
        self.parse()

        for name in ("Sled run", "Deep snow", "Tour"):
            with self.subTest(name):
                _, run = self.one(name, "type")
                self.assertGreater(run["share"], 0.99)
                self.assertEqual(run["reason"], "type")

    def test_not_then(self):
        self.gone(self.piste("Former", (0, 1000), (0, 0)), days=400)
        self.down()
        self.parse()

        _, run = self.one("Former", "not_then")

        self.assertGreater(run["share"], 0.99)

    def test_area(self):
        corners = [(0, 1000), (30, 1000), (30, 0), (0, 0)]
        piste = self.piste("Field", *corners, corners[0])
        nodes = [Node.objects.create(osm_id=next(self.osm_ids), geom=Point(*lonlat(*xy), srid=4326)) for xy in corners]
        for sequence, node in enumerate([*nodes, nodes[0]]):
            WayNode.objects.create(way=piste.way, node=node, sequence=sequence)
        self.down()
        self.parse()

        way, run = self.one("Field", "area")

        self.assertEqual(run["share"], 0)
        self.assertGreater(way["together"], 0.99)  # of its outline

    def test_no_run(self):
        self.piste("Under the lift", (400, 0), (400, 1000))
        self.piste("Climbed", (800, 0), (800, 1000))
        self.down()
        self.way_beside_the_runs(along((400, 0), (400, 1000)))
        self.lap(along((800, 0), (800, 1000)), ascent=300.0, descent=10.0)
        self.parse()

        for name, metres in (("Under the lift", 400), ("Climbed", 800)):
            with self.subTest(name):
                way, run = self.one(name, "no_run")
                self.assertIsNone(run)
                self.assertEqual((way["together"], way["covered"], way["within_100"]), (0, [], 0))
                self.assertAlmostEqual(way["farthest"], metres, delta=3)

    def test_a_day_of_climbs_only(self):
        self.piste("Climbed", (0, 0), (0, 1000))
        self.lap(along((0, 0), (0, 1000)), ascent=300.0, descent=10.0)
        self.parse()

        way, _ = self.one("Climbed", "no_run")

        self.assertIsNone(way["farthest"])

    def test_crossed(self):
        self.piste("Crossed", (0, 100), (0, 0))
        self.lap(along((-300, 50), (300, 50)))
        self.parse()

        _, run = self.one("Crossed", "crossed")

        self.assertGreater(run["share"], 0.9)
        self.assertLess(run["along"], 0.1)

    def test_redrawn(self):
        old = self.piste("Old line", (5, 1000), (5, 0))
        new = self.piste("New line", (0, 1000), (0, 0))
        self.gone(old, days=60)
        self.down()
        self.parse()

        _, run = self.one("Old line", "redrawn")

        self.assertEqual(run["beside"]["way"], new.pk)
        self.assertGreater(run["beside"]["overlap"], 0.99)
        self.assertIsNone(run["beside"]["metres"])
        self.one("New line", None)

    def test_beside(self):
        self.piste("Left", (40, 1000), (40, 0))
        right = self.piste("Right", (0, 1000), (0, 0))
        self.down()
        self.parse()

        _, run = self.one("Left", "beside")
        beside = run["beside"]

        self.assertEqual(beside["way"], right.pk)
        self.assertEqual((beside["overlap"], beside["fitting"], beside["its_fitting"]), (1, 0, 1))
        self.assertAlmostEqual(beside["metres"], 40, delta=1)
        self.assertAlmostEqual(beside["its_metres"], 0, delta=1)

    def test_removed_by_hand(self):
        piste = self.piste("Blue", (0, 1000), (0, 0))
        lap = self.down()
        self.parse()
        delete_piste(self.activity.user, self.activity.pk, lap.pk, piste.pk, None)

        _, run = self.one("Blue", "removed")

        self.assertGreater(run["share"], 0.99)

    def test_a_removal_before_the_last_parse_says_nothing(self):
        piste = self.piste("Blue", (0, 1000), (0, 0))
        lap = self.down()
        self.parse()
        delete_piste(self.activity.user, self.activity.pk, lap.pk, piste.pk, None)
        RideCorrection.objects.update(activity_version=self.activity.version - 1)

        self.one("Blue", "would_count")

    def test_added_by_hand(self):
        piste = self.piste("Red", (400, 1000), (400, 0))
        lap = self.down()
        self.way_beside_the_runs(along((400, 0), (400, 1000)))
        self.parse()
        add_piste(self.activity.user, self.activity.pk, lap.pk, [piste], None)

        _, run = self.one("Red", None)
        self.assertEqual((run["share"], run["reason"]), (0, None))

        self.activity.refresh_from_db()
        delete_piste(self.activity.user, self.activity.pk, lap.pk, piste.pk, None)
        self.one("Red", "removed")

    def test_short(self):
        self.piste("Blue", (0, 1000), (0, 200))
        self.piste("Link", (0, 80), (0, 0), piste_type="connection")
        self.down()
        self.parse()

        _, run = self.one("Link", "short")

        self.assertEqual((round(run["share"], 2), run["reason"]), (1, "short"))
        self.one("Blue", None)

    def test_unnamed(self):
        self.piste("Blue", (0, 1000), (0, 200))
        self.piste(None, (0, 90), (0, 0))
        self.down()
        self.parse()

        _, run = self.one(None, "unnamed")

        self.assertGreater(run["share"], 0.99)

    def test_would_count(self):
        self.down()
        self.parse()
        self.piste("Drawn later", (0, 1000), (0, 0))

        _, run = self.one("Drawn later", "would_count")

        self.assertGreater(run["share"], 0.99)
        self.assertFalse(PisteRide.objects.exists())

    def test_a_stored_ride_counts_whatever_the_rules_say_now(self):
        piste = self.piste("Moved", (0, 1000), (0, 0))
        self.down()
        self.parse()
        line = LineString([lonlat(*p) for p in ((0, 1000), (0, 700), (900, 700))], srid=4326)
        Piste.objects.filter(pk=piste.pk).update(geom=line)

        _, run = self.one("Moved", None)

        self.assertLess(run["share"], 0.5)

    def test_a_piste_of_three_ways_is_one(self):
        for top in (900, 600, 300):
            self.piste("Blue", (0, top), (0, top - 300))
        self.lap(along((0, 900), (0, 580)))
        self.parse()

        [piste] = self.check()["pistes"]

        self.assertEqual(
            (piste["name"], piste["counted"], piste["reason"], len(piste["ways"])), ("Blue", True, None, 2)
        )
        self.assertEqual([run["reason"] for way in piste["ways"] for run in way["runs"]], [None, "share"])

    def test_a_piste_has_the_reason_of_the_way_that_got_furthest(self):
        self.piste("Blue", (0, 900), (0, 600))
        self.piste("Blue", (0, 600), (0, 540))
        self.lap(along((-300, 570), (300, 570)))  # across the short one
        self.lap(along((0, 750), (0, 670)))
        self.parse()

        [piste] = self.check()["pistes"]

        reasons = [[run["reason"] for run in way["runs"]] for way in piste["ways"]]
        self.assertEqual(reasons, [["share", "share"], ["crossed"]])
        self.assertEqual((piste["counted"], piste["reason"]), (False, "crossed"))

    def test_a_gone_way_that_was_never_ridden_joins_no_pistes(self):
        """As on the day's page: two pistes of one name, too far apart to be one."""
        top = self.piste("Blue", (0, 5000), (0, 4600))
        former = self.piste("Blue", (0, 2900), (0, 2600))
        bottom = self.piste("Blue", (0, 1000), (0, 0))
        self.gone(former, days=400)
        self.lap(along((0, 5000), (0, 500)))
        self.parse()

        found = {tuple(p["piste_ids"]): (p["counted"], p["reason"]) for p in self.check()["pistes"]}

        self.assertEqual(
            found, {(top.pk,): (True, None), (former.pk,): (False, "not_then"), (bottom.pk,): (False, "share")}
        )

    def test_a_gone_way_that_was_ridden_joins_them(self):
        ways = [self.piste("Blue", (0, y), (0, y - 400)) for y in (5000, 2900, 1000)]
        self.gone(ways[1], days=60)
        self.lap(along((0, 5000), (0, 800)))
        self.parse()

        [piste] = self.check()["pistes"]

        self.assertEqual((piste["piste_ids"], piste["counted"]), ([way.pk for way in ways], True))

    def test_a_day_that_is_parsed_again_meanwhile(self):
        self.piste("Blue", (0, 1000), (0, 0))
        self.down()
        self.parse()
        parser_of = piste_check._parser_of

        def parsed_again(*args):
            # The runs are read already: they are replaced by others, with rides of their own
            Lap.objects.all().delete()
            self.samples = []
            self.down()
            self.match(self.streams())
            return parser_of(*args)

        with mock.patch.object(piste_check, "_parser_of", side_effect=parsed_again):
            [piste] = self.check()["pistes"]

        self.assertEqual(len(piste["ways"][0]["runs"]), 1)
        self.one("Blue", None)

    def test_a_way_not_listed_on_a_lap_added_by_hand_is_not_on_the_run_before_it(self):
        lap = self.lap(along((0, 1000), (0, 200)))
        self.parse()
        way = self.piste(None, (0, 90), (0, 0))
        lift = Aerialway.objects.create(way=Way.objects.create(osm_id=next(self.osm_ids)), aerialway="chair_lift")
        at = START + timedelta(hours=2)
        rides = {
            "lift_add": LiftRide.objects.create(lap=lap, aerialway=lift, timestamp=at),
            "piste_add": PisteRide.objects.create(lap=lap, piste=way, timestamp=at + timedelta(seconds=1)),
        }
        for kind, ride in rides.items():
            after = {"timestamp": at.isoformat()}
            RideCorrection.objects.create(
                activity=self.activity, kind=kind, ride_id=ride.pk, after=after, activity_version=self.activity.version
            )

        _, run = self.one(None, "unnamed")

        self.assertEqual((run["started_at"], run["share"], run["reason"]), (at, None, "unnamed"))

    def unnamed_ways(self):
        """Ways that touch without a name, and a short one with a name that the day gives all of them."""
        self.top = self.piste(None, (0, 1000), (0, 600))
        self.middle = self.piste(None, (0, 600), (0, 200))
        self.end = self.piste(None, (0, 200), (0, 140))
        self.label = self.piste("Village", (300, 600), (0, 600))

    def test_unnamed_ways_stand_under_the_name_of_the_day_and_keep_their_own(self):
        self.unnamed_ways()
        self.down()
        self.parse()

        [piste] = self.check()["pistes"]

        self.assertEqual((piste["name"], piste["counted"], piste["reason"]), ("Village", True, None))
        self.assertEqual({way["id"]: way["name"] for way in piste["ways"]}, {
            self.top.pk: None, self.middle.pk: None, self.end.pk: None, self.label.pk: "Village",
        })  # fmt: skip
        reasons = {way["id"]: [run["reason"] for run in way["runs"]] for way in piste["ways"]}
        self.assertEqual(reasons[self.top.pk], [None])
        self.assertEqual(reasons[self.middle.pk], [None])
        self.assertEqual(reasons[self.label.pk], ["share"])

    def test_ways_without_any_name_are_counted_and_the_short_one_is_not(self):
        self.unnamed_ways()
        self.label.delete()
        self.down()
        self.parse()

        [piste] = self.check()["pistes"]

        self.assertEqual((piste["name"], piste["counted"]), (None, True))
        reasons = [run["reason"] for way in piste["ways"] for run in way["runs"]]
        self.assertEqual(reasons, [None, None, "unnamed"])

    def test_a_group_that_is_not_ridden_has_the_name_the_day_would_give_it(self):
        self.unnamed_ways()
        self.lap(along((-300, 400), (300, 400)))
        self.parse()

        [piste] = self.check()["pistes"]

        self.assertEqual((piste["name"], piste["reason"]), ("Village", "share"))
        self.assertEqual([way["name"] for way in piste["ways"]], [None])

    def test_a_changed_limit_changes_the_parse_and_the_answer(self):
        self.piste("Long", (0, 1000), (0, 0))
        self.lap(along((0, 1000), (0, 300)))
        self.parse()
        self.one("Long", "share")
        self.assertEqual(self.check()["limits"]["share"], 0.8)

        with mock.patch.object(activity_parser, "PISTE_RIDDEN_PERCENT", 70):
            self.assertEqual(self.check()["limits"]["share"], 0.7)
            self.one("Long", "would_count")
            self.parse()
            self.one("Long", None)

    def test_each_limit_is_the_constant_of_its_rule(self):
        names = {
            "along": "PISTE_FOLLOW_MIN_SPAN",
            "redrawn_overlap": "REDRAWN_PISTE_SHARE",
            "beside_overlap": "BESIDE_PISTE_SHARE",
            "fitting_metres": "PISTE_SHARE_METERS",
            "fitting": "FITTING_PISTE_SHARE",
            "nearer_metres": "NEARER_PISTE_METERS",
        }
        for limit, name in names.items():
            with self.subTest(limit), mock.patch.object(activity_parser, name, 0.123):
                changed = {key for key, value in piste_check.limits().items() if value == 0.123}
                self.assertEqual(changed, {limit})

    def test_nothing_to_go_by(self):
        self.piste("Blue", (0, 1000), (0, 0))
        self.assertEqual(self.check()["pistes"], [])  # no run at all
        self.down()
        Lap.objects.update(geom=None)
        self.assertEqual(self.check()["pistes"], [])
        point = LineString([lonlat(0, 5)] * 2, srid=4326)
        Lap.objects.update(geom=point)
        self.assertEqual(self.check()["pistes"], [])

    def test_without_the_whole_track_the_runs_are_enough(self):
        self.piste("Blue", (0, 1000), (0, 0))
        self.down()
        self.match(self.streams())

        self.one("Blue", None)

    def test_the_followed_line_is_that_of_the_parse(self):
        # The stored line of the run stops before its last samples, which are on this way
        self.piste("Last", (0, 60), (0, 0))
        lap = self.lap(along((0, 400), (0, 0), step=10))
        lap.geom = activity_parser._lap_line(self.streams(), lap.start_index_stream, lap.end_index_stream)
        lap.save()
        self.parse()
        PisteRide.objects.all().delete()
        self.one("Last", "would_count")

        self.activity.geom = None  # its last sample is still known
        self.activity.save()
        self.one("Last", "would_count")

    def test_reads_only_and_logs_no_names(self):
        self.piste("Secret Slope", (0, 1000), (0, 0))
        self.piste("Hidden Path", (0, 100), (20, 100))
        self.down()
        self.parse()
        piste_groups.build()
        topology.map_version()

        with (
            self.assertLogs("core", level="DEBUG") as logs,
            CaptureQueriesContext(connection) as queries,
            mock.patch("socket.socket.connect", side_effect=AssertionError("calls somebody")),
        ):
            self.check()

        self.assertTrue(queries.captured_queries)
        for query in queries.captured_queries:
            self.assertRegex(query["sql"].strip(), r"^(SELECT|WITH|SET LOCAL|SAVEPOINT|RELEASE)")
        for name in ("Secret Slope", "Hidden Path"):
            self.assertNotIn(name, "\n".join(logs.output))

    def test_the_answer_is_plain_data(self):
        self.piste("Blue", (0, 1000), (0, 0))
        self.piste("Red", (40, 1000), (40, 0))
        self.down()
        self.parse()

        json.dumps(self.check(), default=lambda value: value.isoformat())
