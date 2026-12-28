"""Staff sign in with a second factor (ADR-0021): every page of theirs, every way in, and nothing new for the others."""

import json
import re
import time
from unittest import mock
from urllib.parse import urlencode

from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from allauth.mfa.totp.internal.auth import TOTP, format_hotp_value, generate_totp_secret, hotp_value
from allauth.socialaccount.models import SocialAccount, SocialApp
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import get_resolver, resolve, reverse

from core.middleware import StaffSecondFactorMiddleware
from core.tests_transport import CLOUD, _run

PASSWORD = "invented-password-0123"
SET_UP = "/accounts/2fa/totp/activate/"
ENTER = "/accounts/2fa/reauthenticate/"
SIGN_IN_CODE = "/accounts/2fa/authenticate/"
STAFF_PAGE = "/manage/usage/"
VALUES = {"int": "1", "str": "x", "slug": "x", "path": "x"}


def addresses(patterns, prefix=""):
    """Every address of the URL conf with invented values, and its view."""
    for pattern in patterns:
        route = prefix + str(pattern.pattern)
        if hasattr(pattern, "url_patterns"):
            yield from addresses(pattern.url_patterns, route)
            continue
        route = re.sub(r"<(?:(\w+):)?\w+>", lambda found: VALUES[found[1] or "str"], route)
        # The few that are regular expressions: the API's root, and groups of the admin
        route = re.sub(r"\(\?P.*?\)", "x", route.replace(r"(?:/|\Z)", "/"))
        yield "/" + re.sub(r"\\Z|[\^$]", "", route), pattern.callback


def is_staff_view(view, seen=None):
    """Whether Django's ``staff_member_required`` is somewhere around this view."""
    seen = set() if seen is None else seen
    if id(view) in seen or not callable(view):
        return False
    seen.add(id(view))
    if getattr(view, "__module__", "") == "django.contrib.admin.views.decorators":
        return True
    inside = [cell.cell_contents for cell in getattr(view, "__closure__", None) or ()]
    inside += [getattr(getattr(view, "view_class", None), "dispatch", None), getattr(view, "__wrapped__", None)]
    inside += [part for value in inside if isinstance(value, (list, tuple)) for part in value]
    return any(is_staff_view(part, seen) for part in inside)


