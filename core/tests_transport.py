"""HTTPS-only cookies and HSTS: the defaults by environment, what a browser gets, and the deployment checks."""

import json
import os
import subprocess
import sys

from allauth.account.models import EmailAddress
from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

NAMES = (
    "SESSION_COOKIE_SECURE",
    "CSRF_COOKIE_SECURE",
    "CSRF_COOKIE_HTTPONLY",
    "CSRF_COOKIE_NAME",
    "SECURE_HSTS_SECONDS",
    "SECURE_HSTS_INCLUDE_SUBDOMAINS",
    "SECURE_HSTS_PRELOAD",
    "SECURE_SSL_REDIRECT",
)
CLOUD = {"RAILWAY_PROJECT_ID": "invented"}


def _environment(extra):
    """An environment of its own: no .env file, nothing about the cloud and both switches empty unless given."""
    env = {key: value for key, value in os.environ.items() if key not in ("RAILWAY_PROJECT_ID", "RENDER")}
    env.update(
        PYTHON_DOTENV_DISABLED="1",
        DJANGO_SETTINGS_MODULE="core.settings",
        DJANGO_SECRET_KEY="invented-long-test-key-" + "abcdefghijklmnopqrstuvwxyz0123456789",
        DJANGO_DEBUG="False",
        DATABASE_URL="postgresql://u:p@db.invalid:5432/d",
        CELERY_BROKER_URL="redis://redis.invalid:6379/0",
        ALLOWED_HOSTS="app.invalid",
        SECURE_COOKIES="",
        SECURE_HSTS_SECONDS="",
    )
    env.update(extra)
    return env


def _run(command, extra):
    return subprocess.run(
        [sys.executable, *command],
        cwd=settings.BASE_DIR,
        env=_environment(extra),
        capture_output=True,
        text=True,
        timeout=120,
    )


def _load(extra):
    """The settings as a service with these variables reads them."""
    script = (
        "import json, django; django.setup(); from django.conf import settings; "
        f"print(json.dumps({{name: getattr(settings, name) for name in {NAMES!r}}}))"
    )
    result = _run(["-c", script], extra)
    if result.returncode:
        raise AssertionError(result.stderr[-3000:])
    return json.loads(result.stdout.splitlines()[-1])


class SettingsByEnvironmentTests(SimpleTestCase):
    def assert_transport(self, values, cookies, hsts):
        self.assertEqual(
            (values["SESSION_COOKIE_SECURE"], values["CSRF_COOKIE_SECURE"], values["SECURE_HSTS_SECONDS"]),
            (cookies, cookies, hsts),
        )

    def test_on_the_cloud(self):
        for case, env in {
            "Railway": CLOUD,
            "Render": {"RENDER": "true"},
            "with DEBUG": CLOUD | {"DJANGO_DEBUG": "True"},
        }.items():
            with self.subTest(case):
                self.assert_transport(_load(env), True, 3600)

    def test_not_on_the_cloud_with_debug_on_or_off(self):
        for debug in ("True", "False"):
            with self.subTest(debug=debug):
                self.assert_transport(_load({"DJANGO_DEBUG": debug}), False, 0)

    def test_nothing_else_changes(self):
        values = _load(CLOUD)
        self.assertEqual(values["CSRF_COOKIE_NAME"], "csrftoken")
        for name in (
            "CSRF_COOKIE_HTTPONLY",
            "SECURE_HSTS_INCLUDE_SUBDOMAINS",
            "SECURE_HSTS_PRELOAD",
            "SECURE_SSL_REDIRECT",
        ):
            self.assertIs(values[name], False, name)

    def test_variables_switch_each_off_or_on(self):
        self.assert_transport(_load(CLOUD | {"SECURE_COOKIES": "false"}), False, 3600)
        self.assert_transport(_load(CLOUD | {"SECURE_HSTS_SECONDS": "0"}), True, 0)
        self.assert_transport(_load(CLOUD | {"SECURE_COOKIES": " FALSE "}), False, 3600)
        self.assert_transport(_load({"SECURE_COOKIES": "True", "SECURE_HSTS_SECONDS": "60"}), True, 60)
        self.assert_transport(_load(CLOUD | {"SECURE_HSTS_SECONDS": "31536000"}), True, 31536000)

    def test_misspelt_or_out_of_range_values_give_the_default(self):
        for cookies, hsts in (("flase", "-1"), ("", ""), ("0", "31536001"), ("off", "1h")):
            with self.subTest(cookies=cookies, hsts=hsts):
                env = {"SECURE_COOKIES": cookies, "SECURE_HSTS_SECONDS": hsts}
                self.assert_transport(_load(CLOUD | env), True, 3600)
                self.assert_transport(_load(env), False, 0)


class DeploymentCheckTests(SimpleTestCase):
    """The CI step, with the same variables."""

    COMMAND = ["manage.py", "check", "--deploy", "--tag", "security", "--fail-level", "WARNING"]

    def test_passes_with_cloud_defaults(self):
        result = _run(self.COMMAND, CLOUD)
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])

    def test_fails_when_a_protection_is_off(self):
        for env, ids in (
            ({"SECURE_COOKIES": "false"}, ("security.W012", "security.W016")),
            ({"SECURE_HSTS_SECONDS": "0"}, ("security.W004",)),
        ):
            with self.subTest(env):
                result = _run(self.COMMAND, CLOUD | env)
                self.assertNotEqual(result.returncode, 0)
                for check_id in ids:
                    self.assertIn(check_id, result.stderr)


class AnswerTests(TestCase):
    """What a browser gets with the settings of the cloud, and with those of a local copy."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cloud = _load(CLOUD)
        cls.local = _load({})

    def sign_in(self, **headers):
        user = User.objects.create_superuser("invented", "invented@example.com", "invented-password-0123")
        EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
        client = Client(enforce_csrf_checks=True, headers=headers)
        page = client.get(reverse("account_login"))
        token = page.cookies["csrftoken"]
        answer = client.post(
            reverse("account_login"),
            {"login": "invented@example.com", "password": "invented-password-0123", "csrfmiddlewaretoken": token.value},
            headers={"origin": "https://testserver"} if headers else {},
        )
        return token, answer

    def test_cloud_cookies_and_hsts(self):
        with override_settings(**self.cloud):
            token, answer = self.sign_in(host="testserver", x_forwarded_proto="https")
        session = answer.cookies["sessionid"]
        self.assertTrue(token["secure"])
        self.assertFalse(token["httponly"])
        self.assertTrue(session["secure"])
        self.assertEqual(answer.headers["Strict-Transport-Security"], "max-age=3600")

    def test_cloud_plain_http_is_answered_without_redirect_or_hsts(self):
        with override_settings(**self.cloud):
            answer = self.client.get(reverse("account_login"))
        self.assertEqual(answer.status_code, 200)
        self.assertNotIn("Strict-Transport-Security", answer.headers)

    def test_local_cookies_are_plain_and_no_hsts(self):
        with override_settings(**self.local):
            token, answer = self.sign_in()
        self.assertFalse(token["secure"])
        self.assertFalse(answer.cookies["sessionid"]["secure"])
        self.assertNotIn("Strict-Transport-Security", answer.headers)
