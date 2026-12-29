"""Pass networks kept in files (``osm.network_files``), on invented areas."""

import json
import sys
import tempfile
import tomllib
from collections import Counter
from datetime import date
from importlib import import_module
from pathlib import Path
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth.models import User
from django.contrib.gis.geos import MultiPolygon, Point, Polygon
from django.core.cache import cache
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.db.models import F
from django.test import RequestFactory, TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities.activity_parser import ActivityParser
from activities.tests.regression.resort import lonlat
from api.tests.test_areas import at, make_covered_area, make_pass, ride
from core.core.skiarea_manager import init_networks
from core.models import UserProfile
from cost.verdict import assign
from osm import network_files, topology
from osm.models import SkiArea, SkiAreaNetwork, SkiAreaNetworkMember, Way
from osm.tests_same_areas import around, make_relation

FIRST = date(2026, 11, 1)
SECOND = date(2027, 11, 1)
THIRD = date(2028, 11, 1)
EVE = date(2026, 10, 31)


def listed(start, *rows, **changes):
    """A ``[[list]]`` of (area, extra keys) or areas."""
    values = {"from": start, "source": '"https://example.org/list"', "read": "2026-12-26", **changes}
    areas = []
    for row in rows:
        area, extra = row if isinstance(row, tuple) else (row, "")
        areas.append(f'{{ osm = {area.osm_id}, area = "{area.name}", entry = "{area.name}"{extra} }}')
    head = "".join(f"{key} = {value}\n" for key, value in values.items())
    return f"[[list]]\n{head}areas = [{', '.join(areas)}]\n"


def text(*lists, name="Example Pass", first_day=FIRST, head=""):
    return f'name = "{name}"\nfirst_day = {first_day}\n{head}\n' + "".join(lists)


class Files:
    """A directory of network files of the test's own."""

    def setUp(self):
        super().setUp()
        cache.clear()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        patcher = patch.object(network_files, "DIRECTORY", self.directory)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, content, slug="example"):
        path = self.directory / f"{slug}.toml"
        path.write_text(content, encoding="utf-8")
        return path


def rows(network, area=None):
    """[(area name, first day, last day, days)] in order."""
    found = SkiAreaNetworkMember.objects.filter(ski_area_network=network)
    if area:
        found = found.filter(member=area)
    return list(
        found.order_by("member__name", F("valid_from").asc(nulls_first=True)).values_list(
            "member__name", "valid_from", "valid_to", "max_days"
        )
    )


def stored():
    return list(SkiAreaNetworkMember.objects.order_by("pk").values())


def add(network, area, first=None, last=None, days=365, **fields):
    return SkiAreaNetworkMember.objects.create(
        ski_area_network=network, member=area, valid_from=first, valid_to=last, max_days=days, **fields
    )


class NewestMigration(TestCase):
    """The files of the repository, not those of a test."""

    def carried(self):
        """The digest that the newest migration that loads the files carries, or None."""
        found = None
        for app, name in sorted(MigrationLoader(None).disk_migrations):
            if app == "osm":
                module = sys.modules[MigrationLoader(None).disk_migrations[app, name].__module__]
                found = getattr(module, "NETWORK_FILES_DIGEST", found)
        return found

    def test_every_file_is_right_and_is_loaded_by_a_migration(self):
        network_files.parse_all()
        self.assertEqual(
            self.carried(),
            network_files.digest(),
            "A network file changed: add a migration that loads them (docs/dev-guide.md)",
        )


class LoadsPassNetworks(TestCase):
    """The migration that loads the files of the repository."""

    def setUp(self):
        # It changes the settings of the whole process
        self.migration = import_module("osm.migrations.0031_load_four_networks")
        patcher = patch.object(self.migration, "limit_web_publishes")
        self.limit = patcher.start()
        self.addCleanup(patcher.stop)

    def migrate(self):
        self.migration.forward(apps, None)


