"""The "Older days" section of the staff page (``activities/history_import.py``)."""

from unittest import mock

from django.contrib.auth.models import User
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities import history_import
from activities.tests.helpers import make_activity
from activities.tests.test_history_import import NOW, HistoryBase


class OlderDaysPageTests(HistoryBase):
    def setUp(self):
        super().setUp()
        self.url = reverse("sync_strava_admin")
        self.staff = User.objects.create_user(username="staff", password="x", is_staff=True)
        self.client.force_login(self.staff)

    def rows(self):
        return {row["user"].username: row for row in self.client.get(self.url).context["older_days"]}

    def post(self, action, user_id):
        response = self.client.post(self.url, {action: "1", "user": user_id}, follow=True)
        self.assertEqual(response.redirect_chain, [(self.url, 302)])
        return [str(m) for m in get_messages(response.wsgi_request)]

    def marked(self, user):
        return cache.get(history_import.first_key(user.id)) is not None

    def test_a_row_per_linked_person(self):
        a = self.add_user("anna", days_ago=[100, 200])
        make_activity(a, NOW, 500)
        self.add_user("ben")
        User.objects.create_user(username="nolink", password="x")
        rows = self.rows()
        self.assertEqual(sorted(rows), ["anna", "ben"])
        self.assertEqual((rows["anna"]["stored"], rows["anna"]["listed"], rows["anna"]["state"]), (0, False, "in turn"))
        self.run_chain()
        rows = self.rows()
        self.assertEqual((rows["anna"]["left"], rows["anna"]["state"]), (0, "all in"))
        self.assertContains(self.client.get(self.url), "all in")

    def test_stored_counts_strava_sources_and_left_is_at_least_until_all_is_listed(self):
        a = self.add_user("anna", days_ago=[100, 150, 200, 250])
        with mock.patch.object(history_import, "PAGE_SIZE", 3):
            history_import.kick()
            self.step()
            self.assertContains(self.client.get(self.url), "at least 3")
            self.step()
        from activities.models import ActivitySource
        from activities.sources import ensure_source

        activity = a.activity_set.get()
        ensure_source(activity, ActivitySource.Provider.STRAVA, "1", canonical=True)
        self.assertEqual(self.rows()["anna"]["stored"], 1)

    def test_put_first_marks_and_starts_the_chain(self):
        a = self.add_user("anna", days_ago=[100])
        with override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=1):
            cache.set(history_import.GLOBAL_KEY, {"day": "2026-03-10", "count": 1, "last_user": 0})
            self.assertEqual(self.rows()["anna"]["state"], "paused until midnight UTC")
            self.assertEqual(self.post("action_first", a.id), ["anna is first."])
            self.assertTrue(self.marked(a))
            self.assertEqual(len(self.queue), 1)
            self.assertEqual(self.rows()["anna"]["state"], "first")
            self.assertContains(self.client.get(self.url), "Back in turn: anna")

            self.assertEqual(self.post("action_in_turn", a.id), ["anna is back in turn."])
            self.assertFalse(self.marked(a))
            self.assertContains(self.client.get(self.url), "Put first: anna")

    def test_a_person_set_aside_reads_paused_and_can_be_put_back(self):
        a = self.add_user("anna", days_ago=[100])
        self.list_errors[a.id] = ValueError("No Strava token found")
        history_import.put_first(a.id)
        self.step()
        row = self.rows()["anna"]
        self.assertEqual((row["state"], row["first"]), ("paused until midnight UTC", True))
        self.assertContains(self.client.get(self.url), "Back in turn: anna")

    def test_no_button_and_no_mark_for_someone_whose_days_are_all_in(self):
        a = self.add_user("anna")
        self.run_chain()
        self.assertNotContains(self.client.get(self.url), "Put first: anna")
        self.assertEqual(self.post("action_first", a.id), ["All older days of anna are in already."])
        self.assertFalse(self.marked(a))

    def test_an_unknown_or_unlinked_person_is_refused(self):
        unlinked = User.objects.create_user(username="nolink", password="x")
        for user_id in (unlinked.id, 999999, "", "abc", "9" * 40):
            with self.subTest(user_id=user_id):
                self.assertEqual(self.post("action_first", user_id), ["No such Strava user."])
        self.assertIsNone(cache.get(history_import.first_key(unlinked.id)))
        self.assertEqual(self.queue, [])

    def test_a_broker_failure_keeps_the_mark_and_says_so(self):
        a = self.add_user("anna", days_ago=[100])
        with (
            mock.patch("activities.history_import.kick", side_effect=OSError("secret-text")),
            self.assertLogs("activities.views.sync", "WARNING") as logs,
        ):
            (message,) = self.post("action_first", a.id)
        self.assertIn("next scheduled tick", message)
        self.assertNotIn("secret-text", "".join(logs.output))
        self.assertTrue(self.marked(a))

    def test_staff_only_and_post_only_with_csrf(self):
        a = self.add_user("anna", days_ago=[100])
        for user in (None, a):
            self.client.logout()
            if user:
                self.client.force_login(user)
            for response in (
                self.client.get(self.url),
                self.client.post(self.url, {"action_first": "1", "user": a.id}),
            ):
                self.assertEqual(response.status_code, 302)
                self.assertIn("/admin/login/", response["Location"])
        self.assertFalse(self.marked(a))

        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.staff)
        self.assertEqual(strict.post(self.url, {"action_first": "1", "user": a.id}).status_code, 403)
        self.assertEqual(strict.get(self.url, {"action_first": "1", "user": a.id}).status_code, 200)
        self.assertFalse(self.marked(a))

    def test_the_section_shows_no_address_and_calls_no_strava(self):
        a = self.add_user("anna", days_ago=[100])
        make_activity(a, NOW, 500)
        with mock.patch("activities.strava_interface.get_access_token", side_effect=AssertionError):
            response = self.client.get(self.url)
        section = response.content.decode().split('id="older-days"')[1].split("Badge Reassignment")[0]
        self.assertIn("anna", section)
        self.assertNotIn("anna@example.com", response.content.decode())
        self.assertNotIn("/activities/500", section)
        self.assertEqual((self.listings, self.imports, self.queue), ([], [], []))

    def queries(self):
        with CaptureQueriesContext(connection) as context:
            self.assertEqual(self.client.get(self.url).status_code, 200)
        return len(context.captured_queries)

    def test_queries_do_not_grow_with_the_number_of_people(self):
        self.add_user("anna", days_ago=[100])
        self.queries()  # the first request writes what later ones only read
        few = self.queries()
        for i in range(5):
            user = self.add_user(f"user{i}", days_ago=[100])
            make_activity(user, NOW, 900 + i)
            history_import.put_first(user.id)
        self.assertEqual(self.queries(), few)

    def test_switched_off_there_is_one_line_and_nothing_happens(self):
        a = self.add_user("anna", days_ago=[100])
        with override_settings(HISTORY_IMPORT_DAILY_ALLOWANCE=None):
            response = self.client.get(self.url)
            self.assertContains(response, "The older-days import is off (no daily allowance is set).")
            self.assertNotContains(response, "Put first")
            self.assertNotIn("older_days", response.context)
            self.assertEqual(self.post("action_first", a.id), ["The older-days import is off."])
        self.assertFalse(self.marked(a))
        self.assertEqual(self.queue, [])
