from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.models import UserProfile


class ThemeAttributeTests(TestCase):
    def _html_tag(self, response):
        html = response.content.decode()
        start = html.index("<html")
        return html[start : html.index(">", start) + 1]

    def test_anonymous_is_light(self):
        tag = self._html_tag(self.client.get(reverse("terms_of_service")))
        self.assertIn('data-bs-theme="light"', tag)
        self.assertNotIn("dark", tag)

    def _login(self, dark):
        user = User.objects.create_user("u%s" % dark, "u%s@example.com" % dark, "pw")
        profile, _ = UserProfile.objects.get_or_create(user=user)
        profile.dark_mode = dark
        profile.save(update_fields=["dark_mode"])
        self.client.force_login(user)

    def test_dark_user_gets_dark_theme_and_legacy_class(self):
        self._login(True)
        tag = self._html_tag(self.client.get(reverse("profile_management")))
        self.assertIn('data-bs-theme="dark"', tag)
        self.assertIn('class="dark"', tag)

    def test_light_user_gets_light_theme(self):
        self._login(False)
        tag = self._html_tag(self.client.get(reverse("profile_management")))
        self.assertIn('data-bs-theme="light"', tag)
        self.assertNotIn('class="dark"', tag)

    def test_toggle_script_sets_both(self):
        self._login(False)
        html = self.client.get(reverse("profile_management")).content.decode()
        self.assertIn("classList.add('dark')", html)
        self.assertIn("setAttribute('data-bs-theme'", html)
