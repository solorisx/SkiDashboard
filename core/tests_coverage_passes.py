"""The public list of the season passes for several areas, and the look it shares with the list of ski areas."""

import re
from datetime import date, timedelta
from unittest import mock
from urllib.parse import urlsplit

from django.contrib.auth.models import User
from django.core.cache import cache
from django.urls import reverse

from activities.utils.seasons import get_season_dates_containing
from core.tests_account_pages import Page
from core.tests_coverage import CoverageTestCase, make_area, make_lift, make_piste, square
from core.tests_heading_order import heading_levels
from core.tests_languages import live_languages
from core.tests_layout import old_page
from osm import topology
from osm.models import SkiArea, SkiAreaNetwork, SkiAreaNetworkMember, Way

DAY = timedelta(days=1)
TODAY = date(2026, 12, 28)


def season():
    """First and last day of the season that holds today."""
    start, end = get_season_dates_containing(TODAY)
    return start.date(), end.date()


def make_pass(name, *members):
    network = SkiAreaNetwork.objects.create(name=name)
    for member in members:
        add(network, member)
    return network


def add(network, area, **fields):
    return SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area, **fields)


class PassesTestCase(CoverageTestCase):
    """ "Verbier" of the fixtures has two lifts. It is ``TODAY``."""

    def setUp(self):
        super().setUp()
        self.set_today(TODAY)

    def set_today(self, day):
        patcher = mock.patch("core.views.user_today", return_value=day)
        patcher.start()
        self.addCleanup(patcher.stop)

    def get(self):
        response = self.client.get(reverse("coverage_passes"))
        self.assertEqual(response.status_code, 200)
        return response

    def passes(self):
        """``{pass: [(area, lift count, limit)]}`` as the page shows them."""
        return {
            item["name"]: [
                (area["name"], area["lift_count"], area["days"]) for _, areas in item["countries"] for area in areas
            ]
            for item in self.get().context["passes"]
        }

    def lifted(self, osm_id, name, country="CH", lon=None):
        """An area of the public list, with one lift."""
        lon = lon or 10.0 + osm_id / 2
        make_lift(500 + osm_id, lon, 46.0)
        return make_area(osm_id, name, country, square(lon, 46.0))


class SeasonTests(PassesTestCase):
    def test_only_members_with_a_period_in_the_season_of_today(self):
        start, end = season()
        network = make_pass("Larch Pass")
        add(network, self.lifted(10, "Open"))
        add(network, self.lifted(11, "Joins later"), valid_from=end)
        add(network, self.lifted(12, "Leaves today"), valid_to=TODAY)
        add(network, self.lifted(16, "Has left"), valid_to=TODAY - DAY)
        add(network, self.lifted(13, "Last season"), valid_to=start - DAY)
        add(network, self.lifted(14, "Next season"), valid_from=end + DAY)
        add(network, self.lifted(15, "Holds no day"), valid_from=start + 2 * DAY, valid_to=start + DAY)
        self.assertEqual([name for name, *_ in self.passes()["Larch Pass"]], ["Joins later", "Leaves today", "Open"])

    def test_a_pass_that_has_ended_as_a_whole_keeps_the_areas_of_its_last_day(self):
        end = date(2027, 5, 15)
        network = make_pass("Larch Pass")
        add(network, self.lifted(10, "To the end"), valid_from=date(2026, 10, 1), valid_to=end)
        add(network, self.lifted(11, "Left before"), valid_to=date(2026, 9, 30))
        add(make_pass("Two Peaks Card", self.area), self.lifted(12, "Gone"), valid_to=end)
        for today in (end, end + DAY, date(2027, 6, 30)):
            with self.subTest(today):
                self.set_today(today)
                self.assertEqual([name for name, *_ in self.passes()["Larch Pass"]], ["To the end"])
                others = [name for name, *_ in self.passes()["Two Peaks Card"]]
                self.assertEqual(others, ["Gone", "Verbier"] if today == end else ["Verbier"])

    def test_two_periods_show_once_with_the_limit_of_the_later_one(self):
        start, _ = season()
        area = self.lifted(10, "Twice")
        network = make_pass("Larch Pass")
        add(network, area, valid_from=TODAY + DAY, max_days=6)
        add(network, area, valid_to=TODAY, max_days=4)
        self.assertEqual(self.passes()["Larch Pass"], [("Twice", 1, 6)])

    def test_a_later_period_without_a_limit_shows_none(self):
        start, _ = season()
        area = self.lifted(10, "Twice")
        network = make_pass("Larch Pass")
        add(network, area, valid_to=TODAY, max_days=4)
        add(network, area, valid_from=TODAY + DAY)
        self.assertEqual(self.passes()["Larch Pass"], [("Twice", 1, None)])

    def test_the_heading_names_the_season(self):
        start, end = season()
        make_pass("Larch Pass", self.lifted(10, "Open"))
        self.assertIn(f"in the season {start.year}/{end.year % 100:02d}.", self.get().content.decode())

    def test_only_a_limit_of_1_to_364_days_is_shown(self):
        network = make_pass("Larch Pass")
        for osm_id, days in ((10, 0), (11, 1), (12, 4), (13, 364), (14, 365)):
            add(network, self.lifted(osm_id, f"Area {days:03d}"), max_days=days)
        self.assertEqual([days for *_, days in self.passes()["Larch Pass"]], [None, 1, 4, 364, None])
        html = self.get().content.decode()
        self.assertEqual(re.findall(r"up to \d+ days?", html), ["up to 1 day", "up to 4 days", "up to 364 days"])


