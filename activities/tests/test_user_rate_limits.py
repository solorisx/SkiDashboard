"""Per-user limits on user-triggered Strava and recompute actions (core/ratelimit.py)."""

import inspect
from datetime import datetime
from datetime import timezone as dt_timezone
from io import BytesIO
from unittest import mock

from allauth.socialaccount.models import SocialAccount
from django.contrib.auth.models import User
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError, connection
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from activities.models import Activity
from activities.tests.test_dashboard import make_activity
from core import ratelimit
from core.models import UserProfile
from core.ratelimit import RateLimitResult, hit, refund, wait_text

# 10:03:00 UTC: well inside the 10:00-10:10 window, the 10:00-11:00 hour and the UTC day.
PINNED = datetime(2026, 3, 10, 10, 3, 0, tzinfo=dt_timezone.utc).timestamp()
WINDOW = 600
HOUR = 3600
DAY = 86400
WHEN = datetime(2026, 2, 10, 10, tzinfo=dt_timezone.utc)


def rl_key(action, user, window, now=PINNED):
    return f"zz-rl:{action}:{user.id}:{window}:{int(now // window)}"


class ClockMixin:
    """Pin the time seen by core.ratelimit (the DB cache itself uses the real clock)."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch("core.ratelimit.time")
        self.clock = patcher.start().time
        self.addCleanup(patcher.stop)
        self.clock.return_value = PINNED

    def at(self, seconds_after_pinned):
        self.clock.return_value = PINNED + seconds_after_pinned


def remaining_lifetime(key):
    """Seconds until the DB cache row expires, measured against the real clock."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT expires FROM django_cache_table WHERE cache_key = %s", [cache.make_key(key)])
        row = cursor.fetchone()
    return (row[0] - timezone.now()).total_seconds()