class PassNetworks2026(LoadsPassNetworks):
    """TopCard, Magic Pass and Tirol Snowcard."""

    def test_a_database_without_a_map_gets_no_networks(self):
        self.migrate()
        self.assertFalse(SkiAreaNetwork.objects.exists())

    def test_it_ends_what_is_not_listed_and_a_second_run_changes_nothing(self):
        network = SkiAreaNetwork.objects.create(name="Topcard")
        listed_area, other = make_covered_area("Pischa"), make_covered_area("Pischa")
        jump = make_covered_area("Jump")
        SkiArea.objects.filter(pk=listed_area.pk).update(osm_id=601299503)
        SkiArea.objects.filter(pk=jump.pk).update(osm_id=1018289508)
        for area in (listed_area, other, jump):
            add(network, area, date(2024, 11, 1))
        self.migrate()
        found = SkiAreaNetworkMember.objects.filter(ski_area_network=network).order_by("pk")
        self.assertEqual(
            list(found.values_list("member_id", "valid_from", "valid_to")),
            [(listed_area.pk, date(2024, 11, 1), None), (other.pk, date(2024, 11, 1), EVE)],
        )
        self.limit.assert_called_once_with()
        before = stored()
        self.migrate()
        self.assertEqual(stored(), before)

    def test_an_area_that_was_never_on_the_pass_goes_also_without_an_outline(self):
        network = SkiAreaNetwork.objects.create(name="Tirol Snowcard")
        ended = make_covered_area("Embergeralm")
        add(network, ended, date(2024, 11, 1))
        for osm in (9262158, 1353981911):
            area = SkiArea.objects.create(osm_id=osm, name="Never")
            add(network, area, date(2024, 11, 1), date(2025, 4, 30))
            add(network, area, date(2025, 11, 1))
        self.migrate()
        self.assertEqual(rows(network), [("Embergeralm", date(2024, 11, 1), date(2026, 9, 30), 365)])


OCTOBER, NOVEMBER = date(2026, 10, 1), date(2026, 11, 1)
# {file: {(days, first day, last day): areas}}
COUNTS = {
    "epic-pass": {
        (365, OCTOBER, None): 45,
        (7, OCTOBER, None): 18,
        (5, OCTOBER, None): 13,
        (5, OCTOBER, date(2027, 5, 15)): 6,
        (5, OCTOBER, date(2027, 5, 2)): 1,
        (5, date(2026, 10, 10), date(2027, 5, 2)): 3,
    },
    "ikon-pass": {
        (365, OCTOBER, None): 22,
        (7, OCTOBER, None): 100,
        (7, NOVEMBER, date(2027, 5, 31)): 6,
        (7, date(2026, 11, 15), date(2027, 4, 15)): 41,  # one place under its old and its new id
        (2, OCTOBER, None): 13,
    },
    "magic-pass": {(365, date(2026, 5, 1), None): 99, (365, NOVEMBER, date(2027, 4, 30)): 2},
    "tirol-snowcard": {(365, OCTOBER, date(2027, 5, 15)): 81},
    "topcard": {(365, NOVEMBER, None): 7, (3, NOVEMBER, date(2027, 4, 30)): 12},
    "graubuendencard": {(365, date(2026, 5, 1), None): 45},
    "alpspass": {(365, OCTOBER, None): 12, (3, NOVEMBER, date(2027, 4, 30)): 22},
    "schneepass-zentralschweiz": {(365, OCTOBER, None): 25},
    "meilenweiss": {(365, NOVEMBER, None): 51},
}


class TermsOfTheFiles(TestCase):
    """How many areas each file has with which days and dates: a slip in one row shows here."""

    def test_the_areas_by_days_and_dates(self):
        for slug, expected in COUNTS.items():
            with self.subTest(slug):
                file = network_files.parse(network_files.DIRECTORY / f"{slug}.toml")
                self.assertEqual(Counter((area.days, area.first, area.last) for area in file.areas), expected)
        self.assertEqual({path.stem for path in network_files.paths()}, set(COUNTS))


