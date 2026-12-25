"""The grouping of pistes of the whole map: the kept entry and the walk without it (``osm.piste_groups``)."""

import math
import random
import re
import socket
import threading
import time
import zlib
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext

from activities import days
from activities.models import Activity, PisteRide
from api.base import Scope
from api.tests.support import make_activity, make_lap
from osm import piste_groups, tests_area_map, topology
from osm.models import Piste
from osm.tasks import build_piste_groups_task

LATEST = datetime(2026, 12, 1, tzinfo=timezone.utc)
CUTOFF = LATEST - timedelta(days=1)
GONE = LATEST - timedelta(days=200)


@contextmanager
def cutoff_at(cutoff=CUTOFF):
    with patch("osm.history.cutoff", return_value=cutoff):
        yield


def gone(*ways):
    Piste.objects.filter(pk__in=[way.pk for way in ways]).update(verified_on=GONE)


def pistes(found):
    """{way: piste} as a set of sets of ways."""
    groups = {}
    for way, piste in found.items():
        groups.setdefault(piste, set()).add(way)
    for piste, ways in groups.items():
        assert piste == min(ways), "the piste is its lowest way"
    return {frozenset(ways) for ways in groups.values()}


def walked(ids, cutoff=CUTOFF):
    """The answer without an entry, for the pistes of ``ids``: the walk may also hold others that it looked at."""
    with patch.object(piste_groups, "kept", return_value=None), patch.object(piste_groups, "_queue"):
        found = piste_groups.whole_pistes(ids, cutoff)
    wanted = {found[way] for way in ids if way in found}
    return {way: piste for way, piste in found.items() if piste in wanted}


@contextmanager
def queued():
    """The tasks that are queued, without a broker."""
    with patch.object(build_piste_groups_task, "apply_async") as apply_async:
        yield apply_async


def walks(queries):
    return [query for query in queries if "WITH RECURSIVE link" in query["sql"]]


class Base(TestCase):
    make_area = tests_area_map.WholePistes.make_area
    piste = tests_area_map.WholePistes.piste

    def setUp(self):
        piste_groups._held = None
        cache.clear()

    def two_parts(self):
        area = self.make_area()
        return self.piste(area, 0, 200), self.piste(area, 200, 400)

    def answer(self, ids, cutoff=None):
        """(the pistes, the number of walks it took)."""
        with queued(), CaptureQueriesContext(connection) as queries:
            found = piste_groups.whole_pistes(ids, cutoff)
        return pistes(found), len(walks(queries))


