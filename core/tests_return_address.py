"""The ``next`` address of the account pages."""

from urllib.parse import parse_qs, urlencode, urlsplit

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialApp
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase

UNREADABLE = ("http://[", "//[", "http://\u2100.example")
FOREIGN = ("https://other.example", "//other.example", "javascript:alert(1)")
LOGIN = "/accounts/login/"
PASSWORD = "x" * 16  # Only for the user these tests make
# page, methods it takes
PAGES = (
    (LOGIN, ("get", "post")),
    ("/accounts/signup/", ("get", "post")),
    ("/accounts/logout/", ("get", "post")),
    ("/accounts/password/reset/", ("get", "post")),
    ("/accounts/confirm-email/", ("get",)),
)


class ReturnAddressTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("skier", "skier@example.com", PASSWORD)
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True, primary=True)
        SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")

    def answer(self, method, path, address=None, field=False, data=None):
        """Status and target of one request by a visitor who starts without cookies or rate limits."""
        cache.clear()
        self.client.cookies.clear()
        data = dict(data or {})
        if address is not None:
            if field:
                data["next"] = address
            else:
                path = f"{path}?{urlencode({'next': address})}"
        with self.assertNoLogs("django.request", "ERROR"):
            response = getattr(self.client, method)(path, data)
        return response.status_code, response.headers.get("Location")

    def test_account_pages_answer_as_without_it(self):
        for path, methods in PAGES:
            for method in methods:
                normal = self.answer(method, path)
                for address in UNREADABLE:
                    for field in (False, True) if method == "post" else (False,):
                        with self.subTest(path=path, method=method, address=address, field=field):
                            self.assertEqual(self.answer(method, path, address, field), normal)

    def test_sign_in_ends_at_the_usual_page(self):
        credentials = {"login": self.user.email, "password": PASSWORD}
        normal = self.answer("post", LOGIN, data=credentials)
        self.assertEqual(normal, (302, "/"))
        for address in UNREADABLE + FOREIGN:
            for field in (False, True):
                with self.subTest(address=address, field=field):
                    self.assertEqual(self.answer("post", LOGIN, address, field, credentials), normal)

    def test_own_address_is_followed(self):
        credentials = {"login": self.user.email, "password": PASSWORD}
        for field in (False, True):
            self.assertEqual(self.answer("post", LOGIN, "/app/areas", field, credentials), (302, "/app/areas"))

    def test_strava_sign_in_starts_as_without_it(self):
        def start(address=None):
            with self.assertNoLogs("django.request", "ERROR"):
                response = self.client.get("/accounts/strava/login/", {} if address is None else {"next": address})
            self.assertEqual(response.status_code, 302)
            target = urlsplit(response["Location"])
            query = parse_qs(target.query)
            query.pop("state")  # New each time
            return target.netloc, target.path, query

        for signed_in in (False, True):
            if signed_in:
                self.client.force_login(self.user)
            normal = start()
            self.assertEqual(normal[0], "www.strava.com")
            for address in UNREADABLE:
                with self.subTest(signed_in=signed_in, address=address):
                    self.assertEqual(start(address), normal)
