"""Confirming an address by a code, typed in where one signed up. Invented accounts; mail and Strava faked."""

import json
import re
from datetime import timedelta
from unittest import mock

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import get_random_string

from activities import history_import
from activities.models import Activity
from activities.tasks import iter_strava_users, sync_strava_activity_task
from activities.tests.test_strava_link import ATHLETE, READ, FakedStrava
from activities.tests.test_strava_webhook import SUB_ID, TOKEN, URL, event
from core.models import UserProfile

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

    def restart(self, client=None):
        return (client or self.client).post(reverse(PAGE), {"action": "restart"})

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
        first = self.sign_up_with_strava(WRONG)
        old = self.code(WRONG)

        with mock.patch("core.views.clean_up_deleted_user.delay") as clean_up:
            response = self.restart()

        self.assertRedirects(response, reverse("account_signup"), fetch_redirect_response=False)
        self.assertFalse(User.objects.filter(pk=first.pk).exists())
        clean_up.assert_called_once_with(first.pk)
        user = self.sign_up_with_strava(FIRST)
        self.assertEqual(self.enter(old).status_code, 200)
        self.assertIsNone(self.signed_in())
        self.enter(self.code(FIRST))
        self.assertEqual(self.signed_in(), str(user.pk))
        self.delay.assert_called_once_with(user.pk, all=True, update=False)
        self.assertEqual(self.welcomes(), [[FIRST]])
        self.assertEqual(list(EmailAddress.objects.values_list("email", "verified", "primary")), [(FIRST, True, True)])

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


class AnotherAddressTests(SignUpCodeTestCase):
    """The way from the code back to signing up."""

    def test_an_account_that_has_been_used_stays(self):
        def day(user):
            start = timezone.now()
            Activity.objects.create(
                user=user,
                name="Invented",
                timestamp=start,
                start_time=start,
                start_position=Point(7.0, 46.0),
                total_elapsed_time=timedelta(hours=1),
                total_timer_time=timedelta(hours=1),
                total_distance=1000,
                sport_profile_name="AlpineSki",
            )

        for name, use in (
            ("signed_in", lambda user: User.objects.filter(pk=user.pk).update(last_login=timezone.now())),
            ("confirmed", lambda user: EmailAddress.objects.create(user=user, email=SECOND, verified=True)),
            ("days", day),
            ("staff", lambda user: User.objects.filter(pk=user.pk).update(is_staff=True)),
            ("superuser", lambda user: User.objects.filter(pk=user.pk).update(is_superuser=True)),
            ("premium", lambda user: UserProfile.objects.update_or_create(user=user, defaults={"is_premium": True})),
        ):
            with self.subTest(name):
                cache.clear()
                user = User.objects.create_user(name, f"{name}@example.test", self.password)
                EmailAddress.objects.create(user=user, email=user.email, primary=True)
                use(user)
                self.client.post(reverse("account_login"), {"login": user.email, "password": self.password})

                response = self.restart()

                self.assertRedirects(response, reverse("account_signup"), fetch_redirect_response=False)
                self.assertTrue(User.objects.filter(pk=user.pk).exists())
                self.assertEqual(self.client.get(reverse("account_signup")).status_code, 200)

    def test_the_form_after_strava_counts_as_a_sign_up(self):
        """Five an hour, together with the form for an email address. A mistyped address takes two of them."""

        def post(email):
            self.back(READ, process="login")
            return self.client.post(reverse("socialaccount_signup"), {"email": email})

        self.assertEqual(post("not-an-address").status_code, 200)
        self.assertEqual(post(WRONG).status_code, 302)
        self.restart()
        self.assertEqual(post(FIRST).status_code, 302)
        self.restart()
        form = {"email": SECOND, "password1": self.password, "password2": self.password}
        self.assertEqual(self.client.post(reverse("account_signup"), form).status_code, 302)
        self.restart()
        self.assertEqual(post("fifth@example.test").status_code, 302)
        self.restart()
        sent = self.mail.call_count

        response = post("sixth@example.test")

        self.assertContains(response, "Too many tries", status_code=429)
        self.assertEqual(self.mail.call_count, sent)

    def test_the_way_on_is_kept(self):
        form = {"email": FIRST, "password1": self.password, "password2": self.password, "next": "/app/import"}
        self.client.post(reverse("account_signup"), form)

        response = self.client.post(reverse(PAGE), {"action": "restart", "next": "/app/import"})

        self.assertEqual(response["Location"], reverse("account_signup") + "?next=%2Fapp%2Fimport")

    def test_only_by_a_post_with_its_token(self):
        self.client = self.client_class(enforce_csrf_checks=True)
        self.client.get(reverse("account_signup"))
        token = self.client.cookies["csrftoken"].value
        form = {"email": FIRST, "password1": self.password, "password2": self.password, "csrfmiddlewaretoken": token}
        self.client.post(reverse("account_signup"), form)

        self.client.get(reverse(PAGE), {"action": "restart"})
        self.assertEqual(self.restart().status_code, 403)

        self.assertTrue(User.objects.filter(email=FIRST).exists())

    def test_the_same_with_and_without_an_account(self):
        taken = User.objects.create_user("known", SECOND, last_login=timezone.now())
        EmailAddress.objects.create(user=taken, email=SECOND, verified=True, primary=True)

        def seen(response):
            body = re.sub(r'(csrfmiddlewaretoken" value=")[^"]*|[\w.]+@example\.test', "", response.content.decode())
            cookies = {name: (bool(c.value), c["max-age"], c["path"]) for name, c in response.cookies.items()}
            return response.status_code, response.get("Location"), sorted(response.headers), cookies, body

        answers = []
        for email in (FIRST, SECOND):
            cache.clear()
            self.client = self.client_class()
            form = {"email": email, "password1": self.password, "password2": self.password}
            answers.append(
                [
                    seen(self.client.post(reverse("account_signup"), form)),
                    seen(self.client.get(reverse(PAGE))),
                    seen(self.restart()),
                    seen(self.client.get(reverse(PAGE))),
                ]
            )

        self.assertEqual(*answers)
        self.assertTrue(User.objects.filter(pk=taken.pk).exists())
        self.assertFalse(User.objects.filter(email=FIRST).exists())