class Entry(Base):
    def test_with_an_entry_there_is_no_walk_and_no_task(self):
        upper, lower = self.two_parts()
        piste_groups.build()
        with queued() as task, CaptureQueriesContext(connection) as queries:
            found = piste_groups.whole_pistes([upper.pk])
        self.assertEqual(found, {upper.pk: upper.pk, lower.pk: upper.pk})
        self.assertEqual(walks(queries), [])
        task.assert_not_called()

    def test_without_an_entry_the_walk_runs_and_one_task_is_queued(self):
        upper, lower = self.two_parts()
        with queued() as task:
            for _ in range(3):
                with CaptureQueriesContext(connection) as queries:
                    found = piste_groups.whole_pistes([lower.pk])
                self.assertEqual((found, len(walks(queries))), ({upper.pk: upper.pk, lower.pk: upper.pk}, 1))
        task.assert_called_once()

    def test_the_task_builds_the_entry_and_frees_the_lock(self):
        upper, lower = self.two_parts()
        with queued():
            piste_groups.whole_pistes([upper.pk])
        self.assertIsNotNone(cache.get(piste_groups.LOCK_KEY))
        build_piste_groups_task()
        self.assertIsNone(cache.get(piste_groups.LOCK_KEY))
        self.assertEqual(self.answer([upper.pk]), ({frozenset((upper.pk, lower.pk))}, 0))

    def test_a_second_task_for_the_same_map_builds_nothing(self):
        self.two_parts()
        build_piste_groups_task()
        with patch.object(piste_groups, "build") as build:
            build_piste_groups_task()
        build.assert_not_called()

    def test_a_build_that_fails_leaves_the_lock_so_that_the_next_try_waits(self):
        upper, _ = self.two_parts()
        cache.add(piste_groups.LOCK_KEY, 1)
        with patch.object(piste_groups, "build", side_effect=ValueError), self.assertRaises(ValueError):
            build_piste_groups_task()
        self.assertIsNotNone(cache.get(piste_groups.LOCK_KEY))
        with queued() as task:
            piste_groups.whole_pistes([upper.pk])
        task.assert_not_called()

    def test_after_an_import_an_edit_or_an_emptied_cache_the_walk_answers_until_the_task_is_done(self):
        upper, lower = self.two_parts()
        for name, change in (("import", topology.bump), ("admin edit", topology.bump_map), ("emptied", cache.clear)):
            with self.subTest(name):
                build_piste_groups_task()
                change()
                piste_groups._held = None
                self.assertEqual(self.answer([upper.pk]), ({frozenset((upper.pk, lower.pk))}, 1))
                cache.delete(piste_groups.LOCK_KEY)

    def test_a_held_grouping_is_dropped_when_the_map_changes(self):
        upper, lower = self.two_parts()
        build_piste_groups_task()
        self.assertEqual(self.answer([upper.pk])[1], 0)
        Piste.objects.filter(pk=lower.pk).update(name="Other")
        topology.bump_map()
        self.assertEqual(self.answer([upper.pk]), ({frozenset((upper.pk,))}, 1))

    def test_two_processes_read_the_same_entry_once_each(self):
        upper, lower = self.two_parts()
        piste_groups.build()
        for _ in ("first process", "second process, or a restart"):
            piste_groups._held = None
            with patch.object(piste_groups.zlib, "decompress", wraps=zlib.decompress) as unpack:
                for _ in range(2):
                    self.assertEqual(self.answer([upper.pk]), ({frozenset((upper.pk, lower.pk))}, 0))
            unpack.assert_called_once()

    def test_a_map_that_changes_during_a_build_leaves_an_unused_entry(self):
        upper, _ = self.two_parts()
        group = piste_groups._group

        def change_meanwhile(cutoff):
            found = group(cutoff)
            topology.bump_map()
            return found

        with patch.object(piste_groups, "_group", change_meanwhile):
            piste_groups.build()
        self.assertIsNone(piste_groups.kept())
        with queued() as task:
            piste_groups.whole_pistes([upper.pk])
        task.assert_called_once()

    def test_a_broker_that_is_down_holds_nothing_up(self):
        app = build_piste_groups_task.app
        down = app.connection_for_write("redis://127.0.0.1:1/0", transport_options={"max_retries": 0})
        upper, lower = self.two_parts()
        with patch.object(app, "connection_for_write", return_value=down) as connect:
            started = time.monotonic()
            with patch.object(piste_groups.logger, "warning") as warning:
                found = piste_groups.whole_pistes([upper.pk])
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(found, {upper.pk: upper.pk, lower.pk: upper.pk})
        self.assertEqual(connect.call_args_list[0].kwargs["transport_options"]["max_retries"], 0)
        warning.assert_called_once()

    def test_a_broker_that_never_answers_holds_nothing_up(self):
        app = build_piste_groups_task.app
        connect = app.connection_for_write
        # Connections are taken and nothing is ever said. Closed after a while, so that this test can't hang
        silent = socket.create_server(("127.0.0.1", 0))
        url = f"redis://127.0.0.1:{silent.getsockname()[1]}/0"
        give_up = threading.Timer(8, silent.close)
        give_up.start()
        self.addCleanup(silent.close)
        self.addCleanup(give_up.cancel)
        # The options of _queue, on the silent server
        with patch.object(app, "connection_for_write", lambda *_, **options: connect(url, **options)):
            with patch.object(piste_groups.logger, "warning") as warning:
                started = time.monotonic()
                piste_groups._queue()
        self.assertLess(time.monotonic() - started, 6)
        warning.assert_called_once()

    def test_without_a_broker_the_answer_is_right_and_the_next_request_does_not_try_again(self):
        upper, lower = self.two_parts()
        with patch.object(build_piste_groups_task, "apply_async", side_effect=ConnectionError) as task:
            for _ in range(2):
                found = piste_groups.whole_pistes([upper.pk])
                self.assertEqual(found, {upper.pk: upper.pk, lower.pk: upper.pk})
        task.assert_called_once()

    def test_another_rule_number_counts_as_missing(self):
        upper, lower = self.two_parts()
        piste_groups.build()
        self.assertEqual(self.answer([upper.pk])[1], 0)
        with patch.object(piste_groups, "RULE", piste_groups.RULE + 1):
            # Both the grouping that the process holds and the kept one
            self.assertEqual(self.answer([upper.pk])[1], 1)
            piste_groups._held = None
            self.assertIsNone(piste_groups.kept())

    def test_a_damaged_entry_counts_as_missing(self):
        upper, lower = self.two_parts()
        piste_groups.build()
        good = cache.get(piste_groups.KEY)
        damaged = (
            "x",
            {},
            {**good, "ways": None},
            {**good, "ways": good["ways"][:-3]},
            {**good, "ways": good["ways"][::-1]},
            {**good, "ways": zlib.compress(b"123")},
            {**good, "ways": zlib.compress(bytes(24))},  # not pairs
            {name: value for name, value in good.items() if name != "version"},
        )
        for number, entry in enumerate(damaged):
            with self.subTest(number):
                cache.set(piste_groups.KEY, entry, None)
                cache.delete(piste_groups.LOCK_KEY)
                piste_groups._held = None
                with patch.object(piste_groups.logger, "warning"):
                    self.assertEqual(self.answer([upper.pk]), ({frozenset((upper.pk, lower.pk))}, 1))

    def test_only_pistes_of_several_ways_are_kept(self):
        upper, lower = self.two_parts()
        alone = self.piste(self.make_area(longitude=8.0), 0, 200, "Alone")
        piste_groups.build()
        *_, piste_of, _ = piste_groups.kept()
        self.assertEqual(set(piste_of), {upper.pk, lower.pk})
        self.assertEqual(self.answer([alone.pk]), ({frozenset((alone.pk,))}, 0))

    def test_the_map_version_and_the_grouping_are_culled_last(self):
        self.assertTrue(topology.MAP_VERSION_KEY.startswith("zz-"))
        self.assertTrue(piste_groups.KEY.startswith("zz-"))