class Format(Files, TestCase):
    def setUp(self):
        super().setUp()
        self.a, self.b = make_covered_area("A"), make_covered_area("B")

    def faults(self, content):
        with self.assertRaises(network_files.FileError) as raised:
            network_files.parse(self.write(content))
        return str(raised.exception)

    def test_a_whole_file(self):
        entry = 'open = [{ entry = "Elsewhere", why = "no outline" }]\n'
        first = listed(FIRST, self.a, (self.b, ", days = 3, from = 2026-12-01, to = 2027-04-30"), note='"A note"')
        content = text(first + entry, listed(SECOND, self.a), head='former_names = ["Old"]\nnever_members = [1]')
        found = network_files.parse(self.write(content))
        self.assertEqual(found.names, {"example pass", "old"})
        self.assertEqual(
            found.periods(),
            {
                self.a.osm_id: [(FIRST, None, 365)],
                self.b.osm_id: [(date(2026, 12, 1), date(2027, 4, 30), 3)],
            },
        )

    def test_the_newest_list_has_no_end_and_an_area_that_leaves_ends_with_its_list(self):
        found = network_files.parse(self.write(text(listed(FIRST, self.a, self.b), listed(SECOND, self.a))))
        self.assertEqual(found.periods()[self.b.osm_id], [(FIRST, date(2027, 10, 31), 365)])

    def test_each_fault_is_named(self):
        ok = listed(FIRST, self.a)
        cases = [
            (text(ok, head="price = 1"), "unknown key 'price'"),
            (text(listed(FIRST, self.a, colour='"red"')), "unknown key 'colour'"),
            (text(listed(FIRST, (self.a, ", price = 1"))), "unknown key 'price'"),
            (text(ok + 'open = [{ entry = "x" }]\n'), "'why' is missing"),
            (text(ok, first_day='"2026-11-01"'), "wrong value for 'first_day'"),
            (text(listed(FIRST, (self.a, ", to = 2027-04-30T12:00:00"))), "wrong value for 'to'"),
            (text(listed(FIRST, (self.a, ", days = 0"))), "wrong value for 'days'"),
            (text(listed(FIRST, (self.a, ", days = 400"))), "wrong value for 'days'"),
            (text(listed(FIRST, self.a, source='"http://example.org"')), "wrong value for 'source'"),
            (text(ok.replace("read = 2026-12-26\n", "")), "'read' is missing"),
            (text(listed(FIRST, self.a, self.a)), "twice in the list"),
            (text(listed(FIRST, (self.a, ", to = 2027-12-01")), listed(SECOND, self.a)), "overlaps the next list"),
            (text(listed(FIRST, (self.a, ", to = 2026-11-01, from = 2026-12-01"))), "dates out of order"),
            (text(listed(FIRST, (self.a, ", from = 2026-01-01"))), "dates out of order"),
            (text(listed(SECOND, self.a), listed(FIRST, self.a), first_day=SECOND), "in the order of their dates"),
            (text(listed(SECOND, self.a)), "must start on first_day"),
            (text(ok, head=f"never_members = [{self.a.osm_id}]"), "never_members"),
            (text(), "'list' is missing"),
            ("name = ", "example.toml"),
        ]
        for content, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, self.faults(content))

    def test_a_name_belongs_to_one_file(self):
        self.write(text(listed(FIRST, self.a)))
        self.write(text(listed(FIRST, self.b), name="Other", head='former_names = ["EXAMPLE pass"]'), "other")
        with self.assertRaisesMessage(network_files.FileError, "has the name"):
            network_files.parse_all()


