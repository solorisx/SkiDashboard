import json
import threading
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from activities.models import IgnoredSource
from activities.sources import lock_user_imports

LIST = "/api/v1/deleted-days"
TASK = "activities.restore.sync_strava_activity_task"
SETTINGS = override_settings(
    NEW_CLIENT_ENABLED=True,
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "deleted-days"}},
)


def url(pk):
    return f"{LIST}/{pk}/restore"


def ignore(user, external_id="42", **fields):
    return IgnoredSource.objects.create(user=user, provider="strava", external_id=external_id, **fields)


class Base:
    def setUp(self):
        cache.clear()
        # Limit windows are calendar aligned; a fixed clock keeps two requests in the same one
        clock = mock.patch("core.ratelimit.time")
        clock.start().time.return_value = 1_800_000_000.0
        self.addCleanup(clock.stop)
        task = mock.patch(TASK)
        self.task = task.start()
        self.addCleanup(task.stop)
        self.user = User.objects.create_user("a", "a@example.com")
        allowed = override_settings(NEW_CLIENT_USER_IDS={self.user.pk})
        allowed.enable()
        self.addCleanup(allowed.disable)
        self.client.force_login(self.user)

    def link(self, user=None):
        (user or self.user).socialaccount_set.create(provider="strava", uid=str((user or self.user).pk))


@SETTINGS
class DeletedDaysTests(Base, TestCase):
    def restore(self, pk, client=None):
        with self.captureOnCommitCallbacks(execute=True):
            return (client or self.client).post(url(pk))

    def test_lists_the_newest_50_of_the_own_days_and_counts_all(self):
        start = timezone.now()
        rows = [ignore(self.user, str(100 + i), ignored_on=start + timedelta(minutes=i)) for i in range(51)]
        ignore(User.objects.create_user("b"), "7")

        body = self.client.get(LIST).json()

        self.assertEqual((body["connected"], body["total"], len(body["items"])), (False, 51, 50))
        self.assertEqual([item["id"] for item in body["items"]], [row.pk for row in reversed(rows[1:])])
        self.assertEqual(body["items"][0]["strava_url"], "https://www.strava.com/activities/150")
        self.assertIn("deleted_on", body["items"][0])
        self.link()
        self.assertIs(self.client.get(LIST).json()["connected"], True)

    def test_says_where_each_is_from_and_when_the_day_was(self):
        start = datetime(2026, 1, 10, 9, tzinfo=dt_timezone.utc)
        times = {"start": start, "end": start + timedelta(hours=5)}
        ignore(self.user, "3")
        for provider, external_id in (("polar", "p-1"), ("file", "ab" * 32), ("strava", "42")):
            IgnoredSource.objects.create(user=self.user, provider=provider, external_id=external_id, **times)

        items = self.client.get(LIST).json()["items"]

        self.assertEqual(
            [(item["provider"], item["strava_url"], item["start"]) for item in items],
            [
                ("strava", "https://www.strava.com/activities/42", "2026-01-10T09:00:00Z"),
                ("file", None, "2026-01-10T09:00:00Z"),
                ("polar", None, "2026-01-10T09:00:00Z"),
                ("strava", "https://www.strava.com/activities/3", None),
            ],
        )

    def test_a_day_from_a_file_or_polar_is_only_unblocked_with_a_link_too(self):
        self.link()
        for provider, external_id in (("file", "ab" * 32), ("polar", "p-1"), ("file", "cd" * 32)):
            row = IgnoredSource.objects.create(user=self.user, provider=provider, external_id=external_id)
            self.assertEqual(self.restore(row.pk).json(), {"result": "unblocked"})

        self.assertEqual(IgnoredSource.objects.count(), 0)
        self.task.delay.assert_not_called()
        # No allowance used by them
        self.assertEqual(self.restore(ignore(self.user).pk).json(), {"result": "importing"})

    def test_without_a_link_the_day_is_only_unblocked_and_no_limit_counts(self):
        first, second = ignore(self.user, "1"), ignore(self.user, "2")

        answers = [self.restore(row.pk).json() for row in (first, second)]

        self.assertEqual(answers, [{"result": "unblocked"}] * 2)
        self.assertEqual(IgnoredSource.objects.count(), 0)
        self.task.delay.assert_not_called()

    def test_with_a_link_the_import_is_queued_after_the_commit(self):
        self.link()
        row = ignore(self.user)

        with self.captureOnCommitCallbacks() as callbacks:
            response = self.client.post(url(row.pk))
        self.task.delay.assert_not_called()
        callbacks[0]()

        self.assertEqual(response.json(), {"result": "importing"})
        self.task.delay.assert_called_once_with(self.user.id, 42, restored=row.ignored_on.isoformat())

    def test_another_users_day_is_not_found_and_stays(self):
        other = User.objects.create_user("b")
        self.link()
        row = ignore(other)

        for pk in (row.pk, row.pk + 1000):
            self.assertEqual(self.restore(pk).status_code, 404)

        self.assertTrue(IgnoredSource.objects.filter(pk=row.pk).exists())
        self.task.delay.assert_not_called()
        # No allowance used by it
        self.assertEqual(self.restore(ignore(self.user, "43").pk).status_code, 200)

    def test_needs_the_csrf_token(self):
        row = ignore(self.user)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)

        self.assertEqual(self.restore(row.pk, client).status_code, 403)

        self.assertTrue(IgnoredSource.objects.filter(pk=row.pk).exists())

    def test_beyond_the_limit_is_429_with_the_wait_and_the_day_stays(self):
        self.link()
        first, second = ignore(self.user, "1"), ignore(self.user, "2")
        self.restore(first.pk)

        response = self.restore(second.pk)

        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response["Retry-After"]), 0)
        self.assertTrue(IgnoredSource.objects.filter(pk=second.pk).exists())
        self.task.delay.assert_called_once()