class Gone(Base):
    def setUp(self):
        super().setUp()
        area = self.make_area()
        # 3 km apart, so only the gone way between them joins them
        self.low = self.piste(area, 0, 200, "Long Run")
        self.between = self.piste(area, 200, 3200, "Long Run")
        self.high = self.piste(area, 3200, 3400, "Long Run")
        gone(self.between)

    def test_a_gone_way_joins_two_parts_for_the_one_who_asks_with_it_only(self):
        everything = {frozenset((self.low.pk, self.between.pk, self.high.pk))}
        apart = {frozenset((self.low.pk,)), frozenset((self.high.pk,))}
        for kept in (False, True):
            with self.subTest(entry=kept), cutoff_at():
                if kept:
                    piste_groups.build()
                self.assertEqual(self.answer([self.low.pk, self.between.pk], CUTOFF)[0], everything)
                self.assertEqual(self.answer([self.low.pk, self.high.pk], CUTOFF)[0], apart)

    def test_the_gone_way_alone_leads_to_both(self):
        with cutoff_at():
            piste_groups.build()
            found = self.answer([self.between.pk], CUTOFF)
        self.assertEqual(found, ({frozenset((self.low.pk, self.between.pk, self.high.pk))}, 0))

    def test_the_number_of_a_gone_part_counts_for_nothing(self):
        area = self.make_area(longitude=8.0)
        upper = self.piste(area, 0, 200, "Upper", ref="5")
        lower = self.piste(area, 200, 400, "Lower", ref="5")
        # A part of "Lower" from before it was renumbered
        old = self.piste(area, 400, 600, "Lower", ref="6")
        gone(old)
        for kept in (False, True):
            with self.subTest(entry=kept), cutoff_at():
                if kept:
                    piste_groups.build()
                found, _ = self.answer([upper.pk, old.pk], CUTOFF)
                self.assertEqual(found, {frozenset((upper.pk, lower.pk, old.pk))})


