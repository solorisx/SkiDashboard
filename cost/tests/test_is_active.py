"""The cost page marks passes active by the user's date, without loading the profile once per pass."""

from datetime import date, datetime
from datetime import timezone as dt_timezone
from unittest import mock

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from api.tests.support import make_area
from core.models import UserProfile
from cost.models import SeasonPass


class IsActive(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("u", "u@example.com", "pw")
        UserProfile.objects.create(user=self.user, timezone="Pacific/Auckland", profile_confirmed=True)

    def add_pass(self, last_day):
        return SeasonPass.objects.create(
            user=self.user, skiarea=make_area(), valid_from=date(2026, 4, 1), valid_until=last_day, price=100
        )

    def test_without_a_profile(self):
        UserProfile.objects.all().delete()
        season_pass = self.add_pass(date(2026, 6, 30))

        with mock.patch("django.utils.timezone.now", return_value=datetime(2026, 6, 30, 13, tzinfo=dt_timezone.utc)):
            self.assertTrue(SeasonPass.objects.get(pk=season_pass.pk).is_active)

    def test_the_cost_page_reads_the_profile_no_more_for_more_passes(self):
        self.client.force_login(self.user)
        counts = []
        for total in (1, 4):
            while SeasonPass.objects.count() < total:
                self.add_pass(date(2100, 1, 1))
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(reverse("cost_home"))
            self.assertContains(response, "Active")
            counts.append(len([q for q in queries if 'FROM "core_userprofile"' in q["sql"]]))

        self.assertEqual(counts[0], counts[1])