class Loading(Files, TestCase):
    def setUp(self):
        super().setUp()
        self.areas = [make_covered_area(name) for name in "ABCDE"]
        self.a, self.b, self.c, self.d, self.e = self.areas
        self.network = SkiAreaNetwork.objects.create(name="Example Pass", season_pass_price=900)
        self.user = User.objects.create_user("skier")
        UserProfile.objects.create(user=self.user)

    def load(self):
        with patch("cost.tasks.recompute_activity_costs.delay") as queued:
            with self.captureOnCommitCallbacks(execute=True):
                network_files.load()
        return queued

    def writes(self):
        with CaptureQueriesContext(connection) as queries:
            queued = self.load()
        queued.assert_not_called()
        return [q["sql"] for q in queries if q["sql"].split()[0] in ("INSERT", "UPDATE", "DELETE")]

    def test_days_before_the_first_day_count_as_before(self):
        kept = add(self.network, self.a, valid_during="winter")
        add(self.network, self.b, days=3)
        add(self.network, self.c)
        ended = add(self.network, self.d, date(2024, 11, 1), date(2025, 4, 30))
        add(self.network, self.e)
        created = kept.created_on
        season_pass = make_pass(self.user, date(2025, 11, 1), skiarea_network=self.network)
        for month, area in enumerate(self.areas[:4], 1):
            ride(self.user, area, [], at(2026, month, 5))
        before = season_pass.covered_dates(date_until=EVE)
        self.write(text(listed(FIRST, self.a, self.b), head=f"never_members = [{self.e.osm_id}]"))

        queued = self.load()

        self.assertEqual(
            rows(self.network),
            [
                ("A", None, None, 365),
                ("B", None, EVE, 3),
                ("B", FIRST, None, 365),
                ("C", None, EVE, 365),
                ("D", ended.valid_from, ended.valid_to, 365),
            ],
        )
        kept.refresh_from_db()
        self.assertEqual((kept.created_on, kept.valid_during), (created, "winter"))
        self.assertEqual(season_pass.covered_dates(date_until=EVE), before)
        self.assertEqual(len(before), 3)
        queued.assert_called_once_with(self.user.pk)
        self.network.refresh_from_db()
        self.assertEqual(self.network.season_pass_price.amount, 900)

    def test_a_second_load_writes_nothing(self):
        add(self.network, self.a)
        add(self.network, self.c)
        add(self.network, self.d, days=3)
        make_pass(self.user, skiarea_network=self.network)
        partner = (self.b, ", days = 3, from = 2026-12-01, to = 2027-04-30")
        self.write(text(listed(FIRST, self.a, partner, self.d), listed(SECOND, self.a)))
        self.load()
        self.assertEqual(self.writes(), [])

    def test_a_new_list_an_area_that_leaves_returns_and_changes_its_days(self):
        self.write(text(listed(FIRST, self.a, self.b, (self.c, ", days = 3"))))
        self.load()
        first = {row.member_id: (row.pk, row.created_on) for row in SkiAreaNetworkMember.objects.all()}

        later = [listed(FIRST, self.a, self.b, (self.c, ", days = 3")), listed(SECOND, self.a, (self.c, ", days = 5"))]
        self.write(text(*later))
        self.load()
        self.assertEqual(
            rows(self.network),
            [
                ("A", FIRST, None, 365),
                ("B", FIRST, date(2027, 10, 31), 365),
                ("C", FIRST, date(2027, 10, 31), 3),
                ("C", SECOND, None, 5),
            ],
        )
        for area in (self.a, self.b, self.c):
            row = SkiAreaNetworkMember.objects.filter(member=area).order_by("valid_from").first()
            self.assertEqual((row.pk, row.created_on), first[area.pk])

        self.write(text(*later, listed(THIRD, self.a, self.b)))
        self.load()
        self.assertEqual(rows(self.network, self.b), [("B", FIRST, date(2027, 10, 31), 365), ("B", THIRD, None, 365)])
        self.assertEqual(rows(self.network, self.c)[1], ("C", SECOND, date(2028, 10, 31), 5))
        self.assertEqual(self.writes(), [])

    def test_a_row_from_the_first_day_on_that_the_file_does_not_have_goes(self):
        add(self.network, self.a, SECOND)
        add(self.network, self.b, FIRST, valid_during="summer")
        self.write(text(listed(FIRST, self.b)))
        with self.assertLogs("core", "INFO") as logs:
            self.load()
        self.assertEqual(rows(self.network), [("B", FIRST, None, 365)])
        self.assertEqual(SkiAreaNetworkMember.objects.get().valid_during, "all")
        self.assertIn("deleted", "".join(logs.output))

    def test_an_unknown_area_a_relation_and_two_networks_of_a_name(self):
        flat = SkiArea.objects.create(osm_id=999001, name="Flat")
        add(self.network, flat)
        ghost = SkiArea(osm_id=999002, name="Ghost")
        SkiAreaNetwork.objects.create(name="Twice")
        SkiAreaNetwork.objects.create(name="TWICE")
        self.write(text(listed(FIRST, self.a, (flat, ", days = 3"), ghost)))
        self.write(text(listed(FIRST, self.b), name="Twice"), "twice")
        self.write(text(listed(FIRST, self.c), name="New Pass"), "new")

        with self.assertLogs("core", "WARNING") as logs:
            self.load()

        output = "".join(logs.output)
        for expected in ("no ski area 999002", "two networks"):
            self.assertIn(expected, output)
        self.assertEqual(
            rows(self.network), [("A", FIRST, None, 365), ("Flat", None, EVE, 365), ("Flat", FIRST, None, 3)]
        )
        self.assertEqual(rows(SkiAreaNetwork.objects.get(name="New Pass")), [("C", FIRST, None, 365)])
        self.assertFalse(SkiAreaNetworkMember.objects.filter(member=self.b).exists())

    def test_a_former_name_finds_the_network_and_gives_way_to_the_name(self):
        self.write(text(listed(FIRST, self.a), name="New Name", head='former_names = ["example pass"]'))
        self.load()
        self.network.refresh_from_db()
        self.assertEqual(self.network.name, "New Name")
        self.assertEqual(SkiAreaNetwork.objects.count(), 1)

    def test_a_failing_load_leaves_the_rows_and_the_others_are_loaded(self):
        add(self.network, self.a, days=3)
        make_pass(self.user, skiarea_network=self.network)
        other = SkiAreaNetwork.objects.create(name="Other")
        self.write(text(listed(FIRST, self.a)))
        self.write(text(listed(FIRST, self.b), name="Other"), "other")
        before = stored()
        write = network_files._write

        def overlapping(planned, apps):
            written = write(planned, apps)
            if planned.file.name == "Example Pass":
                add(self.network, self.a)  # only the deferred constraint refuses it
            return written

        with patch.object(network_files, "_write", overlapping), self.assertLogs("core", "ERROR"):
            queued = self.load()

        self.assertEqual(stored()[: len(before)], before)
        self.assertEqual(rows(self.network), [("A", None, None, 3)])
        self.assertEqual(rows(other), [("B", FIRST, None, 365)])
        queued.assert_not_called()

    def test_a_wrong_file_is_logged_and_stops_nothing(self):
        self.write("name = ")
        with self.assertLogs("core", "ERROR"):
            self.load()

    def test_loads_with_the_models_of_a_migration(self):
        self.write(text(listed(FIRST, self.a)))
        apps = MigrationExecutor(connection).loader.project_state().apps
        network_files.load(apps)
        self.assertEqual(rows(self.network), [("A", FIRST, None, 365)])


