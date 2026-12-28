from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

STAFF_PAGES = ["sync_strava_admin", "sync_osm", "activity_profiling_dashboard", "membership_admin", "usage_admin"]


class AdminStartPageTest(TestCase):
    def test_links_the_other_staff_pages_and_keeps_django_s_list(self):
        self.client.force_login(User.objects.create_superuser("staff", "staff@example.com", "x"))
        response = self.client.get(reverse("admin:index"))
        for name in STAFF_PAGES:
            self.assertContains(response, f'href="{reverse(name)}"')
        # Django's own list
        self.assertContains(response, f'href="{reverse("admin:auth_user_changelist")}"')

    def test_the_page_of_a_single_app_has_no_staff_pages(self):
        self.client.force_login(User.objects.create_superuser("staff", "staff@example.com", "x"))
        response = self.client.get(reverse("admin:app_list", args=["auth"]))
        self.assertContains(response, f'href="{reverse("admin:auth_user_changelist")}"')
        self.assertNotContains(response, "staff-pages")
