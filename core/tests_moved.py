"""Old addresses lead to the new client, and the client's lead back (core/moved.py)."""

from pathlib import Path
from unittest import mock

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialApp
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import URLPattern, URLResolver, get_resolver, reverse
from django.utils.crypto import get_random_string

from activities.models import Activity, IgnoredSource
from activities.tests.test_account_deletion_speed import seed
from core import client_shell, moved
from core.models import UserProfile
from core.new_client import ALL, client_enabled_for, parse_user_ids

SOURCE = Path(client_shell.__file__).resolve().parent.parent / "web" / "index.html"

# Every URL name that is not in moved.NEW, and the unnamed ones by their route. A new URL goes into one of the two
STAYS = {
    # Signing in and the server's account pages
    *("account_login account_logout account_inactive account_signup account_reauthenticate account_email".split()),
    *("account_request_reauthentication_code account_confirm_reauthentication_code".split()),
    *("account_email_verification_sent account_change_password account_set_password account_reset_password".split()),
    *("account_confirm_login_code account_confirm_email account_reset_password_from_key_done".split()),
    *("account_reset_password_from_key account_reset_password_done account_delete data_export strava-unlink".split()),
    *("socialaccount_login_cancelled socialaccount_login_error socialaccount_signup".split()),
    *("social/login/cancelled/ social/login/error/ social/signup/ social/connections/".split()),
    *("mfa_index mfa_authenticate mfa_reauthenticate mfa_activate_totp mfa_deactivate_totp".split()),
    *("mfa_view_recovery_codes mfa_generate_recovery_codes mfa_download_recovery_codes".split()),
    "socialaccount_connections",  # closed: it leads to strava-connection
    # Addresses known outside
    *("strava_login strava_callback strava_webhook strava_webhook_retired strava_webhook_subscribe".split()),
    "polar_callback",
    *("buymeacoffee_webhook summary_email_unsubscribe".split()),
    # Public
    *("coverage coverage_passes season_pass_calculator privacy_policy terms_of_service premium_info".split()),
    # Staff and debugging
    *("membership_admin usage_admin init_networks sync_strava_admin sync_strava_all reprocess_all reset_all".split()),
    *("activity_map_view activity_map activity_profiling_dashboard activity_profiling_detail corrections_csv".split()),
    *("sync_osm sync-osm-api sync-osm-file assign_network update_segments update_piste_geometry".split()),
    *("create_aerialway_stations skiarea_network_upload map segment_map".split()),
    # Goes on to activity_detail, so ends in the client
    "activity_detail_strava",
    # Downloads
    *("generate_share_image generate_season_share_image".split()),
    *("data_export_delete data_export_part data_export_files data_export_polar".split()),
    # Data and actions of pages that are open already
    *("upload_known upload_file upload_status upload_cancel upload_remove sync_strava sync_status".split()),
    *("restore_deleted_activity reprocess_activity skiarea-autocomplete skiarea-autocomplete2".split()),
    *("skiarea-autocomplete3 activity_completeness_api activity_completeness_batch_api".split()),
    *("activity_piste_completeness_api activity_piste_completeness_batch_api activity_api".split()),
    *("reload_ski_area_completeness reload_ski_area_piste_completeness update_strava_description_api".split()),
    *("season_stats_api toggle_dark_mode detect_timezone lift_ride_api piste_ride_api season_pass_api".split()),
    "delete_season_pass",
    # No equivalent yet
    *("rename_trip recluster_trips".split()),
    # The client, its files and the way back
    *("service_worker web_manifest client_worker client_manifest client_share client_shell".split()),
    *("old_app old_app_off".split()),
}

