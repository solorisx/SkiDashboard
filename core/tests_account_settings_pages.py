"""Email, password, download and deletion: the pages the client's settings lead to, and the question before deleting."""

import logging
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from allauth.account.models import EmailAddress
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.crypto import get_random_string

from activities.tests.test_account_deletion_speed import seed
from core.models import UserProfile
from core.tests_account_deletion import confirmed

PASSWORD = get_random_string(20)  # made up for each run
BACKEND = "allauth.account.auth_backends.AuthenticationBackend"
FOREIGN = "https://example.org/x"
PAGES = ("account_email", "account_change_password", "data_export", "account_delete")
HEADER = "Clear-Site-Data"


@mock.patch("core.tasks.send_email_async.delay")
class AccountSettingsPageTests(TestCase):
    def setUp(self):
        cache.clear()
        clean_up = mock.patch("core.views.clean_up_deleted_user.delay")
        clean_up.start()
        self.addCleanup(clean_up.stop)

    def sign_in(self, name="skier", days=2, password=True, address=True):
        user = seed(name, days, 1)
        if password:
            user.set_password(PASSWORD)
        else:
            user.set_unusable_password()
        user.save()
        if address:
            EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
        UserProfile.objects.update_or_create(user=user, defaults={"profile_confirmed": True})
        self.client.force_login(user, backend=BACKEND)
        return user

    def delete(self):
        return self.client.post(reverse("account_delete"), {"confirm": "DELETE"})

    def assert_asked(self, response, view="account_reauthenticate"):
        self.assertEqual(response.status_code, 302)
        target = urlsplit(response["Location"])
        self.assertEqual((target.path, parse_qs(target.query)), (reverse(view), {"next": [reverse("account_delete")]}))
        self.assertNotIn(HEADER, response)

    def answer(self):
        data = {"password": PASSWORD, "next": reverse("account_delete")}
        response = self.client.post(reverse("account_reauthenticate"), data)
        self.assertEqual(response["Location"], reverse("account_delete"))

    def exists(self, user):
        return User.objects.filter(pk=user.pk).exists()

    # ── The question before deleting ──

    def test_asked_on_get_and_post_and_nothing_is_kept(self, _mail):
        user = self.sign_in()
        self.assert_asked(self.client.get(reverse("account_delete")))
        self.assert_asked(self.delete())
        self.answer()
        self.assertTrue(self.exists(user))
        self.assertContains(self.client.get(reverse("account_delete")), "This deletes 2 ski days")
        self.assertTrue(self.exists(user))
        response = self.delete()
        self.assertFalse(self.exists(user))
        self.assertEqual(response[HEADER], '"storage"')

    def test_sent_after_the_five_minutes_and_answered_days_later(self, _mail):
        user = self.sign_in()
        confirmed(self.client, ago=301)
        self.assert_asked(self.delete())
        # The question is left; later the page is opened again and only then answered
        self.assert_asked(self.client.get(reverse("account_delete")))
        self.answer()
        self.assertEqual(self.client.get(reverse("account_delete")).status_code, 200)
        self.assertTrue(self.exists(user))

    def test_without_a_password_a_code_is_asked_for(self, _mail):
        user = self.sign_in(password=False)
        self.assert_asked(self.delete(), "account_request_reauthentication_code")
        self.assertTrue(self.exists(user))

    def test_with_nothing_to_ask_for_no_question(self, _mail):
        user = self.sign_in(password=False, address=False)
        self.assertContains(self.client.get(reverse("account_delete")), "This deletes 2 ski days")
        self.delete()
        self.assertFalse(self.exists(user))

    def test_own_days_and_own_account_only(self, _mail):
        other = seed("other", 5, 1)
        user = self.sign_in(days=1)
        confirmed(self.client)
        self.assertContains(self.client.get(reverse("account_delete")), "This deletes 1 ski day,")
        self.delete()
        self.assertEqual((self.exists(user), self.exists(other), other.activity_set.count()), (False, True, 5))

    def test_without_days_no_number(self, _mail):
        self.sign_in(days=0)
        confirmed(self.client)
        self.assertContains(self.client.get(reverse("account_delete")), "This deletes your account")

    def test_signed_out_or_without_a_token_nothing_is_deleted(self, _mail):
        user = self.sign_in()
        confirmed(self.client)
        strict = self.client_class(enforce_csrf_checks=True)
        strict.cookies = self.client.cookies
        self.assertEqual(strict.post(reverse("account_delete"), {"confirm": "DELETE"}).status_code, 403)
        self.client.logout()
        response = self.delete()
        self.assertEqual(urlsplit(response["Location"]).path, reverse("account_login"))
        self.assertTrue(self.exists(user))

    def test_no_password_or_address_in_a_log(self, _mail):
        user = self.sign_in()
        records = []
        handler = logging.Handler(logging.DEBUG)
        handler.emit = lambda record: records.append(record.getMessage())
        loggers = [logging.getLogger(name) for name in ("", "activities", "core", "allauth", "django")]
        levels = [logger.level for logger in loggers]
        for logger in loggers:
            logger.addHandler(handler)
            logger.setLevel(logging.INFO)
        try:
            self.delete()
            self.answer()
            self.delete()
        finally:
            for logger, level in zip(loggers, levels):
                logger.removeHandler(handler)
                logger.setLevel(level)
        self.assertFalse(self.exists(user))
        for secret in (PASSWORD, user.email):
            self.assertNotIn(secret, "\n".join(records))

    # ── The look and the way back ──

    def assert_back(self, response, target):
        self.assertTemplateUsed(response, "base/account.html")
        self.assertTemplateNotUsed(response, "base/base.html")
        self.assertContains(response, f'<a class="more" href="{target}">Back to settings</a>', html=True)
        self.assertNotContains(response, f'href="{FOREIGN}"')

    def test_back_to_the_client_or_the_old_page(self, _mail):
        user = self.sign_in()
        confirmed(self.client)
        for listed, target in ((True, "/app/settings"), (False, reverse("profile_management"))):
            with override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS={user.pk} if listed else set()):
                for page in PAGES:
                    with self.subTest(page=page, listed=listed):
                        self.assert_back(self.client.get(reverse(page), {"next": FOREIGN}), target)

    def test_cancel_on_the_question_leads_back(self, _mail):
        user = self.sign_in()
        profile, connection = reverse("profile_management"), reverse("strava-connection")
        asking = ("account_reauthenticate", "account_request_reauthentication_code")
        for listed in (True, False):
            home = "/app/settings" if listed else profile
            cases = [
                (reverse("account_delete"), home),
                (reverse("account_email"), home),
                ("/app/import", "/app/import" if listed else home),
                ("/app/settings/strava", "/app/settings/strava" if listed else home),
                (connection, connection),
                (FOREIGN, home),
                ("//example.org/app/import", home),
                ("", home),
            ]
            with override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS={user.pk} if listed else set()):
                for view in asking:
                    for came_from, target in cases:
                        with self.subTest(view=view, listed=listed, came_from=came_from):
                            response = self.client.get(reverse(view), {"next": came_from})
                            self.assertContains(response, f'<a class="more" href="{target}">Cancel</a>', html=True)

    def test_the_refusal_leads_back_to_the_settings(self, _mail):
        user = self.sign_in(password=False, address=False)
        with override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS={user.pk}):
            response = self.client.get(reverse("account_set_password"))
        link = '<a class="more" href="/app/settings">Back to Slopelog</a>'
        self.assertContains(response, link, status_code=403, html=True)

    def test_a_first_password(self, _mail):
        self.sign_in(password=False)
        confirmed(self.client)
        response = self.client.get(reverse("account_set_password"))
        self.assert_back(response, reverse("profile_management"))
        self.assertContains(response, 'name="password1"')

    def test_email_page_lists_and_adds(self, _mail):
        user = self.sign_in()
        confirmed(self.client)
        response = self.client.get(reverse("account_email"))
        for text in (user.email, "Confirmed, main address", 'name="action_remove"', 'name="action_add"'):
            self.assertContains(response, text)
        response = self.client.post(reverse("account_email"), {"action_add": "", "email": "not-an-address"})
        self.assertContains(response, 'role="alert"')