class MemberTests(PassesTestCase):
    def test_a_member_that_is_not_in_the_list_of_areas_stays_without_a_link(self):
        pistes = make_area(20, "Only Pistes", geom=square(20.0, 46.0))
        make_piste(720, 20.0, 46.0)
        nameless = [self.lifted(22, ""), self.lifted(23, None)]
        make_pass("Larch Pass", self.area, pistes, make_area(21, "No Outline"), *nameless)
        self.assertEqual(
            self.passes()["Larch Pass"],
            [("No Outline", None, None), ("Only Pistes", None, None), ("Verbier", 2, None)],
        )
        html = self.get().content.decode()
        self.assertIn('<span class="aside-count">3 areas</span>', html)
        self.assertEqual(html.count("no lifts on our map"), 2)
        links = [link for link in Page(self.get()).links() if "#area-" in link]
        self.assertEqual(links, [f"{reverse('coverage')}#area-{self.area.pk}"])

    def test_the_link_of_a_member_leads_to_its_row_in_the_list_of_areas(self):
        make_pass("Larch Pass", self.area)
        rows = [attrs.get("id") for tag, attrs in Page(self.client.get(reverse("coverage"))).elements if tag == "li"]
        self.assertEqual(rows, [f"area-{self.area.pk}"])

    def test_passes_by_name_the_first_open_and_areas_grouped_as_in_the_list_of_areas(self):
        austria = self.lifted(10, "Gentian Valley", "AT")
        make_pass("Two Peaks Card", self.area)
        make_pass("Larch Pass", self.area, austria, self.lifted(11, "Alp", None))
        items = self.get().context["passes"]
        self.assertEqual([item["name"] for item in items], ["Larch Pass", "Two Peaks Card"])
        self.assertEqual([country for country, _ in items[0]["countries"]], ["Austria", "Switzerland", "Other"])
        page = Page(self.get())
        self.assertEqual(["open" in attrs for tag, attrs in page.elements if tag == "details"], [True, False])
        main = self.get().content.decode().split("<main>")[1].split("</main>")[0]
        self.assertEqual(heading_levels(main), [1, 2, 3, 3, 3, 2, 3])


