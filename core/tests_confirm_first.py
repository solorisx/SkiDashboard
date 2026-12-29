"""The question before the ways to sign in change (core/confirm_first.py). Invented accounts, mail and Strava faked."""

import logging
import time
from contextlib import contextmanager
from datetime import timedelta
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from allauth.account.internal.flows import reauthentication
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import get_random_string

from core.confirm_first import question
from core.models import DataDownload, UserProfile
from core.ratelimit import hit
from core.tests_account_pages import Page
from core.tests_sign_up_code import PAGE, code_in as sign_up_code_in
from core.tests_strava_signin import _response

PASSWORD = get_random_string(20)  # made up for each run
NEW = get_random_string(20)
ADDRESS = "skier@example.com"
SECOND = "second@example.com"
OTHER = "other@example.com"
SUPPORT = "mailto:contact@slopelog.com"


@mock.patch("core.tasks.send_email_async.delay")
class ConfirmFirstTests(TestCase):
    def setUp(self):
        cache.clear()

    def sign_in(self, password=True, verified=True, address=ADDRESS):
        user = User.objects.create_user(username="skier", email=address, password=PASSWORD if password else None)
        if address:
            EmailAddress.objects.create(user=user, email=address, verified=verified, primary=True)
        UserProfile.objects.update_or_create(user=user, defaults={"profile_confirmed": True})
        self.client.force_login(user, backend="allauth.account.auth_backends.AuthenticationBackend")
        return user

    def addresses(self):
        return list(EmailAddress.objects.values_list("email", "verified", "primary").order_by("email"))

    def assert_asked(self, response, view, back):
        self.assertEqual(response.status_code, 302)
        target = urlsplit(response["Location"])
        self.assertEqual((target.path, parse_qs(target.query)), (reverse(view), {"next": [back]}))

    def email(self, **data):
        return self.client.post(reverse("account_email"), data)

    def code_in(self, sent):
        self.assertEqual(sent.call_args.kwargs["subject"], "Confirm it's you")
        return sent.call_args.kwargs["body"].split("\n\n")[1].strip()

    def confirm(self, sent, back, address=ADDRESS):
        url = reverse("account_request_reauthentication_code")
        response = self.client.post(url, {"recipient": address, "next": back})
        self.assertEqual(urlsplit(response["Location"]).path, reverse("account_confirm_reauthentication_code"))
        self.assertEqual(sent.call_args.kwargs["to_emails"], [address])
        response = self.client.post(response["Location"], {"code": self.code_in(sent), "next": back})
        self.assertEqual(response["Location"], back)

    def confirm_by_password(self, back):
        response = self.client.post(reverse("account_reauthenticate"), {"password": PASSWORD, "next": back})
        self.assertEqual(response["Location"], back)

    @contextmanager
    def later(self, seconds):
        now = time.time() + seconds
        with mock.patch("time.time", return_value=now):
            yield

    # ── A first password ──

    def test_first_password_after_the_code(self, sent):
        user = self.sign_in(password=False)
        url = reverse("account_set_password")
        data = {"password1": NEW, "password2": NEW}
        for response in (self.client.get(url), self.client.post(url, data)):
            self.assert_asked(response, "account_request_reauthentication_code", url)
        user.refresh_from_db()
        self.assertFalse(user.has_usable_password())

        self.confirm(sent, url)
        user.refresh_from_db()
        self.assertFalse(user.has_usable_password(), "the answer alone sets nothing")
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, data)
        user.refresh_from_db()
        self.assertTrue(user.check_password(NEW))

    def test_with_a_password_the_way_is_to_changing_it(self, _sent):
        self.sign_in()
        response = self.client.get(reverse("account_set_password"))
        self.assertEqual(response["Location"], reverse("account_change_password"))

    def test_signed_out(self, _sent):
        for name in ("account_set_password", "account_email"):
            response = self.client.post(reverse(name), {"action_add": "", "email": OTHER})
            self.assertEqual(urlsplit(response["Location"]).path, reverse("account_login"))
        self.assertEqual(self.addresses(), [])

    # ── Email addresses ──

    def changes(self):
        return [
            {"action_add": "", "email": OTHER},
            {"action_add": "", "action_send": "", "email": OTHER},
            {"action_remove": "", "email": SECOND},
            {"action_primary": "", "email": SECOND},
            {"action_send": "", "email": SECOND},
        ]

    def test_every_change_of_the_addresses_is_asked_about(self, sent):
        user = self.sign_in()
        EmailAddress.objects.create(user=user, email=SECOND, verified=True)
        before = self.addresses()
        for data in self.changes():
            with self.subTest(data=data):
                self.assert_asked(self.email(**data), "account_reauthenticate", reverse("account_email"))
                self.assertEqual(self.addresses(), before)
        for method in (self.client.put, self.client.patch, self.client.delete):
            self.assert_asked(method(reverse("account_email")), "account_reauthenticate", reverse("account_email"))
        sent.assert_not_called()
        self.assertEqual(self.client.get(reverse("account_email")).status_code, 200)

    def test_every_change_works_after_the_password(self, sent):
        user = self.sign_in()
        EmailAddress.objects.create(user=user, email=SECOND, verified=True)
        self.confirm_by_password(reverse("account_email"))
        self.email(action_add="", email=OTHER)
        self.client.post(reverse(PAGE), {"code": sign_up_code_in(sent, OTHER)})
        self.assertIn((OTHER, True, False), self.addresses())
        EmailAddress.objects.filter(email=OTHER).update(verified=False)
        sent.reset_mock()
        cache.clear()  # the adapter's pause between two confirmation mails
        self.email(action_send="", email=OTHER)
        self.assertEqual(sent.call_args.kwargs["to_emails"], [OTHER])
        self.email(action_primary="", email=SECOND)
        self.assertIn((SECOND, True, True), self.addresses())
        self.email(action_remove="", email=OTHER)
        self.assertNotIn(OTHER, [address for address, _, _ in self.addresses()])

    # ── What was sent is not kept ──

    def test_the_answer_changes_nothing_by_itself(self, sent):
        self.sign_in()
        before = self.addresses()
        response = self.email(action_add="", email=OTHER)
        self.assertNotIn(OTHER, str(dict(self.client.session)))
        self.confirm_by_password(parse_qs(urlsplit(response["Location"]).query)["next"][0])
        self.assertEqual(self.addresses(), before)
        sent.assert_not_called()

    def kept_request(self):
        """A POST as allauth keeps one, for the view the question leads back to."""
        session = self.client.session
        request = RequestFactory().post(reverse("account_email"), {"action_add": "", "email": OTHER})
        request.session = {}
        request.user = User.objects.get()
        reauthentication.suspend_request(request, reverse("account_reauthenticate"))
        session.update(request.session)
        session.save()
        self.assertIn(reauthentication.STATE_SESSION_KEY, self.client.session)

    def test_a_request_kept_before_is_dropped(self, sent):
        self.sign_in()
        self.kept_request()
        self.email(action_add="", email=OTHER)
        self.assertNotIn(reauthentication.STATE_SESSION_KEY, self.client.session)
        self.confirm_by_password(reverse("account_email"))
        sent.assert_not_called()

    def test_allauth_still_runs_what_it_keeps(self, sent):
        """What the two tests above rely on. If this fails, allauth has moved: look at core/confirm_first.py again."""
        self.sign_in()
        self.kept_request()
        self.client.post(reverse("account_reauthenticate"), {"password": PASSWORD, "next": reverse("account_email")})
        self.assertEqual(sent.call_args.kwargs["to_emails"], [OTHER])

    # ── The ways to answer ──

    def test_password_first_and_the_code_for_who_wants_it(self, sent):
        self.sign_in()
        back = reverse("account_email")
        response = self.email(action_add="", email=OTHER)
        self.assert_asked(response, "account_reauthenticate", back)
        links = Page(self.client.get(response["Location"])).links()
        other = next(link for link in links if urlsplit(link).path == reverse("account_request_reauthentication_code"))
        self.assertEqual(parse_qs(urlsplit(other).query)["next"], [back])
        self.confirm(sent, back)
        self.email(action_add="", email=OTHER)
        self.assertEqual(sent.call_args.kwargs["to_emails"], [OTHER])

    def test_wrong_password(self, _sent):
        self.sign_in()
        url = reverse("account_reauthenticate")
        self.assertEqual(self.client.post(url, {"password": NEW}).status_code, 200)
        self.assert_asked(self.email(action_add="", email=OTHER), "account_reauthenticate", reverse("account_email"))

    def test_the_code_goes_to_confirmed_addresses_only(self, sent):
        user = self.sign_in(password=False)
        EmailAddress.objects.create(user=user, email=SECOND, verified=False)
        url = reverse("account_request_reauthentication_code")
        page = Page(self.client.get(url))
        self.assertEqual([b.get("value") for b in page.all("button")], [ADDRESS])
        self.assertEqual(self.client.post(url, {"recipient": SECOND}).status_code, 200)
        sent.assert_not_called()

    def test_wrong_and_old_codes(self, sent):
        self.sign_in(password=False)
        request = reverse("account_request_reauthentication_code")
        confirm = reverse("account_confirm_reauthentication_code")
        set_password = reverse("account_set_password")
        self.client.post(request, {"recipient": ADDRESS})
        code = self.code_in(sent)
        wrong = "A" * len(code) if code != "A" * len(code) else "B" * len(code)
        self.assertEqual(self.client.post(confirm, {"code": wrong}).status_code, 200)
        with self.later(3600):
            response = self.client.post(confirm, {"code": code})
            self.assertEqual(urlsplit(response["Location"]).path, request)
        self.assert_asked(self.client.get(set_password), "account_request_reauthentication_code", set_password)

    def test_it_asks_again_after_five_minutes(self, sent):
        self.sign_in()
        self.confirm_by_password(reverse("account_email"))
        with self.later(290):
            self.email(action_add="", email=OTHER)
        self.assertEqual(sent.call_args.kwargs["to_emails"], [OTHER])
        with self.later(310):
            response = self.email(action_remove="", email=ADDRESS)
        self.assert_asked(response, "account_reauthenticate", reverse("account_email"))
        self.assertEqual(len(self.addresses()), 1)

    def test_a_sign_in_is_not_an_answer(self, _sent):
        self.sign_in()
        self.client.logout()
        self.client.post(reverse("account_login"), {"login": ADDRESS, "password": PASSWORD})
        self.assert_asked(self.email(action_add="", email=OTHER), "account_reauthenticate", reverse("account_email"))

    def test_a_sign_in_through_strava_is_not_an_answer(self, _sent):
        SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        user = self.sign_in(password=False)
        SocialAccount.objects.create(user=user, provider="strava", uid="7")
        self.client.logout()
        away = self.client.get(reverse("strava_login") + "?process=login")
        state = parse_qs(urlsplit(away["Location"]).query)["state"][0]
        replies = [
            _response(200, {"access_token": "a", "refresh_token": "r", "expires_in": 3600}),
            _response(200, {"id": 7, "firstname": "In", "lastname": "Vented"}),
        ]
        with mock.patch("requests.Session.request", side_effect=replies):
            self.client.get(reverse("strava_callback"), {"code": "x", "state": state})
        self.assertIn("_auth_user_id", self.client.session)
        url = reverse("account_set_password")
        self.assert_asked(self.client.get(url), "account_request_reauthentication_code", url)

    # ── Nothing to ask for ──

    def assert_refused(self, response):
        self.assertContains(response, "Confirm your email address first", status_code=403)
        self.assertIn(SUPPORT, Page(response).links())

    def test_nothing_to_ask_for(self, sent):
        user = self.sign_in(password=False, verified=False)
        EmailAddress.objects.create(user=user, email=SECOND, verified=False)
        before = self.addresses()
        url = reverse("account_set_password")
        self.assert_refused(self.client.get(url))
        self.assert_refused(self.client.post(url, {"password1": NEW, "password2": NEW}))
        for data in self.changes()[:4]:
            with self.subTest(data=data):
                self.assert_refused(self.email(**data))
        self.assertEqual(self.addresses(), before)
        user.refresh_from_db()
        self.assertFalse(user.has_usable_password())
        sent.assert_not_called()
        self.email(action_send="", email=ADDRESS)
        self.assertEqual(sent.call_args.kwargs["to_emails"], [ADDRESS])

    def test_no_address_at_all(self, _sent):
        self.sign_in(password=False, address="")
        self.assert_refused(self.email(action_add="", email=OTHER))
        self.assertEqual(self.addresses(), [])

    # ── The download ──

    def download(self):
        """POST, with the request for a download and its limit watched. Returns the response and what was called."""
        with (
            mock.patch("core.tasks.prepare_data_download.delay") as task,
            mock.patch("core.data_download.hit", wraps=hit) as count,
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = self.client.post(reverse("data_export"))
        return response, task.called, count.called

    def assert_nothing_done(self, queued, counted):
        self.assertEqual((queued, counted), (False, False))
        self.assertFalse(DataDownload.objects.exists())

    def test_download_after_the_password(self, _sent):
        self.sign_in()
        page = reverse("data_export")
        self.assertEqual(self.client.get(page).status_code, 200)
        response, *done = self.download()
        self.assert_asked(response, "account_reauthenticate", page)
        self.assert_nothing_done(*done)
        self.confirm_by_password(page)
        self.assertEqual(self.client.get(page).status_code, 200)
        self.assertFalse(DataDownload.objects.exists())
        response, *done = self.download()
        self.assertRedirects(response, page)
        self.assertEqual(done, [True, True])
        DataDownload.objects.all().delete()
        with self.later(310):
            response, *done = self.download()
        self.assert_asked(response, "account_reauthenticate", page)
        self.assert_nothing_done(*done)

    def test_download_after_the_code(self, sent):
        self.sign_in(password=False)
        page = reverse("data_export")
        response, *done = self.download()
        self.assert_asked(response, "account_request_reauthentication_code", page)
        self.assert_nothing_done(*done)
        self.confirm(sent, page)
        response, *done = self.download()
        self.assertEqual((response.status_code, done), (302, [True, True]))

    def test_download_with_nothing_to_ask_for(self, sent):
        self.sign_in(password=False, verified=False)
        response, *done = self.download()
        self.assert_refused(response)
        self.assertContains(response, "Nothing was changed or downloaded.", status_code=403)
        self.assert_nothing_done(*done)
        sent.assert_not_called()

    def test_download_signed_out(self, _sent):
        response, *done = self.download()
        self.assertEqual(urlsplit(response["Location"]).path, reverse("account_login"))
        self.assert_nothing_done(*done)

    def part(self, download):
        return self.client.get(reverse("data_export_part", args=(download.parts.get().number,)))

    def test_a_part_opens_for_an_hour_after_the_answer(self, sent):
        for password in (True, False):
            with self.subTest(password=password):
                cache.clear()
                User.objects.all().delete()
                user = self.sign_in(password=password)
                ready = {"status": "ready", "requested_on": timezone.now()}
                download = DataDownload.objects.create(
                    user=user, expires_on=timezone.now() + timedelta(hours=9), **ready
                )
                download.parts.create(number=1, data=b"zip", size_bytes=3)
                page = reverse("data_export")
                way = "account_reauthenticate" if password else "account_request_reauthentication_code"
                self.assert_asked(self.part(download), way, page)
                if password:
                    self.confirm_by_password(page)
                else:
                    self.confirm(sent, page)
                for seconds in (0, 310, 3590):
                    with self.later(seconds):
                        response = self.part(download)
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(b"".join(response.streaming_content), b"zip")
                with self.later(3610):
                    self.assert_asked(self.part(download), way, page)

    def test_a_sign_in_does_not_open_a_part(self, _sent):
        user = self.sign_in()
        now = timezone.now()
        download = DataDownload.objects.create(
            user=user, status="ready", requested_on=now, expires_on=now + timedelta(hours=9)
        )
        download.parts.create(number=1, data=b"zip", size_bytes=3)
        self.client.logout()
        self.client.post(reverse("account_login"), {"login": ADDRESS, "password": PASSWORD})
        self.assert_asked(self.part(download), "account_reauthenticate", reverse("data_export"))

    def test_a_view_may_let_go_on_who_cannot_be_asked(self, _sent):
        user = self.sign_in(password=False, verified=False)
        request = RequestFactory().post("/")
        request.user, request.session = user, self.client.session
        self.assertIsNone(question(request, "/accounts/email/", allow_without=True))
        self.assertEqual(question(request, "/accounts/email/").status_code, 403)

    # ── Logs ──

    def test_no_code_address_or_password_is_logged(self, sent):
        records = []
        handler = logging.Handler(logging.DEBUG)
        handler.emit = lambda record: records.append(record.getMessage())
        loggers = [logging.getLogger(name) for name in ("", "core", "allauth", "django")]
        levels = [logger.level for logger in loggers]
        for logger in loggers:
            logger.addHandler(handler)
            logger.setLevel(logging.INFO)
        try:
            self.sign_in()
            self.email(action_add="", email=OTHER)
            self.client.post(reverse("account_reauthenticate"), {"password": NEW})
            self.confirm(sent, reverse("account_email"))
        finally:
            for logger, level in zip(loggers, levels):
                logger.removeHandler(handler)
                logger.setLevel(level)
        self.assertTrue(records)
        for secret in (self.code_in(sent), ADDRESS, OTHER, PASSWORD, NEW):
            self.assertEqual([line for line in records if secret in line], [])

    # ── The pages ──

    def test_the_pages(self, sent):
        self.sign_in()
        back = reverse("account_email")
        request = reverse("account_request_reauthentication_code")
        pages = [self.client.get(f"{reverse('account_reauthenticate')}?next={back}")]
        pages.append(self.client.get(f"{request}?next={back}"))
        response = self.client.post(request, {"recipient": ADDRESS, "next": back})
        pages.append(self.client.get(response["Location"]))
        for response in pages:
            self.assertTemplateUsed(response, "base/account.html")
            page = Page(response)
            self.assertIn(SUPPORT, page.links())
            self.assertContains(response, "No access to this address?")
            self.assertEqual([url for url in page.fetched() if urlsplit(url).netloc], [])
            self.assertIn(back, page.hidden_next())
