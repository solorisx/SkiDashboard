"""``manage.py networks``: check, load and report."""

import io
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

from django.core.management import CommandError, call_command

from activities.models import Activity, ActivityBadge
from activities.tests.test_area_badges import NetworkTestCase
from api.tests.test_areas import at, make_covered_area, make_pass
from cost.models import TicketPrice
from osm import network_files, topology
from osm.models import SkiArea, SkiAreaNetwork, SkiAreaNetworkMember
from osm.tests_network_files import FIRST, listed, text
from osm.tests_same_areas import around, make_relation


class NetworksCommand(NetworkTestCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        patcher = patch.object(network_files, "DIRECTORY", self.directory)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user.email = "someone@example.com"
        self.user.save()
        make_pass(self.user, date(2025, 11, 1), skiarea_network=self.network)
        for area in self.areas:
            TicketPrice.objects.create(
                skiarea=area, price=60, valid_from=date(2020, 1, 1), valid_until=date(2030, 1, 1)
            )
        self.visit_all()
        self.visit(2, at(2026, 12, 1))
        self.judge_all()
        # From the first day on the third area is no longer on the pass
        self.write(text(listed(FIRST, *self.areas[:2])))

    def write(self, content):
        (self.directory / "example.toml").write_text(content.replace("Example Pass", "Pass"), encoding="utf-8")

    def run_command(self, *args):
        out = io.StringIO()
        with patch("cost.tasks.recompute_activity_costs.delay") as queued:
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                call_command("networks", *args, stdout=out)
        return out.getvalue(), queued, callbacks

    def stored(self):
        return [
            list(model.objects.order_by("pk").values())
            for model in (SkiAreaNetwork, SkiAreaNetworkMember, ActivityBadge)
        ] + [list(Activity.objects.order_by("pk").values("pk", "cost", "value"))]

    def test_report_counts_and_writes_and_queues_nothing(self):
        before = self.stored()
        out, queued, callbacks = self.run_command("report")
        self.assertEqual(self.stored(), before)
        queued.assert_not_called()
        self.assertEqual(callbacks, [])
        for line in (
            "before: days 3 -> 3, areas 3 -> 3",
            "from: days 1 -> 0, areas 3 -> 2",
            "from: days without a pass 0 -> 1",
            "stored costs that change: before 0, from 1",
            "badges held 2 -> 2, every area visited yes -> no",  # two areas are too few for one
        ):
            self.assertIn(line, out)
        for name in ("someone@", "Season Pass", "Alp"):
            self.assertNotIn(name, out)

        out = self.run_command("report", "--names", "--user", str(self.user.pk))[0]
        for name in ("someone@example.com", "Season Pass Pass", "area changes: C"):
            self.assertIn(name, out)

    def test_report_that_fails_writes_and_queues_nothing(self):
        before = self.stored()
        with patch("core.management.commands.networks.Command.write_user", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.run_command("report")
        self.assertEqual(self.stored(), before)

    def test_load_and_the_badges_held_stay(self):
        # Awarded before the first day: judged later by the areas of that day
        ActivityBadge.objects.update(created_on=at(2026, 10, 1))
        held = self.network_held()
        _, queued, _ = self.run_command("load")
        queued.assert_called_once_with(self.user.pk)
        self.assertEqual(SkiAreaNetworkMember.objects.get(valid_to=date(2026, 10, 31)).member_id, self.areas[2].pk)
        self.assertEqual(self.network_held(), held)
        self.judge_all(removing=True)
        self.assertEqual(self.network_held(), held)

    def test_check(self):
        flat = SkiArea.objects.create(osm_id=999001, name="Flat")
        inside, _ = make_relation(3)
        around(3, osm_id=77)
        topology.bump_map()
        twin = make_covered_area("Renamed")
        ghost = SkiArea(osm_id=999002, name="Ghost")
        content = text(listed(FIRST, self.areas[0], flat, (inside, ", days = 3, to = 2027-04-30"), ghost, twin))
        self.write(content.replace('area = "Renamed"', 'area = "Old title"'))
        before = self.stored()
        out = self.run_command("check")[0]
        for line in (
            "unknown: 999002 Ghost",
            "counts as a relation: 999001 Flat",
            "add: Flat, 2026-11-01 to open",
            "left out: 1 Fictive Peak, its place has the outline 77",
            "ignored: 2026-11-01 to 2027-04-30, 3 days",
            f"name differs: {twin.osm_id} is 'Renamed' here, 'Old title' in the file",
            "add: Renamed, 2026-11-01 to open",
            "end: B, open to 2026-10-31",
        ):
            self.assertIn(line, out)
        self.assertEqual(self.stored(), before)

    def test_a_wrong_file_fails_the_command(self):
        self.write("name = ")
        with self.assertRaises(CommandError):
            call_command("networks", "check")
