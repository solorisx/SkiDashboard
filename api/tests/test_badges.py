"""The badges over HTTP, on invented areas. The awards are those of ``activities.area_badges``."""

from datetime import date, timedelta
from itertools import count
from unittest.mock import patch

from django.contrib.auth.models import User

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from activities import area_badges
from activities.models import ActivityBadge, Badge, Lap, LiftRide, PisteRide
from activities.tests.test_area_badges import NetworkTestCase, PlaceTestCase, join, on_the_map, place
from core.models import UserProfile
from osm import topology
from osm.models import Piste, SkiArea, SkiAreaNetwork

from .test_areas import at, make_covered_area, make_lift, make_pass, make_piste, name_apart, ride
from .test_gone import import_without, run


class BadgesApiTestCase(NetworkTestCase):
    """``self.network`` with three areas of two lifts; ``self.area`` is the first."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.enable()

    def enable(self, **settings):
        values = {"NEW_CLIENT_ENABLED": True, "NEW_CLIENT_USER_IDS": frozenset({self.user.pk}), **settings}
        enabled = override_settings(**values)
        enabled.enable()
        self.addCleanup(enabled.disable)

    def get(self, status=200, url="/api/v1/badges"):
        response = self.client.get(url)
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def next(self, area=None):
        """{(family, step): (done, needed, to_go)} of the area."""
        area = area or self.area
        return {
            (row["family"], row["step"]): (row["done"], row["needed"], row["to_go"])
            for row in self.get()["next"]
            if row["area"] and row["area"]["id"] == area.pk
        }

    def earned(self, area=None):
        """{(family, step): the row} of the area."""
        area = area or self.area
        return {
            (row["family"], row["step"]): row
            for row in self.get()["earned"]
            if row["area"] and row["area"]["id"] == area.pk
        }

    def networks(self, part):
        return {
            row["family"]: (row["done"], row["needed"]) if part == "next" else row["day_id"]
            for row in self.get()[part]
            if row["network"]
        }


class Next(BadgesApiTestCase):
    def mixed_area(self):
        """An area with 8 lifts and 4 pistes of each colour, and a day that rode some."""
        area = make_covered_area("Mixed")
        lifts = self.lifts(8, area)
        pistes = {}
        for difficulty in ("easy", "intermediate", "advanced"):
            found = [make_piste(area) for _ in range(4)]
            name_apart(*found)
            Piste.objects.filter(pk__in=[piste.pk for piste in found]).update(piste_difficulty=difficulty)
            on_the_map(*found)
            pistes[difficulty] = found
        ridden = [*lifts[:3], *pistes["easy"][:2], pistes["intermediate"][0]]
        self.day(at(2026, 1, 1), ridden, area)
        return area, lifts, pistes

    def test_done_is_the_ridden_count_of_the_area_page(self):
        area, _, pistes = self.mixed_area()
        # One ride from next door, on an older day
        self.day(at(2025, 1, 1), [pistes["advanced"][0]], self.areas[1])
        self.judge(area)

        page = self.get(url=f"/api/v1/areas/{area.pk}/ridden")
        ridden = {piste["id"] for piste in page["pistes"] if piste["first_ridden"]}
        expected = {"lifts": len(page["lifts"]), "pistes": len(ridden)}
        for colour, difficulty in (("blue", "easy"), ("red", "intermediate"), ("black", "advanced")):
            expected[colour] = len(ridden & {piste.pk for piste in pistes[difficulty]})
        self.assertEqual(expected, {"lifts": 3, "pistes": 4, "blue": 2, "red": 1, "black": 1})
        self.assertEqual({family: done for (family, _), (done, *_) in self.next(area).items()}, expected)

    def test_riding_to_go_lines_earns_the_badge(self):
        area, lifts, pistes = self.mixed_area()
        self.judge(area)
        found = self.next(area)
        self.assertEqual(
            found,
            {
                ("lifts", 50): (3, 4, 1),
                ("pistes", 50): (3, 6, 3),
                ("blue", None): (2, 4, 2),
                ("red", None): (1, 4, 3),
                ("black", None): (0, 4, 4),
            },
        )
        for done, needed, to_go in found.values():
            self.assertEqual(to_go, needed - done)
            self.assertGreaterEqual(to_go, 1)

        left = {
            "lifts": lifts[3:],
            "blue": pistes["easy"][2:],
            "red": pistes["intermediate"][1:],
            "black": pistes["advanced"],
        }
        left["pistes"] = [*left["blue"], *left["red"], *left["black"]]
        for number, ((family, step), (_, _, to_go)) in enumerate(found.items()):
            with self.subTest(family=family):
                day = self.day(at(2026, 2, 1 + number), left[family][: to_go - 1], area)
                self.judge(area)
                self.assertNotIn((family, step), self.earned(area))  # one line short
                last = self.day(at(2026, 2, 10 + number), left[family][to_go - 1 : to_go], area)
                self.judge(area)
                self.assertEqual(self.earned(area)[family, step]["day_id"], last.pk)
                LiftRide.objects.filter(lap__activity__in=[day, last]).delete()
                PisteRide.objects.filter(lap__activity__in=[day, last]).delete()
                ActivityBadge.objects.filter(activity__in=[day, last]).delete()

    def test_no_step_below_one_that_is_held(self):
        lifts = self.of[self.area.pk] + self.lifts(6)
        self.day(at(2026, 1, 1), lifts[:6])
        self.judge()
        self.assertEqual(set(self.earned()), {("lifts", 75)})
        self.assertEqual(self.next(), {("lifts", 100): (6, 8, 2)})

        self.day(at(2026, 1, 2), lifts[6:])
        self.judge()
        self.assertEqual(set(self.earned()), {("lifts", 100)})
        self.assertEqual(self.next(), {})

    def test_a_held_step_whose_area_has_grown_is_not_next(self):
        self.day(at(2026, 1, 1), self.of[self.area.pk][:1])
        self.judge()
        self.assertEqual(set(self.earned()), {("lifts", 50)})
        self.lifts(6)  # 1 of 8 now: not even a quarter, yet half is held
        self.assertEqual(self.next(), {("lifts", 75): (1, 6, 5)})
        self.assertEqual(set(self.earned()), {("lifts", 50)})

    def test_a_step_reached_and_not_yet_awarded_is_left_out(self):
        self.day(at(2026, 1, 1), self.lifts(2) + self.of[self.area.pk][:1])  # 3 of 4
        badges = Badge.objects.count()
        self.assertEqual(ActivityBadge.objects.count(), 0)
        self.assertEqual(self.next(), {("lifts", 100): (3, 4, 1)})
        self.assertEqual(self.get()["earned"], [])
        self.assertEqual(ActivityBadge.objects.count(), 0)  # reading awards nothing
        self.assertEqual(Badge.objects.count(), badges)

    def test_fewest_to_go_first_then_the_larger_share_then_the_name(self):
        SkiAreaNetwork.objects.all().delete()
        areas = {name: make_covered_area(name) for name in ("Zed", "Amber", "Big", "Near")}
        for name, total, ridden in (("Zed", 4, 0), ("Amber", 4, 0), ("Big", 12, 5), ("Near", 4, 2)):
            lifts = self.lifts(total, areas[name])
            self.day(at(2026, 1, 1 + len(name) + total % 7), lifts[:ridden], areas[name])
        rows = self.get()["next"]
        self.assertEqual(
            [(row["area"]["name"], row["done"], row["needed"]) for row in rows],
            # 5 of 6, 2 of 3, then none of 1 by name
            [("Big", 5, 6), ("Near", 2, 3), ("Amber", 0, 1), ("Zed", 0, 1)],
        )

    def test_areas_with_one_and_two_lifts_and_without_pistes(self):
        for number, steps in ((1, {("lifts", 100): (0, 1, 1)}), (2, {("lifts", 50): (0, 1, 1)})):
            with self.subTest(lifts=number):
                area = make_covered_area(f"Small {number}")
                lifts = self.lifts(number, area)
                day = self.day(at(2026, 1, number), [], area)
                self.judge(area)
                self.assertEqual(self.next(area), steps)
                LiftRide.objects.create(lap=Lap.objects.get(activity=day), aerialway=lifts[0], timestamp=day.start_time)
                self.judge(area)
                self.assertEqual(set(self.earned(area)), set(steps))


class Earned(BadgesApiTestCase):
    def test_the_highest_step_of_each_family_newest_first(self):
        first = self.day(at(2026, 1, 1), self.of[self.area.pk][:1])
        second = self.day(at(2026, 3, 1, 23, 30), self.of[self.area.pk][1:])
        UserProfile.objects.filter(user=self.user).update(timezone="Europe/Zurich")
        self.judge()
        SkiArea.objects.filter(pk=self.area.pk).update(country="ch")
        visit, _ = Badge.objects.update_or_create(natural_key="FIRST_SKI_AREA", defaults={"description": "old"})
        ActivityBadge.objects.create(activity=first, badge=visit)

        rows = self.get()["earned"]

        area = {"id": self.area.pk, "name": "Alp", "country": "CH", "has_page": True}
        self.assertEqual(
            [(row["family"], row["step"], row["day_id"], row["date"], row["area"]) for row in rows],
            [
                ("lifts", 100, second.pk, "2026-03-02", area),  # local date of Europe/Zurich
                ("visit", None, first.pk, "2026-01-01", area),
            ],
        )
        self.assertEqual(rows[0]["name"], "Alp: all lifts")
        self.assertEqual((rows[0]["rarity"], rows[0]["new_since"], rows[0]["network"]), ("silver", 0, None))
        self.assertEqual(rows[1]["description"], "You visited a new ski area for the first time!")

    def test_new_since_counts_the_later_lines_not_ridden(self):
        lifts = self.of[self.area.pk]
        pistes = self.pistes(3, "advanced")
        self.day(at(2026, 1, 1), [*lifts, *pistes])
        self.judge()

        def new():
            return {family: row["new_since"] for (family, _), row in self.earned().items()}

        self.assertEqual(new(), {"lifts": 0, "pistes": 0, "black": 0})
        lift, piste, blue = make_lift(self.area), make_piste(self.area), make_piste(self.area)
        name_apart(piste, blue)
        Piste.objects.filter(pk=piste.pk).update(piste_difficulty="advanced")
        Piste.objects.filter(pk=blue.pk).update(piste_difficulty="easy")
        topology.bump()
        self.assertEqual(new(), {"lifts": 1, "pistes": 2, "black": 1})
        self.assertEqual(set(self.next()), set())  # a held step whose area has grown

        self.day(at(2026, 2, 1), [lift, piste])
        self.assertEqual(new(), {"lifts": 0, "pistes": 1, "black": 0})

    def test_a_line_stored_before_the_award_is_not_new_when_its_ride_is_gone(self):
        lifts = self.of[self.area.pk]
        pistes = self.pistes(3, "advanced")
        self.day(at(2026, 1, 1), [*lifts, *pistes])
        self.judge()
        LiftRide.objects.filter(aerialway=lifts[0]).delete()
        PisteRide.objects.filter(piste=pistes[0]).delete()
        self.assertEqual({row["new_since"] for row in self.earned().values()}, {0})

    def test_a_gone_way_never_ridden_does_not_make_its_successor_old(self):
        pistes = self.pistes(3, "advanced")
        old = run(self.area, "Old name", (40, 0), (42, 2), piste_difficulty="advanced")
        ridden_gone = run(self.areas[1], "Elsewhere", (0, 0), (2, 2))
        on_the_map(old, ridden_gone)
        self.day(at(2025, 1, 1), [ridden_gone], self.areas[1])
        import_without(old, ridden_gone)
        self.day(at(2026, 1, 1), pistes)
        self.judge()
        run(self.area, "Old name", (40, 0), (42, 2), piste_difficulty="advanced")  # mapped anew
        topology.bump()
        self.assertEqual({family: row["new_since"] for (family, _), row in self.earned().items()}["black"], 1)

    def test_only_a_whole_or_colour_badge_says_what_is_new(self):
        self.day(at(2026, 1, 1), self.of[self.area.pk][:1])
        self.judge()
        make_lift(self.area)
        topology.bump()
        self.assertEqual(self.earned()["lifts", 50]["new_since"], 0)

    def test_retired_badges_appear_nowhere(self):
        day = self.day(at(2026, 1, 1), self.of[self.area.pk][:1])
        for key in ("LIFTS_5_DAY", "COMPLETENESS_100", "SEASON_BEST_LIFTS", "NOBODY_KNOWS"):
            badge, _ = Badge.objects.get_or_create(natural_key=key, defaults={"name": key, "rarity": "gold"})
            ActivityBadge.objects.create(activity=day, badge=badge)
        found = self.get()
        self.assertEqual(found["earned"], [])
        self.assertEqual({row["family"] for row in found["next"]}, {"lifts"})

    def test_an_area_without_a_page_is_still_named(self):
        day = self.day(at(2026, 1, 1), self.of[self.area.pk])
        self.judge()
        visit, _ = Badge.objects.get_or_create(natural_key="FIRST_SKI_AREA")
        ActivityBadge.objects.create(activity=day, badge=visit)
        SkiArea.objects.filter(pk=self.area.pk).update(geom=None)
        topology.bump()

        rows = self.get()["earned"]

        area = {"id": self.area.pk, "name": "Alp", "country": None, "has_page": False}
        self.assertEqual({(row["family"], row["step"]) for row in rows}, {("lifts", 100), ("visit", None)})
        self.assertEqual([row["area"] for row in rows], [area, area])

    def test_a_deleted_area_and_network_keep_the_name(self):
        self.visit_all()
        self.judge_all()
        self.network.delete()
        gone = self.areas[2]
        SkiArea.objects.filter(pk=gone.pk).update(name="")  # no longer covered
        topology.bump()
        rows = self.get()["earned"]
        lost = [row for row in rows if row["name"] == "C: 50% of the lifts"]
        self.assertEqual([(row["area"], row["step"]) for row in lost], [(None, 50)])
        passes = [row for row in rows if row["family"].startswith("network")]
        self.assertEqual(
            {(row["name"], row["network"]) for row in passes},
            {("Pass: every area", None), ("Pass: every area half ridden", None)},
        )


class Networks(BadgesApiTestCase):
    def test_a_network_on_no_pass_is_earned_but_never_next(self):
        self.visit(0, at(2026, 1, 1))
        self.assertEqual(self.networks("next"), {})
        days = [self.visit(number, at(2026, 1, 2 + number)) for number in (1, 2)]
        self.judge_all()
        self.assertEqual(self.networks("earned"), {"network_visited": days[1].pk, "network_half": days[1].pk})
        self.assertEqual(self.networks("next"), {})

    def test_areas_to_go_on_a_pass(self):
        make_pass(self.user, skiarea_network=self.network)
        self.visit(0, at(2026, 1, 1))
        empty = make_covered_area("No lifts")  # can't be ridden: not needed
        join(self.network, empty)
        self.lifts(2, self.areas[1])  # 1 of 4 would be under half
        self.visit(1, at(2026, 1, 2))
        self.assertEqual(self.networks("next"), {"network_visited": (2, 3), "network_half": (1, 3)})
        rows = [row for row in self.get()["next"] if row["network"]]
        self.assertEqual(rows[0]["network"], {"id": self.network.pk, "name": "Pass"})
        self.assertEqual(
            [(row["family"], row["to_go"], row["area"], row["step"]) for row in rows],
            [("network_visited", 1, None, None), ("network_half", 2, None, None)],
        )

        third = self.visit(2, at(2026, 1, 3))
        # Reached, not yet awarded: left out
        self.assertEqual(self.networks("next"), {"network_half": (2, 3)})
        self.judge_all()
        self.assertEqual(self.networks("earned"), {"network_visited": third.pk})

    def test_a_network_with_two_areas_to_ride_gives_nothing_next(self):
        make_pass(self.user, skiarea_network=self.network)
        LiftRide.objects.all().delete()
        for lift in self.of[self.areas[2].pk]:
            lift.delete()
        topology.bump()
        self.visit(0, at(2026, 1, 1))
        self.assertEqual(self.networks("next"), {})

    def test_an_earned_badge_stays_when_the_network_grows(self):
        make_pass(self.user, skiarea_network=self.network)
        self.visit_all()
        self.judge_all()
        before = self.networks("earned")
        later = make_covered_area("D")
        self.lifts(2, later)
        join(self.network, later, stored=timezone.now())
        self.assertEqual(self.networks("earned"), before)
        self.assertEqual(set(before), {"network_visited", "network_half"})
        self.assertEqual(self.networks("next"), {})

    def test_lines_are_read_only_of_the_visited_areas_of_a_network(self):
        make_pass(self.user, skiarea_network=self.network)
        self.visit(0, at(2026, 1, 1))
        with patch.object(area_badges, "_build", wraps=area_badges._build) as build:
            self.assertEqual(self.networks("next"), {"network_visited": (1, 3), "network_half": (1, 3)})
        read = {pk for call in build.call_args_list for pk in call.args[0]}
        self.assertEqual(read, {self.areas[0].pk})

    def test_a_pass_that_is_over_and_a_network_of_two_give_nothing_next(self):
        make_pass(self.user, date(2020, 1, 1), date(2020, 4, 1), skiarea_network=self.network)
        two = SkiAreaNetwork.objects.create(name="Two")
        for area in self.areas[:2]:
            join(two, area)
        make_pass(self.user, skiarea_network=two)
        self.visit(0, at(2026, 1, 1))
        self.assertEqual(self.networks("next"), {})


class Places(PlaceTestCase, BadgesApiTestCase):
    """The network of the base class plays no part: its areas are in no country."""

    VALAIS = {"code": "CH-VS", "name_en": "Valais", "name_fr": "Valais", "name_de": "Wallis"}

    def rows(self, part):
        return {(row["family"], row["step"]): row for row in self.get()[part] if row["place"]}

    def test_what_is_earned_with_names_and_what_is_new(self):
        areas, days = self.three_visited()
        earned = self.rows("earned")
        self.assertEqual(set(earned), {("region", 100), ("country", 100)})
        row = earned["region", 100]
        self.assertEqual({key: row["place"][key] for key in self.VALAIS}, self.VALAIS)
        self.assertEqual(
            (row["day_id"], row["new_since"], row["area"], row["network"], row["rarity"], row["name"]),
            (days[2].pk, 0, None, None, "platinum", "Valais: every area"),
        )
        self.assertEqual(earned["country", 100]["place"]["code"], "CH")

        new = self.places(1)[0]
        place(new, since=timezone.now().date() + timedelta(days=1))
        earned = self.rows("earned")
        self.assertEqual({row["new_since"] for row in earned.values()}, {1})
        self.assertEqual(self.rows("next"), {})  # a held step whose region has grown
        self.go(new, 1, month=2)
        self.assertEqual({row["new_since"] for row in self.rows("earned").values()}, {0})

    def test_to_go_only_with_a_visited_area(self):
        areas = self.places(8)
        self.places(3, "CH-GR")
        self.assertEqual(self.rows("next"), {})
        self.go(areas[0], 1)
        rows = self.get()["next"]
        found = {
            (row["family"], row["place"]["code"]): (row["step"], row["done"], row["needed"], row["to_go"])
            for row in rows
            if row["place"]
        }
        self.assertEqual(found, {("region", "CH-VS"): (25, 1, 2, 1), ("country", "CH"): (25, 1, 3, 2)})
        self.assertEqual([row["name"] for row in rows if row["family"] == "region"], ["Valais: a quarter of the areas"])

    def test_nothing_to_go_after_a_day_in_an_area_that_does_not_count_alone(self):
        areas = self.places(4)
        SkiArea.objects.filter(pk=areas[0].pk).update(counted_since=None)
        self.go(areas[0], 1)
        self.assertEqual(self.rows("next"), {})

    def test_two_regions_are_two_rows(self):
        areas = [*self.places(3), *self.places(3, "CH-GR")]
        for number, area in enumerate(areas):
            self.go(area, number + 1)
        self.judge(*areas)
        found = [(row["family"], row["place"]["code"]) for row in self.get()["earned"] if row["place"]]
        self.assertEqual(sorted(found), [("country", "CH"), ("region", "CH-GR"), ("region", "CH-VS")])

    def test_the_day_says_the_family(self):
        _, days = self.three_visited()
        badges = self.get(url=f"/api/v1/days/{days[2].pk}")["badges"]
        found = {(badge["family"], badge["name"]) for badge in badges if badge["family"] in ("region", "country")}
        self.assertEqual(found, {("region", "Valais: every area"), ("country", "Switzerland: every area")})
        named = {
            (badge["family"], badge["step"], badge["place"]["code"], badge["place"]["name_en"], badge["area"])
            for badge in badges
            if badge["place"]
        }
        self.assertEqual(named, {("region", 100, "CH-VS", "Valais", None), ("country", 100, "CH", "Switzerland", None)})
        self.assertEqual({(badge["family"], badge["step"]) for badge in badges if not badge["place"]}, {("lifts", 100)})

    def test_as_many_queries_for_one_country_as_for_two(self):
        def queries(region):
            areas = self.places(3, region)
            for number, area in enumerate(areas[:2]):
                self.go(area, number + 1)
            self.judge(*areas)
            self.get()
            with CaptureQueriesContext(connection) as captured:
                self.get()
            return len(captured)

        self.assertEqual(queries("CH-VS"), queries("FR-73"))


class Gate(BadgesApiTestCase):
    def test_no_day_at_all(self):
        make_pass(self.user, skiarea_network=self.network)
        self.assertEqual(self.get(), {"earned": [], "next": []})

    def test_another_users_awards_and_rides_change_nothing(self):
        make_pass(self.user, skiarea_network=self.network)
        self.visit(0, at(2026, 1, 1))
        self.judge_all()
        before = self.get()
        other = User.objects.create_user("other")
        for number, area in enumerate(self.areas):
            ride(other, area, self.of[area.pk], at(2025, 1, 1 + number))
        area_badges.refresh(other, dict.fromkeys([area.pk for area in self.areas], False))
        make_pass(other, skiarea=self.area)
        self.assertEqual(self.get(), before)

    def test_anonymous_flag_off_and_limited_plan(self):
        self.client.logout()
        self.assertEqual(self.get(401)["error"]["code"], "not_authenticated")
        self.client.force_login(self.user)
        self.enable(PREMIUM_ENABLED=True)
        self.assertEqual(self.get(403)["error"]["code"], "plan_limit")
        self.enable(NEW_CLIENT_ENABLED=False)
        self.get(404)

    def test_the_queries_are_as_many_for_one_area_as_for_ten(self):
        SkiAreaNetwork.objects.all().delete()
        numbers = count(1)

        def add():
            area = make_covered_area(f"Area {next(numbers)}")
            lifts, piste = self.lifts(2, area), make_piste(area)
            on_the_map(piste)
            self.day(at(2026, 1, next(numbers)), [*lifts[:1], piste], area)
            self.judge(area)

        def queries():
            self.get()  # keeps the lines of the areas
            with CaptureQueriesContext(connection) as captured:
                found = self.get()
            return len(captured), len(found["earned"])

        add()
        one, earned_of_one = queries()
        for _ in range(9):
            add()
        ten, earned_of_ten = queries()
        self.assertEqual(earned_of_ten, 10 * earned_of_one)
        self.assertEqual(one, ten)