class HelperTests(ClockMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")

    def test_allowed_until_limit_then_denied_then_next_window(self):
        self.assertTrue(hit("strava_sync", self.user).allowed)
        denied = hit("strava_sync", self.user)
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.retry_after, 7 * 60)  # 10:03 -> 10:10
        self.at(WINDOW)  # 10:13, next window
        self.assertTrue(hit("strava_sync", self.user).allowed)

    def test_denied_attempts_increment_nothing(self):
        for _ in range(5):
            hit("strava_sync", self.user)
        self.assertEqual(cache.get(rl_key("strava_sync", self.user, WINDOW)), 1)
        self.assertEqual(cache.get(rl_key("strava_sync", self.user, DAY)), 1)

    def test_retry_after_is_the_longest_denying_window(self):
        for i in range(10):
            self.at(i * WINDOW)
            self.assertTrue(hit("strava_sync", self.user).allowed)
        self.at(10 * WINDOW)  # fresh short window, daily limit reached
        denied = hit("strava_sync", self.user)
        self.assertFalse(denied.allowed)
        self.assertGreater(denied.retry_after, 3600)

    def test_refund_restores_allowance(self):
        result = hit("strava_sync", self.user)
        self.assertFalse(hit("strava_sync", self.user).allowed)
        refund(result)
        self.assertIsNone(cache.get(rl_key("strava_sync", self.user, WINDOW)))
        self.assertEqual(cache.get(rl_key("strava_sync", self.user, DAY)), None)
        self.assertTrue(hit("strava_sync", self.user).allowed)

    def test_refund_deletes_the_key_so_next_hit_uses_add(self):
        key = rl_key("strava_sync", self.user, WINDOW)
        refund(hit("strava_sync", self.user))
        self.assertIsNone(cache.get(key))
        with mock.patch("django.core.cache.backends.db.DatabaseCache.add", return_value=True) as add:
            self.assertTrue(hit("strava_sync", self.user).allowed)
        self.assertIn(cache.make_key(key), [cache.make_key(c.args[0]) for c in add.call_args_list])

    def test_unknown_action_raises_instead_of_failing_open(self):
        with self.assertRaises(ImproperlyConfigured):
            hit("no_such_action", self.user)

    def test_refund_never_goes_below_zero(self):
        result = hit("strava_sync", self.user)
        refund(result)
        refund(result)
        self.assertEqual(cache.get(rl_key("strava_sync", self.user, DAY)), None)

    def test_counters_keep_their_own_expiry(self):
        seconds_to_day_end = (int(PINNED // DAY) + 1) * DAY - PINNED
        seconds_to_window_end = (int(PINNED // HOUR) + 1) * HOUR - PINNED
        day_key = rl_key("strava_reprocess", self.user, DAY)
        hour_key = rl_key("strava_reprocess", self.user, HOUR)

        hit("strava_reprocess", self.user)
        self.assertAlmostEqual(remaining_lifetime(day_key), seconds_to_day_end + 60, delta=2)
        self.assertAlmostEqual(remaining_lifetime(hour_key), seconds_to_window_end + 60, delta=2)
        self.assertGreater(remaining_lifetime(day_key), 900)

        # A second bump of a multi-hit window must not reset the expiry to the default timeout.
        hit("strava_reprocess", self.user)
        self.assertEqual(cache.get(day_key), 2)
        self.assertAlmostEqual(remaining_lifetime(day_key), seconds_to_day_end + 60, delta=2)
        self.assertAlmostEqual(remaining_lifetime(hour_key), seconds_to_window_end + 60, delta=2)

    def test_incr_is_not_used(self):
        self.assertNotIn(".incr(", inspect.getsource(ratelimit))

    def test_staff_are_never_throttled_and_touch_no_cache(self):
        staff = User.objects.create_user("staff", "staff@example.com", "pw", is_staff=True)
        with mock.patch("core.ratelimit.cache") as fake_cache:
            for _ in range(50):
                self.assertTrue(hit("strava_sync", staff).allowed)
        fake_cache.add.assert_not_called()
        fake_cache.get.assert_not_called()
        with self.assertNumQueries(0):
            refund(hit("strava_sync", staff))

    def test_fails_open_and_logs_when_cache_raises(self):
        with mock.patch("django.core.cache.backends.db.DatabaseCache.add", side_effect=DatabaseError("boom")):
            with self.assertLogs("core.ratelimit", level="WARNING") as logs:
                result = hit("strava_sync", self.user)
        self.assertTrue(result.allowed)
        self.assertIn(str(self.user.id), logs.output[0])

    def test_after_an_error_nothing_stays_counted_and_the_database_is_usable(self):
        real_bump = ratelimit._bump
        cases = (
            ("file_upload", None),
            ("file_import", None),
            ("cost_write", None),
            ("feedback", [(5, WINDOW), (10, DAY)]),
        )
        for action, limits in cases:
            keys = [key for key, *_ in ratelimit._windows(action, self.user, PINNED, limits)]

            def failing_bump(key, timeout):
                real_bump(key, timeout)
                if key == keys[-1]:
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT 1 / 0")  # a real error, which aborts the transaction

            # The test itself runs in a transaction, as some callers do
            with (
                self.subTest(action=action),
                mock.patch("core.ratelimit._bump", side_effect=failing_bump),
                self.assertLogs("core.ratelimit", level="WARNING"),
            ):
                result = hit(action, self.user, limits=limits)
                self.assertEqual((result.allowed, result.keys), (True, ()))
                self.assertEqual([cache.get(key) for key in keys], [None] * len(keys))
                with self.assertNumQueries(0):
                    refund(result)
                self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def test_a_failed_refund_changes_nothing_and_the_database_is_usable(self):
        result = hit("strava_sync", self.user)
        real_delete = cache.delete

        def failing_delete(key):
            real_delete(key)
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1 / 0")

        with mock.patch.object(ratelimit.cache, "delete", side_effect=failing_delete):
            with self.assertLogs("core.ratelimit", level="WARNING"):
                refund(result)
        self.assertEqual([cache.get(key) for key, _t in result.keys], [1, 1])

    def test_keys_survive_culling(self):
        small = {
            "default": {
                "BACKEND": "django.core.cache.backends.db.DatabaseCache",
                "LOCATION": "django_cache_table",
                "TIMEOUT": 900,
                "OPTIONS": {"MAX_ENTRIES": 10, "CULL_FREQUENCY": 3},
            }
        }
        with override_settings(CACHES=small):
            self.assertTrue(hit("strava_sync", self.user).allowed)
            for i in range(40):
                cache.set(f"completeness_{self.user.id}_{i}", {"x": i}, 900)
            self.assertIsNone(cache.get(f"completeness_{self.user.id}_0"))  # the cull really ran
            self.assertEqual(cache.get(rl_key("strava_sync", self.user, WINDOW)), 1)
            self.assertEqual(cache.get(rl_key("strava_sync", self.user, DAY)), 1)

    def test_wait_text(self):
        self.assertEqual(wait_text(RateLimitResult(False, 1)), "about 1 minute")
        self.assertEqual(wait_text(RateLimitResult(False, 59 * 60)), "about 59 minutes")
        self.assertEqual(wait_text(RateLimitResult(False, 89 * 60)), "about 89 minutes")
        self.assertEqual(wait_text(RateLimitResult(False, 5 * 3600)), "about 5 hours")


class ViewBase(ClockMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user("owner", "owner@example.com", "pw")
        self.staff = User.objects.create_user("staff", "staff@example.com", "pw", is_staff=True)
        for u in (self.user, self.staff):
            UserProfile.objects.create(
                user=u, profile_confirmed=True, is_premium=True, premium_expires_at=None, opt_in_strava_write=True
            )
            SocialAccount.objects.create(user=u, provider="strava", uid=f"strava-{u.id}")
        self.client.force_login(self.user)

        patchers = {
            "sync_task": mock.patch("activities.views.sync.sync_user_new_activities_task"),
            "parse_activity": mock.patch("activities.views.sync.parse_strava_activity"),
            "update_description": mock.patch("activities.activity_parser.ActivityParser.update_strava_description"),
            "lift_completeness": mock.patch("activities.views.lift_insights.calculate_ski_area_completeness"),
            "piste_completeness": mock.patch("activities.views.piste_insights.calculate_ski_area_piste_completeness"),
        }
        self.mocks = {}
        for name, patcher in patchers.items():
            self.mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)
        self.mocks["lift_completeness"].return_value = {}
        self.mocks["piste_completeness"].return_value = {}
        self.mocks["update_description"].return_value = True

    def messages_of(self, response):
        return [str(m) for m in get_messages(response.wsgi_request)]


class SyncStravaTests(ViewBase):
    def post(self, client=None):
        return (client or self.client).post(reverse("sync_strava"))

    def test_second_sync_in_same_window_is_refused(self):
        first = self.post()
        self.assertRedirects(first, reverse("home"), fetch_redirect_response=False)
        second = self.post()
        self.assertRedirects(second, reverse("home"), fetch_redirect_response=False)
        self.assertEqual(self.mocks["sync_task"].delay.call_count, 1)
        message = self.messages_of(second)[-1]
        self.assertIn("You synced with Strava recently", message)
        self.assertIn("about 7 minutes", message)

    def test_next_window_is_allowed_again(self):
        self.post()
        self.at(WINDOW)
        self.post()
        self.assertEqual(self.mocks["sync_task"].delay.call_count, 2)

    def test_eleventh_sync_of_the_day_is_refused(self):
        for i in range(10):
            self.at(i * WINDOW)
            self.post()
        self.assertEqual(self.mocks["sync_task"].delay.call_count, 10)
        self.at(10 * WINDOW)
        response = self.post()
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)
        self.assertEqual(self.mocks["sync_task"].delay.call_count, 10)
        self.assertIn("You synced with Strava recently", self.messages_of(response)[-1])

    def test_refused_attempts_use_no_allowance(self):
        for _ in range(5):
            self.post()
        self.assertEqual(self.mocks["sync_task"].delay.call_count, 1)
        self.assertEqual(cache.get(rl_key("strava_sync", self.user, WINDOW)), 1)
        self.assertEqual(cache.get(rl_key("strava_sync", self.user, DAY)), 1)

    def test_broker_failure_refunds_the_allowance(self):
        self.mocks["sync_task"].delay.side_effect = Exception("broker down")
        response = self.post()
        self.assertIn("Could not start", self.messages_of(response)[-1])
        self.mocks["sync_task"].delay.side_effect = None
        self.post()
        self.assertEqual(self.mocks["sync_task"].delay.call_count, 2)
        self.assertEqual(cache.get(rl_key("strava_sync", self.user, DAY)), 1)

    def test_users_have_separate_allowances(self):
        other = User.objects.create_user("other", "other@example.com", "pw")
        UserProfile.objects.create(user=other, profile_confirmed=True, is_premium=True)
        SocialAccount.objects.create(user=other, provider="strava", uid="strava-other")
        self.post()
        self.client.force_login(other)
        self.post()
        self.assertEqual(self.mocks["sync_task"].delay.call_count, 2)

    def test_staff_are_not_throttled(self):
        self.client.force_login(self.staff)
        for _ in range(12):
            self.post()
        self.assertEqual(self.mocks["sync_task"].delay.call_count, 12)


class ReprocessTests(ViewBase):
    def setUp(self):
        super().setUp()
        self.activities = [make_activity(self.user, WHEN, 2000 + i) for i in range(12)]

    def post(self, activity):
        return self.client.post(reverse("reprocess_activity", args=[activity.id]))

    def dedup_key(self, activity):
        return f"zz-reprocess:{self.user.id}:{activity.id}"

    def test_module_level_tracking_is_gone(self):
        from activities.views import sync

        self.assertFalse(hasattr(sync, "_reprocessing_activities"))
        self.assertFalse(hasattr(sync, "_clean_completed_reprocessing_tasks"))

    def test_second_post_is_already_queued_via_cache(self):
        activity = self.activities[0]
        self.post(activity)
        response = self.post(activity)
        self.assertEqual(self.mocks["parse_activity"].call_count, 1)
        self.assertIn("already queued", self.messages_of(response)[-1])
        # Only the first POST used allowance.
        self.assertEqual(cache.get(rl_key("strava_reprocess", self.user, HOUR)), 1)

        cache.delete(self.dedup_key(activity))  # the key expired
        self.post(activity)
        self.assertEqual(self.mocks["parse_activity"].call_count, 2)

    def test_eleventh_distinct_reprocess_in_the_hour_is_refused(self):
        for activity in self.activities[:10]:
            self.post(activity)
        self.assertEqual(self.mocks["parse_activity"].call_count, 10)
        eleventh = self.activities[10]
        response = self.post(eleventh)
        self.assertRedirects(response, reverse("activity_detail", args=[eleventh.id]), fetch_redirect_response=False)
        self.assertEqual(self.mocks["parse_activity"].call_count, 10)
        self.assertIn("reprocessed several activities recently", self.messages_of(response)[-1])
        self.assertIsNone(cache.get(self.dedup_key(eleventh)))
        self.assertIsNotNone(cache.get(self.dedup_key(self.activities[0])))

        # Once the window moves on the same activity is not blocked as "already queued".
        self.at(HOUR)
        self.post(eleventh)
        self.assertEqual(self.mocks["parse_activity"].call_count, 11)

    def test_dedup_cache_error_fails_open_and_releases_nothing(self):
        activity = self.activities[0]
        with mock.patch("django.core.cache.backends.db.DatabaseCache.add", side_effect=DatabaseError("boom")):
            with mock.patch("django.core.cache.backends.db.DatabaseCache.delete") as delete:
                self.mocks["parse_activity"].side_effect = Exception("broker down")
                response = self.post(activity)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.mocks["parse_activity"].call_count, 1)
        # Not acquired by this request, so it is not released (the failing throttle bump also fails open).
        delete.assert_not_called()

    def test_failing_cleanup_does_not_turn_the_response_into_a_500(self):
        activity = self.activities[0]
        self.mocks["parse_activity"].side_effect = Exception("broker down")
        with mock.patch("django.core.cache.backends.db.DatabaseCache.delete", side_effect=DatabaseError("boom")):
            response = self.post(activity)
        self.assertEqual(response.status_code, 302)
        self.assertIn("Failed to queue", self.messages_of(response)[-1])

    def test_throttle_refusal_does_not_release_a_key_it_did_not_acquire(self):
        for activity in self.activities[:10]:
            self.post(activity)
        activity = self.activities[10]
        with mock.patch("django.core.cache.backends.db.DatabaseCache.delete", side_effect=DatabaseError("boom")):
            response = self.post(activity)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.mocks["parse_activity"].call_count, 10)

    def test_queue_failure_releases_key_and_allowance(self):
        activity = self.activities[0]
        self.mocks["parse_activity"].side_effect = Exception("broker down")
        self.post(activity)
        self.assertIsNone(cache.get(self.dedup_key(activity)))
        self.assertEqual(cache.get(rl_key("strava_reprocess", self.user, HOUR)), None)

    def test_other_users_activity_is_404_and_uses_nothing(self):
        other = User.objects.create_user("other", "other@example.com", "pw")
        foreign = make_activity(other, WHEN, 9999)
        self.assertEqual(self.post(foreign).status_code, 404)
        self.assertIsNone(cache.get(rl_key("strava_reprocess", self.user, HOUR)))

    def test_staff_are_not_throttled(self):
        self.client.force_login(self.staff)
        mine = [make_activity(self.staff, WHEN, 5000 + i) for i in range(12)]
        for activity in mine:
            self.post(activity)
        self.assertEqual(self.mocks["parse_activity"].call_count, 12)


class DescriptionApiTests(ViewBase):
    def setUp(self):
        super().setUp()
        self.activity = make_activity(self.user, WHEN, 3001)
        Activity.objects.filter(pk=self.activity.pk).update(manually_modified=True)
        self.url = reverse("update_strava_description_api", args=[self.activity.id])

    def test_eleventh_call_in_an_hour_returns_429_and_skips_strava(self):
        for _ in range(10):
            self.assertEqual(self.client.post(self.url).status_code, 200)
        self.assertEqual(self.mocks["update_description"].call_count, 10)
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, 429)
        self.assertIn("Too many requests", response.json()["error"])
        self.assertEqual(response["Retry-After"], str(HOUR - 180))
        self.assertEqual(self.mocks["update_description"].call_count, 10)

    def test_validation_failures_use_no_allowance(self):
        Activity.objects.filter(pk=self.activity.pk).update(manually_modified=False)
        self.assertEqual(self.client.post(self.url).status_code, 400)
        self.assertIsNone(cache.get(rl_key("strava_description", self.user, HOUR)))

    def test_staff_are_not_throttled(self):
        self.client.force_login(self.staff)
        activity = make_activity(self.staff, WHEN, 3002)
        Activity.objects.filter(pk=activity.pk).update(manually_modified=True)
        url = reverse("update_strava_description_api", args=[activity.id])
        for _ in range(12):
            self.assertEqual(self.client.post(url).status_code, 200)
        self.assertEqual(self.mocks["update_description"].call_count, 12)


