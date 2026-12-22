from datetime import timedelta
from io import StringIO
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from activities.models import ActivityPisteSegment
from activities.tests.test_dashboard import make_activity
from osm.models import Piste, WayNode
from osm.osm_parser import OSMHandler, process_nodes, process_ways
from osm.osm_segments import mark_outdated_pistes, update_piste_segments

DELAY = "activities.tasks.recompute_activity_segments_task.delay"

NODES = {
    1: (7.000, 46.0),
    2: (7.001, 46.0),
    3: (7.002, 46.0),
    4: (7.003, 46.0),
    5: (7.010, 46.1),
    6: (7.011, 46.1),
    7: (7.012, 46.1),
}
PISTE_WAY, OTHER_WAY, CLOSED_WAY = 100, 200, 300
WAYS = {PISTE_WAY: [1, 2, 3], OTHER_WAY: [5, 6, 7]}


def run_import(nodes=NODES, ways=WAYS):
    """Feed hand-filled handler lists through the node and way processing (no file involved)."""
    handler = OSMHandler((True, True, False, False))
    handler.nodes = [{"osm_id": i, "geom": f"POINT({x} {y})", "tags": {}} for i, (x, y) in nodes.items()]
    handler.ways = [
        {"osm_id": i, "nodes": refs, "tags": {"piste:type": "downhill"} if i != CLOSED_WAY else {}}
        for i, refs in ways.items()
    ]
    process_nodes(handler)
    process_ways(handler)


def links(osm_id):
    """Stored way-node rows of a way as (row id, node osm id, sequence)."""
    return list(WayNode.objects.filter(way__osm_id=osm_id).values_list("id", "node__osm_id", "sequence"))


def node_ids(osm_id):
    return [node for _, node, _ in links(osm_id)]


def piste(osm_id):
    return Piste.objects.get(way__osm_id=osm_id)


def coords(osm_id):
    return [tuple(round(v, 6) for v in point) for point in piste(osm_id).geom.coords]


class TopologyImportTests(TestCase):
    def setUp(self):
        run_import()
        update_piste_segments()
        user = User.objects.create_user("rider", "rider@example.com", "pw")
        self.activities = {}
        for index, way in enumerate(WAYS, start=1):
            activity = make_activity(user, timezone.now() - timedelta(days=index), strava_id=index)
            ActivityPisteSegment.objects.create(activity=activity, piste_segment=piste(way).segments.first())
            self.activities[way] = activity
        self.stamp = piste(OTHER_WAY).geom_updated_on

    def assert_only_piste_way_updated(self, nodes):
        self.assertIsNone(piste(PISTE_WAY).geom_updated_on)
        self.assertEqual(piste(OTHER_WAY).geom_updated_on, self.stamp)

        affected = update_piste_segments()

        self.assertEqual(affected, {self.activities[PISTE_WAY].id})
        self.assertEqual(coords(PISTE_WAY), nodes)
        self.assertEqual(piste(PISTE_WAY).segments.count(), len(nodes) - 1)

    def test_lost_node_removes_only_that_link(self):
        other = links(OTHER_WAY)
        run_import(ways={**WAYS, PISTE_WAY: [1, 3]})

        self.assertEqual(node_ids(PISTE_WAY), [1, 3])
        self.assertEqual(links(OTHER_WAY), other)
        self.assert_only_piste_way_updated([NODES[1], NODES[3]])

    def test_gained_node(self):
        run_import(ways={**WAYS, PISTE_WAY: [1, 2, 3, 4]})

        self.assertEqual(node_ids(PISTE_WAY), [1, 2, 3, 4])
        self.assert_only_piste_way_updated([NODES[1], NODES[2], NODES[3], NODES[4]])

    def test_reordered_nodes(self):
        run_import(ways={**WAYS, PISTE_WAY: [1, 3, 2]})

        self.assertEqual(node_ids(PISTE_WAY), [1, 3, 2])
        self.assert_only_piste_way_updated([NODES[1], NODES[3], NODES[2]])

    def test_moved_node(self):
        moved = (7.0015, 46.001)
        run_import(nodes={**NODES, 2: moved})

        self.assert_only_piste_way_updated([NODES[1], moved, NODES[3]])

    def test_identical_data_marks_nothing_and_writes_no_way_nodes(self):
        before = list(WayNode.objects.order_by("id").values_list("id", "node_id", "sequence", "modified_on"))
        stamps = list(Piste.objects.order_by("id").values_list("geom_updated_on", flat=True))

        run_import()

        after = list(WayNode.objects.order_by("id").values_list("id", "node_id", "sequence", "modified_on"))
        self.assertEqual(after, before)
        self.assertEqual(list(Piste.objects.order_by("id").values_list("geom_updated_on", flat=True)), stamps)

    def test_float_noise_is_not_a_change(self):
        run_import(nodes={**NODES, 2: (NODES[2][0] + 1e-9, NODES[2][1])})

        self.assertIsNotNone(piste(PISTE_WAY).geom_updated_on)

    def test_closed_way_keeps_both_rows_of_repeated_node(self):
        ways = {**WAYS, CLOSED_WAY: [1, 2, 3, 1]}
        run_import(ways=ways)
        first = links(CLOSED_WAY)
        run_import(ways=ways)

        self.assertEqual(node_ids(CLOSED_WAY), [1, 2, 3, 1])
        self.assertEqual(links(CLOSED_WAY), first)

    def test_mark_returns_number_marked(self):
        self.assertEqual(mark_outdated_pistes(Piste.objects.all()), 0)
        WayNode.objects.filter(way__osm_id=PISTE_WAY, sequence=2).delete()
        self.assertEqual(mark_outdated_pistes(Piste.objects.all()), 1)
        self.assertEqual(mark_outdated_pistes(Piste.objects.all()), 0)  # already marked

    def test_non_downhill_pistes_are_not_marked(self):
        Piste.objects.filter(way__osm_id=PISTE_WAY).update(piste_type="nordic")
        WayNode.objects.filter(way__osm_id=PISTE_WAY, sequence=2).delete()

        self.assertEqual(mark_outdated_pistes(Piste.objects.all()), 0)
        self.assertIsNotNone(piste(PISTE_WAY).geom_updated_on)

    def test_marked_piste_without_segments_is_updated_in_one_run(self):
        piste(PISTE_WAY).segments.clear()
        moved = (7.0015, 46.001)
        run_import(nodes={**NODES, 2: moved})
        self.assertIsNone(piste(PISTE_WAY).geom_updated_on)

        update_piste_segments()

        self.assertEqual(coords(PISTE_WAY), [NODES[1], moved, NODES[3]])
        segment_ends = {
            tuple(round(v, 6) for v in point) for s in piste(PISTE_WAY).segments.all() for point in s.geom.coords
        }
        self.assertEqual(segment_ends, {NODES[1], moved, NODES[3]})
        self.assertIsNotNone(piste(PISTE_WAY).geom_updated_on)


