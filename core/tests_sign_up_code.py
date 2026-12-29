"""Confirming an address by a code, typed in where one signed up. Invented accounts; mail and Strava faked."""

import json
import re
from unittest import mock

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth.models import User
from django.core.cache import cache
from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.crypto import get_random_string

from activities import history_import
from activities.tasks import iter_strava_users, sync_strava_activity_task
from activities.tests.test_strava_link import ATHLETE, READ, FakedStrava
from activities.tests.test_strava_webhook import SUB_ID, TOKEN, URL, event

# allauth's code, as it stands on a line of the mail
CODE = re.compile(r"^[BCDFGHJKLMNPQRSTVWXZ]{4}-[BCDFGHJKLMNPQRSTVWXZ]{4}$", re.M)
FIRST = "first@example.test"
WRONG = "wrong@example.test"
SECOND = "second@example.test"
PAGE = "account_email_verification_sent"


def code_in(sent, to=None):
    """The code of the last mail that has one, to ``to`` if given."""
    for call in reversed(sent.call_args_list):
        found = CODE.search(call.kwargs["body"])
        if found and to in (None, *call.kwargs["to_emails"]):
            return found.group()
    raise AssertionError("No code was mailed")


DELAY = "activities.first_import.sync_user_activities_task.delay"
WEBHOOK = {
    "STRAVA_WEBHOOK_PATH_TOKEN": TOKEN,
    "STRAVA_WEBHOOK_SUBSCRIPTION_ID": SUB_ID,
    "STRAVA_WEBHOOK_SIGNING_SECRET": "",
    "STRAVA_WEBHOOK_REQUIRE_SIGNATURE": False,
}


@override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=None)
class SignUpCodeTestCase(FakedStrava, TestCase):
    """The real signup, code and Strava views."""

    def setUp(self):
        super().setUp()  # also clears the cache, and with it allauth's rate limits
        self.mail = self.patch("core.tasks.send_email_async.delay")
        self.delay = self.patch(DELAY)
        self.password = get_random_string(20)

    def code(self, to=FIRST):
        return code_in(self.mail, to)

    def welcomes(self):
        subject = render_to_string("account/email/welcome_subject.txt").strip()
        return [call.kwargs["to_emails"] for call in self.mail.call_args_list if call.kwargs["subject"] == subject]

    def enter(self, code, client=None):
        with self.captureOnCommitCallbacks(execute=True):
            return (client or self.client).post(reverse(PAGE), {"code": code})

    def sign_up_with_strava(self, email=FIRST):
        with self.captureOnCommitCallbacks(execute=True):
            self.back(READ, process="login")
            response = self.client.post(reverse("socialaccount_signup"), {"email": email})
        self.assertRedirects(response, reverse(PAGE), fetch_redirect_response=False)
        return User.objects.get(socialaccount__uid=str(ATHLETE))

    def sign_up_with_email(self, email=FIRST):
        form = {"email": email, "password1": self.password, "password2": self.password}
        response = self.client.post(reverse("account_signup"), form)
        self.assertRedirects(response, reverse(PAGE), fetch_redirect_response=False)
        return User.objects.get(email=email)

    def signed_in(self):
        return self.client.session.get("_auth_user_id")

    def change_address(self, email):
        cache.clear()
        response = self.client.post(reverse(PAGE), {"action": "change", "email": email})
        self.assertRedirects(response, reverse(PAGE), fetch_redirect_response=False)

    def reset_password(self, email):
        """By the owner of the mailbox, in a browser of their own."""
        browser = self.client_class()
        cache.clear()
        browser.post(reverse("account_reset_password"), {"email": email})
        link = re.search(r"/accounts/password/reset/key/[^\s]+/", self.mail.call_args.kwargs["body"]).group()
        page = browser.get(link)["Location"]
        value = get_random_string(20)
        response = browser.post(page, {"password1": value, "password2": value})
        self.assertEqual(response.status_code, 302)
        return browser, value


