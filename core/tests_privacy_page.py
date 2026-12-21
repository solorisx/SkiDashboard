from django.test import TestCase
from django.urls import reverse


class PrivacyPageMapProvidersTests(TestCase):
    def test_privacy_page_names_tile_provider_and_leaflet_cdn(self):
        response = self.client.get(reverse("privacy_policy"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "OpenStreetMap")
        self.assertContains(response, "https://wiki.osmfoundation.org/wiki/Privacy_Policy")
        self.assertContains(response, "unpkg")
        self.assertContains(response, "IP address")
        self.assertContains(response, "user agent")
        self.assertContains(response, "referrer")

    def test_named_cdn_matches_leaflet_host_in_head(self):
        response = self.client.get(reverse("privacy_policy"))
        self.assertContains(response, "https://unpkg.com/leaflet@")

    def test_unpkg_is_described_as_loaded_on_every_page(self):
        response = self.client.get(reverse("privacy_policy"))
        self.assertContains(response, "on every page view")
        self.assertContains(response, "https://github.com/unpkg/unpkg")
        self.assertNotContains(response, "mjackson/unpkg")
