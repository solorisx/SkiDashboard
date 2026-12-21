from django.urls import reverse

from activities.tests.test_season_access import CURRENT, SeasonAccessBase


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
