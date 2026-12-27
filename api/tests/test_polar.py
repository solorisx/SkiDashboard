"""``/polar``: connected or not, connect and disconnect. The way to Polar and back: activities/tests/test_polar_link.py."""

from datetime import timedelta
from unittest import mock

import httpx
from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from activities.models import Activity, PolarConnection

from .support import make_activity

URL = "/api/v1/polar"
CONNECT = f"{URL}/connect"


@override_settings(NEW_CLIENT_ENABLED=True, POLAR_CLIENT_ID="invented", POLAR_CLIENT_SECRET="invented-secret")
class PolarTests(TestCase):
    def setUp(self):
        self.user, self.other = User.objects.create_user("u"), User.objects.create_user("o")
        self.enterContext(override_settings(NEW_CLIENT_USER_IDS=frozenset({self.user.pk, self.other.pk})))
        self.client.force_login(self.user)
        # None of the three asks Polar anything
        self.enterContext(mock.patch.object(httpx.HTTPTransport, "handle_request", side_effect=AssertionError))

    def make_connection(self, user, **fields):
        return PolarConnection.objects.create(
            user=user, access_token="invented-a", refresh_token="invented-r", expires_at=timezone.now(), **fields
        )

    def test_state(self):
        empty = {"connected": False, "connected_on": None, "last_looked_on": None, "reconnect": False}
        self.make_connection(self.other)
        self.assertEqual(self.client.get(URL).json(), empty)
        when = timezone.now().replace(microsecond=0)
        self.make_connection(self.user, connected_on=when, last_looked_on=when + timedelta(hours=1), reconnect=True)
        found = self.client.get(URL)
        self.assertEqual(set(found.json()), set(empty))
        self.assertEqual((found.json()["connected"], found.json()["reconnect"]), (True, True))
        self.assertEqual(timezone.datetime.fromisoformat(found.json()["connected_on"]), when)
        self.assertNotIn(b"invented", found.content)

    def test_disconnect_keeps_days_and_other_connections(self):
        self.make_connection(self.user)
        self.make_connection(self.other)
        day = make_activity(self.user)
        for _ in range(2):  # also when nothing is connected any more
            response = self.client.delete(URL)
            self.assertEqual((response.status_code, response.content), (204, b""))
        self.assertEqual(PolarConnection.objects.get().user, self.other)
        self.assertTrue(Activity.objects.filter(pk=day.pk).exists())

    def test_connect_names_no_secret(self):
        self.assertNotIn(b"invented-secret", self.client.post(CONNECT).content)

    def test_writes_need_the_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.make_connection(self.user)
        self.assertEqual(client.post(CONNECT).status_code, 403)
        self.assertEqual(client.delete(URL).status_code, 403)
        self.assertTrue(PolarConnection.objects.exists())

    def test_not_set_up(self):
        self.make_connection(self.user)
        for setting in ("POLAR_CLIENT_ID", "POLAR_CLIENT_SECRET"):
            with override_settings(**{setting: ""}):
                for method, url in (("get", URL), ("delete", URL), ("post", CONNECT)):
                    with self.subTest(setting=setting, method=method):
                        self.assertEqual(getattr(self.client, method)(url).status_code, 404)
                        self.assertEqual(getattr(Client(), method)(url).status_code, 401)
        self.assertTrue(PolarConnection.objects.exists())
