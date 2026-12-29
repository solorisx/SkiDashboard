"""Sessions: their lifetime, the daily clean-up and signing everybody out (docs/dev-guide.md)."""

from datetime import timedelta

from django.conf import global_settings, settings
from django.contrib.auth.models import User
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from activities.celery import app
from core.tasks import clear_expired_sessions_and_admin_log


class LifetimeTests(TestCase):
    def test_sessions_are_in_the_database_for_14_days(self):
        self.assertEqual(settings.SESSION_ENGINE, "django.contrib.sessions.backends.db")
        self.assertEqual(settings.SESSION_COOKIE_AGE, 14 * 24 * 60 * 60)
        self.assertEqual(settings.SESSION_COOKIE_AGE, global_settings.SESSION_COOKIE_AGE)

    def test_a_new_session_expires_after_14_days(self):
        store = SessionStore()
        store.create()
        left = Session.objects.get(pk=store.session_key).expire_date - timezone.now()
        self.assertAlmostEqual(left.total_seconds(), timedelta(days=14).total_seconds(), delta=60)


class CleanUpExpiredTests(TestCase):
    def session(self, expires_in):
        store = SessionStore()
        store.create()
        Session.objects.filter(pk=store.session_key).update(expire_date=timezone.now() + expires_in)
        return store.session_key

    def test_deletes_expired_sessions_only(self):
        expired = [self.session(timedelta(seconds=-1)), self.session(timedelta(days=-30))]
        valid = [self.session(timedelta(minutes=1)), self.session(timedelta(days=14))]

        clear_expired_sessions_and_admin_log()

        left = set(Session.objects.values_list("pk", flat=True))
        self.assertEqual(left, set(valid))
        self.assertFalse(left & set(expired))

    def test_runs_daily(self):
        entry = settings.CELERY_BEAT_SCHEDULE["sessions-and-admin-log-clean-up"]
        self.assertEqual(entry["task"], clear_expired_sessions_and_admin_log.name)
        self.assertIn(entry["task"], app.tasks)
        self.assertEqual((len(entry["schedule"].hour), len(entry["schedule"].minute)), (1, 1))
        self.assertEqual(len(entry["schedule"].day_of_week), 7)


class SignEverybodyOutTests(TestCase):
    def setUp(self):
        users = [
            User.objects.create_user("skier", "skier@example.com", "pw"),
            User.objects.create_superuser("staff", "staff@example.com", "pw"),
        ]
        self.clients = []
        for user in users:
            client = self.client_class()
            client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
            self.clients.append(client)

    def signed_in(self):
        return [client.get(reverse("account_email")).wsgi_request.user.is_authenticated for client in self.clients]

    def test_deleting_the_sessions(self):
        self.assertEqual(self.signed_in(), [True, True])
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM django_session;")
        self.assertEqual(self.signed_in(), [False, False])

    def test_a_new_secret_key(self):
        self.assertEqual(self.signed_in(), [True, True])
        with override_settings(SECRET_KEY="another-key-for-tests", SECRET_KEY_FALLBACKS=[]):
            self.assertEqual(self.signed_in(), [False, False])