# Old URL name, its values, the client's address
ROWS = [
    ("landing", [], "/app/"),
    ("home", [], "/app/"),
    ("activity_list", [], "/app/"),
    ("activity_detail", [7], "/app/days/7"),
    ("activity_upload", [], "/app/import"),
    ("trip_list", [], "/app/trips"),
    ("trip_detail", [5], "/app/trips/5"),
    ("skiarea_detail", [3], "/app/areas/3"),
    ("skiarea_detail_season", [3, "2025-2026"], "/app/areas/3"),
    ("ski_area_completeness_detail", [3], "/app/areas/3"),
    ("ski_area_completeness_detail_season", [3, "2025-2026"], "/app/areas/3"),
    ("ski_area_piste_completeness_detail", [3], "/app/areas/3"),
    ("ski_area_piste_completeness_detail_season", [3, "2025-2026"], "/app/areas/3"),
    ("ski_area_completeness_all", [], "/app/areas"),
    ("ski_area_completeness_all_season", ["2025-2026"], "/app/areas"),
    ("ski_area_piste_completeness_all", [], "/app/areas"),
    ("ski_area_piste_completeness_all_season", ["2025-2026"], "/app/areas"),
    ("activity_insights", [], "/app/areas?from=statistics"),
    ("activity_insights_season", ["2025-2026"], "/app/areas?from=statistics"),
    ("lift_insights", [], "/app/areas?from=statistics"),
    ("lift_insights_season", ["2025-2026"], "/app/areas?from=statistics"),
    ("piste_insights", [], "/app/areas?from=statistics"),
    ("piste_insights_season", ["2025-2026"], "/app/areas?from=statistics"),
    ("lift_ride_list", [], "/app/areas?from=statistics"),
    ("lift_ride_list_season_all", [], "/app/areas?from=statistics"),
    ("lift_ride_list_all", [], "/app/areas?from=statistics"),
    ("lift_ride_list_year", [2025], "/app/areas?from=statistics"),
    ("lift_ride_list_season", ["2025-2026"], "/app/areas?from=statistics"),
    ("cost", [], "/app/passes"),
    ("cost_home", [], "/app/passes"),
    ("season_pass_detail", [4], "/app/passes/4"),
    ("profile_management", [], "/app/settings"),
    ("strava-connection", [], "/app/settings/strava"),
]

# The client's address, the old URL name it leads back to and its values
BACK = [
    ("/app/days/7", "activity_detail", [7]),
    ("/app/days/7/fix", "activity_detail", [7]),
    ("/app/areas", "ski_area_completeness_all", []),
    ("/app/areas/3", "ski_area_completeness_detail", [3]),
    ("/app/areas/3/days", "ski_area_completeness_detail", [3]),
    ("/app/areas/3/lifts/9", "ski_area_completeness_detail", [3]),
    ("/app/areas/3/pistes/9/", "ski_area_completeness_detail", [3]),
    ("/app/passes", "cost", []),
    ("/app/passes/new", "cost", []),
    ("/app/passes/without", "cost", []),
    ("/app/passes/compare?season=2025-2026", "cost", []),
    ("/app/passes/4", "season_pass_detail", [4]),
    ("/app/passes/4/edit", "season_pass_detail", [4]),
    ("/app/import?shared=0", "activity_upload", []),
    ("/app/trips", "trip_list", []),
    ("/app/trips/", "trip_list", []),
    ("/app/trips/5", "trip_detail", [5]),
    ("/app/settings", "profile_management", []),
    ("/app/settings/strava", "strava-connection", []),
    ("/app/settings/deleted-days", "strava-connection", []),
    ("/app/", "home", []),
    ("/app/next", "home", []),
    ("/app/more", "home", []),
    ("/app/feedback", "home", []),
    ("/app/nope?next=https://example.com", "home", []),
    ("/app/days/1234567890123456", "home", []),
    ("/app/days/x", "home", []),
    ("/app/days/%D9%A1", "home", []),
    ("/app//example.com", "home", []),
]


def names(patterns, prefix=""):
    """(name, or the route of an unnamed one) of every URL but the admin's, the API's and the profiler's."""
    for pattern in patterns:
        route = str(pattern.pattern)
        if isinstance(pattern, URLResolver):
            if pattern.namespace not in ("admin", "silk") and not route.startswith("^api/v1"):
                yield from names(pattern.url_patterns, prefix + route)
        elif isinstance(pattern, URLPattern):
            yield pattern.name or (prefix + route).removeprefix("accounts/")


