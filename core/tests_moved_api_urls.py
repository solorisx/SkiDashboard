"""Routing checks for the ride and season-pass JSON APIs, which live in activities and cost views."""

from django.test import SimpleTestCase
from django.urls import resolve, reverse


class MovedApiUrlsTests(SimpleTestCase):
    def assert_route(self, name, args, path, module):
        self.assertEqual(reverse(name, args=args), path)
        func = resolve(path).func
        view = getattr(func, "view_class", func)
        self.assertEqual(view.__module__, module)

    def test_lift_ride_api_collection(self):
        self.assert_route("lift_ride_api", [], "/api/lift-ride/", "activities.views.api")

    def test_lift_ride_api_item(self):
        self.assert_route("lift_ride_api", [5], "/api/lift-ride/5/", "activities.views.api")

    def test_piste_ride_api(self):
        self.assert_route("piste_ride_api", [5], "/api/piste-ride/5/", "activities.views.api")

    def test_season_pass_api_collection(self):
        self.assert_route("season_pass_api", [], "/api/season-pass/", "cost.views")

    def test_season_pass_api_item(self):
        self.assert_route("season_pass_api", [5], "/api/season-pass/5/", "cost.views")