class SamePlaceTests(PassesTestCase):
    """OSM holds an area twice: "Gentian" without a boundary and an outline around its lifts."""

    def outline(self, kind="chair_lift", name="Gentian Outline"):
        """An outline with three lifts, and a way to make relations of them."""
        lifts = [make_lift(600 + n, 30.0, 46.0, kind) for n in range(3)]
        for n, lift in enumerate(lifts):
            lift.way = Way.objects.create(osm_id=900 + n)
            lift.save()
        self.ways = [lift.way for lift in lifts]
        return make_area(30, name, "AT", square(30.0, 46.0))

    def relation(self, osm_id=31, name="Gentian"):
        area = make_area(osm_id, name, "CH")
        area.ways.add(*self.ways)
        return area

    def rows(self):
        return self.passes()["Larch Pass"]

    def test_a_relation_and_its_outline_are_one_row(self):
        outline = self.outline()
        make_pass("Larch Pass", self.relation(), outline)
        self.assertEqual(self.rows(), [("Gentian Outline", 3, None)])
        response = self.get()
        [(country, [area])] = response.context["passes"][0]["countries"]
        self.assertEqual((country, area["id"]), ("Austria", outline.pk))
        self.assertIn('<span class="aside-count">1 area</span>', response.content.decode())
        links = [link for link in Page(response).links() if "#area-" in link]
        self.assertEqual(links, [f"{reverse('coverage')}#area-{outline.pk}"])

    def test_a_small_area_and_its_outline_are_one_row(self):
        lift = make_lift(600, 30.0, 46.0)
        lift.way = Way.objects.create(osm_id=900)
        lift.save()
        self.ways = [lift.way]
        outline = make_area(30, "Gentian Outline", "AT", square(30.0, 46.0))
        make_pass("Larch Pass", self.relation(), outline)
        self.assertEqual(self.rows(), [("Gentian Outline", 1, None)])
        response = self.get()
        content = response.content.decode()
        self.assertIn('<span class="aside-count">1 area</span>', content)
        self.assertIn("1 lift", content)
        links = [link for link in Page(response).links() if "#area-" in link]
        self.assertEqual(links, [f"{reverse('coverage')}#area-{outline.pk}"])

    def test_the_relation_alone_shows_the_outline_with_its_own_limit(self):
        self.outline()
        add(make_pass("Larch Pass"), self.relation(), max_days=4)
        self.assertEqual(self.rows(), [("Gentian Outline", 3, 4)])

    def test_the_limit_of_the_outline_counts_whichever_period_is_later(self):
        start, _ = season()
        outline, relation = self.outline(), self.relation()
        network = make_pass("Larch Pass")
        first, later = {"valid_to": TODAY}, {"valid_from": TODAY + DAY}
        for of_outline, of_relation in ((first, later), (later, first)):
            for limit, shown in ((4, 4), (0, None)):
                with self.subTest(outline=of_outline, limit=limit):
                    network.members.all().delete()
                    add(network, outline, max_days=limit, **of_outline)
                    add(network, relation, max_days=6, **of_relation)
                    self.assertEqual(self.rows(), [("Gentian Outline", 3, shown)])

    def test_an_outline_outside_the_season_gives_no_limit(self):
        start, _ = season()
        network = make_pass("Larch Pass")
        add(network, self.outline(), valid_to=start - DAY, max_days=4)
        add(network, self.relation(), max_days=6)
        self.assertEqual(self.rows(), [("Gentian Outline", 3, 6)])

    def test_two_relations_of_one_outline_are_one_row_with_the_later_limit(self):
        start, _ = season()
        self.outline()
        network = make_pass("Larch Pass")
        add(network, self.relation(32, "Alp"), valid_from=TODAY + DAY, max_days=6)
        add(network, self.relation(), valid_to=TODAY, max_days=4)
        self.assertEqual(self.rows(), [("Gentian Outline", 3, 6)])

    def test_a_joint_relation_stands_for_its_parts(self):
        lifts = [make_lift(600 + n, 30.0, 46.0, "chair_lift") for n in range(3)]
        self.ways = [Way.objects.create(osm_id=900 + n) for n in range(3)]
        for lift, way in zip(lifts, self.ways):
            lift.way = way
            lift.save()
        joint, part = self.relation(31, "Gentian Joint"), make_area(32, "Gentian Part", "CH")
        part.ways.add(self.ways[0])
        make_pass("Larch Pass", joint, part, self.area)
        make_pass("Two Peaks Card", part)
        self.assertEqual(self.rows(), [("Gentian Joint", None, None), ("Verbier", 2, None)])
        self.assertEqual(self.passes()["Two Peaks Card"], [("Gentian Part", None, None)])
        self.assertIn('<span class="aside-count">2 areas</span>', self.get().content.decode())

    def test_an_outline_that_is_not_in_the_list_of_areas_changes_nothing(self):
        # Left out of the list by default, but a lift for telling that both are one place
        self.outline("magic_carpet")
        make_pass("Larch Pass", self.relation())
        self.assertEqual(self.rows(), [("Gentian", None, None)])
        response = self.get()
        self.assertIn("no lifts on our map", response.content.decode())
        self.assertEqual([link for link in Page(response).links() if "#area-" in link], [])

    def test_a_new_member_and_a_new_map_are_looked_up_with_the_cache_kept(self):
        outline = self.outline(name="")  # without a name it is no outline to lead to
        relation = self.relation()
        network = make_pass("Larch Pass", self.area)
        self.get()
        add(network, relation)
        self.assertEqual(self.rows(), [("Gentian", None, None), ("Verbier", 2, None)])
        with self.assertNumQueries(1):
            self.get()

        SkiArea.objects.filter(pk=outline.pk).update(name="Gentian Outline")
        topology.bump_map()
        self.assertEqual(self.rows(), [("Gentian Outline", 3, None), ("Verbier", 2, None)])

        later = self.relation(32, "Alp")
        add(network, later)
        self.assertEqual(self.rows(), [("Gentian Outline", 3, None), ("Verbier", 2, None)])
        with self.assertNumQueries(1):
            self.get()


