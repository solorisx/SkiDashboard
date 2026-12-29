"""What the OSM admin page says the last import changed."""

import os
import tempfile
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.crypto import get_random_string

from osm import import_changes, osm_parser
from osm.models import Aerialway, Piste, SkiArea
from osm.tasks import update_piste_geometry_task
from osm.tests_history import ALL, age, tag_xml

LIFT = {"aerialway": "chair_lift"}
RUN = {"piste:type": "downhill"}


def lift(name, place, **tags):
    """A way of two nodes: ``place`` says where, so two ways of one place have the same ends."""
    return ({**LIFT, "name": name, **tags}, place)


def run(place, **tags):
    return ({**RUN, **tags}, place)


# Enough that stays, so that a file without a few others is still confirmed
STAYS = {**{i: lift(f"Stays {i}", i) for i in range(100, 200)}, **{i: run(i) for i in range(200, 300)}}


def import_file(found):
    nodes = "".join(
        f'<node id="{way * 10 + end}" version="1" lat="{46 + place / 1000}" lon="{7 + end / 200}"/>'
        for way, (_, place) in sorted(found.items())
        for end in (1, 2)
    )
    body = "".join(
        f'<way id="{way}" version="1"><nd ref="{way * 10 + 1}"/><nd ref="{way * 10 + 2}"/>{tag_xml(tags)}</way>'
        for way, (tags, _) in sorted(found.items())
    )
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "invented.osm")
        with open(path, "w") as file:
            file.write(f'<?xml version="1.0" encoding="UTF-8"?><osm version="0.6">{nodes}{body}</osm>')
        osm_parser.parse_osm_file(path, ALL)


def area(osm_id, name, south=46, north=47):
    box = Polygon.from_bbox((6.9, south, 7.1, north))
    return SkiArea.objects.create(osm_id=osm_id, name=name, geom=MultiPolygon(box, srid=4326))


def names(part):
    return [row["name"] for row in part["rows"]]


def summary():
    found = import_changes.changes()
    new, removed = found["lifts"]["lists"]
    return names(new), names(removed), found["lifts"]["drawn_again"], found["pistes"]["new"], found["pistes"]["removed"]


FIRST = {
    **STAYS,
    1: lift("Gone", 1),
    2: lift("Redrawn", 2),
    3: lift("Old chair", 3),
    4: run(4),
    5: run(5, **{"piste:type": "nordic"}),
}
SECOND = {
    **STAYS,
    12: lift("Redrawn", 2),
    13: lift("New gondola", 3, aerialway="gondola"),
    14: lift("Added", 14),
    15: run(15),
    16: run(16, **{"piste:type": "connection"}),
    17: run(17, **{"piste:type": "nordic"}),
}
CHANGED = (["Added", "New gondola"], ["Gone", "Old chair"], 1, 2, 1)


class PageTestCase(TestCase):
    def page(self):
        staff = get_user_model().objects.create_superuser(
            f"staff{get_random_string(6)}", "staff@example.test", get_random_string(20)
        )
        self.client.force_login(staff)
        response = self.client.get(reverse("sync_osm"))
        self.assertEqual(response.status_code, 200)
        return response

    def two_imports(self, first=FIRST, second=SECOND):
        import_file(first)
        age()
        import_file(second)


