"""Coverage notice on the activity page and dashboard, the public coverage page and the landing numbers."""

import re
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon, Point, Polygon
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from activities.models import Activity
from core.tests_heading_order import heading_levels
from osm import topology
from osm import area_map as area_maps
from osm.area_map import covered, covered_with_lines, without_lines
from osm.models import Aerialway, Node, Piste, SkiArea, Station, Way
from osm.tasks import update_places_task, warm_up_maps_task

# The database cache would add its own queries to the counts
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "coverage-tests"}}

NOTICE = "started outside the ski areas Slopelog covers"


def square(lon, lat, size=0.1):
    ring = ((lon, lat), (lon + size, lat), (lon + size, lat + size), (lon, lat + size), (lon, lat))
    return MultiPolygon(Polygon(ring), srid=4326)


def make_area(osm_id, name, country="CH", geom=None):
    return SkiArea.objects.create(osm_id=osm_id, name=name, country=country, geom=geom)


def make_lift(osm_id, lon, lat, kind="chair_lift"):
    """A lift with two stations inside the square that starts at lon, lat."""
    lift = Aerialway.objects.create(aerialway=kind)
    for n, offset in enumerate((0.02, 0.04)):
        node = Node.objects.create(osm_id=osm_id * 10 + n, geom=Point(lon + offset, lat + offset, srid=4326))
        lift.station_nodes.add(Station.objects.create(node=node))
    return lift


def make_piste(osm_id, lon, lat, **fields):
    """A piste inside the square that starts at lon, lat."""
    line = LineString((lon + 0.02, lat + 0.02), (lon + 0.04, lat + 0.04), srid=4326)
    way = Way.objects.create(osm_id=osm_id)
    return Piste.objects.create(way=way, geom=line, **{"piste_type": "downhill", **fields})


def make_activity(user, **kwargs):
    values = {
        "user": user,
        "name": "Ski day",
        "timestamp": timezone.now(),
        "start_time": timezone.now(),
        "processed_on": timezone.now(),
        "total_elapsed_time": timedelta(hours=1),
        "total_timer_time": timedelta(hours=1),
        "total_distance": 1000,
        "start_position": Point(7.123456, 46.567891, srid=4326),
        "sport_profile_name": "Ski",
    }
    values.update(kwargs)
    return Activity.objects.create(**values)


@override_settings(CACHES=LOCMEM)
class CoverageTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="skier", email="skier@example.com", password="x", first_name="Ada", last_name="Skier"
        )
        cls.area = make_area(1, "Verbier", geom=square(7.0, 46.0))
        make_lift(101, 7.0, 46.0)
        make_lift(102, 7.0, 46.0, "gondola")
        make_lift(103, 7.0, 46.0, "goods")  # never a ski lift
        make_area(2, "No Geometry")

    def setUp(self):
        cache.clear()