@SETTINGS
class RealCommitTests(Base, TransactionTestCase):
    def test_a_queue_that_is_down_is_500_and_the_day_can_be_restored_again(self):
        self.link()
        row = ignore(self.user)
        self.task.delay.side_effect = [OSError("broker down"), None]

        response = self.client.post(url(row.pk))

        self.assertEqual(response.status_code, 500)
        self.assertEqual(json.loads(response.content)["error"]["code"], "server_error")
        self.assertEqual(IgnoredSource.objects.get().pk, row.pk)
        # The allowance came back
        self.assertEqual(self.client.post(url(row.pk)).json(), {"result": "importing"})
        self.assertEqual(IgnoredSource.objects.count(), 0)

    def test_while_an_import_runs_it_is_409_the_day_stays_and_no_allowance_is_used(self):
        self.link()
        row = ignore(self.user)
        locked, release = threading.Event(), threading.Event()

        def other_import():
            from django.db import transaction

            with transaction.atomic():
                lock_user_imports(self.user.id)
                locked.set()
                release.wait(10)
            connection.close()

        thread = threading.Thread(target=other_import)
        thread.start()
        try:
            locked.wait(10)
            response = self.client.post(url(row.pk))
        finally:
            release.set()
            thread.join()

        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "import_running"))
        self.assertTrue(IgnoredSource.objects.filter(pk=row.pk).exists())
        self.assertEqual(self.client.post(url(row.pk)).status_code, 200)

    def test_twice_at_once_is_one_import_and_no_error(self):
        self.link()
        row = ignore(self.user)
        together = threading.Barrier(2)
        statuses = []

        def post():
            client = Client()
            client.force_login(self.user)
            together.wait(10)
            statuses.append(client.post(url(row.pk)).status_code)
            connection.close()

        threads = [threading.Thread(target=post) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(statuses.count(200), 1, statuses)
        self.assertLess(max(statuses), 500, statuses)
        self.task.delay.assert_called_once()