class RiddenDays(Base):
    """The same on the day page, for the rider of a gone part."""

    def setUp(self):
        super().setUp()
        self.area = self.make_area()
        self.user = User.objects.create_user("rider")

    def rode(self, day, *ways):
        start = datetime(2026, 1, day, 10, tzinfo=timezone.utc)
        activity = make_activity(self.user, start_time=start, timestamp=start)
        lap = make_lap(activity)
        for way in ways:
            PisteRide.objects.create(lap=lap, piste=way, timestamp=start)
        return activity, lap

    def item(self, activity, lap):
        scope = Scope(self.user)
        (item,) = days.day_rides(scope, self.user, [activity.pk])[activity.pk][lap.pk]["pistes"]
        return item

    def test_a_gone_part_and_an_unlabelled_end_make_the_piste_new_on_that_day(self):
        self.piste(self.area, 0, 400, "Red 4")
        old = self.piste(self.area, 400, 700, "Red 4")
        end = self.piste(self.area, 0, 200, None, east=2)
        gone(old)
        for kept in (False, True):
            with self.subTest(entry=kept), cutoff_at():
                if kept:
                    piste_groups.build()
                PisteRide.objects.all().delete()
                Activity.objects.all().delete()
                self.rode(5, old)  # 300 of 900 m
                found = self.item(*self.rode(6, end))  # 500 of 900 m
                self.assertEqual((found["name"], found["is_new_ever"]), ("Red 4", True))

    def test_a_gone_part_with_an_old_number_does_not_keep_two_pistes_apart(self):
        upper = self.piste(self.area, 0, 200, "Upper", ref="5")
        lower = self.piste(self.area, 200, 400, "Lower", ref="5")
        old = self.piste(self.area, 400, 600, "Lower", ref="6")
        gone(old)
        with cutoff_at():
            self.rode(5, old)
            found = self.item(*self.rode(6, upper, lower))
        self.assertEqual(found["piste_ids"], sorted((upper.pk, lower.pk)))


def key(text):
    return (text or "").replace(" ", "").lower() or None


class Independent:
    """The rules once more, on the plan of the invented ways: columns that run north, measured in flat metres."""

    def __init__(self, ways):
        self.ways = ways  # {id: dict(east, south, north, name, ref, grade, grooming, gone)}

    def apart(self, a, b):
        a, b = self.ways[a], self.ways[b]
        return math.hypot(a["east"] - b["east"], max(0, a["south"] - b["north"], b["south"] - a["north"]))

    def label(self, way):
        return key(self.ways[way]["name"]) or key(self.ways[way]["ref"])

    def grade(self, way):
        return key(self.ways[way]["grade"]) or ""

    def by_label(self, a, b):
        if not (self.label(a) and self.label(b)) or self.grade(a) != self.grade(b):
            return False
        if self.label(a) == self.label(b):
            return self.apart(a, b) <= 2000
        refs = [key(self.ways[way]["ref"]) for way in (a, b)]
        named = [key(self.ways[way]["name"]) is not None for way in (a, b)]
        return refs[0] == refs[1] and refs[0] is not None and named[0] != named[1] and self.apart(a, b) <= 50

    def on_map(self, way):
        way = self.ways[way]
        return way["grooming"] != "backcountry" and way["grade"] != "freeride"

    def same_number(self, a, b):
        first, second = self.ways[a], self.ways[b]
        if key(first["ref"]) is None or key(first["ref"]) != key(second["ref"]):
            return False
        if key(first["name"]) == key(second["name"]):
            return False
        return all(
            re.match(r"\s*[A-Za-z]{0,2}[0-9]", way["ref"]) and "funpark" not in (key(way["name"]) or "")
            for way in (first, second)
        )

    def same_name(self, a, b):
        name = key(self.ways[a]["name"])
        return (
            name is not None
            and name == key(self.ways[b]["name"])
            and not re.match(r"^[a-z]{0,2}[0-9][0-9.,/;+-]*[a-z]?$", name)
            and self.grade(a) != self.grade(b)
        )

    @staticmethod
    def components(nodes, links):
        groups = {node: {node} for node in nodes}
        for a, b in links:
            if groups[a] is not groups[b]:
                merged = groups[a] | groups[b]
                for node in merged:
                    groups[node] = merged
        return {node: frozenset(group) for node, group in groups.items()}

    def living(self):
        ids = [way for way, data in self.ways.items() if not data["gone"]]
        pairs = [(a, b) for a in ids for b in ids if a < b]
        labelled = [way for way in ids if self.label(way)]
        bare = [way for way in ids if not self.label(way)]
        links, touching, numbered = [], [], []
        for a, b in pairs:
            if self.by_label(a, b):
                links.append((a, b))
            if not (self.apart(a, b) <= 5 and self.on_map(a) and self.on_map(b)):
                continue
            if self.label(a) and self.label(b):
                if self.same_name(a, b):
                    links.append((a, b))
                elif self.grade(a) == self.grade(b) and self.same_number(a, b):
                    numbered.append((a, b))
            elif self.grade(a) == self.grade(b):
                touching.append((a, b))
        piste = self.components(labelled, links)
        numbers = {way: {key(self.ways[w]["ref"]) for w in piste[way]} - {None} for way in labelled}
        links += [(a, b) for a, b in numbered if len(numbers[a]) == 1 and len(numbers[b]) == 1]
        piste = self.components(labelled, links)
        group = self.components(bare, [(a, b) for a, b in touching if a in bare and b in bare])
        for members in set(group.values()):
            around = {
                piste[other]
                for a, b in touching
                for one, other in ((a, b), (b, a))
                if one in members and other in piste
            }
            if len(around) == 1:
                first = next(iter(around))
                links.append((min(first), min(members)))
        links += [(a, b) for a, b in touching if a in bare and b in bare]
        return ids, links

    def pistes(self, asked):
        ids, links = self.living()
        lost = [way for way in asked if self.ways[way]["gone"]]
        links += [(a, b) for a in lost for b in [*ids, *lost] if a != b and self.by_label(a, b)]
        found = self.components([*ids, *lost], links)
        return {found[way] for way in asked}


