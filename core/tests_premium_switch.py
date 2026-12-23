"""PREMIUM_ENABLED: off gives every signed-in user every feature and closes the webhook; on keeps the paid tier."""

import json
from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone
from unittest import mock

from django.contrib.auth.models import AnonymousUser, User
from django.core.cache import cache
from django.core.handlers.base import BaseHandler
from django.core.handlers.wsgi import WSGIRequest
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from djmoney.money import Money
from PIL import ImageDraw

from activities.tests.helpers import make_activity
from core.models import UserProfile
from core.premium import grant_premium, is_premium_user
from core.tasks import send_premium_expiry_reminders
from core.test_buymeacoffee_webhook import load, sign
from core.tests_body_limit import ExplodingInput
from cost.models import SeasonPass
from osm.models import SkiArea, Way

OFF = override_settings(PREMIUM_ENABLED=False)
ON = override_settings(PREMIUM_ENABLED=True)

TODAY = date(2026, 2, 15)  # season 2025-2026 (default 1 July start)
CURRENT = "2025-2026"
PAST = "2024-2025"
MALFORMED = ("abc", "2025", "2025-2027")
AJAX = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
WEBHOOK = "/webhooks/buymeacoffee/"
SECRET = "test-secret"
SUPPORT = "https://support.example.test/slopelog"
DEFAULT_SUPPORT = "https://buymeacoffee.com/slopelog"
PREMIUM_FIELDS = [f.attname for f in UserProfile._meta.fields if "premium" in f.name]


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.free = User.objects.create_user("free", "free@example.test", "pw")
        UserProfile.objects.create(user=cls.free, profile_confirmed=True)
        cls.paid = User.objects.create_user("paid", "paid@example.test", "pw")
        UserProfile.objects.create(user=cls.paid, profile_confirmed=True)
        grant_premium(cls.paid, source="test")
        cls.area = SkiArea.objects.create(osm_id=1, name="Test Area")
        cls.area.ways.add(Way.objects.create(osm_id=100))
        for n, user in enumerate((cls.free, cls.paid)):
            for offset, year in enumerate((2026, 2025)):
                make_activity(user, datetime(year, 2, 1, 10, tzinfo=dt_timezone.utc), 10 * n + offset + 1)
        cls.season_pass = SeasonPass.objects.create(
            user=cls.free,
            skiarea=cls.area,
            price=Money(100, "CHF"),
            valid_from=date(2025, 11, 1),
            valid_until=date(2026, 4, 30),
        )

    def setUp(self):
        cache.clear()
        patcher = mock.patch("activities.utils.seasons.timezone.localdate", return_value=TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(self.free)

    def past_season_urls(self):
        return [
            "/activities/insights/",
            f"/activities/insights/{PAST}/",
            f"/activities/lift-insights/{PAST}/",
            f"/activities/piste-insights/{PAST}/",
            f"/activities/liftrides/{PAST}",
            f"/activities/ski-area-completeness/all/{PAST}/",
            f"/activities/ski-area-piste-completeness/all/{PAST}/",
            f"/activities/ski-area-completeness/{self.area.id}/{PAST}/",
            f"/activities/ski-area-piste-completeness/{self.area.id}/{PAST}/",
        ]

    def cost_urls(self):
        return ["/cost/", reverse("season_pass_detail", args=[self.season_pass.id])]

    def refresh_urls(self):
        return [
            reverse(name, args=[self.area.id])
            for name in ("reload_ski_area_completeness", "reload_ski_area_piste_completeness")
        ]


@OFF
class OffAccessTests(Base):
    def test_free_user_opens_past_and_all_seasons_and_cost(self):
        for url in self.past_season_urls() + self.cost_urls():
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.get("/activities/insights/")
        self.assertTrue(response.context["is_all_seasons"])
        self.assertEqual(response.context["overall_stats"]["total_activities"], 2)

    def test_apis(self):
        self.assertEqual(self.client.get("/api/season-stats/?season=previous", **AJAX).status_code, 200)
        for url in self.refresh_urls():
            self.assertEqual(self.client.get(url, {"season": PAST}, **AJAX).status_code, 200)
        response = self.client.delete(f"/api/season-pass/{self.season_pass.pk}/")
        self.assertLess(response.status_code, 300)

    def test_share_image(self):
        response = self.client.get(f"/activities/insights/{PAST}/share-image/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/png")

    def test_user_without_profile_has_access_and_anonymous_does_not(self):
        user = User.objects.create_user("noprofile", "np@example.test", "pw")
        self.assertTrue(is_premium_user(user))
        self.assertFalse(is_premium_user(AnonymousUser()))

    def test_premium_page_redirects_home(self):
        for user in (self.free, self.paid):
            self.client.force_login(user)
            self.assertRedirects(self.client.get("/premium/"), reverse("home"), fetch_redirect_response=False)


class MalformedSeasonTests(Base):
    def test_both_values(self):
        for enabled in (False, True):
            for user in (self.free, self.paid):
                self.client.force_login(user)
                for season in MALFORMED:
                    with self.subTest(enabled=enabled, user=user.username, season=season):
                        with override_settings(PREMIUM_ENABLED=enabled):
                            cache.clear()
                            for url in (
                                f"/activities/insights/{season}/",
                                f"/activities/lift-insights/{season}/",
                                f"/activities/liftrides/{season}",
                            ):
                                self.assertEqual(self.client.get(url).status_code, 404, url)
                            # A free user with premium on is turned away from the share image before the season
                            gated = enabled and user == self.free
                            share = self.client.get(f"/activities/insights/{season}/share-image/")
                            self.assertEqual(share.status_code, 302 if gated else 404)
                            for url in self.refresh_urls():
                                response = self.client.get(url, {"season": season}, **AJAX)
                                self.assertEqual(response.status_code, 403 if gated else 400, url)
                                self.assertIn("error", response.json())

    def test_empty_season_is_not_rejected(self):
        for enabled in (False, True):
            self.client.force_login(self.paid)
            with override_settings(PREMIUM_ENABLED=enabled):
                for url in self.refresh_urls():
                    self.assertEqual(self.client.get(url, {"season": ""}, **AJAX).status_code, 200)


@override_settings(SUPPORT_URL=SUPPORT)
class PageTextTests(Base):
    def pages(self):
        return [
            "/home/",
            "/activities/",
            "/activities/insights/",
            f"/activities/insights/{CURRENT}/",
            "/activities/lift-insights/",
            "/activities/piste-insights/",
            "/accounts/profile/",
            *self.cost_urls(),
            "/privacy/",
            "/terms/",
        ]

    @OFF
    def test_off_no_page_says_premium(self):
        for user in (self.free, self.paid, None):
            if user:
                self.client.force_login(user)
                urls = self.pages()
            else:
                self.client.logout()
                urls = ["/privacy/", "/terms/"]
            for url in urls:
                if user == self.paid and url.startswith("/cost/season_pass_detail"):
                    continue  # the pass is the free user's
                with self.subTest(url=url, user=user and user.username):
                    response = self.client.get(url)
                    self.assertEqual(response.status_code, 200)
                    self.assertNotIn("premium", response.content.decode().lower())

    @OFF
    def test_off_sidebar_footer_and_home_use_the_support_url(self):
        html = self.client.get("/home/").content.decode()
        self.assertIn('data-label="Support Slopelog"', html)
        self.assertNotIn("Go Premium", html)
        self.assertNotIn(DEFAULT_SUPPORT, html)
        self.assertGreaterEqual(html.count(f'href="{SUPPORT}"'), 4)  # sidebar, footer twice, home

    def test_empty_support_url_hides_the_links(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled), override_settings(PREMIUM_ENABLED=enabled, SUPPORT_URL=""):
                html = self.client.get("/home/").content.decode()
                for text in ("Support Slopelog", "Buy Me a Coffee", DEFAULT_SUPPORT):
                    self.assertNotIn(text, html)

    @OFF
    def test_off_profile_states_the_import_limit_unless_membership_is_active(self):
        line = "Strava history import covers the last 365 days."
        self.assertContains(self.client.get("/accounts/profile/"), line)
        self.client.force_login(self.paid)
        self.assertNotContains(self.client.get("/accounts/profile/"), line)

    @ON
    def test_on_prompts(self):
        html = self.client.get("/home/").content.decode()
        self.assertIn("Go Premium", html)
        self.assertNotIn('data-label="Support Slopelog"', html)
        self.assertGreaterEqual(html.count(f'href="{SUPPORT}"'), 3)  # footer twice, home
        self.assertContains(self.client.get("/accounts/profile/"), "Upgrade to Premium")
        self.client.force_login(self.paid)
        self.assertNotIn("Go Premium", self.client.get("/home/").content.decode())


class ShareImageTextTests(Base):
    def drawn_strings(self):
        self.client.force_login(self.paid)
        with mock.patch.object(ImageDraw.ImageDraw, "text", autospec=True, side_effect=ImageDraw.ImageDraw.text) as spy:
            response = self.client.get(f"/activities/insights/{CURRENT}/share-image/")
        self.assertEqual(response.status_code, 200)
        return [str(c.args[2] if len(c.args) > 2 else c.kwargs["text"]) for c in spy.call_args_list]

    @OFF
    def test_off(self):
        strings = self.drawn_strings()
        self.assertIn("✦  Season Summary  ✦", strings)
        self.assertFalse([s for s in strings if "premium" in s.lower()])

    @ON
    def test_on(self):
        self.assertIn("✦  Premium Season Summary  ✦", self.drawn_strings())


class OnGateTests(Base):
    @ON
    def test_free_user_is_gated(self):
        for url in self.past_season_urls()[1:] + self.cost_urls():
            with self.subTest(url=url):
                self.assertRedirects(self.client.get(url), reverse("premium_info"), fetch_redirect_response=False)
        self.assertEqual(self.client.get("/api/season-stats/?season=previous", **AJAX).status_code, 403)
        self.assertEqual(self.client.delete(f"/api/season-pass/{self.season_pass.pk}/").status_code, 403)
        self.assertEqual(self.client.get("/premium/").status_code, 200)

    def test_switching_writes_no_premium_field(self):
        def snapshot():
            return list(UserProfile.objects.order_by("pk").values_list(*PREMIUM_FIELDS))

        before = snapshot()
        for enabled in (False, True, False):
            with override_settings(PREMIUM_ENABLED=enabled):
                for user in (self.free, self.paid):
                    self.client.force_login(user)
                    for url in ("/home/", "/accounts/profile/", "/premium/", f"/activities/insights/{PAST}/", "/cost/"):
                        self.client.get(url)
                send_premium_expiry_reminders()
        self.assertEqual(snapshot(), before)


@override_settings(BUYMEACOFFEE_WEBHOOK_SECRET=SECRET)
class WebhookSwitchTests(Base):
    def request(self):
        body = json.dumps(load("donation_created.json")).encode()
        environ = (
            RequestFactory()
            .post(
                WEBHOOK,
                body,
                content_type="application/json",
                HTTP_X_SIGNATURE_SHA256=sign(body, SECRET),
            )
            .environ
        )
        environ["wsgi.input"] = ExplodingInput()
        return WSGIRequest(environ)

    def handler(self):
        handler = BaseHandler()
        handler.load_middleware()
        return handler

    @OFF
    def test_off_is_404_without_reading_the_body_or_logging(self):
        handler = self.handler()
        before = list(UserProfile.objects.order_by("pk").values_list(*PREMIUM_FIELDS))
        with self.assertNoLogs("core", level="DEBUG"):
            response = handler.get_response(self.request())
        self.assertEqual(response.status_code, 404)
        self.assertEqual(list(UserProfile.objects.order_by("pk").values_list(*PREMIUM_FIELDS)), before)

    @OFF
    def test_off_is_404_for_any_method(self):
        for method in ("get", "put", "delete"):
            self.assertEqual(getattr(self.client, method)(WEBHOOK).status_code, 404, method)

    @ON
    def test_on_reads_the_body(self):
        from core.views import buymeacoffee_webhook

        with self.assertRaisesMessage(AssertionError, "body was read"):
            buymeacoffee_webhook(self.request())

    @ON
    def test_on_rejects_other_methods(self):
        self.assertEqual(self.client.get(WEBHOOK).status_code, 405)


class ReminderSwitchTests(TestCase):
    def setUp(self):
        user = User.objects.create_user("expiring", "expiring@example.test", "pw")
        self.profile = UserProfile.objects.create(
            user=user, is_premium=True, premium_expires_at=timezone.now() + timedelta(days=5)
        )

    @OFF
    def test_off_does_nothing(self):
        with mock.patch("core.tasks.send_email_async.delay") as delay, self.assertNumQueries(0):
            send_premium_expiry_reminders()
        delay.assert_not_called()
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.premium_expiry_30d_notified)
        self.assertFalse(self.profile.premium_expiry_7d_notified)

    @ON
    def test_on_sends_and_marks(self):
        with mock.patch("core.tasks.send_email_async.delay") as delay:
            send_premium_expiry_reminders()
        self.assertEqual(delay.call_count, 2)
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.premium_expiry_30d_notified)
        self.assertTrue(self.profile.premium_expiry_7d_notified)
