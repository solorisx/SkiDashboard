from datetime import datetime
from datetime import timezone as dt_timezone

from django.urls import reverse

from activities.models import Activity
from activities.tests.test_season_access import CURRENT, SeasonAccessBase, make_lift_ride
from osm.models import Aerialway, Way


class LiftRidesPageScriptTests(SeasonAccessBase):
    def assert_single_script(self, url):
        resp = self.client.get(url)
        self.assertContains(resp, "display-toggles.js", count=1)
        self.assertContains(resp, "stats-summary-item")
        self.assertContains(resp, "Test Lift")

    def test_season_view_loads_display_toggles_once(self):
        self.login(self.free)
        url = reverse("lift_ride_list")
        self.assertEqual(self.client.get(url).context["selected_season"], CURRENT)
        self.assert_single_script(url)

    def test_all_seasons_view_loads_display_toggles_once(self):
        self.login(self.premium)
        self.assert_single_script(reverse("lift_ride_list_season_all"))


class LiftRidesWithoutLocationMixin:
    """A ridden lift with no derivable location must not break the lift rides pages."""

    LIFT_NAME = "Unlocated Lift"

    def make_lift(self):
        raise NotImplementedError

    def setUp(self):
        super().setUp()
        lift = self.make_lift()
        when = datetime(2026, 2, 1, 11, tzinfo=dt_timezone.utc)
        for user in (self.free, self.premium):
            activity = Activity.objects.filter(user=user).order_by("timestamp").last()
            make_lift_ride(activity, lift, when)

    def assert_lists_lift_without_area(self, user, url):
        self.login(user)
        for query in ({}, {"sort": "area"}):
            with self.subTest(url=url, query=query):
                resp = self.client.get(url, query)
                self.assertContains(resp, self.LIFT_NAME)
                stats = {s["aerialway_name"]: s["location_name"] for s in resp.context["lift_stats"]}
                self.assertEqual(stats, {self.LIFT_NAME: None, "Test Lift": "Test Area"})

    def test_season_view(self):
        self.assert_lists_lift_without_area(self.free, reverse("lift_ride_list"))

    def test_year_view(self):
        self.assert_lists_lift_without_area(self.premium, reverse("lift_ride_list_all"))


class LiftRidesLiftWithoutWayTests(LiftRidesWithoutLocationMixin, SeasonAccessBase):
    def make_lift(self):
        return Aerialway.objects.create(aerialway="chair_lift", name=self.LIFT_NAME, way=None)


class LiftRidesWayWithoutNodesTests(LiftRidesWithoutLocationMixin, SeasonAccessBase):
    def make_lift(self):
        way = Way.objects.create(osm_id=200)
        return Aerialway.objects.create(aerialway="chair_lift", name=self.LIFT_NAME, way=way)