class EmptyTests(PassesTestCase):
    def test_no_pass_at_all(self):
        html = self.get().content.decode()
        self.assertIn("No season passes yet.", html)
        self.assertNotIn("by hand", html)

    def test_a_pass_without_a_member_this_season_is_left_out(self):
        start, _ = season()
        make_pass("Empty Pass")
        add(make_pass("Old Pass"), self.area, valid_to=start - DAY)
        self.assertEqual(self.passes(), {})
        self.assertIn("No season passes yet.", self.get().content.decode())


class PageTests(PassesTestCase):
    def pages(self):
        return [self.client.get(reverse(name)) for name in ("coverage", "coverage_passes")]

    def test_the_number_of_queries_does_not_grow_with_passes_or_areas(self):
        make_pass("Larch Pass", self.area)
        self.get()  # the areas of the list are cached
        with self.assertNumQueries(1):
            self.get()
        areas = [self.lifted(osm_id, f"Area {osm_id}") for osm_id in range(10, 15)]
        for n in range(3):
            make_pass(f"Pass {n}", *areas)
        cache.clear()
        self.get()
        with self.assertNumQueries(1):
            self.get()

    def test_signed_out_and_signed_in_without_scripts_and_other_hosts(self):
        make_pass("Larch Pass", self.area)
        for signed_in in (False, True):
            if signed_in:
                self.client.force_login(User.objects.get(pk=self.user.pk))
            for response in self.pages():
                with self.subTest(signed_in=signed_in, path=response.request["PATH_INFO"]):
                    self.assertTemplateUsed(response, "base/account.html")
                    self.assertTemplateNotUsed(response, "base/base.html")
                    page = Page(response)
                    self.assertEqual([url for url in page.fetched() + page.links() if urlsplit(url).netloc], [])
                    self.assertEqual(reverse("account_login") in page.links(), not signed_in)
                    # The content is in the HTML as it is sent
                    self.assertIn("Verbier", response.content.decode())

    def test_each_list_links_to_the_other(self):
        areas, passes = self.pages()
        self.assertIn(reverse("coverage_passes"), Page(areas).links())
        self.assertIn(reverse("coverage"), Page(passes).links())

    def test_front_page_and_footer_link_to_the_page(self):
        self.assertIn(reverse("coverage_passes"), Page(self.client.get(reverse("landing"))).links())
        self.assertIn(f'href="{reverse("coverage_passes")}"', old_page())

    def test_get_and_head_only(self):
        self.assertEqual(self.client.head(reverse("coverage_passes")).status_code, 200)
        self.assertEqual(self.client.post(reverse("coverage_passes")).status_code, 405)


class SharedDaysTests(PassesTestCase):
    def test_the_sentence_on_shared_days_is_in_each_language(self):
        make_pass("Larch Pass", self.area)
        with live_languages("de,fr"):
            for name, words in (
                ("coverage_passes", "several areas together"),
                ("de:coverage_passes", "Gebiete zusammen"),
                ("fr:coverage_passes", "domaines ensemble"),
            ):
                with self.subTest(name):
                    self.assertContains(self.client.get(reverse(name)), words)
