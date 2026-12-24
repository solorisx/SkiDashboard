"""Where the mail to reset a password goes: an account with a confirmed address gets a link only to a confirmed one."""

from unittest import mock

from allauth.account.models import EmailAddress
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import resolve, reverse
from django.utils.crypto import get_random_string

from core.password_reset import ConfirmedFirstResetPasswordForm

PASSWORD = get_random_string(20)  # made up for each run
LINK = "/password/reset/key/"
CONTACT = "Neither works? Write to contact@slopelog.com."
OWN = "own@example.com"
OTHER = "other@example.com"


@mock.patch("core.tasks.send_email_async.delay")
class PasswordResetTests(TestCase):
    def setUp(self):
        cache.clear()

    def account(self, name="skier", email=OWN, confirmed=(), unconfirmed=()):
        """A user whose ``User.email`` is ``email``, with the given address rows."""
        user = User.objects.create_user(username=name, email=email, password=PASSWORD)
        for addresses, verified in ((confirmed, True), (unconfirmed, False)):
            for address in addresses:
                EmailAddress.objects.create(user=user, email=address, verified=verified)
        return user

    def reset(self, sent, email, **data):
        """Ask for a link and return the one mail that goes out."""
        sent.reset_mock()
        response = self.client.post(reverse("account_reset_password"), {"email": email, **data})
        target = data.get("next") or reverse("account_reset_password_done")
        self.assertRedirects(response, target, fetch_redirect_response=False)
        sent.assert_called_once()
        return sent.call_args.kwargs

    def assert_link(self, mail, to):
        self.assertIn(LINK, mail["body"])
        self.assertEqual(list(mail["to_emails"]), [to])

    def assert_as_unknown(self, sent, email):
        mail = self.reset(sent, email)
        self.assertNotIn(LINK, mail["body"])
        unknown = self.reset(sent, "nobody@example.com")
        for part in ("subject", "body"):
            self.assertEqual(mail[part].replace(email, "?"), unknown[part].replace("nobody@example.com", "?"))
        self.assertIn(CONTACT, mail["body"])

    def test_no_link_to_an_unconfirmed_address_next_to_a_confirmed_one(self, sent):
        self.account(confirmed=[OWN], unconfirmed=[OTHER])
        self.assert_as_unknown(sent, OTHER)

    def test_link_to_the_confirmed_address_also_in_capitals(self, sent):
        self.account(confirmed=[OWN], unconfirmed=[OTHER])
        self.assert_link(self.reset(sent, OWN), OWN)
        self.assert_link(self.reset(sent, OWN.upper()), OWN)

    def test_a_confirmed_row_stored_with_capitals_counts(self, sent):
        self.account(confirmed=[OWN])
        EmailAddress.objects.update(email=OWN.title())  # past the model, which lower-cases
        self.assert_link(self.reset(sent, OWN), OWN)

    def test_link_to_each_of_two_confirmed_addresses(self, sent):
        self.account(confirmed=[OWN, OTHER])
        for email in (OWN, OTHER):
            self.assert_link(self.reset(sent, email), email)

    def test_link_without_any_confirmed_address(self, sent):
        self.account(unconfirmed=[OWN, OTHER])
        for email in (OWN, OTHER):
            self.assert_link(self.reset(sent, email), email)

    def test_user_email_without_a_row(self, sent):
        self.account(email=OWN)
        self.assert_link(self.reset(sent, OWN), OWN)
        User.objects.all().delete()
        self.account(email=OWN, confirmed=[OTHER])
        self.assert_as_unknown(sent, OWN)

    def test_only_the_account_that_confirmed_it(self, sent):
        self.account("a", email="a@example.com", unconfirmed=[OWN])
        confirmed = self.account("b", email=OWN, confirmed=[OWN])
        mail = self.reset(sent, OWN)
        self.assert_link(mail, OWN)
        uid = mail["body"].split(LINK)[1].split("-")[0]
        self.assertEqual(int(uid, 36), confirmed.pk)

    def test_next_as_before(self, sent):
        self.account(confirmed=[OWN])
        self.assert_link(self.reset(sent, OWN, next="/app/areas"), OWN)

    def test_rate_limit_as_before(self, sent):
        self.account(confirmed=[OWN], unconfirmed=[OTHER])
        for email in (OWN, OTHER):
            with self.subTest(email=email):
                statuses = [
                    self.client.post(reverse("account_reset_password"), {"email": email}).status_code for _ in range(6)
                ]
                self.assertEqual(statuses, [302] * 5 + [429])

    def test_the_sign_up_mail_has_the_contact_line(self, sent):
        self.account(confirmed=[OWN])
        data = {"email": OWN, "password1": PASSWORD, "password2": PASSWORD}
        self.client.post(reverse("account_signup"), data)
        body = sent.call_args.kwargs["body"]
        self.assertIn("an account using that email address already exists", body)
        self.assertIn(CONTACT, body)

    def test_the_form_in_use(self, _sent):
        match = resolve(reverse("account_reset_password"))
        view = match.func.view_class(**match.func.view_initkwargs)
        self.assertIs(view.get_form_class(), ConfirmedFirstResetPasswordForm)
