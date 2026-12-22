"""The profile time zone can be set, and changing it or the season start refreshes what depends on them."""

from datetime import date, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.test import TestCase
from django.urls import reverse

from activities.models import Activity, Trip
from activities.trips import cluster_activities_into_trips
from activities.utils import completeness_cache
from activities.utils.seasons import get_season_bounds
from core.forms import UserProfileForm
from core.models import UserProfile

SCRIPT = "js/pages/profile-timezone.js"


class ProfileTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        self.profile = UserProfile.objects.create(user=self.user, profile_confirmed=True)

    def data(self, **overrides):
        return {
            "username": "skier",
            "timezone": self.profile.timezone,
            "season_start_month": 7,
            "season_start_day": 1,
            **overrides,
        }


class TimezoneFormTests(ProfileTestCase):
    def form(self, timezone_name):
        return UserProfileForm(self.data(timezone=timezone_name), instance=self.profile)

    def test_accepts_area_location_names_and_utc(self):
        for name in ("Europe/Zurich", "America/Argentina/Salta", "UTC"):
            with self.subTest(name=name):
                self.assertTrue(self.form(name).is_valid())

    def test_rejects_unknown_and_abbreviated_zones(self):
        for name in ("Mars/Olympus", "EST", ""):
            with self.subTest(name=name):
                form = self.form(name)
                self.assertFalse(form.is_valid())
                self.assertIn("timezone", form.errors)

    def test_choices_are_sorted(self):
        values = [value for value, _ in UserProfileForm(instance=self.profile).fields["timezone"].choices]

        self.assertEqual(values, sorted(values))

    def test_stored_invalid_zone_starts_as_utc(self):
        UserProfile.objects.filter(pk=self.profile.pk).update(timezone="Mars/Olympus")
        self.profile.refresh_from_db()

        self.assertEqual(UserProfileForm(instance=self.profile)["timezone"].value(), "UTC")


class TimezonePageTests(ProfileTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def get(self):
        response = self.client.get(reverse("profile_management"))
        self.assertEqual(response.status_code, 200)
        return response

    def set_profile(self, **values):
        UserProfile.objects.filter(pk=self.profile.pk).update(**values)

    def test_stored_invalid_zone_renders_utc_selected(self):
        self.set_profile(timezone="Mars/Olympus")

        self.assertContains(self.get(), '<option value="UTC" selected>')

    def test_first_setup_on_utc_asks_for_browser_detection(self):
        self.set_profile(profile_confirmed=False)

        response = self.get()

        self.assertContains(response, "data-detect-timezone")
        self.assertContains(response, SCRIPT)

    def test_no_detection_for_a_confirmed_profile(self):
        self.assertNotContains(self.get(), "data-detect-timezone")

    def test_no_detection_when_a_zone_is_already_set(self):
        self.set_profile(profile_confirmed=False, timezone="Europe/Zurich")

        self.assertNotContains(self.get(), "data-detect-timezone")

    def test_script_is_not_loaded_elsewhere(self):
        response = self.client.get(reverse("privacy_policy"))

        self.assertNotContains(response, SCRIPT)


class ProfileSaveRefreshTests(ProfileTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        delay = mock.patch("cost.tasks.recompute_activity_costs.delay")
        self.delay = delay.start()
        self.addCleanup(delay.stop)
        reassign = mock.patch("activities.tasks.reassign_badges_task.delay")
        reassign.start()
        self.addCleanup(reassign.stop)

    def post(self, **overrides):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("profile_management"), self.data(**overrides))
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)

    def assert_refreshes(self, **overrides):
        version = completeness_cache.user_version(self.user.id)
        with mock.patch("core.views.cluster_activities_into_trips") as cluster:
            self.post(**overrides)

        self.assertNotEqual(completeness_cache.user_version(self.user.id), version)
        cluster.assert_called_once_with(self.user)
        self.delay.assert_called_once_with(self.user.id)

    def test_saving_a_zone_stores_it_and_moves_the_season_bounds(self):
        self.post(timezone="Europe/Zurich")

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.timezone, "Europe/Zurich")
        self.user.refresh_from_db()
        self.assertEqual(get_season_bounds(2026, self.user)[0], datetime(2026, 7, 1, tzinfo=ZoneInfo("Europe/Zurich")))

    def test_changing_the_zone_refreshes(self):
        self.assert_refreshes(timezone="Europe/Zurich")

    def test_changing_the_season_start_month_refreshes(self):
        self.assert_refreshes(season_start_month=9)

    def test_changing_the_season_start_day_refreshes(self):
        self.assert_refreshes(season_start_day=15)

    def test_tasks_wait_for_the_commit(self):
        with self.captureOnCommitCallbacks() as callbacks:
            self.client.post(reverse("profile_management"), self.data(timezone="Europe/Zurich"))

        self.delay.assert_not_called()
        self.assertEqual(len(callbacks), 2)  # costs and badges

    def test_unreachable_broker_does_not_fail_the_save(self):
        self.delay.side_effect = OSError("broker down")

        with self.assertLogs("django.test", "ERROR"):
            self.post(timezone="Europe/Zurich")

    def test_unrelated_save_refreshes_nothing(self):
        version = completeness_cache.user_version(self.user.id)

        with mock.patch("core.views.cluster_activities_into_trips") as cluster:
            self.post(username="renamed", opt_in_newsletter="on")

        self.assertEqual(completeness_cache.user_version(self.user.id), version)
        cluster.assert_not_called()
        self.delay.assert_not_called()

    def test_trips_follow_the_new_zone_for_activities_without_their_own(self):
        # The UTC dates are 10 and 13 January (two trips); the Tokyo dates are 11 and 13 January (one trip)
        for day, hour in ((10, 20), (13, 10)):
            start = datetime(2026, 1, day, hour, tzinfo=ZoneInfo("UTC"))
            Activity.objects.create(
                user=self.user,
                name="Ski day",
                timestamp=start,
                start_time=start,
                timezone="",
                total_elapsed_time=timedelta(hours=5),
                total_timer_time=timedelta(hours=4),
                total_distance=30000,
                total_descent=4000,
                start_position=Point(138.5, 36.7, srid=4326),
                sport_profile_name="AlpineSki",
            )
        cluster_activities_into_trips(self.user)
        self.assertEqual(Trip.objects.filter(user=self.user).count(), 2)

        self.post(timezone="Asia/Tokyo")

        self.assertEqual(
            list(Trip.objects.filter(user=self.user).values_list("start_date", "end_date")),
            [(date(2026, 1, 11), date(2026, 1, 13))],
        )