class LongTimeUserTests(SignUpCodeTestCase):
    def test_who_has_signed_in_before_keeps_syncing(self):
        user = User.objects.create_user("old", "old@example.test", last_login=timezone.now())
        self.link(user)

        self.back(READ, process="login")  # no address row: one is made, and a code is asked for

        self.assertFalse(EmailAddress.objects.get(user=user).verified)
        self.assertIn(user, iter_strava_users())
        self.assertIn(user.pk, history_import._linked())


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
            (("unconfirmed", [False]), ("confirmed", [False, True]), ("no_address", []), ("long_time", [False])),
            start=1,
        ):
            last_login = timezone.now() if name == "long_time" else None
            user = self.users[name] = User.objects.create_user(name, last_login=last_login)
            SocialAccount.objects.create(user=user, provider="strava", uid=str(number))
            for row, verified in enumerate(rows):
                EmailAddress.objects.create(user=user, email=f"{name}{row}@example.test", verified=verified)

    def expected(self):
        return {self.users[name].pk for name in ("confirmed", "no_address", "long_time")}

    def test_the_sweep(self):
        self.assertEqual({user.pk for user in iter_strava_users()}, self.expected())

    def test_the_history_import(self):
        self.assertEqual(set(history_import._linked()), self.expected())

    @override_settings(**WEBHOOK)
    def test_the_webhook(self):
        with mock.patch.object(sync_strava_activity_task, "apply_async") as queued:
            for owner in (1, 2, 3, 4):
                body = json.dumps(event(object_id=100 + owner, owner_id=owner))
                response = self.client.post(URL, body, content_type="application/json")
                self.assertEqual(response.status_code, 200)
        self.assertEqual({call.kwargs["args"][0] for call in queued.call_args_list}, self.expected())