class Relations(Files, TestCase):
    """Areas that are on the map without a boundary. Invented lifts, 100 m apart."""

    def setUp(self):
        super().setUp()
        self.network = SkiAreaNetwork.objects.create(name="Example Pass")
        topology.bump()

    def load(self):
        topology.bump_map()
        with patch("cost.tasks.recompute_activity_costs.delay"), self.captureOnCommitCallbacks(execute=True):
            network_files.load()

    def left_out(self, *areas):
        """Load a file with the areas, which writes nothing; the log."""
        before = stored()
        self.write(text(listed(FIRST, *areas)))
        with self.assertLogs("core", "WARNING") as logs:
            self.load()
        self.assertEqual(stored(), before)
        return "".join(logs.output)

    def covered(self):
        """The area the parser gives a day at the first lift, and whether the pass covers that day."""
        found = ActivityParser()._find_ski_area(Point(*lonlat(0, -100), srid=4326), "test")
        season_pass = make_pass(User.objects.create_user("skier"), skiarea_network=self.network)
        return found, season_pass.covers_day(found.pk, FIRST)

    def test_one_without_an_outline_covers_the_days_there(self):
        area, _ = make_relation(3)
        self.write(text(listed(FIRST, (area, ", days = 3"))))
        self.load()
        self.assertEqual(rows(self.network), [("Fictive Peak", FIRST, None, 3)])
        self.assertEqual(self.covered(), (area, True))
        before = stored()
        with CaptureQueriesContext(connection) as queries:
            self.load()
        self.assertEqual(stored(), before)
        written = [q["sql"] for q in queries if q["sql"].startswith(("INSERT", "UPDATE", "DELETE"))]
        self.assertEqual([sql for sql in written if "network" in sql], [])

    def test_one_with_an_outline_in_its_place_stays_as_stored(self):
        area, _ = make_relation(3)
        around(3, osm_id=77)
        add(self.network, area, days=5)
        self.assertIn("1 (Fictive Peak) left out, its place has the outline 77", self.left_out(area))

    def test_one_lift_in_an_outline_of_the_same_name(self):
        area, _ = make_relation(1)
        around(1, osm_id=77)
        add(self.network, area, days=5)
        self.assertIn("outline 77", self.left_out(area))

    def test_an_outline_that_comes_later_leaves_the_stored_row(self):
        area, _ = make_relation(3)
        self.write(text(listed(FIRST, area)))
        self.load()
        self.assertEqual(rows(self.network), [("Fictive Peak", FIRST, None, 365)])
        around(3, osm_id=77)
        self.assertIn("outline 77", self.left_out((area, ", days = 3")))

    def test_several_over_the_same_lifts(self):
        area, lifts = make_relation(3)
        others = [SkiArea.objects.create(osm_id=osm, name=f"Part {osm}") for osm in (2, 3)]
        for other in others:
            other.ways.add(*[lift.way for lift in lifts])
        self.write(text(listed(FIRST, area, *others)))
        self.load()
        found, covered = self.covered()
        self.assertIn(found, [area, *others])
        self.assertTrue(covered)
        self.assertEqual(SkiAreaNetworkMember.objects.count(), 3)


