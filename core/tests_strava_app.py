"""The Strava app's settings come from the environment, the social application's row is the fallback."""

import copy
import logging
import re
from datetime import timedelta
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from allauth.account.models import EmailAddress
from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.conf import settings
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from activities import strava_link
from activities.strava_interface import get_access_token
from core import strava_app
from core.account_deletion import delete_account, disconnect_strava
from core.logging_filters import RedactSecretsFilter
from core.tests_strava_signin import _response
from core.tests_transport import _run

SETTING = "invented-from-the-environment"
ROW = "invented-from-the-row"


class StravaAppMixin:
    row = ROW

    def setUp(self):
        self.app = SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret=self.row)
        self.user = User.objects.create_user("invented", "invented@example.com", "x")
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True, primary=True)
        self.sent = []
        patcher = mock.patch("requests.Session.request", side_effect=self.strava)
        patcher.start()
        self.addCleanup(patcher.stop)

    def strava(self, method, url, **kwargs):
        """Strava's answers. ``sent`` collects the value of each call to the token endpoint."""
        if "/oauth/token" in url:
            self.sent.append((kwargs.get("data") or {}).get("client_secret"))
            tokens = {"access_token": "new-access", "refresh_token": "new-refresh"}
            return _response(200, {**tokens, "expires_in": 21600, "expires_at": 4102444800})
        if "/oauth/deauthorize" in url:
            return _response(200, {})
        return _response(200, {"id": 7, "firstname": "In", "lastname": "Vented"})

    def link(self):
        account = SocialAccount.objects.create(user=self.user, provider="strava", uid="7")
        return SocialToken.objects.create(
            app=self.app,
            account=account,
            token="old-access",
            token_secret="old-refresh",
            expires_at=timezone.now() - timedelta(hours=1),
        )

    def sign_in(self, process="login"):
        login = self.client.get(reverse("strava_login"), {"process": process})
        (state,) = parse_qs(urlsplit(login["Location"]).query)["state"]
        self.assertEqual(self.client.get(reverse("strava_callback"), {"code": "x", "state": state}).status_code, 302)

    def stored(self):
        return SocialApp.objects.values_list("secret", flat=True).get()

    def from_adapter(self):
        return get_adapter().get_app(None, "strava")


@override_settings(STRAVA_CLIENT_SECRET=SETTING)
class SettingTests(StravaAppMixin, TestCase):
    def tearDown(self):
        self.assertEqual(self.stored(), self.row)

    def test_sign_in_keeps_the_token_and_its_app(self):
        token = self.link()
        self.sign_in()
        self.assertEqual(self.sent, [SETTING])
        self.assertEqual(self.client.session["_auth_user_id"], str(self.user.pk))
        rows = SocialToken.objects.values_list("pk", "app", "token")
        self.assertEqual(list(rows), [(token.pk, self.app.pk, "new-access")])

    def test_connect(self):
        self.client.force_login(self.user)
        self.sign_in(process="connect")
        self.assertEqual(self.sent, [SETTING])
        self.assertEqual(SocialToken.objects.get(account__user=self.user).app, self.app)

    def test_refresh(self):
        self.link()
        self.assertEqual(get_access_token(self.user), "new-access")
        self.assertEqual(self.sent, [SETTING])

    def test_disconnect(self):
        self.link()
        self.assertTrue(strava_link.disconnect(self.user))
        self.assertEqual(self.sent, [SETTING])

    def test_account_deletion(self):
        self.link()
        self.assertTrue(disconnect_strava(self.user.pk, delete_account(self.user.pk), 1e12))
        self.assertEqual(self.sent, [SETTING])

    def test_saving_a_filled_app_keeps_the_row(self):
        for save in (
            lambda app: app.save(),
            lambda app: app.save(update_fields=["name", "secret"]),
            lambda app: copy.copy(app).save(),
            lambda app: (strava_app.fill_from_settings(app), app.save(), app.save()),
        ):
            app = self.from_adapter()
            self.assertEqual(app.secret, SETTING)
            app.name = "Renamed"
            save(app)
            self.assertEqual(self.stored(), self.row)
            self.assertEqual(SocialApp.objects.get().name, "Renamed")

    def test_a_new_value_can_be_saved(self):
        app = self.from_adapter()
        app.secret = "invented-new"
        app.save()
        self.assertEqual(self.stored(), "invented-new")
        SocialApp.objects.update(secret=self.row)

    def test_each_lookup_has_its_own_app(self):
        first, second = self.from_adapter(), self.from_adapter()
        self.assertIsNot(first, second)
        self.assertEqual(SocialApp.objects.get().secret, self.row)

    def test_other_providers_are_left_alone(self):
        other = SocialApp.objects.create(provider="google", name="Other", client_id="2", secret="invented-other")
        self.assertEqual(get_adapter().get_app(None, "google").secret, "invented-other")
        other.delete()

    def test_admin_shows_and_saves_the_row(self):
        self.client.force_login(User.objects.create_superuser("staff", "staff@example.com", "x"))
        self.from_adapter()
        url = reverse("admin:socialaccount_socialapp_change", args=[self.app.pk])
        page = self.client.get(url)
        self.assertNotContains(page, SETTING)
        form = page.context["adminform"].form
        data = {name: form.get_initial_for_field(field, name) for name, field in form.fields.items()}
        data = {name: value for name, value in data.items() if value is not None} | {
            "name": "Renamed",
            "settings": "{}",
        }
        self.assertRedirects(self.client.post(url, data), reverse("admin:socialaccount_socialapp_changelist"))
        self.assertEqual(SocialApp.objects.get().name, "Renamed")

    def test_the_log_filter_knows_it(self):
        record = logging.LogRecord("tests", logging.WARNING, "", 0, "sent %s", (SETTING,), None)
        RedactSecretsFilter().filter(record)
        self.assertEqual(record.getMessage(), "sent [redacted]")