class CompletenessReloadTests(ViewBase):
    AJAX = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}

    def setUp(self):
        super().setUp()
        from osm.models import SkiArea

        self.area = SkiArea.objects.create(osm_id=424242, name="Test Area")
        self.lift_url = reverse("reload_ski_area_completeness", args=[self.area.id])
        self.piste_url = reverse("reload_ski_area_piste_completeness", args=[self.area.id])

    def test_seventh_call_across_both_views_returns_429(self):
        urls = [self.lift_url, self.piste_url] * 3
        for url in urls:
            self.assertEqual(self.client.get(url, **self.AJAX).status_code, 200)
        self.assertEqual(self.mocks["lift_completeness"].call_count, 3)
        self.assertEqual(self.mocks["piste_completeness"].call_count, 3)

        for url in (self.lift_url, self.piste_url):
            response = self.client.get(url, **self.AJAX)
            self.assertEqual(response.status_code, 429)
            body = response.json()
            self.assertIs(body["success"], False)
            self.assertIn("Too many requests", body["error"])
            self.assertEqual(response["Retry-After"], str(7 * 60))
        self.assertEqual(self.mocks["lift_completeness"].call_count, 3)
        self.assertEqual(self.mocks["piste_completeness"].call_count, 3)

    def test_requests_without_ajax_header_use_no_allowance(self):
        self.assertEqual(self.client.get(self.lift_url).status_code, 400)
        self.assertIsNone(cache.get(rl_key("completeness_reload", self.user, WINDOW)))

    def test_next_window_is_allowed_again(self):
        for _ in range(6):
            self.client.get(self.lift_url, **self.AJAX)
        self.assertEqual(self.client.get(self.lift_url, **self.AJAX).status_code, 429)
        self.at(WINDOW)
        self.assertEqual(self.client.get(self.lift_url, **self.AJAX).status_code, 200)

    def test_staff_are_not_throttled(self):
        self.client.force_login(self.staff)
        for _ in range(10):
            self.assertEqual(self.client.get(self.piste_url, **self.AJAX).status_code, 200)


