from django.test import TestCase
from django.urls import reverse

from core.models import UserProfile
from core.tests_pwa import make_user

CARD_HEADING = "Finish setting up"
OPT_INS = [
    f.name
    for f in UserProfile._meta.get_fields()
    if f.get_internal_type() == "BooleanField" and f.name != "profile_confirmed"
]


class OnboardingCardTests(TestCase):
    def setUp(self):
        self.user = make_user("new@example.test", confirmed=False)
        self.client.force_login(self.user)

    def profile(self):
        return UserProfile.objects.get(user=self.user)

    def get_dashboard(self):
        response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        return response

    def test_unconfirmed_user_sees_dashboard_with_card(self):
        response = self.get_dashboard()
        self.assertContains(response, f">{CARD_HEADING}</h2>")
        self.assertContains(response, f'href="{reverse("profile_management")}" class="btn btn-primary')

    def test_confirmed_user_sees_no_card(self):
        UserProfile.objects.filter(user=self.user).update(profile_confirmed=True)
        self.assertNotContains(self.get_dashboard(), CARD_HEADING)

    def test_saving_settings_confirms_profile_and_removes_card(self):
        url = reverse("profile_management")
        form = self.client.get(url).context["form"]
        data = {name: form[name].value() for name in form.fields}
        data = {name: value for name, value in data.items() if value not in (None, False)}
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.profile().profile_confirmed)
        self.assertNotContains(self.get_dashboard(), CARD_HEADING)

    def test_visiting_pages_changes_no_opt_in(self):
        before = {name: getattr(self.profile(), name) for name in OPT_INS}
        self.get_dashboard()
        self.client.get(reverse("profile_management"))
        self.assertEqual({name: getattr(self.profile(), name) for name in OPT_INS}, before)
        self.assertFalse(self.profile().profile_confirmed)

    def test_profile_page_banner_invites(self):
        response = self.client.get(reverse("profile_management"))
        self.assertNotContains(response, "Please review and confirm")
        self.assertContains(response, "Take a moment to set things up")
