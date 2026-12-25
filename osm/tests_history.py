"""Which lifts and pistes the import leaves as gone."""

import os
import tempfile
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from importlib import import_module
from types import SimpleNamespace
from unittest import mock

from billiard.exceptions import SoftTimeLimitExceeded
from django.apps import apps
from django.db import connection
from django.db.models import F
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from osm import history, osm_parser, topology
from osm.models import Aerialway, Node, Piste, Way

ALL = (True, True, True, True)
YEAR = timedelta(days=365)
CHAIR = {"aerialway": "chair_lift", "name": "Chair"}
RUN = {"piste:type": "downhill", "name": "Run"}
LIFTS = range(100, 110)
PISTES = range(200, 210)


def ways(without=(), **changed):
    """Ten lifts and ten pistes; ``changed`` maps "w<id>" to other tags."""
    found = {**{i: CHAIR for i in LIFTS}, **{i: RUN for i in PISTES}}
    found.update({int(key[1:]): tags for key, tags in changed.items()})
    return {osm_id: tags for osm_id, tags in found.items() if osm_id not in without}


def tag_xml(tags):
    return "".join(f'<tag k="{key}" v="{value}"/>' for key, value in tags.items())


def osm_xml(found):
    """Every way has two nodes of its own, so a way missing from the file leaves the others as they are."""
    nodes = "".join(
        f'<node id="{way * 10 + end}" version="1" lat="{46 + way / 10000}" lon="{7 + end / 1000}"/>'
        for way in sorted(found)
        for end in (1, 2)
    )
    body = "".join(
        f'<way id="{way}" version="1"><nd ref="{way * 10 + 1}"/><nd ref="{way * 10 + 2}"/>{tag_xml(tags)}</way>'
        for way, tags in sorted(found.items())
    )
    return f'<?xml version="1.0" encoding="UTF-8"?><osm version="0.6">{nodes}{body}</osm>'


def import_file(found, scope=ALL, **kwargs):
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "invented.osm")
        with open(path, "w") as file:
            file.write(osm_xml(found))
        osm_parser.parse_osm_file(path, scope, **kwargs)


def age(by=YEAR):
    """Move everything stored into the past, as if it was imported then."""
    for model in (Aerialway, Piste):
        model.objects.update(created_on=F("created_on") - by, verified_on=F("verified_on") - by)
    topology.bump()


def gone(model):
    return set(model.objects.filter(history.gone_q()).values_list("way__osm_id", flat=True))


def dates():
    return {
        model.__name__: dict(model.objects.values_list("way__osm_id", "verified_on")) for model in (Aerialway, Piste)
    }


class HistoryTestCase(TestCase):
    def setUp(self):
        import_file(ways())
        age()
        self.before = dates()

    def assert_unchanged(self):
        """The stored lifts and pistes keep their date, and none is gone."""
        topology.bump()
        for name, rows in dates().items():
            self.assertEqual({osm_id: rows[osm_id] for osm_id in self.before[name]}, self.before[name], name)
        self.assertEqual((gone(Aerialway), gone(Piste)), (set(), set()))


class GoneTests(HistoryTestCase):
    def assert_gone(self, lifts, pistes):
        self.assertEqual((gone(Aerialway), gone(Piste)), (lifts, pistes))
        now = dates()
        for name, missing in (("Aerialway", lifts), ("Piste", pistes)):
            for osm_id, verified_on in now[name].items():
                if osm_id in missing:
                    self.assertEqual(verified_on, self.before[name][osm_id])
                else:
                    self.assertGreater(verified_on, timezone.now() - timedelta(minutes=5))
        # One time for all of them
        self.assertEqual(len({t for rows in now.values() for i, t in rows.items() if i not in lifts | pistes}), 1)

    def test_nothing_is_gone_after_the_same_file(self):
        import_file(ways())

        self.assert_gone(set(), set())

    def test_a_lift_and_a_piste_missing_from_the_file(self):
        import_file(ways(without=(103, 204)))

        self.assert_gone({103}, {204})

    def test_a_lift_and_a_piste_that_lost_their_tag(self):
        import_file(ways(w103={"name": "Chair"}, w204={"name": "Run"}))

        self.assert_gone({103}, {204})

    def test_a_gone_lift_and_piste_that_are_back_are_living(self):
        import_file(ways(without=(103, 204)))

        import_file(ways())

        self.assertEqual((gone(Aerialway), gone(Piste)), (set(), set()))

    def test_eight_of_ten_lifts_are_enough(self):
        import_file(ways(without=(103, 104)))

        self.assert_gone({103, 104}, set())

    def test_a_row_without_a_date_that_is_not_in_the_file_gets_the_date_it_was_created(self):
        Aerialway.objects.filter(way__osm_id=103).update(verified_on=None)
        Piste.objects.filter(way__osm_id=204).update(verified_on=None)

        import_file(ways(without=(103, 204)))

        lift, piste = Aerialway.objects.get(way__osm_id=103), Piste.objects.get(way__osm_id=204)
        self.assertEqual((lift.verified_on, piste.verified_on), (lift.created_on, piste.created_on))
        self.assertEqual((gone(Aerialway), gone(Piste)), ({103}, {204}))

    def test_a_lift_of_a_way_that_could_not_be_written_is_still_in_the_file(self):
        with self.assertLogs("osm.osm_parser", "ERROR"):
            import_file(ways(w103={"aerialway": "chair_lift", "name": "Chair", "aerialway:occupancy": "9" * 12}))

        self.assert_gone(set(), set())