class Random(Base):
    def make(self, rng, seed):
        area = self.make_area(latitude=(46.0, 69.0)[seed % 2], longitude=7.0 + seed / 2)
        ways = {}
        norths = {0: 0, 2: 0, 30: 0}
        for _ in range(24):
            east = rng.choice((0, 0, 2, 30))
            south = norths[east] + rng.choice((0, 0, 1, 8, 8, 40, 60, 1900, 2100))
            north = south + rng.choice((100, 300))
            norths[east] = north
            data = {
                "east": east,
                "south": south,
                "north": north,
                "name": rng.choice((None, None, " ", "Run", "run", "Far", "Far Funpark", "Top", "4")),
                "ref": rng.choice((None, None, "7", "7", "7 a", "7A", "8", "S 06")),
                "grade": rng.choice(("easy", "easy", "easy", "Easy", "advanced", None, "freeride")),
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
                piste_type=rng.choice(("downhill", "connection")),
                verified_on=GONE if data["gone"] else LATEST,
            )
            ways[way.pk] = data
        return ways

    def test_entry_and_walk_give_the_same_as_the_rules_done_again(self):
        compared = 0
        for seed in range(12):
            rng = random.Random(seed)
            Piste.objects.all().delete()
            cache.clear()
            piste_groups._held = None
            ways = self.make(rng, seed)
            rules = Independent(ways)
            lost = [way for way, data in ways.items() if data["gone"]]
            living = [way for way in ways if way not in lost]
            asked = [[way] for way in ways] + [living, list(ways)]
            asked += [rng.sample(living, 3) + rng.sample(lost, rng.randint(0, len(lost))) for _ in range(6)]
            with cutoff_at():
                piste_groups.build()
                for ids in asked:
                    with self.subTest(seed=seed, ids=ids):
                        expected = rules.pistes(ids)
                        found, walk_count = self.answer(ids, CUTOFF)
                        self.assertEqual(walk_count, 0)
                        self.assertEqual(found, expected)
                        self.assertEqual(pistes(walked(ids)), expected)
                        compared += 1
        self.assertGreater(compared, 300)


class OneTask(TransactionTestCase):
    make_area = tests_area_map.WholePistes.make_area
    piste = tests_area_map.WholePistes.piste

    def test_two_requests_at_once_queue_one_task(self):
        piste_groups._held = None
        cache.clear()
        way = self.piste(self.make_area(), 0, 200)
        topology.map_version()
        both, errors = threading.Barrier(2), []

        def request():
            try:
                piste_groups._living_pistes({way.pk}, None)
            except Exception as error:  # surfaces in the test's thread
                errors.append(error)
            finally:
                connections.close_all()

        read = cache.get

        def read_together(name, *args, **kwargs):
            found = read(name, *args, **kwargs)
            if name == piste_groups.LOCK_KEY:
                both.wait(10)  # both have seen no lock
            return found

        with queued() as task, patch.object(piste_groups.cache, "get", read_together):
            threads = [threading.Thread(target=request) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(20)
        self.assertEqual(errors, [])
        task.assert_called_once()
