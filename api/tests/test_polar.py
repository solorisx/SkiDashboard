"""``/polar``: connected or not, connect and disconnect. The way to Polar and back: activities/tests/test_polar_link.py."""

from datetime import timedelta
from unittest import mock

import httpx
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from activities import polar_history, polar_sync, tasks
from activities.models import Activity, PolarConnection
from activities.sources import ensure_source

from .support import make_activity

URL = "/api/v1/polar"
CONNECT = f"{URL}/connect"
LOOK = f"{URL}/look"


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
        empty = {
            "connected": False,
            "connected_on": None,
            "last_looked_on": None,
            "reconnect": False,
            "history_running": False,
            "history_from": None,
            "days": 0,
            "removing": False,
            "first_import_days": None,
        }
        self.make_connection(self.other)
        self.assertEqual(self.client.get(URL).json(), empty)
        when = timezone.now().replace(microsecond=0)
        self.make_connection(self.user, connected_on=when, last_looked_on=when + timedelta(hours=1), reconnect=True)
        found = self.client.get(URL)
        self.assertEqual(set(found.json()), set(empty))
        self.assertEqual((found.json()["connected"], found.json()["reconnect"]), (True, True))
        self.assertEqual(timezone.datetime.fromisoformat(found.json()["connected_on"]), when)
        self.assertNotIn(b"invented", found.content)

    def test_history(self):
        def state():
            answer = self.client.get(URL).json()
            return answer["history_running"], answer["history_from"]

        self.make_connection(self.user)
        self.assertEqual(state(), (True, None))
        rows, today = PolarConnection.objects.filter(user=self.user), timezone.now().date()
        for days, going_on in ((3652, True), (3653, False)):
            rows.update(history_from=today - timedelta(days=days))
            self.assertEqual(state(), (going_on, str(today - timedelta(days=days))))
        with override_settings(PREMIUM_ENABLED=True, FREE_TIER_MAX_SYNC_DAYS=100):
            for days, going_on in ((99, True), (100, False)):
                rows.update(history_from=today - timedelta(days=days))
                self.assertEqual(state()[0], going_on)
        rows.update(reconnect=True, history_from=today)
        self.assertEqual(state(), (False, str(today)))

    def test_disconnect_takes_the_window(self):
        self.make_connection(self.user)
        for user in (self.user, self.other):
            cache.set(polar_history.user_key(user.pk), "window")
        self.client.delete(URL)
        self.assertIsNone(cache.get(polar_history.user_key(self.user.pk)))
        self.assertIsNotNone(cache.get(polar_history.user_key(self.other.pk)))

    def test_disconnect_keeps_days_and_other_connections(self):
        self.make_connection(self.user)
        self.make_connection(self.other)
        day = make_activity(self.user)
        for _ in range(2):  # also when nothing is connected any more
            response = self.client.delete(URL)
            self.assertEqual((response.status_code, response.content), (204, b""))
        self.assertEqual(PolarConnection.objects.get().user, self.other)
        self.assertTrue(Activity.objects.filter(pk=day.pk).exists())

    def make_polar_day(self, user):
        day = make_activity(user)
        ensure_source(day, "polar", f"polar-{user.pk}", canonical=True)

    def removal(self):
        found = self.client.get(URL).json()
        return found["connected"], found["days"], found["removing"]

    def test_disconnect_with_the_days(self):
        self.make_connection(self.user)
        self.make_polar_day(self.user)
        self.make_polar_day(self.other)
        self.assertEqual(self.removal(), (True, 1, False))
        with mock.patch("activities.tasks.remove_source_task.delay") as queued:
            self.assertEqual(self.client.delete(URL).status_code, 204)
            queued.assert_not_called()
            self.assertEqual(self.removal(), (False, 1, False))
            # Also later, when nothing is connected any more
            self.assertEqual(self.client.delete(f"{URL}?days=true").status_code, 204)
        queued.assert_called_once_with(self.user.pk, "polar")
        self.assertEqual(self.removal(), (False, 1, True))

    def test_disconnecting_again_and_keeping_the_days_ends_a_removal_that_waits(self):
        self.make_connection(self.user)
        self.make_polar_day(self.user)
        with mock.patch("activities.tasks.remove_source_task.delay"):
            self.client.delete(f"{URL}?days=true")
        self.make_connection(self.user)
        self.assertEqual(self.client.delete(URL).status_code, 204)
        self.assertEqual(self.removal(), (False, 1, False))

        tasks.remove_source_task(self.user.pk, "polar")

        self.assertEqual(self.removal(), (False, 1, False))

    def test_a_removal_that_cannot_be_queued(self):
        self.make_connection(self.user)
        with mock.patch("activities.tasks.remove_source_task.delay", side_effect=OSError("broker")):
            response = self.client.delete(f"{URL}?days=true")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (500, "not_removed"))
        self.assertEqual(self.removal(), (False, 0, False))
        self.assertFalse(PolarConnection.objects.filter(user=self.user).exists())

    def test_first_import_days(self):
        with override_settings(PREMIUM_ENABLED=True, FREE_TIER_MAX_SYNC_DAYS=100):
            self.assertEqual(self.client.get(URL).json()["first_import_days"], 100)

    def look(self, reason):
        """The status of the answer, and the ``minutes`` of the look it queued, if any."""
        with mock.patch("activities.tasks.look_at_polar_task.apply_async", side_effect=self.queue_error) as queued:
            self.answer = self.client.post(LOOK, {"reason": reason}, content_type="application/json")
        for call in queued.call_args_list:
            self.assertEqual(call.args[0], (self.user.pk,))
        return self.answer.status_code, [call.args[1]["minutes"] for call in queued.call_args_list]

    queue_error = None

    def test_look(self):
        cache.clear()
        self.make_connection(self.other)
        for reason in ("opened", "button"):
            self.assertEqual(self.look(reason), (409, []))
        self.make_connection(self.user, last_looked_on=timezone.now() - timedelta(minutes=29))
        rows = PolarConnection.objects.filter(user=self.user)

        self.assertEqual(self.look("opened"), (204, []))
        rows.update(last_looked_on=timezone.now() - timedelta(minutes=31))
        self.assertEqual(self.look("opened"), (204, [30]))
        rows.update(last_looked_on=None)
        self.assertEqual(self.look("opened"), (204, [30]))
        self.assertEqual(self.look("other"), (422, []))

        self.queue_error = OSError("broker")
        self.assertEqual(self.look("button")[0], 500)
        self.queue_error = None
        self.assertEqual(self.look("button"), (204, [0]), "the allowance was not given back")
        self.assertEqual(self.look("button"), (429, []))
        self.assertGreater(int(self.answer["Retry-After"]), 0)

        rows.update(reconnect=True)
        for reason in ("opened", "button"):
            self.assertEqual(self.look(reason), (409, []))

    def test_look_while_polar_takes_no_requests(self):
        cache.clear()
        self.make_connection(self.user)
        cache.set(polar_sync.PAUSE_KEY, True, 900)
        self.assertEqual(self.look("opened"), (204, []))
        self.assertEqual(self.look("button"), (429, []))
        self.assertEqual(self.answer["Retry-After"], "900")
        cache.clear()
        self.assertEqual(self.look("button"), (204, [0]))

    def test_connect_names_no_secret(self):
        self.assertNotIn(b"invented-secret", self.client.post(CONNECT).content)

    def test_writes_need_the_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.make_connection(self.user)
        self.assertEqual(client.post(CONNECT).status_code, 403)
        self.assertEqual(client.post(LOOK).status_code, 403)
        self.assertEqual(client.delete(URL).status_code, 403)
        self.assertTrue(PolarConnection.objects.exists())

    def test_not_set_up(self):
        self.make_connection(self.user)
        for setting in ("POLAR_CLIENT_ID", "POLAR_CLIENT_SECRET"):
            with override_settings(**{setting: ""}):
                for method, url in (("get", URL), ("delete", URL), ("post", CONNECT), ("post", LOOK)):
                    body = [{"reason": "button"}, "application/json"] if url == LOOK else []
                    with self.subTest(setting=setting, url=url, method=method):
                        self.assertEqual(getattr(self.client, method)(url, *body).status_code, 404)
                        self.assertEqual(getattr(Client(), method)(url).status_code, 401)
        self.assertTrue(PolarConnection.objects.exists())