@override_settings(STAFF_SECOND_FACTOR=True)
class SecondFactorTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.staff = self.user("staff", is_staff=True, is_superuser=True)

    def user(self, name, **fields):
        user = User.objects.create_user(name, f"{name}@example.com", PASSWORD, **fields)
        EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
        return user

    def set_up(self, user):
        self.secret = generate_totp_secret()
        TOTP.activate(user, self.secret)
        return RecoveryCodes.activate(user).get_unused_codes()

    def code(self, step=0):
        return format_hotp_value(hotp_value(self.secret, int(time.time()) // 30 + step))

    def sign_in(self, user, **data):
        return self.client.post(reverse("account_login"), {"login": user.email, "password": PASSWORD, **data})

    def confirm(self):
        return self.client.post(reverse("account_reauthenticate"), {"password": PASSWORD})

    def assert_led_to(self, response, address, back=None):
        address += "?" + urlencode({"next": back}) if back else ""
        self.assertRedirects(response, address, fetch_redirect_response=False)

    def assert_open(self):
        self.assertEqual(self.client.get(STAFF_PAGE).status_code, 200)


class EveryPageTests(SecondFactorTestCase):
    def setUp(self):
        super().setUp()
        self.all = list(addresses(get_resolver().url_patterns))

    def is_open(self, address):
        return (
            address.startswith(StaffSecondFactorMiddleware.OPEN_PATHS)
            or resolve(address).view_name in StaffSecondFactorMiddleware.OPEN_VIEWS
        )

    def test_no_page_but_the_open_ones_answers_without_it(self):
        closed = [address for address, _ in self.all if not self.is_open(address)]
        self.assertGreater(len(closed), 200)
        self.client.force_login(self.staff)
        for is_set_up in (False, True):
            if is_set_up:
                self.set_up(self.staff)
            for address in closed:
                for method in ("get", "post"):
                    with self.subTest(address, method=method, is_set_up=is_set_up):
                        response = getattr(self.client, method)(address)
                        self.assertEqual(response.status_code, 302)
                        self.assertEqual(response["Location"].partition("?")[0], ENTER if is_set_up else SET_UP)

    def test_no_staff_view_is_among_the_open_ones(self):
        staff = {address for address, view in self.all if is_staff_view(view)}
        self.assertGreaterEqual(len(staff), 22)
        self.assertIn(reverse("skiarea_network_upload"), staff)  # a class
        self.assertIn(reverse("strava_webhook_subscribe"), staff)  # inside another decorator
        self.assertEqual([address for address in sorted(staff) if self.is_open(address)], [])
        self.assertFalse(self.is_open(reverse("admin:index")))

    def test_the_client_stays_usable(self):
        self.client.force_login(self.staff)
        for name in ("service_worker", "web_manifest", "client_worker", "client_manifest", "account_email"):
            with self.subTest(name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)
        for address in ("/app/", "/api/v1/me", reverse("generate_share_image", args=[1])):
            with self.subTest(address):
                self.assertNotIn("/2fa/", self.client.get(address).headers.get("Location", ""))
        self.assertNotEqual(self.client.post(reverse("detect_timezone")).status_code, 302)


class SigningInTests(SecondFactorTestCase):
    def test_the_admin_has_no_form_of_its_own(self):
        for method in (self.client.get, self.client.post):
            response = method("/admin/login/?next=/admin/", {"username": "staff", "password": PASSWORD})
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response["Location"].startswith("/accounts/login/?next="))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertRedirects(self.client.get("/admin/"), "/admin/login/?next=/admin/", target_status_code=302)

    def test_first_time(self):
        """From signing in without one, to setting it up, to the staff page."""
        self.assert_led_to(self.sign_in(self.staff, next=STAFF_PAGE), STAFF_PAGE)
        self.assert_led_to(self.client.get(STAFF_PAGE), SET_UP)
        self.assert_led_to(self.client.get(SET_UP), reverse("account_reauthenticate"), SET_UP)
        self.assert_led_to(
            self.client.post(reverse("account_reauthenticate"), {"password": PASSWORD, "next": SET_UP}), SET_UP
        )
        page = self.client.get(SET_UP)
        self.secret = page.context["form"].secret
        self.assertContains(page, self.secret)
        self.assertContains(page, "data:image/svg+xml;base64,")
        self.assertContains(page, "otpauth://totp/staff%40example.com?")
        self.assertIn("no-store", page["Cache-Control"])
        self.assertContains(self.client.post(SET_UP, {"code": "000000x"}), self.secret)  # the same key again
        # At once, as outside a test: here nothing is ever committed
        with mock.patch("django.db.transaction.on_commit", side_effect=lambda call: call()):
            response = self.client.post(SET_UP, {"code": self.code()})
        self.assert_led_to(response, reverse("mfa_view_recovery_codes"))
        self.assert_open()  # the code just entered counts
        codes = self.client.get(reverse("mfa_view_recovery_codes"))
        self.assertEqual(len(codes.context["unused_codes"]), 10)
        self.assertContains(codes, codes.context["unused_codes"][0])

    def test_password(self):
        self.set_up(self.staff)
        self.assert_led_to(self.sign_in(self.staff, next=STAFF_PAGE), SIGN_IN_CODE)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.client.get(SIGN_IN_CODE).status_code, 200)
        # The clocks may differ by one code
        self.assert_led_to(self.client.post(SIGN_IN_CODE, {"code": self.code(1)}), STAFF_PAGE)
        self.assert_open()

    def test_strava(self):
        app = SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="invented")
        SocialAccount.objects.create(user=self.staff, provider="strava", uid="42")

        def come_back():
            start = self.client.get(reverse("strava_login"))
            state = re.search(r"state=([^&]+)", start["Location"])[1]
            token = {"access_token": "invented", "token_type": "Bearer", "expires_in": 3600, "refresh_token": "x"}
            answer = mock.Mock(status_code=200, json=lambda: {"id": 42, "firstname": "I", "lastname": "N"})
            session = mock.MagicMock()
            session.__enter__.return_value.get.return_value = answer
            with (
                mock.patch("allauth.socialaccount.providers.oauth2.client.OAuth2Client.get_access_token") as get_token,
                mock.patch("core.strava_adapter.CustomSocialAccountAdapter.get_requests_session") as get_session,
            ):
                get_token.return_value, get_session.return_value = token, session
                return self.client.get(reverse("strava_callback"), {"code": "invented", "state": state})

        self.assertTrue(app.pk)
        come_back()
        self.assertEqual(self.client.session["_auth_user_id"], str(self.staff.pk))
        self.assert_led_to(self.client.get(STAFF_PAGE), SET_UP)
        self.client.logout()
        self.set_up(self.staff)
        self.assert_led_to(come_back(), SIGN_IN_CODE)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_a_password_reset_signs_nobody_in(self):
        self.set_up(self.staff)
        with mock.patch("core.account_adapter.AsyncEmailAccountAdapter.send_mail") as send:
            self.client.post(reverse("account_reset_password"), {"email": self.staff.email})
        address = re.sub(r"^https?://[^/]+", "", send.call_args[0][2]["password_reset_url"])
        form = self.client.get(address)["Location"]
        self.client.post(form, {"password1": "another-invented-0123", "password2": "another-invented-0123"})
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.check_password("another-invented-0123"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_a_session_from_before(self):
        self.sign_in(self.staff)
        self.set_up(self.staff)
        self.assert_led_to(self.client.get(STAFF_PAGE), ENTER, STAFF_PAGE)
        self.confirm()  # the password is no second factor
        self.assert_led_to(self.client.get(STAFF_PAGE), ENTER, STAFF_PAGE)
        for name in ("mfa_index", "mfa_view_recovery_codes", "mfa_download_recovery_codes", "mfa_deactivate_totp"):
            with self.subTest(name):
                self.assert_led_to(self.client.get(reverse(name)), ENTER, reverse(name))
                self.assert_led_to(self.client.post(reverse(name)), ENTER)
        self.client.post(ENTER, {"code": self.code()})
        self.assert_open()
        self.assertEqual(self.client.get(reverse("mfa_index")).status_code, 200)

    def test_wrong_codes_are_limited(self):
        codes = self.set_up(self.staff)
        self.sign_in(self.staff)
        for _ in range(5):
            self.assertContains(self.client.post(SIGN_IN_CODE, {"code": "000000x"}), "Incorrect code.")
        for right in (self.code(), codes[0]):
            self.assertContains(self.client.post(SIGN_IN_CODE, {"code": right}), "Too many failed login attempts")
        self.assertNotIn("_auth_user_id", self.client.session)
        # The time is over
        cache.clear()
        self.client.post(SIGN_IN_CODE, {"code": self.code()})
        self.assert_open()

    def test_a_recovery_code_works_once(self):
        code = self.set_up(self.staff)[3]
        for works in (True, False):
            self.client.logout()
            self.sign_in(self.staff)
            self.client.post(SIGN_IN_CODE, {"code": code})
            self.assertEqual("_auth_user_id" in self.client.session, works)
            if works:
                self.assert_open()


class ChangingTests(SecondFactorTestCase):
    def test_removing_and_new_codes_ask_again(self):
        self.set_up(self.staff)
        self.sign_in(self.staff)
        self.client.post(SIGN_IN_CODE, {"code": self.code()})
        self.assert_open()
        for name in ("mfa_deactivate_totp", "mfa_generate_recovery_codes", "mfa_view_recovery_codes"):
            with self.subTest(name):
                self.assert_led_to(
                    self.client.get(reverse(name)), reverse("account_reauthenticate"), back=reverse(name)
                )
        self.client.post(reverse("mfa_deactivate_totp"))
        self.assertEqual(Authenticator.objects.count(), 2)
        self.confirm()
        self.client.post(reverse("mfa_deactivate_totp"))
        self.assertEqual(Authenticator.objects.count(), 0)
        self.assert_led_to(self.client.get(STAFF_PAGE), SET_UP)

    def enter(self, client, code):
        client.post(reverse("account_login"), {"login": self.staff.email, "password": PASSWORD})
        client.post(SIGN_IN_CODE, {"code": code})
        return client.get(STAFF_PAGE).status_code == 200

    def new_codes(self, client):
        """Make new codes, as a person does, and what the page then shows."""
        page = reverse("mfa_generate_recovery_codes")
        self.assert_led_to(client.post(page), reverse("account_reauthenticate"), page)
        self.assert_led_to(client.post(reverse("account_reauthenticate"), {"password": PASSWORD, "next": page}), page)
        response = client.post(page, follow=True)
        self.assertEqual(response.redirect_chain, [(reverse("mfa_view_recovery_codes"), 302)])
        return response.context["unused_codes"]

    def test_new_codes_after_signing_in_with_an_old_one(self):
        old = self.set_up(self.staff)
        self.assertTrue(self.enter(self.client, old[0]))
        new = self.new_codes(self.client)
        self.assertEqual((len(new), set(new) & set(old)), (10, set()))
        self.assert_open()
        self.assertFalse(self.enter(Client(), old[1]))
        self.assertTrue(self.enter(Client(), new[0]))
        self.assertEqual(self.client.get(reverse("mfa_view_recovery_codes")).context["unused_codes"], new[1:])

    def test_new_codes_with_two_sessions_open(self):
        old, by_app, by_code = self.set_up(self.staff), Client(), Client()
        self.assertTrue(self.enter(by_app, self.code()))
        self.assertTrue(self.enter(by_code, old[0]))
        first = self.new_codes(by_app)
        self.assertEqual(by_code.get(STAFF_PAGE).status_code, 200)
        second = self.new_codes(by_code)
        self.assertEqual(by_app.get(STAFF_PAGE).status_code, 200)
        self.assertEqual(by_app.get(reverse("mfa_view_recovery_codes")).context["unused_codes"], second)
        self.assertFalse(self.enter(Client(), first[0]))
        self.assertTrue(self.enter(Client(), second[0]))

    def test_the_last_code(self):
        codes = self.set_up(self.staff)
        row = Authenticator.objects.get(type="recovery_codes")
        row.data["used_mask"] = 0b0111111111
        row.save()
        self.assertTrue(self.enter(self.client, codes[9]))
        self.confirm()
        page = self.client.get(reverse("mfa_view_recovery_codes"))
        self.assertContains(page, "0 of 10 are left")
        self.assertNotContains(page, reverse("mfa_download_recovery_codes"))
        self.client.post(reverse("mfa_generate_recovery_codes"))
        new = self.client.get(reverse("mfa_view_recovery_codes")).context["unused_codes"]
        self.assertTrue(self.enter(Client(), new[9]))

    def test_another_phone(self):
        """Removed and set up again in one session: the other one and the old codes end."""
        old, other = self.set_up(self.staff), Client()
        self.assertTrue(self.enter(self.client, old[0]))
        self.assertTrue(self.enter(other, old[1]))
        self.confirm()
        self.client.post(reverse("mfa_deactivate_totp"))
        self.assert_led_to(self.client.get(STAFF_PAGE), SET_UP)
        self.assert_led_to(other.get(STAFF_PAGE), SET_UP)
        self.secret = self.client.get(SET_UP).context["form"].secret
        with mock.patch("django.db.transaction.on_commit", side_effect=lambda call: call()):
            response = self.client.post(SET_UP, {"code": self.code()}, follow=True)
        new = response.context["unused_codes"]
        self.assert_open()
        self.assert_led_to(other.get(STAFF_PAGE), ENTER, STAFF_PAGE)
        self.assertFalse(self.enter(Client(), old[2]))
        self.assertTrue(self.enter(Client(), new[0]))

    def test_before_setting_up_only_that_page_is_open(self):
        self.sign_in(self.staff)
        self.confirm()
        for name in ("index", "reauthenticate", "view_recovery_codes", "generate_recovery_codes", "deactivate_totp"):
            for method in (self.client.get, self.client.post):
                with self.subTest(name, method=method):
                    self.assert_led_to(method(reverse(f"mfa_{name}")), SET_UP)
        self.assertEqual(self.client.get(SET_UP).status_code, 200)

    def test_no_step_is_kept_for_later(self):
        """A POST that was asked to confirm first does nothing once the password is there, whatever came in between."""
        for name in ("mfa_generate_recovery_codes", "mfa_deactivate_totp"):
            for was_set_up in (False, True):
                with self.subTest(name, was_set_up=was_set_up):
                    cache.clear()
                    Authenticator.objects.all().delete()
                    client, page = Client(), reverse(name)
                    if was_set_up:
                        self.set_up(self.staff)
                        self.assertTrue(self.enter(client, self.code()))
                    else:
                        client.post(reverse("account_login"), {"login": self.staff.email, "password": PASSWORD})
                    client.post(page)
                    Authenticator.objects.all().delete()
                    self.set_up(self.staff)
                    before = list(Authenticator.objects.order_by("pk").values())
                    client.post(reverse("account_reauthenticate"), {"password": PASSWORD, "next": page})
                    self.assertEqual(list(Authenticator.objects.order_by("pk").values()), before)
                    self.assert_led_to(client.get(STAFF_PAGE), ENTER, STAFF_PAGE)

    def test_without_a_password_and_a_confirmed_address(self):
        self.staff.set_unusable_password()
        self.staff.save()
        EmailAddress.objects.update(verified=False)
        self.client.force_login(self.staff)
        for page in (STAFF_PAGE, SET_UP, reverse("mfa_index")):
            self.assert_led_to(self.client.get(page), reverse("account_email"))
        self.assertContains(self.client.get(reverse("account_email")), "Send confirmation again")
        EmailAddress.objects.update(verified=True)
        self.assert_led_to(self.client.get(STAFF_PAGE), SET_UP)

    def test_without_a_password_a_code_by_mail_is_asked_for(self):
        self.staff.set_unusable_password()
        self.staff.save()
        self.client.force_login(self.staff)
        self.assert_led_to(self.client.get(SET_UP), reverse("account_request_reauthentication_code"), SET_UP)

    def test_an_unconfirmed_address_keeps_nobody_from_setting_up(self):
        EmailAddress.objects.create(user=self.staff, email="new@example.com", verified=False)
        self.sign_in(self.staff)
        self.confirm()
        self.assertEqual(self.client.get(SET_UP).status_code, 200)

    def test_lost_phone_and_codes(self):
        """The rows are deleted by hand: open sessions no longer count, and it is set up again."""
        self.set_up(self.staff)
        self.sign_in(self.staff)
        self.client.post(SIGN_IN_CODE, {"code": self.code()})
        self.assert_open()
        Authenticator.objects.filter(user=self.staff).delete()
        self.assert_led_to(self.client.get(STAFF_PAGE), SET_UP)
        self.set_up(self.staff)
        self.assert_led_to(self.client.get(STAFF_PAGE), ENTER, STAFF_PAGE)
        self.client.logout()
        Authenticator.objects.filter(type="totp").delete()  # only one of the two rows
        self.sign_in(self.staff)
        self.assert_led_to(self.client.get(STAFF_PAGE), SET_UP)

    def test_the_admin_shows_no_key_and_deletes(self):
        self.set_up(self.staff)
        self.sign_in(self.staff)
        self.client.post(SIGN_IN_CODE, {"code": self.code()})
        other = self.user("other", is_staff=True)
        row = TOTP.activate(other, "INVENTEDKEY").instance
        page = self.client.get(reverse("admin:mfa_authenticator_change", args=[row.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "INVENTEDKEY")
        self.assertEqual(self.client.get(reverse("admin:mfa_authenticator_add")).status_code, 403)
        self.client.post(reverse("admin:mfa_authenticator_delete", args=[row.pk]), {"post": "yes"})
        self.assertFalse(Authenticator.objects.filter(pk=row.pk).exists())


class OthersTests(SecondFactorTestCase):
    def test_nothing_new(self):
        user = self.user("ordinary")
        pages = [reverse("mfa_index"), SET_UP, ENTER, SIGN_IN_CODE, reverse("mfa_view_recovery_codes")]
        for page in pages:
            if page != SIGN_IN_CODE:
                self.assertEqual(self.client.get(page).status_code, 404, page)
        self.assert_led_to(self.client.get(SIGN_IN_CODE), reverse("account_login"))
        self.assert_led_to(self.sign_in(user), "/")
        for page in pages:
            for method in (self.client.get, self.client.post):
                self.assertEqual(method(page).status_code, 404, page)
        self.assertNotContains(self.client.get(reverse("account_reauthenticate")), "2fa")
        self.assertEqual(self.client.get(reverse("home")).status_code, 200)
        self.assertEqual(self.client.get("/admin/login/").status_code, 403)

    def test_staff_can_confirm_by_the_app_and_are_told_so(self):
        self.set_up(self.staff)
        self.client.force_login(self.staff)
        page = self.client.get(reverse("account_reauthenticate"))
        self.assertContains(page, "Get a code by email instead", count=1)
        self.assertContains(page, "Use authenticator app or code", count=1)

    @override_settings(STAFF_SECOND_FACTOR=False)
    def test_switched_off(self):
        self.client.force_login(self.staff)
        self.assert_open()
        self.client.force_login(self.user("ordinary"))
        self.assertEqual(self.client.get(reverse("mfa_index")).status_code, 404)


class SwitchTests(SimpleTestCase):
    def test_on_the_cloud_only_unless_set(self):
        script = (
            "import json, django; django.setup(); from django.conf import settings; "
            "print(json.dumps(settings.STAFF_SECOND_FACTOR))"
        )
        for env, expected in (
            (CLOUD, True),
            ({"RENDER": "true"}, True),
            ({}, False),
            (CLOUD | {"STAFF_SECOND_FACTOR": " False "}, False),
            (CLOUD | {"STAFF_SECOND_FACTOR": "flase"}, True),
            ({"STAFF_SECOND_FACTOR": "true"}, True),
        ):
            with self.subTest(env):
                result = _run(["-c", script], {"STAFF_SECOND_FACTOR": ""} | env)
                self.assertEqual(result.returncode, 0, result.stderr[-3000:])
                self.assertIs(json.loads(result.stdout.splitlines()[-1]), expected)
