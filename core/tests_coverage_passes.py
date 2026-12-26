"""The public list of the season passes for several areas, and the look it shares with the list of ski areas."""

import re
from datetime import timedelta
from urllib.parse import urlsplit

from django.contrib.auth.models import User
from django.core.cache import cache
from django.urls import reverse

from activities.utils.seasons import get_season_dates_containing, user_today
from core.tests_account_pages import Page
from core.tests_coverage import CoverageTestCase, make_area, make_lift, make_piste, square
from core.tests_heading_order import heading_levels
from core.tests_layout import old_page
from osm.models import SkiAreaNetwork, SkiAreaNetworkMember

DAY = timedelta(days=1)


def season():
    """First and last day of the season that holds today."""
    start, end = get_season_dates_containing(user_today())
    return start.date(), end.date()


def make_pass(name, *members):
    network = SkiAreaNetwork.objects.create(name=name)
    for member in members:
        add(network, member)
    return network


def add(network, area, **fields):
    return SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area, **fields)


class PassesTestCase(CoverageTestCase):
    """ "Verbier" of the fixtures has two lifts."""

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
        add(network, self.lifted(12, "Leaves early"), valid_to=start)
        add(network, self.lifted(13, "Last season"), valid_to=start - DAY)
        add(network, self.lifted(14, "Next season"), valid_from=end + DAY)
        add(network, self.lifted(15, "Holds no day"), valid_from=start + 2 * DAY, valid_to=start + DAY)
        self.assertEqual([name for name, *_ in self.passes()["Larch Pass"]], ["Joins later", "Leaves early", "Open"])

    def test_two_periods_show_once_with_the_limit_of_the_later_one(self):
        start, _ = season()
        area = self.lifted(10, "Twice")
        network = make_pass("Larch Pass")
        add(network, area, valid_from=start + 10 * DAY, max_days=6)
        add(network, area, valid_to=start + 9 * DAY, max_days=4)
        self.assertEqual(self.passes()["Larch Pass"], [("Twice", 1, 6)])

    def test_a_later_period_without_a_limit_shows_none(self):
        start, _ = season()
        area = self.lifted(10, "Twice")
        network = make_pass("Larch Pass")
        add(network, area, valid_to=start + 9 * DAY, max_days=4)
        add(network, area, valid_from=start + 10 * DAY)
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