@override_settings(NEW_CLIENT_ENABLED=True)
class Base(TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(client_shell, "INDEX", SOURCE))
        SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        self.password = get_random_string(20)
        self.user = seed("skier", 1, 1)
        self.user.set_password(self.password)
        self.user.save()
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True, primary=True)
        UserProfile.objects.update_or_create(user=self.user, defaults={"profile_confirmed": True})
        self.listed([self.user.pk])

    def listed(self, ids):
        self.enterContext(override_settings(NEW_CLIENT_USER_IDS=frozenset(ids)))

    def choose_old_app(self):
        self.client.cookies[moved.OLD_APP_COOKIE] = "1"

    def assert_moved(self, response, address):
        self.assertEqual((response.status_code, response.get("Location")), (302, address))
        self.assertEqual(response["Cache-Control"], "no-store")


class SortedTests(Base):
    def test_every_url_is_sorted(self):
        found = set(names(get_resolver().url_patterns))
        self.assertEqual(found - set(moved.NEW) - STAYS, set(), "add it to core/moved.py or to STAYS")
        self.assertEqual((set(moved.NEW) | STAYS) - found, set(), "no such URL")
        self.assertEqual(set(moved.NEW) & STAYS, set())

    def test_the_rows_are_the_whole_map(self):
        self.assertEqual(sorted(name for name, _, _ in ROWS), sorted(moved.NEW))


class ThereTests(Base):
    def test_with_the_client_every_old_address_leads_there(self):
        self.client.force_login(self.user)
        for name, values, address in ROWS:
            with self.subTest(name):
                path = reverse(name, args=values)
                self.assert_moved(self.client.get(f"{path}?page=2&next=/x"), address)
                self.assert_moved(self.client.head(path), address)

    def test_without_the_client_the_old_view_answers(self):
        self.listed([])
        self.client.force_login(self.user)
        for name, values, _ in ROWS:
            with self.subTest(name):
                response = self.client.get(reverse(name, args=values))
                self.assertNotIn("/app/", response.get("Location", ""))

    def test_signed_out_signs_in_and_comes_back(self):
        for name, values, address in ROWS:
            if name == "landing":
                self.assertEqual(self.client.get("/").status_code, 200)
                continue
            with self.subTest(name):
                path = reverse(name, args=values)
                response = self.client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response["Location"], f"/accounts/login/?next={path}")
                self.client.force_login(self.user)
                self.assert_moved(self.client.get(path), address)
                self.client.logout()

    def test_post_is_answered_as_before(self):
        self.client.force_login(self.user)
        for name, values in (("profile_management", []), ("cost", []), ("activity_upload", [])):
            with self.subTest(name):
                response = self.client.post(reverse(name, args=values), {})
                self.assertNotIn("/app/", response.get("Location", ""))

    def test_a_number_too_long_for_an_id_is_not_passed_on(self):
        self.client.force_login(self.user)
        response = self.client.get("/activities/1234567890123456/")
        self.assertEqual(response.status_code, 404)

    def test_the_closed_page_of_connected_accounts(self):
        self.client = self.client_class(enforce_csrf_checks=True)
        self.client.force_login(self.user)
        for response in (
            self.client.get("/accounts/3rdparty/"),
            self.client.post("/accounts/3rdparty/", {"account": 1}),
        ):
            self.assert_moved(response, reverse("strava-connection"))

    def test_other_pages_stay(self):
        self.client.force_login(self.user)
        for name in ("coverage", "privacy_policy", "terms_of_service", "account_email"):
            with self.subTest(name):
                self.assertNotIn("/app/", self.client.get(reverse(name)).get("Location", ""))


