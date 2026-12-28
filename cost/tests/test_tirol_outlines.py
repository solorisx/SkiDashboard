"""The migration that adds the outlines of five areas to the Tirol Snowcard."""

import importlib
from datetime import date, timedelta
from unittest import mock

from django.apps import apps
from django.contrib.auth.models import User
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.test import TestCase
from django.utils import timezone

from cost import tasks
from cost.models import SeasonPass
from osm.models import SkiArea, SkiAreaNetwork, SkiAreaNetworkMember

migration = importlib.import_module("cost.migrations.0006_tirol_outlines")

TERMS = ("valid_from", "valid_to", "max_days", "valid_during")
# Those of the first relation; the others have one open row
PERIODS = [
    (date(2023, 11, 1), date(2024, 4, 30), 3, "winter"),
    (date(2024, 11, 1), None, 365, "all"),
]
OPEN = [(date(2024, 11, 1), None, 365, "winter")]
# Written out, as the ids are what counts
PAIRS = (
    (5675207, 1468673583),
    (9068423, 1577017421),
    (6151487, 539205777),
    (9068573, 660590648),
    (14291651, 1577430759),
)
RELATION, OUTLINE = PAIRS[0]


class TirolOutlineTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.network = SkiAreaNetwork.objects.create(name="TIROL Snowcard")
        square = MultiPolygon(Polygon.from_bbox((11, 47, 11.1, 47.1)))
        for number, (relation, outline) in enumerate(PAIRS):
            # Names as in no list: only the ids count
            area = SkiArea.objects.create(osm_id=relation, name=f"Relation {number}")
            SkiArea.objects.create(osm_id=outline, name=f"Outline {number}", geom=square)
            for terms in OPEN if number else PERIODS:
                cls.add_row(area, *terms)
        cls.users = [User.objects.create_user(f"skier{n}", f"skier{n}@example.com", "pw") for n in range(3)]
        # Two passes of one holder, one of another; the third has a pass of another network
        cls.past = cls.make_pass(cls.users[0], cls.network, 2023)
        cls.make_pass(cls.users[0], cls.network, 2024)
        cls.make_pass(cls.users[1], cls.network, 2024)
        cls.other = SkiAreaNetwork.objects.create(name="Other card")
        cls.make_pass(cls.users[2], cls.other, 2024)

    def setUp(self):
        # It changes the settings of the whole process
        patcher = mock.patch.object(migration, "limit_web_publishes")
        self.limit = patcher.start()
        self.addCleanup(patcher.stop)

    @classmethod
    def add_row(cls, area, *terms, network=None):
        return SkiAreaNetworkMember.objects.create(
            ski_area_network=network or cls.network, member=area, **dict(zip(TERMS, terms))
        )

    @staticmethod
    def make_pass(user, network, year):
        return SeasonPass.objects.create(
            user=user,
            skiarea_network=network,
            valid_from=date(year, 10, 1),
            valid_until=date(year + 1, 5, 31),
            price=900,
        )

    def run_migration(self):
        """The arguments of what was queued, and the log."""
        with mock.patch.object(migration.current_app, "send_task") as send:
            with self.assertLogs("core", "INFO") as logs, self.captureOnCommitCallbacks(execute=True):
                migration.forward(apps, None)
                send.assert_not_called()  # only after the commit
        for call in send.call_args_list:
            self.assertEqual(call.args, (tasks.recompute_activity_costs.name,))
            self.assertEqual(call.kwargs["countdown"], 600)
        return [call.kwargs["args"] for call in send.call_args_list], logs.output

    def terms(self, osm_id):
        rows = SkiAreaNetworkMember.objects.filter(ski_area_network=self.network, member__osm_id=osm_id)
        return list(rows.order_by("valid_from").values_list(*TERMS))

    def assert_added_except(self, *skipped):
        added = {outline for _, outline in PAIRS if self.terms(outline)}
        self.assertEqual(added, {outline for _, outline in PAIRS} - set(skipped))

    def assert_logged(self, logs, relation, outline, text):
        [line] = [line for line in logs if f"relation {relation}, outline {outline}:" in line]
        self.assertIn(text, line)

    def test_the_outlines_are_added_on_the_terms_of_the_relations(self):
        old = timezone.now() - timedelta(days=30)
        SkiAreaNetworkMember.objects.update(created_on=old)
        queued, logs = self.run_migration()
        for number, (relation, outline) in enumerate(PAIRS):
            expected = OPEN if number else PERIODS
            self.assertEqual(self.terms(relation), expected)
            self.assertEqual(self.terms(outline), expected)
            self.assert_logged(logs, relation, outline, f"{len(expected)} rows added")
        # Badges that are held rely on when a row was added
        self.assertEqual(SkiAreaNetworkMember.objects.filter(created_on__gt=old).count(), 6)
        self.assertEqual(queued, [[user.pk] for user in self.users[:2]])
        self.assertFalse(self.other.members.exists())

    def test_a_day_at_the_outline_is_covered_also_in_a_past_season(self):
        outline_id = SkiArea.objects.get(osm_id=OUTLINE).pk
        day = date(2024, 1, 20)
        self.assertFalse(self.past.covers_day(outline_id, day))
        self.run_migration()
        self.assertTrue(SeasonPass.objects.get(pk=self.past.pk).covers_day(outline_id, day))
        self.assertFalse(SeasonPass.objects.get(pk=self.past.pk).covers_day(outline_id, date(2024, 5, 10)))

    def test_the_same_names_with_other_ids_are_not_added(self):
        SkiArea.objects.filter(osm_id=OUTLINE).update(osm_id=1, name="Hochfügen - Zillertal")
        self.run_migration()
        self.assertEqual(self.terms(1), [])
        self.assert_added_except(OUTLINE)

    def test_a_second_run_changes_nothing(self):
        self.run_migration()
        before = list(SkiAreaNetworkMember.objects.order_by("pk").values())
        queued, logs = self.run_migration()
        self.assertEqual(list(SkiAreaNetworkMember.objects.order_by("pk").values()), before)
        self.assertEqual(queued, [])
        for pair in PAIRS:
            self.assert_logged(logs, *pair, "already there")

    def test_an_outline_with_a_row_is_left_alone(self):
        ended = (date(2020, 11, 1), date(2021, 4, 30), 5, "winter")
        self.add_row(SkiArea.objects.get(osm_id=OUTLINE), *ended)
        _, logs = self.run_migration()
        self.assertEqual(self.terms(OUTLINE), [ended])
        self.assert_logged(logs, RELATION, OUTLINE, "already there")
        self.assert_added_except()

    def test_one_added_outline_is_enough_to_queue(self):
        for _, outline in PAIRS[1:]:
            self.add_row(SkiArea.objects.get(osm_id=outline), *OPEN[0])
        queued, _ = self.run_migration()
        self.assertEqual(len(queued), 2)

    def test_a_row_of_the_outline_in_another_network_does_not_count(self):
        self.add_row(SkiArea.objects.get(osm_id=OUTLINE), *OPEN[0], network=self.other)
        self.run_migration()
        self.assertEqual(self.terms(OUTLINE), PERIODS)

    def test_pairs_that_are_not_complete_are_skipped(self):
        missing, bare, unlisted = PAIRS[:3]
        SkiArea.objects.filter(osm_id=missing[1]).delete()
        SkiArea.objects.filter(osm_id=bare[1]).update(geom=None)
        # Only in another network
        SkiAreaNetworkMember.objects.filter(member__osm_id=unlisted[0]).update(ski_area_network=self.other)
        _, logs = self.run_migration()
        self.assert_added_except(missing[1], bare[1], unlisted[1])
        self.assert_logged(logs, *missing, "no such outline or without a boundary")
        self.assert_logged(logs, *bare, "no such outline or without a boundary")
        self.assert_logged(logs, *unlisted, "the relation is not in the network")

    def test_a_pair_that_fails_leaves_the_others(self):
        copy = migration._copy
        failing = SkiArea.objects.get(osm_id=OUTLINE).pk

        def twice(Member, rows, outline_id):
            copy(Member, rows, outline_id)
            if outline_id == failing:
                copy(Member, rows, outline_id)  # periods that overlap: found by the deferred constraint only

        with mock.patch.object(migration, "_copy", twice):
            queued, logs = self.run_migration()
        self.assert_added_except(OUTLINE)
        self.assert_logged(logs, RELATION, OUTLINE, "failed")
        self.assertEqual(len(queued), 2)

    def test_nothing_is_queued_if_every_pair_fails(self):
        with mock.patch.object(migration, "_copy", side_effect=ValueError):
            queued, _ = self.run_migration()
        self.assertEqual(queued, [])

    def test_without_the_network_nothing_happens(self):
        SkiAreaNetwork.objects.filter(pk=self.network.pk).update(name="Tirol Snowcard 2")
        before = SkiAreaNetworkMember.objects.count()
        queued, logs = self.run_migration()
        self.assertEqual((queued, SkiAreaNetworkMember.objects.count()), ([], before))
        self.assertEqual(len(logs), 1)
        self.assertIn("no such network", logs[0])

    def test_the_first_broker_failure_ends_the_queueing(self):
        with mock.patch.object(migration.current_app, "send_task", side_effect=OSError("secret")) as send:
            with self.assertLogs("core", "WARNING") as logs, self.captureOnCommitCallbacks(execute=True):
                migration.forward(apps, None)
        self.limit.assert_called_once_with()
        send.assert_called_once()
        [line] = logs.output
        self.assertIn("2 of 2 cost recalculations were not queued", line)
        self.assertNotIn("secret", line)
        self.assert_added_except()
