from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse


class SignOutCancelLinkTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_user(username="signout", email="signout@example.com"))

    def assertCancelLeadsTo(self, target, response):
        self.assertContains(response, f'<a href="{target}" class="btn btn-link mt-2">Cancel</a>', count=1, html=True)

    def test_other_addresses_lead_to_the_start_page(self):
        addresses = [
            "javascript:alert(1)",
            "JavaScript:alert(1)",
            " javascript:alert(1)",
            "java\tscript:alert(1)",
            "\x00javascript:alert(1)",
            "data:text/html,hello",
            "DATA:text/html,hello",
            "//example.org",
            "///example.org",
            "/\t/example.org",
            "/\n/example.org",
            "\x01//example.org",
            "https://example.org/",
            "HTTPS://EXAMPLE.ORG/",
            "https:example.org",
            "https:///example.org",
            "\\\\example.org",
            "/\\example.org",
            "\\/example.org",
            "https://testserver\\@example.org",
            "http://[",
        ]
        for address in addresses:
            with self.subTest(address=address):
                self.assertCancelLeadsTo("/", self.client.get(reverse("account_logout"), {"next": address}))

    def test_encoded_addresses_lead_to_the_start_page(self):
        for query in ("%2F%2Fexample.org", "%6A%61vascript%3Aalert(1)", "%5C%5Cexample.org", "%09//example.org"):
            with self.subTest(query=query):
                self.assertCancelLeadsTo("/", self.client.get(f"{reverse('account_logout')}?next={query}"))

    def test_own_addresses_are_kept(self):
        for address in ("/activities/?season=2025&amp;page=2", "http://testserver/activities/"):
            with self.subTest(address=address):
                response = self.client.get(reverse("account_logout"), {"next": address.replace("&amp;", "&")})
                self.assertCancelLeadsTo(address, response)

    def test_without_an_address_it_leads_to_the_start_page(self):
        self.assertCancelLeadsTo("/", self.client.get(reverse("account_logout")))

    def test_signing_out_is_unchanged(self):
        response = self.client.post(reverse("account_logout"))
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)