class BackTests(Base):
    def assert_back(self):
        for path, name, values in BACK:
            with self.subTest(path):
                self.assert_moved(self.client.get(path), reverse(name, args=values))

    def test_unlisted_user(self):
        self.listed([])
        self.client.force_login(self.user)
        self.assert_back()

    def test_client_switched_off(self):
        self.client.force_login(self.user)
        with override_settings(NEW_CLIENT_ENABLED=False):
            self.assert_back()

    def test_browser_with_the_old_app(self):
        self.client.force_login(self.user)
        self.choose_old_app()
        self.assert_back()

    def test_with_the_client_the_client_answers(self):
        self.client.force_login(self.user)
        for path, _, _ in BACK:
            with self.subTest(path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_signed_out_signs_in_also_with_the_client_off(self):
        for enabled in (True, False):
            for path, _, _ in BACK[:15]:
                with self.subTest(path, enabled=enabled), override_settings(NEW_CLIENT_ENABLED=enabled):
                    response = self.client.get(path)
                    self.assertEqual(response.status_code, 302)
                    self.assertTrue(response["Location"].startswith("/accounts/login/?next=/app/"))

    def test_an_area_that_does_not_exist_is_not_found(self):
        self.listed([])
        self.client.force_login(self.user)
        for path in (
            "/app/areas/999999",
            "/app/areas/999999/lifts/1",
            "/activities/ski-area-piste-completeness/999999/",
        ):
            with self.subTest(path):
                self.assertEqual(self.client.get(path, follow=True).status_code, 404)

    def test_the_api_stays_closed(self):
        self.listed([])
        self.client.force_login(self.user)
        self.assertEqual(self.client.get("/api/v1/me").status_code, 404)

    def test_a_mailed_day_ends_on_the_old_page(self):
        day = Activity.objects.get(user=self.user).pk
        mailed, old = f"/app/days/{day}", f"/activities/{day}/"

        with override_settings(NEW_CLIENT_ENABLED=False):
            to_sign_in = self.client.get(mailed)["Location"]
            self.assertEqual(to_sign_in, f"/accounts/login/?next={mailed}")
            signed_in = self.client.post(
                reverse("account_login"), {"login": self.user.email, "password": self.password, "next": mailed}
            )
            self.assertRedirects(signed_in, mailed, fetch_redirect_response=False)
            self.assertRedirects(self.client.get(mailed, follow=True), old)

        self.listed([])
        self.assertRedirects(self.client.get(mailed, follow=True), old)

        self.listed([self.user.pk])
        self.choose_old_app()
        self.assertRedirects(self.client.get(mailed, follow=True), old)


class LoopTests(Base):
    def test_every_start_ends_on_a_page(self):
        states = {
            "on": (True, [self.user.pk]),
            "off": (False, [self.user.pk]),
            "unlisted": (True, []),
            "all": (True, [ALL]),
        }
        for state, (enabled, ids) in states.items():
            for cookie in (False, True):
                for message in (False, True):
                    with (
                        self.subTest(state, cookie=cookie, message=message),
                        override_settings(NEW_CLIENT_ENABLED=enabled, NEW_CLIENT_USER_IDS=frozenset(ids)),
                    ):
                        self.client = self.client_class()
                        self.client.force_login(self.user)
                        for path in ("/", "/home/", "/app/", "/accounts/profile/"):
                            if cookie:
                                self.choose_old_app()
                            if message:
                                self.client.post(reverse("sync_strava"))  # no Strava: it says so
                            # A loop raises RedirectCycleError
                            response = self.client.get(path, follow=True)
                            self.assertEqual(response.status_code, 200)
                            new = state in ("on", "all") and not cookie
                            if new and not message:
                                self.assertTrue(response.request["PATH_INFO"].startswith("/app/"), path)
                            if not new:
                                self.assertFalse(response.request["PATH_INFO"].startswith("/app/"), path)


class MessageTests(Base):
    """An old page that is open already posts its forms; what they say is shown once, on an old page."""

    def assert_said_once(self, response, text):
        page = self.client.get(response["Location"])
        self.assertContains(page, text)
        address = moved.NEW["home" if response["Location"] == "/home/" else "strava-connection"]
        self.assert_moved(self.client.get(response["Location"]), address)

    def test_sync_restore_and_unlink(self):
        self.client.force_login(self.user)
        self.assert_said_once(self.client.post(reverse("sync_strava")), "Connect your Strava account first.")
        ignored = IgnoredSource.objects.create(user=self.user, provider="file", external_id="a" * 64)
        response = self.client.post(reverse("restore_deleted_activity", args=[ignored.pk]))
        self.assert_said_once(response, "Import the archive or the file again")
        self.assert_said_once(self.client.post(reverse("strava-unlink")), "Your account is not linked to Strava.")

    def test_the_start_page_keeps_a_message_for_the_page_it_leads_to(self):
        self.client.force_login(self.user)
        self.client.post(reverse("sync_strava"))
        self.assertContains(self.client.get("/", follow=True), "Connect your Strava account first.")

    def test_a_redirect_leaves_the_message_waiting(self):
        self.client.force_login(self.user)
        self.client.post(reverse("sync_strava"))
        self.choose_old_app()
        self.assertEqual(self.client.get("/app/").status_code, 302)
        self.assertContains(self.client.get("/home/"), "Connect your Strava account first.")


class OldAppTests(Base):
    LINE = "This is the old app."

    def test_the_way_to_the_old_app_and_back(self):
        self.client.force_login(self.user)
        self.assertRedirects(self.client.get("/old-app/"), "/home/", fetch_redirect_response=False)
        cookie = self.client.cookies[moved.OLD_APP_COOKIE]
        self.assertEqual((cookie["max-age"], cookie["httponly"], cookie["samesite"]), (30 * 24 * 3600, True, "Lax"))
        page = self.client.get("/home/")
        self.assertContains(page, self.LINE)
        self.assertContains(page, 'href="/old-app/off"')
        self.assertRedirects(self.client.get("/old-app/off"), "/app/", fetch_redirect_response=False)
        self.assertEqual(self.client.cookies[moved.OLD_APP_COOKIE]["max-age"], 0)
        del self.client.cookies[moved.OLD_APP_COOKIE]  # as a browser does
        self.assert_moved(self.client.get("/home/"), "/app/")

    @override_settings(SESSION_COOKIE_SECURE=True)
    def test_the_cookie_is_secure_like_the_session(self):
        self.assertTrue(self.client.get("/old-app/").cookies[moved.OLD_APP_COOKIE]["secure"])

    def test_no_line_without_the_client(self):
        self.listed([])
        self.client.force_login(self.user)
        self.choose_old_app()
        self.assertNotContains(self.client.get("/home/"), self.LINE)

    def test_post_sets_nothing(self):
        self.assertEqual(self.client.post("/old-app/").status_code, 405)


class EveryoneTests(Base):
    def test_all_is_everyone(self):
        for value in ("all", "ALL", " all ", "all,5"):
            with self.subTest(value), override_settings(NEW_CLIENT_USER_IDS=parse_user_ids(value)):
                self.assertTrue(client_enabled_for(self.user))
        for value in ("al", "", "alle", "all5"):
            with self.subTest(value), override_settings(NEW_CLIENT_USER_IDS=parse_user_ids(value)):
                self.assertFalse(client_enabled_for(self.user))
        self.assertEqual(parse_user_ids("all,5"), {ALL, 5})

    def test_switching_writes_nothing(self):
        self.client.force_login(self.user)
        with CaptureQueriesContext(connection) as queries:
            for ids, path in (([ALL], "/home/"), ([self.user.pk], "/home/"), ([], "/app/"), ([ALL], "/app/")):
                with override_settings(NEW_CLIENT_USER_IDS=frozenset(ids)):
                    self.client.get(path)
        written = [q["sql"] for q in queries if q["sql"].startswith(("INSERT", "UPDATE", "DELETE"))]
        self.assertEqual(written, [])