class ActivityNoticeTests(CoverageTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def page(self, activity):
        response = self.client.get(reverse("activity_detail", args=[activity.id]))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_processed_without_ski_area_shows_notice_and_links(self):
        html = self.page(make_activity(self.user))
        self.assertIn(NOTICE, html)
        self.assertIn("Request this area", html)
        self.assertIn('href="%s"' % reverse("coverage"), html.split(NOTICE)[1].split("</section>")[0])

    def test_request_link_holds_date_and_rounded_start_only(self):
        when = datetime(2026, 1, 15, 23, 30, tzinfo=dt_timezone.utc)  # 16 January in Zurich
        activity = make_activity(
            self.user, name="Secret name", start_time=when, timestamp=when, timezone="Europe/Zurich"
        )
        href = re.search(r'href="(mailto:[^"]*subject=[^"]*)"', self.page(activity)).group(1)
        link = urlsplit(href.replace("&amp;", "&"))
        self.assertEqual(link.path, "contact@slopelog.com")
        self.assertEqual(
            parse_qs(link.query),
            {"subject": ["Ski area request"], "body": ["Date: 2026-01-16\nStart point: 46.57, 7.12"]},
        )

    def test_with_ski_area_or_unprocessed_is_unchanged(self):
        for activity in (make_activity(self.user, ski_area=self.area), make_activity(self.user, processed_on=None)):
            html = self.page(activity)
            self.assertNotIn(NOTICE, html)
            self.assertNotIn("Request this area", html)


class DashboardNoteTests(CoverageTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def get(self):
        response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        return response

    def test_note_counts_this_seasons_unmatched_activities(self):
        make_activity(self.user, ski_area=self.area)
        make_activity(self.user)
        make_activity(self.user)
        old = timezone.now() - timedelta(days=800)
        make_activity(self.user, timestamp=old, start_time=old)
        response = self.get()
        self.assertEqual(response.context["unmatched_activities"], 2)
        html = response.content.decode()
        self.assertIn("2 activities this season are outside the ski areas", html)
        self.assertIn('href="%s"' % reverse("coverage"), html)

    def test_note_is_singular_for_one(self):
        make_activity(self.user)
        self.assertIn("1 activity this season is outside the ski areas", self.get().content.decode())

    def test_no_note_when_all_matched(self):
        make_activity(self.user, ski_area=self.area)
        response = self.get()
        self.assertEqual(response.context["unmatched_activities"], 0)
        self.assertNotIn("outside the ski areas", response.content.decode())


class CoveragePageTests(CoverageTestCase):
    def get(self):
        response = self.client.get(reverse("coverage"))
        self.assertEqual(response.status_code, 200)
        return response

    def test_logged_out_lists_named_areas_with_geometry_by_country(self):
        make_area(3, "Unnamed area 3", geom=square(8.0, 46.0))
        make_area(4, "Unnamed relation 4", geom=square(8.0, 46.0))
        make_area(5, None, geom=square(8.0, 46.0))
        make_area(6, "", geom=square(8.0, 46.0))
        make_area(7, "Arlberg", country="AT", geom=square(10.0, 47.0))
        make_area(8, "Nowhere", country=None, geom=square(11.0, 47.0))
        make_area(9, "Zermatt", geom=square(7.7, 45.9))
        for osm_id, lon, lat in ((201, 10.0, 47.0), (202, 11.0, 47.0), (203, 7.7, 45.9)):
            make_lift(osm_id, lon, lat)
        make_area(10, "Nothing Here", geom=square(12.0, 47.0))
        response = self.get()
        groups = [
            (country, [(area["name"], area["lift_count"]) for area in areas])
            for country, areas in response.context["countries"]
        ]
        self.assertEqual(
            groups,
            [
                ("Austria", [("Arlberg", 1)]),
                ("Switzerland", [("Verbier", 2), ("Zermatt", 1)]),
                ("Other", [("Nowhere", 1)]),
            ],
        )
        html = response.content.decode()
        self.assertNotIn("No Geometry", html)
        self.assertNotIn("Unnamed", html)
        self.assertNotIn("Nothing Here", html)
        self.assertEqual(heading_levels(html.split("<main>")[1].split("</main>")[0]), [1, 2, 2, 2])

    def test_excluded_lift_types_are_not_counted(self):
        for osm_id, kind in enumerate(("magic_carpet", "rope_tow", "zip_line", "disused"), start=110):
            make_lift(osm_id, 7.0, 46.0, kind)
        [(_, [area])] = self.get().context["countries"]
        self.assertEqual(area["lift_count"], 2)

    def test_lift_with_both_stations_inside_counts_once_per_area(self):
        make_area(30, "Overlap", geom=square(7.0, 46.0))
        [(_, areas)] = self.get().context["countries"]
        self.assertEqual([(area["name"], area["lift_count"]) for area in areas], [("Overlap", 2), ("Verbier", 2)])

    def test_query_count_does_not_grow_with_areas(self):
        # Two; which areas have nothing to ride, and which lifts are gone, are already known
        without_lines()
        with self.assertNumQueries(2):
            self.get()
        cache.clear()
        for n in range(20, 25):
            make_area(n, f"Area {n}", geom=square(n / 2, 46.0))
            make_piste(200 + n, n / 2, 46.0)
        without_lines()
        with self.assertNumQueries(2):
            self.get()
        with self.assertNumQueries(0):
            self.get()

    def test_footer_links_to_the_page(self):
        self.assertIn('href="%s"' % reverse("coverage"), self.client.get(reverse("privacy_policy")).content.decode())


class LandingNumberTests(CoverageTestCase):
    def get(self):
        response = self.client.get(reverse("landing"))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def covered_link(self, html):
        [text] = re.findall(r'<a class="covered" href="%s">([^<]*)</a>' % reverse("coverage"), html)
        return text

    def add_areas(self, number):
        for n in range(10, 10 + number):  # besides the one in the fixtures
            make_area(n, f"Area {n}", geom=square(n / 2, 46.0))
            make_lift(200 + n, n / 2, 46.0)

    def test_area_count_is_floored_to_ten(self):
        self.add_areas(23)
        self.assertEqual(self.covered_link(self.get()), "Is my ski area covered? See all 20+")

    def test_area_count_is_grouped_in_thousands(self):
        with mock.patch("core.views._covered_areas", return_value=[{}] * 4149):
            self.assertEqual(self.covered_link(self.get()), "Is my ski area covered? See all 4,140+")

    def test_ten_areas_show_a_number(self):
        self.add_areas(9)
        self.assertEqual(self.covered_link(self.get()), "Is my ski area covered? See all 10+")

    def test_fewer_than_ten_areas_show_no_number(self):
        self.add_areas(8)
        self.assertEqual(self.covered_link(self.get()), "Is my ski area covered? See the list")

    def test_counts_the_areas_of_the_coverage_page(self):
        self.add_areas(8)  # nine with the one of the fixtures
        for n in range(30, 33):
            make_area(n, f"Pistes {n}", geom=square(n / 2, 46.0))
            make_piste(200 + n, n / 2, 46.0)
        listed = self.client.get(reverse("coverage")).context["countries"]
        self.assertEqual(sum(len(areas) for _, areas in listed), 9)
        self.assertEqual(self.covered_link(self.get()), "Is my ski area covered? See the list")

    def test_count_and_list_share_one_cache(self):
        self.get()
        # The one query is the landing page's, for the link to the pass calculator
        with self.assertNumQueries(1):
            self.get()
            self.client.get(reverse("coverage"))


class OnlyWithLiftsTests(CoverageTestCase):
    """The public list names the areas with a lift that counts; "Verbier" of the fixtures has two."""

    def listed(self):
        countries = self.client.get(reverse("coverage")).context["countries"]
        return {country: [area["name"] for area in areas] for country, areas in countries}

    def test_a_lift_with_its_stations_on_the_edge_counts_as_in_the_app(self):
        # Stations at 0.02 and 0.04 east and north of the corner: the square's edge runs through both
        ring = ((24.0, 46.0), (24.1, 46.0), (24.1, 46.1), (24.0, 46.0))
        area = make_area(24, "Edge", "AT", geom=MultiPolygon(Polygon(ring), srid=4326))
        make_lift(305, 24.0, 46.0)
        self.assertEqual(self.listed()["Austria"], ["Edge"])
        self.assertEqual(len(area_maps.members([area.pk]).lifts[area.pk]), 1)

    def test_areas_without_a_counted_lift_and_their_countries_are_left_out(self):
        make_area(21, "Piste only", "AT", geom=square(21.0, 46.0))
        make_piste(301, 21, 46.0)
        make_area(22, "Carpet only", "FR", geom=square(22.0, 46.0))
        make_lift(302, 22, 46.0, "magic_carpet")
        make_area(23, "Rope tow and pistes", "IT", geom=square(23.0, 46.0))
        make_lift(303, 23, 46.0, "rope_tow")
        make_piste(304, 23, 46.0)
        self.assertEqual(self.listed(), {"Switzerland": ["Verbier"]})
        # Only the public list: the app still has them
        self.assertEqual(
            sorted(covered_with_lines().values_list("name", flat=True)),
            ["Carpet only", "Piste only", "Rope tow and pistes", "Verbier"],
        )


class NothingToRideTests(CoverageTestCase):
    """Areas without a lift and without a piste are not covered; the fixtures' "Verbier" has two lifts."""

    def names(self):
        return sorted(covered_with_lines().values_list("name", flat=True))

    def add(self, n, name):
        return make_area(n, name, geom=square(n, 46.0))

    def test_a_lift_or_a_piste_is_enough(self):
        self.add(20, "Empty")
        self.add(21, "Piste only")
        make_piste(301, 21, 46.0, piste_type="connection")
        self.add(22, "Magic carpet only")
        make_lift(302, 22, 46.0, "magic_carpet")
        self.assertEqual(self.names(), ["Magic carpet only", "Piste only", "Verbier"])

    def test_lines_that_no_map_shows_do_not_count(self):
        self.add(23, "Goods lift only")
        make_lift(303, 23, 46.0, "goods")
        self.add(24, "Freeride only")
        make_piste(304, 24, 46.0, piste_difficulty="freeride")
        self.assertEqual(self.names(), ["Verbier"])

    def test_gone_lines_do_not_count(self):
        now = timezone.now()
        Aerialway.objects.update(verified_on=now)
        self.add(25, "All gone")
        lift = make_lift(305, 25, 46.0)
        Aerialway.objects.filter(pk=lift.pk).update(verified_on=now - timedelta(days=30))
        make_piste(306, 25, 46.0, verified_on=now - timedelta(days=30))
        self.assertEqual(self.names(), ["Verbier"])

    def test_a_first_lift_shows_with_the_next_map_version(self):
        self.add(26, "New")
        self.assertEqual(self.names(), ["Verbier"])
        make_lift(307, 26, 46.0)
        self.assertEqual(self.names(), ["Verbier"])  # kept for this version of the map
        topology.bump()  # as every import that changes the map does
        self.assertEqual(self.names(), ["New", "Verbier"])

    def test_the_public_list_is_counted_again_only_for_a_new_map(self):
        def listed():
            countries = self.client.get(reverse("coverage")).context["countries"]
            return [(area["name"], area["lift_count"]) for _, areas in countries for area in areas]

        self.assertEqual(listed(), [("Verbier", 2)])
        make_lift(308, 7.0, 46.0)
        with self.assertNumQueries(0):
            self.assertEqual(listed(), [("Verbier", 2)])
        # Its one query is for the link to the pass calculator
        with self.assertNumQueries(1):
            self.client.get(reverse("landing"))
        topology.bump()
        self.assertEqual(listed(), [("Verbier", 3)])

    def test_a_country_written_after_an_import_shows_on_the_public_list(self):
        area = make_area(29, "New", None, square(29.0, 46.0))
        make_lift(309, 29.0, 46.0)

        def countries():
            return [country for country, _ in self.client.get(reverse("coverage")).context["countries"]]

        def write_country():
            SkiArea.objects.filter(pk=area.pk).update(country="FR")

        topology.bump()  # the import
        self.assertEqual(countries(), ["Switzerland", "Other"])  # opened before the places are written
        with mock.patch.object(warm_up_maps_task, "apply_async") as queued:
            with mock.patch("osm.places.update_places", side_effect=write_country):
                update_places_task()
        queued.assert_called_once_with()
        warm_up_maps_task()
        with self.assertNumQueries(0):
            self.assertEqual(countries(), ["France", "Switzerland"])

    def test_the_kept_set_is_not_worked_out_again(self):
        first = without_lines()
        with self.assertNumQueries(0):
            self.assertEqual(without_lines(), first)

    def test_the_warm_up_keeps_the_set_for_the_new_map(self):
        self.add(28, "Empty")
        topology.bump_map()
        warm_up_maps_task()
        with self.assertNumQueries(0):
            without_lines()

    def test_an_empty_area_keeps_its_page_in_the_app(self):
        area = self.add(27, "Empty")
        self.assertIn(area, covered())
        self.assertNotIn(area, covered_with_lines())