class RefreshPisteGeometryCommandTests(TestCase):
    def setUp(self):
        run_import()
        update_piste_segments()
        user = User.objects.create_user("rider", "rider@example.com", "pw")
        self.activities = {}
        for index, way in enumerate(WAYS, start=1):
            activity = make_activity(user, timezone.now() - timedelta(days=index), strava_id=index)
            ActivityPisteSegment.objects.create(activity=activity, piste_segment=piste(way).segments.first())
            self.activities[way] = activity
        self.stamp = piste(OTHER_WAY).geom_updated_on

    def drift(self, way):
        """Remove a way's last link behind the piste's back, as left over by earlier imports."""
        WayNode.objects.filter(way__osm_id=way, sequence=2).delete()

    def run_command(self, *args):
        out = StringIO()
        with mock.patch(DELAY) as delay:
            call_command("refresh_piste_geometry", *args, stdout=out)
        return delay, out.getvalue()

    def test_only_drifted_pistes_are_marked_and_one_task_is_queued(self):
        self.drift(PISTE_WAY)

        delay, output = self.run_command()

        delay.assert_called_once_with([self.activities[PISTE_WAY].id])
        self.assertEqual(len(coords(PISTE_WAY)), 2)
        self.assertEqual(piste(OTHER_WAY).geom_updated_on, self.stamp)
        self.assertIn("1 piste(s) marked", output)
        self.assertIn("1 activity(ies) queued", output)

    def test_several_drifted_pistes_queue_one_task(self):
        self.drift(PISTE_WAY)
        self.drift(OTHER_WAY)

        delay, _ = self.run_command()

        delay.assert_called_once_with(sorted(a.id for a in self.activities.values()))

    def test_osm_id_limits_the_run(self):
        self.drift(PISTE_WAY)
        self.drift(OTHER_WAY)

        delay, _ = self.run_command("--osm-id", str(OTHER_WAY))

        delay.assert_called_once_with([self.activities[OTHER_WAY].id])
        self.assertEqual(len(coords(PISTE_WAY)), 3)
        self.assertEqual(len(coords(OTHER_WAY)), 2)

    def test_nothing_drifted_queues_nothing(self):
        delay, output = self.run_command()

        delay.assert_not_called()
        self.assertIn("0 piste(s) marked", output)
