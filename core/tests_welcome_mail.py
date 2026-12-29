"""The welcome mail: once per account, and never in the way of confirming an address."""

from unittest import mock

from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.models import EmailAddress
from django.contrib.auth.models import User
from django.core.cache import cache
from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.crypto import get_random_string

from core.account_adapter import AsyncEmailAccountAdapter
from core.tests_sign_up_code import PAGE, code_in

FIRST = "first@example.test"
SECOND = "second@example.test"


class WelcomeMailTests(TestCase):
    def setUp(self):
        cache.clear()  # allauth's rate limits
        patcher = mock.patch("core.tasks.send_email_async.delay")
        self.delay = patcher.start()
        self.addCleanup(patcher.stop)

    def welcome_recipients(self):
        subject = render_to_string("account/email/welcome_subject.txt").strip()
        return [c.kwargs["to_emails"] for c in self.delay.call_args_list if c.kwargs["subject"] == subject]

    def sign_up(self, email=FIRST):
        self.post_signup(email)
        return User.objects.get(email=email)

    def post_signup(self, email):
        value = self.password = get_random_string(20)
        self.client.post("/accounts/signup/", {"email": email, "password1": value, "password2": value})

    def add_address(self, user, email):
        self.client.force_login(user)
        self.client.post("/accounts/reauthenticate/", {"password": self.password})  # asked before an address changes
        self.client.post("/accounts/email/", {"action_add": "", "email": email})

    def enter(self, code):
        return self.client.post(reverse(PAGE), {"code": code})

    def confirm(self):
        response = self.enter(code_in(self.delay))
        self.assertEqual(response.status_code, 302)
        return response

    def enter_and_record(self, code):
        """Enter the code and return what the adapter's confirm_email returned."""
        results = []
        original = AsyncEmailAccountAdapter.confirm_email

        def spy(adapter, request, email_address):
            results.append(original(adapter, request, email_address))
            return results[-1]

        with mock.patch.object(AsyncEmailAccountAdapter, "confirm_email", spy):
            self.enter(code)
        return results

    def assertVerified(self, email, verified=True):
        self.assertEqual(EmailAddress.objects.get(email=email).verified, verified)

    def test_first_confirmation_sends_one_mail_and_a_second_address_none(self):
        user = self.sign_up()
        self.confirm()
        self.assertVerified(FIRST)
        self.assertEqual(self.welcome_recipients(), [[FIRST]])

        self.add_address(user, SECOND)
        self.confirm()
        self.assertVerified(SECOND)
        self.assertEqual(self.welcome_recipients(), [[FIRST]])

    def test_mail_goes_to_the_confirmed_address(self):
        user = self.sign_up()
        User.objects.filter(pk=user.pk).update(email=SECOND)
        self.confirm()
        self.assertEqual(self.welcome_recipients(), [[FIRST]])

    @override_settings(ACCOUNT_CHANGE_EMAIL=True)
    def test_changed_address_sends_none(self):
        user = self.sign_up()
        self.confirm()
        self.add_address(user, SECOND)
        self.confirm()
        self.assertEqual(list(EmailAddress.objects.filter(user=user).values_list("email", flat=True)), [SECOND])
        self.assertEqual(self.welcome_recipients(), [[FIRST]])

    def test_refused_confirmation_sends_none(self):
        self.sign_up()
        code = code_in(self.delay)
        # Another account has verified the same address in the meantime
        other = User.objects.create_user("other", email=FIRST)
        EmailAddress.objects.create(user=other, email=FIRST, verified=True)

        self.assertEqual(self.enter(code).status_code, 200)

        self.assertFalse(EmailAddress.objects.exclude(user=other).get(email=FIRST).verified)
        self.assertEqual(self.welcome_recipients(), [])

    def test_success_returns_true(self):
        self.sign_up()
        self.assertEqual(self.enter_and_record(code_in(self.delay)), [True])

    def test_queueing_failure_does_not_fail_the_page(self):
        self.sign_up()
        usual = self.confirm().url
        User.objects.all().delete()
        self.client.cookies.clear()
        cache.clear()

        self.sign_up()
        self.delay.side_effect = ConnectionError("broker down")
        with self.assertLogs("core", level="WARNING") as logs:
            response = self.confirm()

        self.assertEqual(response.url, usual)
        self.assertVerified(FIRST)
        self.assertEqual(sorted(r.levelname for r in logs.records), ["ERROR", "WARNING"])
        warning = next(r for r in logs.records if r.levelname == "WARNING")
        self.assertIn("ConnectionError", warning.getMessage())
        for line in logs.output:
            self.assertNotIn(FIRST, line)

    def test_failure_of_the_confirmation_itself_is_not_caught(self):
        self.sign_up()
        code = code_in(self.delay)
        with mock.patch.object(DefaultAccountAdapter, "confirm_email", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.enter(code)
        self.assertEqual(self.welcome_recipients(), [])

    def test_confirmation_mail_still_raises_if_it_cannot_be_queued(self):
        self.delay.side_effect = ConnectionError("broker down")
        with self.assertRaises(ConnectionError):
            self.post_signup(FIRST)