class ChangeTests(PageTestCase):
    def test_new_removed_and_drawn_again_after_two_imports(self):
        self.two_imports()

        self.assertEqual(summary(), CHANGED)
        response = self.page()
        self.assertContains(response, "Changes from the import of ")
        self.assertContains(response, "New: 2, removed: 2, drawn again: 1")
        self.assertContains(response, 'href="https://www.openstreetmap.org/way/14"')

    def test_a_third_import_of_the_same_file_within_a_day_changes_nothing(self):
        self.two_imports()
        age(timedelta(hours=3))
        before = import_changes.changes()["before"]

        import_file(SECOND)

        self.assertEqual(summary(), CHANGED)
        self.assertEqual(import_changes.changes()["before"], before)

    def test_a_later_import_that_removes_nothing_does_not_repeat_the_new_ones(self):
        self.two_imports()
        age(timedelta(days=7))

        import_file(SECOND)

        # Accepted: a redrawn one then counts as removed
        self.assertEqual(summary(), ([], ["Gone", "Old chair", "Redrawn"], 0, 0, 1))

    def test_two_imports_within_a_day_count_together_as_the_one_before(self):
        import_file({**STAYS, 1: lift("One", 1), 2: lift("Two", 2)})
        age(timedelta(hours=3))
        import_file({**STAYS, 2: lift("Two", 2)})
        age(timedelta(hours=3))

        import_file(STAYS)

        self.assertEqual(summary(), ([], ["One", "Two"], 0, 0, 0))

    def test_only_the_new_ones_after_imports_that_removed_nothing(self):
        import_file(STAYS)
        age(timedelta(days=7))

        import_file({**STAYS, 1: lift("Added", 1), 2: run(2)})

        self.assertIsNone(import_changes.changes()["before"])
        self.assertEqual(summary(), (["Added"], [], 0, 1, 0))
        self.assertContains(self.page(), "Changes of the import of ")

    def test_an_error_leaves_the_rest_of_the_page(self):
        self.two_imports()

        with mock.patch.object(import_changes, "_LIFT_AREAS_SQL", "SELECT nothing {covered}"):
            with self.assertLogs("core", "ERROR"):
                response = self.page()

        self.assertContains(response, "Could not be worked out.")
        self.assertContains(response, "Database Overview")
        self.assertContains(response, "downhill")

    def test_a_failed_unconfirmed_or_running_import_changes_nothing(self):
        self.two_imports()
        found = import_changes.changes()
        third = {**SECOND, 30: lift("Not yet", 30), 31: run(31)}

        for confirm in ({"side_effect": RuntimeError}, {"return_value": False}):
            with self.subTest(confirm=confirm), mock.patch.object(osm_parser, "confirm_lifts_and_pistes", **confirm):
                try:
                    import_file(third)
                except RuntimeError:
                    pass
                self.assertTrue(Aerialway.objects.filter(way__osm_id=30, verified_on=None).exists())
                self.assertEqual(import_changes.changes(), found)
        import_file({32: lift("Alone", 32)})  # far less than is stored: refused
        self.assertEqual(import_changes.changes(), found)

    def test_excluded_types_and_undated_rows_never_count(self):
        self.two_imports()
        found = import_changes.changes()
        between = found["before"] + (found["last"] - found["before"]) / 2
        later = found["last"] + timedelta(days=1)
        import_file({**SECOND, 40: lift("Goods", 40, aerialway="goods"), 41: lift("Undated", 41)})
        Aerialway.objects.filter(way__osm_id=40).update(created_on=between, verified_on=later)
        Aerialway.objects.filter(way__osm_id=41).update(created_on=between, verified_on=between)
        Aerialway.objects.exclude(way__osm_id__in=[40, 41]).filter(verified_on__gt=found["last"]).update(
            verified_on=found["last"]
        )
        Piste.objects.filter(verified_on__gt=found["last"]).update(verified_on=found["last"])

        self.assertEqual(import_changes.changes(), found)

    def test_a_lift_that_is_back_after_another_took_its_place(self):
        # The import renews its created_on, which is then its date too
        self.two_imports({**STAYS, 1: lift("First", 1)}, {**STAYS, 2: lift("Second", 1)})
        age(timedelta(days=7))
        import_file({**STAYS, 1: lift("First", 1)})

        back = Aerialway.objects.get(way__osm_id=1)
        self.assertEqual(back.created_on, back.verified_on)
        self.assertEqual(summary(), ([], [], 1, 0, 0))

    def test_nothing_to_compare_with_after_the_first_import(self):
        import_file(FIRST)

        self.assertIsNone(import_changes.changes())
        self.assertContains(self.page(), "Nothing to compare with yet.")

    def test_nothing_stored(self):
        self.assertIsNone(import_changes.changes())
        self.assertContains(self.page(), "Nothing to compare with yet.")

    def test_empty_lists(self):
        self.two_imports({**STAYS, 1: run(1)}, STAYS)

        self.assertEqual(summary(), ([], [], 0, 0, 1))
        self.assertContains(self.page(), "<p>None</p>", count=3)


class FormerImportTests(PageTestCase):
    """Rows as the former import left them: dated batch by batch, then an import of the present kind."""

    def setUp(self):
        former = {**STAYS, 1: lift("Gone early", 1), 2: lift("Gone late", 2), 3: lift("Redrawn", 3), 4: run(4)}
        former.update({5: run(5), 6: lift("Late batch", 6)})
        import_file(former)
        age(timedelta(days=30))
        self.start = Piste.objects.first().verified_on + timedelta(days=23)
        # {hours after the start: ways}; the rest of STAYS is spread over four batches
        batches = {0: [1, 3, 4], 1: [2, 5], 2: [6]}
        for hour in range(4):
            batches.setdefault(hour, []).extend(way for way in STAYS if way % 4 == hour)
        for hour, ways in batches.items():
            for model in (Aerialway, Piste):
                model.objects.filter(way__osm_id__in=ways).update(verified_on=self.start + timedelta(hours=hour))
        Aerialway.objects.filter(way__osm_id=6).update(created_on=self.start + timedelta(minutes=90))

    def test_nothing_while_the_last_import_is_dated_in_batches(self):
        self.assertIsNone(import_changes.changes())
        self.assertContains(self.page(), "Nothing to compare with yet.")

    def test_the_import_after_it(self):
        import_file({**STAYS, 6: lift("Late batch", 6), 13: lift("Redrawn", 3), 14: lift("Added", 14)})
        # As if the batch of "Late batch" was the last with anything gone
        Aerialway.objects.filter(way__osm_id=2).update(verified_on=self.start + timedelta(hours=1))

        self.assertEqual(summary(), (["Added"], ["Gone early", "Gone late"], 1, 0, 2))