class EmptyRowTests(SettingTests):
    row = ""


@override_settings(STRAVA_CLIENT_SECRET="")
class FallbackTests(StravaAppMixin, TestCase):
    def setUp(self):
        super().setUp()
        strava_app._warn_once.cache_clear()
        self.addCleanup(strava_app._warn_once.cache_clear)

    def use_all(self):
        self.link()
        self.sign_in()
        SocialToken.objects.update(expires_at=timezone.now() - timedelta(hours=1))
        get_access_token(self.user)
        SocialToken.objects.update(expires_at=timezone.now() - timedelta(hours=1))
        strava_link.disconnect(self.user)
        self.assertEqual(self.sent, [ROW] * 3)

    @override_settings(ON_CLOUD=True)
    def test_the_row_is_used_with_one_warning_on_the_cloud(self):
        with self.assertLogs("core.strava_app", "WARNING") as logs:
            self.use_all()
        (line,) = logs.output
        self.assertIn("STRAVA_CLIENT_SECRET is not set", line)
        self.assertNotIn(ROW, line)

    @override_settings(ON_CLOUD=False)
    def test_the_row_is_used_without_a_warning_elsewhere(self):
        with self.assertNoLogs("core.strava_app", "WARNING"):
            self.use_all()


class EnvironmentTests(SimpleTestCase):
    def test_the_worker_reads_the_variable(self):
        script = (
            "import activities.celery, django; django.setup(); from types import SimpleNamespace; "
            "from activities.strava_interface import client_secret; print(client_secret(SimpleNamespace(secret='')))"
        )
        result = _run(["-c", script], {"STRAVA_CLIENT_SECRET": f" {SETTING}\n"})
        self.assertEqual(result.stdout.splitlines()[-1:], [SETTING], result.stderr[-2000:])


class ReaderTests(SimpleTestCase):
    def test_only_the_helper_reads_the_row(self):
        readers = {
            path.relative_to(settings.BASE_DIR).as_posix()
            for package in ("activities", "api", "core", "cost", "osm")
            for path in (Path(settings.BASE_DIR) / package).rglob("*.py")
            if "test" not in path.as_posix().removeprefix(str(settings.BASE_DIR)) and "migrations" not in path.parts
            if re.search(r"\.secret\b", path.read_text())
        }
        self.assertEqual(readers, {"core/strava_app.py"})