class AfterTheCommit(Files, TransactionTestCase):
    def test_without_a_queue_the_commit_succeeds_and_the_first_failure_ends_the_queueing(self):
        area = make_covered_area("A")
        network = SkiAreaNetwork.objects.create(name="Example Pass")
        holders = [User.objects.create_user(name) for name in ("first", "second")]
        for user in holders:
            make_pass(user, skiarea_network=network)
        self.write(text(listed(FIRST, area)))

        with patch("cost.tasks.recompute_activity_costs.delay", side_effect=OSError("no broker")) as queued:
            with self.assertLogs("core", "ERROR") as logs:
                # As in a migration: the commit is outside ``load`` and what it catches
                with transaction.atomic():
                    network_files.load()

        self.assertEqual([call.args for call in queued.call_args_list], [(holders[0].pk,)])
        self.assertEqual([r.getMessage() for r in logs.records], ["Stored costs not recalculated for 2 of 2 users"])
        self.assertEqual(rows(network), [("A", FIRST, None, 365)])


class WhoChanges(Files, TestCase):
    """A network with a file is changed in the file only; one without as before."""

    def setUp(self):
        super().setUp()
        self.area = make_covered_area("A")
        self.kept = SkiAreaNetwork.objects.create(name="Example Pass")
        self.open = SkiAreaNetwork.objects.create(name="Hand Pass")
        self.row = add(self.kept, self.area)
        self.open_row = add(self.open, self.area)
        self.write(text(listed(FIRST, self.area)))
        admin = User.objects.create_superuser("admin", "admin@example.com", "pw-synthetic-123")
        UserProfile.objects.update_or_create(user=admin, defaults={"profile_confirmed": True})
        self.client.force_login(admin)

    def change_form(self, network, row, **changes):
        return {
            "name": network.name,
            "season_pass_price_0": "1234",
            "season_pass_price_1": "CHF",
            "members-TOTAL_FORMS": "1",
            "members-INITIAL_FORMS": "1",
            "members-MIN_NUM_FORMS": "0",
            "members-MAX_NUM_FORMS": "1000",
            "members-0-id": row.pk,
            "members-0-ski_area_network": network.pk,
            "members-0-member": self.area.pk,
            "members-0-max_days": "7",
            "members-0-valid_during": "all",
            **changes,
        }

    def url(self, model, action, *args):
        return reverse(f"admin:osm_{model}_{action}", args=args)

    def test_admin_change_keeps_name_and_areas_but_takes_the_price(self):
        url = self.url("skiareanetwork", "change", self.kept.pk)
        self.assertContains(self.client.get(url), "osm/networks/example.toml")
        self.client.post(url, self.change_form(self.kept, self.row, name="Renamed", **{"members-0-DELETE": "on"}))
        self.kept.refresh_from_db()
        self.assertEqual((self.kept.name, self.kept.season_pass_price.amount), ("Example Pass", 1234))
        self.assertEqual(rows(self.kept), [("A", None, None, 365)])

        response = self.client.post(
            self.url("skiareanetwork", "change", self.open.pk), self.change_form(self.open, self.open_row)
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(rows(self.open), [("A", None, None, 7)])

    def test_admin_delete(self):
        self.assertEqual(self.client.get(self.url("skiareanetwork", "delete", self.kept.pk)).status_code, 403)
        self.assertEqual(self.client.get(self.url("skiareanetworkmember", "delete", self.row.pk)).status_code, 403)
        for model, chosen in (("skiareanetwork", self.kept), ("skiareanetworkmember", self.row)):
            self.client.post(
                self.url(model, "changelist"),
                {"action": "delete_selected", "_selected_action": [chosen.pk], "post": "yes"},
            )
        self.assertTrue(SkiAreaNetworkMember.objects.filter(pk=self.row.pk).exists())
        self.assertEqual(self.client.get(self.url("skiareanetwork", "delete", self.open.pk)).status_code, 200)

    def test_admin_add_and_change_of_single_rows(self):
        other = make_covered_area("B")
        values = {"ski_area_network": self.kept.pk, "member": other.pk, "max_days": 365, "valid_during": "all"}
        response = self.client.post(self.url("skiareanetworkmember", "add"), values)
        self.assertContains(response, "is kept in")
        url = self.url("skiareanetworkmember", "change", self.row.pk)
        self.assertEqual(self.client.post(url, {**values, "member": self.area.pk, "max_days": 2}).status_code, 403)
        self.assertEqual(rows(self.kept), [("A", None, None, 365)])
        values["ski_area_network"] = self.open.pk
        self.assertEqual(self.client.post(self.url("skiareanetworkmember", "add"), values).status_code, 302)

    def test_admin_new_network_with_a_name_of_a_file(self):
        self.kept.delete()
        values = self.change_form(self.open, self.open_row, name="example pass", **{"members-INITIAL_FORMS": "0"})
        values.update({"members-TOTAL_FORMS": "0"})
        self.assertContains(self.client.post(self.url("skiareanetwork", "add"), values), "is kept in")
        self.assertEqual(SkiAreaNetwork.objects.count(), 1)

    def test_assign(self):
        other = make_covered_area("B", way=Way.objects.create(osm_id=999100))
        for network in (self.kept, self.open):
            values = {"skiarea": other.pk, "skiarea_network": network.pk}
            values |= {"valid_from": "2026-11-01", "valid_until": "2027-04-30"}
            self.client.post(reverse("assign_network"), values)
        self.assertEqual(SkiAreaNetworkMember.objects.filter(member=other).get().ski_area_network, self.open)

    def test_upload(self):
        other = make_covered_area("B")
        member = [{"osm_id": other.osm_id}]
        before = stored()
        for kept in ({"name": "EXAMPLE PASS"}, {"id": self.kept.pk}):
            networks = [{"name": "Fresh", "members": member}, {**kept, "members": member}]
            response = self.upload(networks)
            self.assertContains(response, "is kept in")
            self.assertEqual(stored(), before)
            self.assertFalse(SkiAreaNetwork.objects.filter(name="Fresh").exists())
        self.upload([{"name": "Fresh", "members": member}])
        self.assertEqual(rows(SkiAreaNetwork.objects.get(name="Fresh")), [("B", None, None, 365)])

    def upload(self, networks):
        file = tempfile.NamedTemporaryFile(suffix=".json")
        with file:
            file.write(json.dumps({"networks": networks}).encode())
            file.seek(0)
            return self.client.post(reverse("skiarea_network_upload"), {"json_file": file}, follow=True)

    def test_init_networks(self):
        self.write(text(listed(FIRST, self.area), name="Topcard"), "topcard")
        make_covered_area("Laax")
        # Its list of areas is a file that isn't in the repository
        SkiAreaNetwork.objects.create(name="Tirol Snowcard")
        request = RequestFactory().post("/init_networks/")
        request.user = User(is_staff=True)
        init_networks(request)
        self.assertFalse(SkiAreaNetwork.objects.filter(name="Topcard").exists())

        # One without a file is still made
        (self.directory / "topcard.toml").unlink()
        init_networks(request)
        self.assertTrue(SkiAreaNetwork.objects.filter(name="Topcard").exists())


class EpicAndIkon(LoadsPassNetworks):
    """The two files of the repository, on invented areas with their ids."""

    def files(self):
        return [network_files.parse(network_files.DIRECTORY / f"{slug}-pass.toml") for slug in ("epic", "ikon")]

    def entries(self, slug):
        """{entry on the list: days of its areas, or what is left open}."""
        listed = tomllib.loads((network_files.DIRECTORY / f"{slug}-pass.toml").read_text(encoding="utf-8"))["list"][0]
        found = {}
        for area in listed["areas"]:
            for entry in area["entry"].split("; "):  # one outline, two entries
                found.setdefault(entry, set()).add(area.get("days"))
        return found, [left["entry"] for left in listed["open"]]

    def test_the_entries_and_their_days(self):
        epic, epic_open = self.entries("epic")
        self.assertEqual(sum(days == {None} for days in epic.values()), 41)  # and Paoli Peaks
        self.assertEqual(epic["Telluride"], {7})
        self.assertEqual(epic_open, ["Paoli Peaks", "Ski Arlberg"])
        ikon, ikon_open = self.entries("ikon")
        counts = [sum(days == {limit} for days in ikon.values()) for limit in (None, 7, 2)]
        self.assertEqual(counts, [18, 60, 13])  # and the one that is open
        self.assertEqual(ikon_open, ["Crystal Ridge"])

    def test_areas_with_equal_names_are_told_apart(self):
        epic, ikon = self.files()
        # Alpine Valley in Ohio, Hidden Valley in Pennsylvania and in Missouri
        self.assertLessEqual({1432101063, 1432790358, 398100052, 990531013}, set(epic.periods()))
        self.assertEqual(epic.never_members, {758644690, 278930064, 18052629})
        # Crystal Mountain in Washington, Panorama in British Columbia, Blue Mountain in Ontario and Pennsylvania
        self.assertLessEqual({11518092, 476844342, 1040649718, 390536570}, set(ikon.periods()))
        self.assertEqual(ikon.never_members, {1155757094, 391762114, 10495018})

    def test_the_migration_ends_what_is_not_listed_and_a_second_run_writes_nothing(self):
        files = self.files()
        ids = sorted({area.osm for file in files for area in file.areas} | {o for f in files for o in f.never_members})
        outline = MultiPolygon(Polygon.from_bbox((7.0, 46.0, 7.1, 46.1)), srid=4326)
        SkiArea.objects.bulk_create([SkiArea(osm_id=osm, name=str(osm), geom=outline) for osm in ids])
        network = SkiAreaNetwork.objects.create(name="IKON")
        gone = make_covered_area("Gone")
        add(network, gone)
        add(network, SkiArea.objects.get(osm_id=391762114))  # never on the pass

        self.migrate()

        self.assertEqual(rows(network, gone), [("Gone", None, date(2026, 9, 30), 365)])
        self.assertFalse(SkiAreaNetworkMember.objects.filter(member__osm_id=391762114).exists())
        for file in files:
            found = SkiAreaNetworkMember.objects.filter(
                ski_area_network__name=file.name, valid_from__gte=file.first_day
            )
            self.assertEqual(found.count(), len(file.areas))
        before = stored()
        self.migrate()
        self.assertEqual(stored(), before)


class FourMoreNetworks(LoadsPassNetworks):
    """graubündenCARD, AlpsPass, Schneepass Zentralschweiz and Meilenweiss, on invented areas with their ids."""

    SLUGS = ("graubuendencard", "alpspass", "schneepass-zentralschweiz", "meilenweiss")

    def setUp(self):
        super().setUp()
        self.files = [network_files.parse(network_files.DIRECTORY / f"{slug}.toml") for slug in self.SLUGS]
        ids = sorted({area.osm for file in self.files for area in file.areas})
        # A square of its own for each, so that an activity lies in one area only
        SkiArea.objects.bulk_create(
            SkiArea(
                osm_id=osm, name=str(osm), geom=MultiPolygon(Polygon.from_bbox((x, 40.0, x + 0.1, 40.1)), srid=4326)
            )
            for x, osm in ((n * 0.2, osm) for n, osm in enumerate(ids))
        )

    def test_the_entries_and_what_is_not_in(self):
        entries = []
        for slug in self.SLUGS:
            listed = tomllib.loads((network_files.DIRECTORY / f"{slug}.toml").read_text(encoding="utf-8"))["list"][0]
            names = {name for area in listed["areas"] for name in area["entry"].split("; ")}
            entries.append(len(names | {left["entry"] for left in listed.get("open", [])}))
        self.assertEqual(entries, [31, 11, 15, 49])
        # Ski Arlberg, Seebodenalp, Skilift Malbun, Chäserrugg
        left_out = {539407909, 1446372440, 1446968568, 601297222}
        self.assertFalse(left_out & {area.osm for file in self.files for area in file.areas})

    def test_a_second_run_of_the_migration_writes_nothing(self):
        self.migrate()
        for file in self.files:
            found = SkiAreaNetworkMember.objects.filter(ski_area_network__name=file.name)
            self.assertEqual(found.count(), len(file.areas))
        before = stored()
        self.migrate()
        self.assertEqual(stored(), before)

    def test_a_pass_covers_every_day_without_limit_and_three_at_a_partner(self):
        self.migrate()
        user = User.objects.create_user("skier")
        network = SkiAreaNetwork.objects.get(name="AlpsPass")
        season_pass = make_pass(user, date(2026, 10, 1), date(2027, 4, 30), skiarea_network=network)
        partner = SkiArea.objects.get(osm_id=660203241)  # 4 Vallées
        unlimited = SkiArea.objects.get(osm_id=1226018440)  # Aletsch Arena
        days = [date(2026, 12, day) for day in range(1, 9)]
        visits = [(day, partner.pk) for day in days[:4]] + [(day, unlimited.pk) for day in days[4:]]

        found = assign([season_pass], visits)

        self.assertEqual(sorted(found.counted[season_pass.pk]), days[:3] + days[4:])
        self.assertEqual(found.uncovered, {days[3]: {partner.pk}})