class ListTests(PageTestCase):
    def test_at_most_50_lifts_by_name(self):
        added = {i: lift(f"Lift {i}", i) for i in range(300, 351)}
        self.two_imports({**STAYS, 1: run(1)}, {**STAYS, **added})

        new = import_changes.changes()["lifts"]["lists"][0]

        self.assertEqual((new["count"], new["more"]), (51, 1))
        self.assertEqual(names(new), [f"Lift {i}" for i in range(300, 350)])
        self.assertContains(self.page(), "and 1 more")

    def test_area_of_the_lowest_id_or_none(self):
        area(1, "Unnamed area 1")
        area(2, "Lower")
        area(3, "Higher")
        self.two_imports({**STAYS, 1: run(1)}, {**STAYS, 2: lift("Inside", 2), 3: lift("Outside", 2000)})

        new = import_changes.changes()["lifts"]["lists"][0]

        self.assertEqual([(row["name"], row["area"]) for row in new["rows"]], [("Inside", "Lower"), ("Outside", None)])
        self.assertContains(self.page(), "<td>–</td>")

    def test_the_10_areas_with_the_most_new_and_removed_pistes(self):
        for i in range(11):
            area(i + 1, f"Area {i:02}", south=46.3 + i / 100, north=46.3 + i / 100 + 0.005)
        area(20, "Busy", south=46.5, north=46.6)
        first = {**STAYS, 1: run(501), 2: run(502)}
        second = {**STAYS, **{20 + i: run(301 + i * 10) for i in range(11)}, 3: run(503)}
        import_file(first)
        update_piste_geometry_task()
        age()
        import_file(second)
        update_piste_geometry_task()

        areas = import_changes.changes()["pistes"]["areas"]

        self.assertEqual(areas[0], ("Busy", 1, 2))
        self.assertEqual(areas[1:], [(f"Area {i:02}", 1, 0) for i in range(9)])
        self.assertContains(self.page(), "<tr><td>Busy</td><td>1</td><td>2</td></tr>", html=True)

    def test_names_are_escaped(self):
        area(1, "<b>Area</b>")
        self.two_imports({**STAYS, 1: run(1)}, {**STAYS, 2: lift("&lt;b&gt;Bold", 2)})

        response = self.page()

        self.assertContains(response, "&lt;b&gt;Bold")
        self.assertContains(response, "&lt;b&gt;Area&lt;/b&gt;")
        self.assertNotContains(response, "<b>")

    def test_the_number_of_queries_does_not_grow_with_the_changes(self):
        area(1, "Area")
        counts = []
        for size in (2, 20):
            Aerialway.objects.all().delete()
            Piste.objects.all().delete()
            first = {**STAYS, **{i: lift(f"Old {i}", i) for i in range(300, 300 + size)}, 1: run(1)}
            second = {**STAYS, **{i: lift(f"New {i}", i - 100) for i in range(400, 400 + size)}, 2: run(2)}
            import_file(first)
            update_piste_geometry_task()
            age()
            import_file(second)
            update_piste_geometry_task()
            with CaptureQueriesContext(connection) as queries:
                found = import_changes.changes()
            self.assertEqual(found["lifts"]["drawn_again"], size)
            counts.append(len(queries))

        self.assertEqual(counts[0], counts[1])


class CountTests(PageTestCase):
    """The counts of what the buttons can still do."""

    def test_without_what_cannot_be_done(self):
        import_file(
            {**STAYS, 1: lift("Line", 1), 2: lift("Goods", 2, aerialway="goods"), 3: lift("Loop", 3), 4: run(4)}
        )
        loop = Aerialway.objects.get(way__osm_id=3).way
        start = loop.waynode_set.order_by("sequence").first().node
        loop.waynode_set.create(node=start, sequence=9)
        for row in Aerialway.objects.filter(way__osm_id__in=[1, 2, 3]):
            row.station_nodes.clear()
        Piste.objects.update(geom=None)
        short = Piste.objects.get(way__osm_id=4).way
        short.waynode_set.order_by("sequence").last().delete()

        response = self.page()

        stats = response.context["db_stats"]
        self.assertEqual(stats["aerialways_without_stations"], 1)
        self.assertEqual(stats["pistes_without_geom"], 100)  # not the one with one node
        self.assertContains(
            response, "This runs by itself after every import; the button is for repairs only.", count=2
        )