class ShareImageTests(ViewBase):
    SEASON = "2025-2026"
    GENERATORS = {
        "activity_image": "activities.utils.image_generator.generate_activity_share_image_bytes",
        "season_image": "activities.utils.image_generator.generate_season_share_image_bytes",
    }
    ERROR_BODY = b"Error generating share image. Please try again later."

    def setUp(self):
        super().setUp()
        for name, target in self.GENERATORS.items():
            patcher = mock.patch(target, side_effect=lambda *args, **kwargs: BytesIO(b"png"))
            self.mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)
        self.activity = make_activity(self.user, WHEN, 4001)

    def activity_image(self, activity=None):
        return self.client.get(reverse("generate_share_image", args=[(activity or self.activity).id]))

    def season_image(self):
        return self.client.get(reverse("generate_season_share_image", args=[self.SEASON]))

    def use_up_allowance(self):
        for _ in range(10):
            self.assertEqual(self.activity_image().status_code, 200)

    def assert_denied(self, response):
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response["Content-Type"], "text/plain")
        self.assertEqual(response["Retry-After"], str(7 * 60))
        self.assertEqual(response.content, b"Too many requests. Please try again in about 7 minutes.")

    def test_eleventh_activity_image_is_refused_without_rendering(self):
        self.use_up_allowance()
        self.assert_denied(self.activity_image())
        self.assertEqual(self.mocks["activity_image"].call_count, 10)

    def test_next_window_is_allowed_again(self):
        self.use_up_allowance()
        self.at(WINDOW)
        self.assertEqual(self.activity_image().status_code, 200)

    def test_both_views_share_the_counter(self):
        for _ in range(5):
            self.assertEqual(self.activity_image().status_code, 200)
            self.assertEqual(self.season_image().status_code, 200)
        self.assert_denied(self.activity_image())
        self.assert_denied(self.season_image())
        self.assertEqual(self.mocks["activity_image"].call_count, 5)
        self.assertEqual(self.mocks["season_image"].call_count, 5)

    def test_denied_season_request_runs_no_aggregate(self):
        self.use_up_allowance()
        with mock.patch("activities.views.insights.get_user_activities_base_query") as base_query:
            self.assert_denied(self.season_image())
        base_query.assert_not_called()
        self.mocks["season_image"].assert_not_called()

    def test_generator_error_returns_500_refunds_and_logs_only_the_type(self):
        cases = [
            ("activity_image", self.activity_image, "activities.views.activity"),
            ("season_image", self.season_image, "activities.views.insights"),
        ]
        for name, request, logger_name in cases:
            with self.subTest(name):
                self.mocks[name].side_effect = ValueError("secret detail")
                with self.assertLogs(logger_name, level="ERROR") as logs:
                    response = request()
                self.assertEqual(response.status_code, 500)
                self.assertEqual(response.content, self.ERROR_BODY)
                self.assertIn("ValueError", logs.output[0])
                self.assertNotIn("secret detail", "".join(logs.output))
                self.assertIsNone(cache.get(rl_key("share_image", self.user, WINDOW)))
                self.assertIsNone(cache.get(rl_key("share_image", self.user, DAY)))

    def test_requests_that_render_nothing_use_no_allowance(self):
        other = User.objects.create_user("other", "other@example.com", "pw")
        foreign = make_activity(other, WHEN, 4002)
        self.assertEqual(self.activity_image(foreign).status_code, 404)
        self.assertEqual(self.client.get(reverse("generate_season_share_image", args=["2025-2030"])).status_code, 404)
        self.assertIsNone(cache.get(rl_key("share_image", self.user, WINDOW)))

    def test_other_users_are_unaffected(self):
        self.use_up_allowance()
        other = User.objects.create_user("other", "other@example.com", "pw")
        UserProfile.objects.create(user=other, profile_confirmed=True, is_premium=True)
        SocialAccount.objects.create(user=other, provider="strava", uid="strava-other")
        activity = make_activity(other, WHEN, 4003)
        self.client.force_login(other)
        self.assertEqual(self.activity_image(activity).status_code, 200)
        self.assertEqual(self.season_image().status_code, 200)

    def test_staff_are_not_throttled(self):
        self.client.force_login(self.staff)
        activity = make_activity(self.staff, WHEN, 4004)
        for _ in range(12):
            self.assertEqual(self.activity_image(activity).status_code, 200)
            self.assertEqual(self.season_image().status_code, 200)