class NothingConfirmedTests(HistoryTestCase):
    """Whatever keeps the import from reading a whole file leaves every stored date as it was."""

    def assert_later_import_is_right(self):
        import_file(ways(without=(103, 204)))
        topology.bump()
        self.assertEqual((gone(Aerialway), gone(Piste)), ({103}, {204}))

    def aborted(self, error, **patches):
        # Four of the 18 ways a batch, so that several batches are written before the abort
        with mock.patch.object(osm_parser, "OSM_IMPORT_BATCH", 4), self.assertRaises(error):
            import_file(ways(without=(103, 204)), **patches)
        self.assert_unchanged()

    def test_exception_in_the_ways_pass(self):
        real = Way.objects.bulk_create
        calls = []

        def fail_third_batch(*args, **kwargs):
            calls.append(1)
            if len(calls) == 3:
                raise RuntimeError("stopped")
            return real(*args, **kwargs)

        with mock.patch.object(Way.objects, "bulk_create", fail_third_batch):
            self.aborted(RuntimeError)

        self.assert_later_import_is_right()

    def test_time_limit_in_the_ways_pass(self):
        for stop_at in (4, 18):  # after the first batch of ways, and after the last one

            def progress(kind, count):
                if kind == "ways" and count >= stop_at:
                    raise SoftTimeLimitExceeded

            with self.subTest(stop_at=stop_at):
                self.aborted(SoftTimeLimitExceeded, progress=progress)

        self.assert_later_import_is_right()

    def test_killed_between_the_nodes_and_the_ways(self):
        def progress(kind, count):
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            import_file(ways(without=(103, 204)), progress=progress)

        self.assert_unchanged()
        self.assert_later_import_is_right()

    def test_killed_while_confirming(self):
        # After the lifts and pistes are dated, before the rows without a date are: all or nothing
        Aerialway.objects.filter(way__osm_id=103).update(verified_on=None)
        self.before = dates()
        with mock.patch.object(osm_parser, "F", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            import_file(ways(without=(103, 204)))

        self.assert_unchanged()
        self.assert_later_import_is_right()

    def test_missing_file(self):
        with self.assertRaises(RuntimeError):
            osm_parser.parse_osm_file("no-such-file.osm", ALL)

        self.assert_unchanged()

    def test_empty_file(self):
        with self.assertLogs("osm.osm_parser", "ERROR") as logs:
            import_file({})

        self.assertIn("holds none", logs.output[0])
        self.assert_unchanged()

    def test_file_of_no_bytes_and_cut_off_file(self):
        for content in ("", osm_xml(ways())[:-200]):
            with self.subTest(length=len(content)), tempfile.TemporaryDirectory() as directory:
                path = os.path.join(directory, "broken.osm")
                with open(path, "w") as file:
                    file.write(content)
                with self.assertRaises(RuntimeError):
                    osm_parser.parse_osm_file(path, ALL)

                self.assert_unchanged()

    def test_much_smaller_file(self):
        with self.assertLogs("osm.osm_parser", "ERROR") as logs:
            import_file(ways(without=(107, 108, 109, *PISTES[1:])))

        self.assertIn("holds 7 of the 10 lifts and 1 of the 10 pistes", logs.output[0])
        self.assert_unchanged()

    def test_new_lifts_do_not_make_up_for_missing_ones(self):
        with self.assertLogs("osm.osm_parser", "ERROR"):
            import_file({**ways(without=(107, 108, 109)), **{i: CHAIR for i in range(300, 330)}})

        self.assert_unchanged()

    def test_all_lifts_but_too_few_pistes(self):
        for held in (7, 0):
            with self.subTest(held=held), self.assertLogs("osm.osm_parser", "ERROR") as logs:
                import_file(ways(without=PISTES[held:]))

            self.assertIn(f"holds 10 of the 10 lifts and {held} of the 10 pistes", logs.output[0])
            self.assert_unchanged()

    def test_run_without_ways(self):
        import_file({}, scope=(True, False, True, True))

        self.assert_unchanged()


class LivingShareTests(HistoryTestCase):
    """Rows that are already gone do not count against a later file."""

    def test_eight_of_ten_after_two_are_gone(self):
        import_file(ways(without=(100, 101, 200, 201)))

        age()

        # Seven of the eight that are left; of all ten stored it would be only seven
        import_file(ways(without=(100, 101, 102, 200, 201, 202)))

        topology.bump()
        self.assertEqual((gone(Aerialway), gone(Piste)), ({100, 101, 102}, {200, 201, 202}))


class NoPisteStoredTests(TestCase):
    def test_lifts_are_confirmed(self):
        import_file({i: CHAIR for i in LIFTS})
        age()

        import_file({i: CHAIR for i in LIFTS[1:]})

        topology.bump()
        self.assertEqual(gone(Aerialway), {100})


class ExcludedShareTests(TestCase):
    def test_many_goods_lifts_do_not_hide_a_missing_chair(self):
        goods = {i: {"aerialway": "goods"} for i in range(300, 330)}
        import_file({**{i: CHAIR for i in LIFTS}, **goods})
        self.assertEqual(Aerialway.objects.filter(aerialway="goods").count(), 30)
        age()

        import_file({**{i: CHAIR for i in LIFTS[1:]}, **goods})

        topology.bump()
        self.assertIsNotNone(history.cutoff())
        self.assertEqual(gone(Aerialway), {100, *goods})


class RefusedTests(TestCase):
    def test_the_caller_is_told_only_about_a_refusal(self):
        refused = mock.Mock()
        import_file(ways(), refused=refused)
        import_file(ways(), scope=(True, False, True, True), refused=refused)
        refused.assert_not_called()

        with self.assertLogs("osm.osm_parser", "WARNING"):
            import_file(ways(without=PISTES), refused=refused)
        refused.assert_called_once_with()


class CameBackTests(HistoryTestCase):
    def test_no_lift_that_was_gone_no_search(self):
        with mock.patch.object(history, "_lifts_where") as search:
            import_file(ways(without=(103,)))

        search.assert_not_called()

    def test_took_place(self):
        day = datetime(2026, 1, 1, tzinfo=dt_timezone.utc)

        def week(number):
            return None if number is None else day + number * timedelta(weeks=1)

        def lift(way, created, seen=None, kind="chair_lift"):
            return SimpleNamespace(
                aerialway=kind, way_created_on=week(way), created_on=week(created), verified_on=week(seen)
            )

        seconds = 0.00001  # of a week, as between the rows of one import
        stayed = lift(1, 1, seen=3)
        back = lift(1, 5, seen=7)
        cases = {
            "newer than the last sight": (lift(4, 4), stayed, True),
            "came back while it was there": (lift(0, 2), stayed, True),
            "came back before it was drawn": (lift(0, 0.5), stayed, False),
            "its way is newer than the gone one": (lift(1.5, 2), stayed, False),
            "came back, first drawn after the last sight": (lift(4, 6), stayed, True),
            "came back after the last sight, drawn before it": (lift(1, 6), stayed, False),
            "a twin of the first import that came back": (lift(1 - seconds, 2), stayed, False),
            "stored with its way": (lift(2, 2), stayed, False),
            "without a way": (lift(None, 2), stayed, False),
            "there when the gone one came back": (lift(2, 2), back, True),
            "of another type, there when it came back": (lift(2, 2, kind="t-bar"), back, False),
            "a twin, there when the gone one came back": (lift(1 + seconds, 3), back, False),
            "there when a lift came back that had not": (lift(2, 2), stayed, False),
            "came back while one of another type was there": (lift(0, 2, kind="t-bar"), stayed, False),
            "came back in the import that first held the other one": (lift(0, 1 + seconds), stayed, False),
            "stored in the import that brought the gone one back": (lift(5 - seconds, 5 - seconds), back, False),
            "drawn after the gone one came back": (lift(6, 6), back, False),
        }
        for name, (row, gone_one, expected) in cases.items():
            with self.subTest(name):
                self.assertIs(history.took_place(row, gone_one), expected)


class ExcludedTypeTests(HistoryTestCase):
    def test_a_stored_lift_keeps_type_name_and_stations(self):
        for index, retired in enumerate(sorted(osm_parser.LiftFilterConfig.GLOBAL_EXCLUDED_LIFT_TYPES)):
            with self.subTest(retired=retired):
                lift = Aerialway.objects.get(way__osm_id=103)
                stored = (lift.aerialway, lift.name, lift.modified_on, sorted(lift.station_nodes.values_list("pk")))

                import_file(ways(w103={"aerialway": retired, "name": f"Old {index}"}))

                lift.refresh_from_db()
                after = (lift.aerialway, lift.name, lift.modified_on, sorted(lift.station_nodes.values_list("pk")))
                self.assertEqual(after, stored)
                self.assertEqual(len(stored[3]), 2)
                self.assertEqual(lift.verified_on, self.before["Aerialway"][103])
                self.assertEqual(gone(Aerialway), {103})

    def test_a_new_retired_lift_is_stored_and_does_not_count_against_the_next_import(self):
        new = {i: {"aerialway": "disused"} for i in range(300, 303)}

        import_file({**ways(), **new})

        self.assertEqual(
            set(Aerialway.objects.filter(aerialway="disused").values_list("way__osm_id", flat=True)), set(new)
        )
        self.assertEqual(gone(Aerialway), set())
        age()
        import_file({**ways(without=(103,)), **new})
        topology.bump()
        self.assertEqual(gone(Aerialway), {103, *new})

    def test_a_goods_lift_that_becomes_a_gondola_is_living(self):
        import_file(ways(w300={"aerialway": "goods"}))
        age()

        import_file(ways(w300={"aerialway": "gondola"}))

        topology.bump()
        lift = Aerialway.objects.get(way__osm_id=300)
        self.assertEqual(lift.aerialway, "gondola")
        self.assertEqual(lift.station_nodes.count(), 2)
        self.assertNotIn(300, gone(Aerialway))

    def test_another_type_of_lift_is_taken_over(self):
        import_file(ways(w103={"aerialway": "gondola", "name": "Cabin"}))

        lift = Aerialway.objects.get(way__osm_id=103)
        self.assertEqual((lift.aerialway, lift.name), ("gondola", "Cabin"))
        self.assertEqual(gone(Aerialway), set())


class CutoffTests(TestCase):
    def setUp(self):
        import_file(ways())

    def dated(self, *times):
        """Give the lifts these dates, in turn."""
        for index, lift in enumerate(Aerialway.objects.order_by("pk")):
            Aerialway.objects.filter(pk=lift.pk).update(verified_on=times[index % len(times)])
        topology.bump()

    def test_dates_of_one_former_import_spread_over_an_hour(self):
        now = timezone.now()
        self.dated(*(now - timedelta(minutes=6 * i) for i in range(10)))

        self.assertEqual(gone(Aerialway), set())

    def test_no_cutoff_after_a_former_import_that_stopped_early(self):
        now = timezone.now()
        self.dated(*[now] * 3, *[now - YEAR] * 7)

        self.assertIsNone(history.cutoff())
        self.assertEqual(gone(Aerialway), set())

    def test_half_of_the_lifts_are_enough(self):
        now = timezone.now()
        self.dated(*[now] * 5, *[now - YEAR] * 5)

        self.assertEqual(history.cutoff(), now - timedelta(days=1))
        self.assertEqual(len(gone(Aerialway)), 5)

    def test_a_row_without_a_date_is_not_gone(self):
        self.dated(timezone.now(), None)

        self.assertIsNotNone(history.cutoff())
        self.assertEqual(gone(Aerialway), set())
        self.assertEqual(Aerialway.objects.exclude(history.gone_q()).count(), 10)

    def test_no_lift_has_a_date(self):
        self.dated(None)
        Piste.objects.update(verified_on=timezone.now() - YEAR)

        self.assertIsNone(history.cutoff())
        self.assertEqual(gone(Piste), set())

    def test_prefix(self):
        now = timezone.now()
        self.dated(*[now] * 9, now - YEAR)

        self.assertEqual(Way.objects.filter(history.gone_q("aerialway__")).count(), 1)
        self.dated(None)
        self.assertEqual(Node.objects.filter(history.gone_q("ways__aerialway__")).count(), 0)

    def test_cached_until_the_topology_changes(self):
        history.cutoff()

        with CaptureQueriesContext(connection) as queries:
            history.cutoff()

        self.assertFalse([q for q in queries if "osm_aerialway" in q["sql"]])


class ConfirmQueryTests(TestCase):
    def test_the_number_of_queries_does_not_depend_on_the_number_of_rows(self):
        counts = []
        for size in (2, 20):
            import_file({**{i: CHAIR for i in range(100, 100 + size)}, **{i: RUN for i in range(200, 200 + size)}})
            handler = osm_parser.OSMHandler((False, True, False, False))
            handler.lift_ids.extend(range(100, 100 + size))
            handler.piste_ids.extend(range(200, 200 + size))
            with CaptureQueriesContext(connection) as queries:
                osm_parser.confirm_lifts_and_pistes(handler)
            counts.append(len(queries))

        self.assertEqual(counts[0], counts[1])


date_undated = import_module("osm.migrations.0024_date_undated_lifts_and_pistes").date_undated


def day(year, month, number):
    return datetime(year, month, number, tzinfo=dt_timezone.utc)


class DateUndatedMigrationTests(TestCase):
    """The data migration that dates the rows stored before the import dated them."""

    def setUp(self):
        import_file(ways())
        # As the former import left them, but for one row of each kind made later
        for model, later in ((Aerialway, 101), (Piste, 201)):
            model.objects.update(created_on=day(2025, 9, 10), verified_on=None)
            model.objects.filter(way__osm_id=later).update(created_on=day(2026, 2, 3))
        topology.bump()

    def migrate(self):
        date_undated(apps, None)
        topology.bump()

    def expected(self, first, later):
        return {osm_id: day(2026, 2, 3) if osm_id == later else day(2025, 12, 1) for osm_id in range(first, first + 10)}

    def test_dates_by_creation_and_a_second_run_changes_nothing(self):
        for _ in range(2):
            self.migrate()

            self.assertEqual(dates(), {"Aerialway": self.expected(100, 101), "Piste": self.expected(200, 201)})

    def test_rows_with_a_date_and_lifts_without_a_way_stay(self):
        dated = day(2025, 3, 4)
        for model, osm_id in ((Aerialway, 102), (Piste, 202)):
            model.objects.filter(way__osm_id=osm_id).update(verified_on=dated)
        loose = Aerialway.objects.create(aerialway="chair_lift")

        self.migrate()

        self.assertEqual((dates()["Aerialway"][102], dates()["Piste"][202]), (dated, dated))
        loose.refresh_from_db()
        self.assertIsNone(loose.verified_on)

    def test_nothing_is_gone_before_the_next_import(self):
        # Without the later rows, whose date alone would leave no cutoff
        for model in (Aerialway, Piste):
            model.objects.update(created_on=day(2025, 9, 10))

        self.migrate()

        self.assertIsNotNone(history.cutoff())
        self.assertEqual((gone(Aerialway), gone(Piste)), (set(), set()))

    def test_a_cut_off_file_is_refused(self):
        self.migrate()
        before = dates()

        for missing in (LIFTS[7:], PISTES[7:]):
            with self.subTest(missing=missing), self.assertLogs("osm.osm_parser", "WARNING"):
                import_file(ways(without=missing))

            self.assertEqual(dates(), before)

    def test_what_a_full_file_lacks_is_gone(self):
        self.migrate()

        import_file(ways(without=(103, 204)))

        topology.bump()
        self.assertEqual((gone(Aerialway), gone(Piste)), ({103}, {204}))
        now = dates()
        self.assertEqual((now["Aerialway"].pop(103), now["Piste"].pop(204)), (day(2025, 12, 1), day(2025, 12, 1)))
        times = {*now["Aerialway"].values(), *now["Piste"].values()}
        self.assertEqual(len(times), 1)
        self.assertGreater(times.pop(), timezone.now() - timedelta(minutes=5))


class DateUndatedOnEmptyDatabaseTests(TestCase):
    def test_no_rows(self):
        date_undated(apps, None)

        self.assertFalse(Aerialway.objects.exists() or Piste.objects.exists())


LIFT_OUT_OF_USE = ("abandoned", "disused", "proposed", "construction", "removed")
PISTE_OUT_OF_USE = (
    *({key: "yes"} for key in LIFT_OUT_OF_USE),
    *({key: "yes"} for key in ("piste:abandoned", "piste:disused", "piste:proposed")),
    *({"piste:status": status} for status in ("abandoned", "disused", "proposed", "planned")),
)


class OutOfUseTests(HistoryTestCase):
    """Ways that OSM keeps but marks as no longer, or not yet, in use."""

    def stored(self):
        lift, piste = Aerialway.objects.get(way__osm_id=103), Piste.objects.get(way__osm_id=204)
        return (
            (lift.pk, lift.name, lift.aerialway, lift.modified_on, sorted(lift.station_nodes.values_list("pk"))),
            (piste.pk, piste.name, piste.piste_type, piste.modified_on),
        )

    def import_marked(self, lift_tags, piste_tags):
        import_file(ways(w103={**CHAIR, "name": "New", **lift_tags}, w204={**RUN, "name": "New", **piste_tags}))
        topology.bump()

    def test_every_tag(self):
        for index, piste_tags in enumerate(PISTE_OUT_OF_USE):
            key = LIFT_OUT_OF_USE[index % len(LIFT_OUT_OF_USE)]
            with self.subTest(piste=piste_tags, lift=key):
                import_file(ways())
                age()
                before, dated = self.stored(), dates()

                self.import_marked({key: "yes"}, piste_tags)

                self.assertEqual((gone(Aerialway), gone(Piste)), ({103}, {204}))
                self.assertEqual(self.stored(), before)
                self.assertEqual(
                    (dates()["Aerialway"][103], dates()["Piste"][204]), (dated["Aerialway"][103], dated["Piste"][204])
                )

    def test_other_values_and_tags_leave_them_living(self):
        for lift_tags, piste_tags in (
            ({"disused": "no"}, {"disused": "no"}),
            ({"abandoned": "1990"}, {"piste:status": "closed"}),
            ({"piste:disused": "yes"}, {"piste:disused": "no"}),
            ({"piste:status": "abandoned"}, {"piste:status": "open"}),
        ):
            with self.subTest(lift=lift_tags, piste=piste_tags):
                age()
                self.import_marked(lift_tags, piste_tags)

                self.assertEqual((gone(Aerialway), gone(Piste)), (set(), set()))
                self.assertEqual(Aerialway.objects.get(way__osm_id=103).name, "New")

    def test_on_a_road_only_the_piste_tags_count_for_a_piste(self):
        for key in LIFT_OUT_OF_USE:
            with self.subTest(key=key):
                age()
                self.import_marked({}, {"highway": "track", key: "yes"})

                self.assertEqual(gone(Piste), set())

        age()
        self.import_marked({}, {"highway": "track", "piste:disused": "yes"})

        self.assertEqual(gone(Piste), {204})

    def test_a_new_way_out_of_use_is_neither_lift_nor_piste(self):
        new = ways(w300={**CHAIR, "disused": "yes"}, w301={**RUN, "piste:status": "proposed"})

        for _ in range(2):
            import_file(new)

            self.assertEqual(Way.objects.filter(osm_id__in=[300, 301]).count(), 2)
            self.assertFalse(Aerialway.objects.filter(way__osm_id__in=[300, 301]).exists())
            self.assertFalse(Piste.objects.filter(way__osm_id__in=[300, 301]).exists())

    def test_in_use_again(self):
        before = self.stored()
        self.import_marked({"disused": "yes"}, {"disused": "yes"})

        import_file(ways())
        topology.bump()

        self.assertEqual((gone(Aerialway), gone(Piste)), (set(), set()))
        self.assertEqual((self.stored()[0][0], self.stored()[1][0]), (before[0][0], before[1][0]))

    def test_they_count_as_missing_for_the_refusal(self):
        marked = {f"w{i}": {**CHAIR, "disused": "yes"} for i in (107, 108, 109)}

        with self.assertLogs("osm.osm_parser", "WARNING") as logs:
            import_file(ways(**marked))

        self.assertIn("holds 7 of the 10 lifts", logs.output[0])
        self.assert_unchanged()
