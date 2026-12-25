"""Who is told that their days were read again."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities import reprocess_campaign as campaign
from activities.models import Activity
from core.moved import OLD_APP_COOKIE

from .test_reprocess_campaign import STARTED_BY, CampaignTestCase

PAGES = ("home", "activity_list")
NOTE = "Your days were read again"


class ReadAgainCase(CampaignTestCase):
    def day(self, stored=-1, processed=1, user=None):
        """A day of ``user``, stored and processed so many hours after the marker; ``processed`` None: not yet."""
        activity = self.activity()
        hours = lambda offset: self.marker + timedelta(hours=offset)
        Activity.objects.filter(pk=activity.pk).update(
            user=user or self.user,
            created_on=hours(stored),
            processed_on=None if processed is None else hours(processed),
        )
        return activity

    def told(self):
        return campaign.read_again(self.user)

    def queries(self):
        with CaptureQueriesContext(connection) as queries:
            answer = self.told()
        return answer, [query["sql"] for query in queries]


class RuleTests(ReadAgainCase):
    def test_a_day_from_before_processed_after_the_marker(self):
        self.day()

        answer, queries = self.queries()

        self.assertTrue(answer)
        self.assertEqual(len(queries), 2)

    def test_not_for_new_days_days_not_yet_done_or_those_of_others(self):
        other = get_user_model().objects.create_user("yak", "yak@example.com")
        self.day(stored=0.5)  # joined later
        self.day(stored=-2, processed=-1)  # not yet read again
        self.day(processed=None)
        self.day(user=other)

        self.assertFalse(self.told())

    def test_gone_30_days_after_the_marker_without_looking_at_days(self):
        self.day()
        with patch("django.utils.timezone.now", return_value=self.marker + timedelta(days=30, seconds=-1)):
            self.assertTrue(self.told())
        with patch("django.utils.timezone.now", return_value=self.marker + timedelta(days=30)):
            answer, queries = self.queries()

        self.assertFalse(answer)
        self.assertNotIn("activities_activity", " ".join(queries))

    def test_never_without_a_campaign_and_nothing_is_asked(self):
        self.day()
        with patch.object(campaign, "MIGRATION", None):
            self.assertEqual(self.queries(), (False, []))

    def test_never_before_the_migration_is_applied(self):
        self.day()
        MigrationRecorder(connection).migration_qs.filter(app="activities", name=STARTED_BY).delete()

        answer, queries = self.queries()

        self.assertFalse(answer)
        self.assertNotIn("activities_activity", " ".join(queries))


@override_settings(NEW_CLIENT_ENABLED=True)
class ShownTests(ReadAgainCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        allowed = override_settings(NEW_CLIENT_USER_IDS=frozenset({self.user.pk}))
        allowed.enable()
        self.addCleanup(allowed.disable)
        # The old app in this browser: its pages would else lead to the client
        self.client.cookies[OLD_APP_COOKIE] = "1"

    def pages(self):
        return [self.client.get(reverse(name)) for name in PAGES]

    def me(self):
        return self.client.get("/api/v1/me").json()["read_again"]

    def test_both_apps_show_it(self):
        self.day()

        for response in self.pages():
            self.assertContains(response, NOTE, count=1)
            # Hidden until the script has looked at the key; the button has a name and is 44 px
            self.assertContains(response, 'class="alert alert-info d-none')
            self.assertContains(response, 'style="width: 2.75rem; height: 2.75rem" aria-label="Close"')
        self.assertTrue(self.me())

    def test_neither_shows_it_to_somebody_without_such_a_day(self):
        self.day(stored=0.5)

        for response in self.pages():
            self.assertNotContains(response, NOTE)
        self.assertFalse(self.me())