class StravaSignUpTests(SignUpCodeTestCase):
    def test_nothing_is_queued_before_the_code_and_one_full_import_after_it(self):
        user = self.sign_up_with_strava()
        self.delay.assert_not_called()
        self.assertIsNone(self.signed_in())

        response = self.enter(self.code())

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.signed_in(), str(user.pk))
        self.delay.assert_called_once_with(user.pk, all=True, update=False)
        self.assertEqual(self.welcomes(), [[FIRST]])

    def test_the_browser_was_lost(self):
        user = self.sign_up_with_strava()
        self.client.cookies.clear()
        cache.clear()

        with self.captureOnCommitCallbacks(execute=True):
            self.back(READ, process="login")
        self.enter(self.code())

        self.assertEqual(self.signed_in(), str(user.pk))
        self.delay.assert_called_once_with(user.pk, all=True, update=False)

    def test_the_code_from_another_browser_is_refused(self):
        self.sign_up_with_strava()
        other = self.client_class()

        response = self.enter(self.code(), other)

        self.assertRedirects(response, reverse("account_login"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", other.session)
        self.assertFalse(EmailAddress.objects.get().verified)
        self.delay.assert_not_called()

    def test_after_a_password_reset_by_the_mailbox_owner_there_is_no_link_and_no_day(self):
        user = self.sign_up_with_strava()

        owner, value = self.reset_password(FIRST)

        self.assertFalse(SocialAccount.objects.filter(user=user).exists())
        cache.clear()
        with self.captureOnCommitCallbacks(execute=True):
            owner.post(reverse("account_login"), {"login": FIRST, "password": value})
        self.enter(self.code(), owner)
        self.assertEqual(owner.session["_auth_user_id"], str(user.pk))
        self.delay.assert_not_called()
        self.assertFalse(user.activity_set.exists())

    def test_a_corrected_address(self):
        user = self.sign_up_with_strava(WRONG)
        old = self.code(WRONG)
        self.change_address(FIRST)

        self.assertEqual(self.enter(old).status_code, 200)
        self.assertIsNone(self.signed_in())
        self.enter(self.code(FIRST))

        self.assertEqual(self.signed_in(), str(user.pk))
        self.delay.assert_called_once_with(user.pk, all=True, update=False)
        self.assertEqual(self.welcomes(), [[FIRST]])
        # The mistyped address is no longer the account's: whoever has that mailbox gets no way in
        self.assertEqual(list(EmailAddress.objects.values_list("email", "verified", "primary")), [(FIRST, True, True)])
        self.assertEqual(User.objects.get(pk=user.pk).email, FIRST)

    def test_a_refused_new_address_is_said(self):
        self.sign_up_with_strava()

        for email in (FIRST, "not-an-address"):
            with self.subTest(email):
                response = self.client.post(reverse(PAGE), {"action": "change", "email": email})
                self.assertContains(response, "<details open>")
        self.enter(self.code())
        self.assertIsNotNone(self.signed_in())

    def test_two_sign_ins_within_ten_seconds(self):
        self.sign_up_with_strava()
        self.client.cookies.clear()

        state = self.start("login")[1]
        replies = [
            self.reply({"access_token": "a", "refresh_token": "r", "expires_in": 3600}),
            self.reply({"id": ATHLETE}),
        ]
        with mock.patch("requests.Session.request", side_effect=replies):
            response = self.client.get(reverse("strava_callback"), {"code": "x", "state": state, "scope": READ})

        self.assertContains(response, "Too many tries", status_code=429)


class EmailSignUpTests(SignUpCodeTestCase):
    def test_sign_up_by_email(self):
        user = self.sign_up_with_email()

        self.enter(self.code())

        self.assertEqual(self.signed_in(), str(user.pk))
        self.assertEqual(self.welcomes(), [[FIRST]])
        self.delay.assert_not_called()

    def test_an_address_added_in_the_settings_after_the_question(self):
        user = self.sign_up_with_email()
        self.enter(self.code())
        SocialAccount.objects.create(user=user, provider="strava", uid=str(ATHLETE))

        add = {"action_add": "", "email": SECOND}
        asked = self.client.post(reverse("account_email"), add)
        self.assertIn("/accounts/reauthenticate/", asked["Location"])
        self.client.post(reverse("account_reauthenticate"), {"password": self.password})
        response = self.client.post(reverse("account_email"), add)
        self.assertRedirects(response, reverse(PAGE), fetch_redirect_response=False)
        page = self.client.get(reverse(PAGE))
        self.assertContains(page, SECOND)
        self.assertContains(page, f'href="{reverse("account_email")}"')

        self.enter(self.code(SECOND))

        self.assertTrue(EmailAddress.objects.get(email=SECOND).verified)
        self.assertTrue(EmailAddress.objects.get(email=FIRST).verified)
        self.assertEqual(self.welcomes(), [[FIRST]])
        self.delay.assert_not_called()


class UnconfirmedImportTests(TestCase):
    """The sweep, the history import and the webhook. Someone without an address row counts as before."""

    def setUp(self):
        cache.clear()
        self.users = {}
        for number, (name, rows) in enumerate(
            (("unconfirmed", [False]), ("confirmed", [False, True]), ("no_address", [])), start=1
        ):
            user = self.users[name] = User.objects.create_user(name)
            SocialAccount.objects.create(user=user, provider="strava", uid=str(number))
            for row, verified in enumerate(rows):
                EmailAddress.objects.create(user=user, email=f"{name}{row}@example.test", verified=verified)

    def expected(self):
        return {self.users["confirmed"].pk, self.users["no_address"].pk}

    def test_the_sweep(self):
        self.assertEqual({user.pk for user in iter_strava_users()}, self.expected())

    def test_the_history_import(self):
        self.assertEqual(set(history_import._linked()), self.expected())

    @override_settings(**WEBHOOK)
    def test_the_webhook(self):
        with mock.patch.object(sync_strava_activity_task, "apply_async") as queued:
            for owner in (1, 2, 3):
                body = json.dumps(event(object_id=100 + owner, owner_id=owner))
                response = self.client.post(URL, body, content_type="application/json")
                self.assertEqual(response.status_code, 200)
        self.assertEqual({call.kwargs["args"][0] for call in queued.call_args_list}, self.expected())
