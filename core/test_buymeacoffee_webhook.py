import copy
import hashlib
import hmac
import json
import logging
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock

from allauth.account.models import EmailAddress
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from core import buymeacoffee as bmc
from core import error_reports
from core.logging_filters import RedactSecretsFilter
from core.models import UserProfile
from core.tasks import send_error_report

SECRET = "test-signing-secret-value"
URL = "/webhooks/buymeacoffee/"
FIXTURES = Path(__file__).parent / "testdata" / "buymeacoffee"
EMAIL = "supporter@example.com"


def load(name):
    return json.loads((FIXTURES / name).read_text())


def sign(raw, secret=SECRET):
    return hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


def mutate(payload, path, value):
    out = copy.deepcopy(payload)
    node = out
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return out


def drop(payload, path):
    out = copy.deepcopy(payload)
    node = out
    for key in path[:-1]:
        node = node[key]
    del node[path[-1]]
    return out


class SignatureTests(SimpleTestCase):
    def test_valid_and_invalid(self):
        raw = b"{}"
        self.assertTrue(bmc.verify_signature(raw, sign(raw), SECRET))
        self.assertTrue(bmc.verify_signature(raw, " " + sign(raw).upper() + " ", SECRET))
        self.assertFalse(bmc.verify_signature(raw, "", SECRET))
        self.assertFalse(bmc.verify_signature(raw, "zz", SECRET))
        self.assertFalse(bmc.verify_signature(raw, "\u00e9\u00e9", SECRET))
        self.assertFalse(bmc.verify_signature(raw, sign(raw), ""))
        self.assertFalse(bmc.verify_signature(raw, sign(raw, "other"), SECRET))


class ParseTests(SimpleTestCase):
    def test_parse_fixture(self):
        event = bmc.parse_event(json.dumps(load("donation_created.json")).encode())
        self.assertEqual((event.type, event.live_mode, event.attempt), ("donation.created", True, 1))
        payment = bmc.parse_donation(event.data)
        self.assertEqual(payment.amount, Decimal("50"))
        self.assertIsNone(bmc.eligibility_reason(payment))

    def test_optional_fields_default_to_none(self):
        p = {"type": "x", "live_mode": True, "data": {}, "event_id": "1", "attempt": True}
        event = bmc.parse_event(json.dumps(p).encode())
        self.assertIsNone(event.event_id)
        self.assertIsNone(event.attempt)
        self.assertIsNone(event.created)

    def test_invalid(self):
        for raw in (b"nope", b"[]", b"1", b"{}", b'{"type":1,"live_mode":true,"data":{}}'):
            with self.assertRaises(bmc.InvalidEvent):
                bmc.parse_event(raw)
        with self.assertRaises(bmc.InvalidEvent):
            bmc.parse_event(json.dumps({"type": "a", "live_mode": "true", "data": {}}).encode())

    def test_eligibility_reasons(self):
        base = load("donation_created.json")["data"]
        cases = {
            "invalid_payment_id": ("id", True),
            "unexpected_object": ("object", "commission"),
            "status_not_succeeded": ("status", "refunded"),
            "refunded": ("refunded", "yes"),
            "invalid_amount": ("amount", True),
            "missing_email": ("supporter_email", ""),
            "unsupported_currency": ("currency", None),
        }
        for reason, (key, value) in cases.items():
            data = dict(base, **{key: value})
            self.assertEqual(bmc.eligibility_reason(bmc.parse_donation(data)), reason, reason)
        for amount in ("abc", "NaN", "Infinity", 0, -1, [1], None):
            data = dict(base, amount=amount)
            self.assertEqual(bmc.eligibility_reason(bmc.parse_donation(data)), "invalid_amount", amount)
        for refunded in (False, "false", None):
            data = dict(base, refunded=refunded)
            self.assertIsNone(bmc.eligibility_reason(bmc.parse_donation(data)))


@override_settings(BUYMEACOFFEE_WEBHOOK_SECRET=SECRET, PREMIUM_ENABLED=True)
class WebhookTests(TestCase):
    def setUp(self):
        self.user = self.make_user("payer", EMAIL)
        self.base = load("donation_created.json")

    def make_user(self, name, email, verified=True, **kwargs):
        user = User.objects.create_user(name, email, **kwargs)
        UserProfile.objects.update_or_create(user=user)
        EmailAddress.objects.create(user=user, email=email, verified=verified, primary=True)
        return user

    def profile(self, user=None):
        return UserProfile.objects.get(user=user or self.user)

    def post(self, payload, client=None, signature=None, raw=None):
        if raw is None:
            raw = json.dumps(payload).encode()
        sig = sign(raw) if signature is None else signature
        return (client or self.client).post(URL, raw, content_type="application/json", HTTP_X_SIGNATURE_SHA256=sig)

    def send(self, payload, expected=200, **kwargs):
        """Post and check log hygiene; return (response, log output)."""
        with self.assertLogs("core", level="DEBUG") as cm:
            resp = self.post(payload, **kwargs)
        self.assertEqual(resp.status_code, expected)
        self.assertNoSensitive(cm.output)
        return resp, cm.output

    def assertNoSensitive(self, lines):
        d = self.base["data"]
        needles = [
            EMAIL,
            d["supporter_name"],
            str(d["supporter_id"]),
            d["support_note"],
            d["message"],
            d["transaction_id"],
            SECRET,
        ]
        for line in lines:
            for needle in needles:
                self.assertNotIn(needle, line)

    def assertNotGranted(self, payload, reason=None, expected=200):
        _, out = self.send(payload, expected)
        self.assertFalse(self.profile().is_premium)
        if reason:
            self.assertTrue(any(reason in line for line in out), out)

    # --- positive control -------------------------------------------------

    def test_valid_payment_grants_yearly(self):
        _, out = self.send(self.base)
        p = self.profile()
        self.assertTrue(p.is_premium_active())
        self.assertEqual((p.premium_plan, p.premium_payment_source), ("yearly", "buymeacoffee"))
        self.assertTrue(any("BMC payment granted" in line for line in out))

    def test_thresholds(self):
        cases = [
            (Decimal("4.99"), None),
            (5, "monthly"),
            ("5.00", "monthly"),
            (Decimal("49.99"), "monthly"),
            (50, "yearly"),
            ("50.00", "yearly"),
        ]
        for amount, plan in cases:
            UserProfile.objects.filter(user=self.user).update(
                is_premium=False, premium_plan="", premium_expires_at=None
            )
            value = float(amount) if isinstance(amount, Decimal) else amount
            self.send(mutate(self.base, ["data", "amount"], value))
            p = self.profile()
            self.assertEqual(p.is_premium, plan is not None, amount)
            if plan:
                self.assertEqual(p.premium_plan, plan, amount)

    def test_refunded_null_is_treated_as_not_refunded(self):
        self.send(mutate(self.base, ["data", "refunded"], None))
        self.assertTrue(self.profile().is_premium_active())

    def test_below_threshold_logged(self):
        self.assertNotGranted(mutate(self.base, ["data", "amount"], 4.99), "below_threshold")

    def test_optional_envelope_fields_not_required(self):
        for path in (["event_id"], ["created"], ["attempt"], ["data", "object"], ["data", "refunded"]):
            UserProfile.objects.filter(user=self.user).update(is_premium=False, premium_expires_at=None)
            self.send(drop(self.base, path))
            self.assertTrue(self.profile().is_premium_active(), path)

    # --- request level ---------------------------------------------------

    def test_not_post(self):
        with self.assertNoLogs("core"):
            resp = self.client.get(URL)
        self.assertEqual(resp.status_code, 405)
        self.assertEqual(resp["Allow"], "POST")

    @override_settings(BUYMEACOFFEE_WEBHOOK_SECRET="")
    def test_secret_not_configured(self):
        with self.assertLogs("core", level="ERROR") as cm:
            resp = self.post(self.base, signature="")
        self.assertEqual(resp.status_code, 403)
        self.assertIn("signing secret not configured", cm.output[0])
        self.assertNoSensitive(cm.output)
        self.assertFalse(self.profile().is_premium)

    def test_bad_signatures(self):
        for sig in ("", "bad", "\u00e9\u00e9\u00e9", "g" * 64, sign(b"other")):
            _, out = self.send(self.base, expected=403, signature=sig)
            self.assertTrue(any("signature mismatch" in line for line in out))
            self.assertFalse(self.profile().is_premium)

    def test_missing_header(self):
        raw = json.dumps(self.base).encode()
        with self.assertLogs("core", level="WARNING") as cm:
            resp = self.client.post(URL, raw, content_type="application/json")
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(any("signature mismatch" in line for line in cm.output))
        self.assertNoSensitive(cm.output)

    def test_invalid_bodies(self):
        for raw in (b"not json", b"[1]", b'"x"'):
            self.assertNotGranted_raw(raw)

    def assertNotGranted_raw(self, raw):
        with self.assertLogs("core", level="DEBUG") as cm:
            resp = self.post(None, raw=raw)
        self.assertEqual(resp.status_code, 400)
        self.assertNoSensitive(cm.output)
        self.assertFalse(self.profile().is_premium)

    def test_envelope_field_types(self):
        for payload in (
            drop(self.base, ["type"]),
            mutate(self.base, ["type"], 5),
            drop(self.base, ["live_mode"]),
            mutate(self.base, ["live_mode"], "true"),
            drop(self.base, ["data"]),
            mutate(self.base, ["data"], []),
        ):
            self.assertNotGranted(payload, "invalid or missing", expected=400)

    def test_legacy_flat_body_rejected(self):
        self.assertNotGranted(load("legacy_flat.json"), expected=400)
        self.assertNotGranted({"supporter_email": EMAIL, "amount": 100}, expected=400)

    # --- classification ---------------------------------------------------

    def test_test_event_never_grants(self):
        payload = load("donation_created_test_event.json")
        self.assertGreater(payload["data"]["amount"], 50)
        self.assertNotGranted(payload, "test event ignored")

    def test_live_mode_false_derived(self):
        self.assertNotGranted(mutate(self.base, ["live_mode"], False), "test event ignored")

    def test_refund_event_grants_nothing_and_warns(self):
        payload = load("donation_refunded.json")
        payload["data"]["amount"] = 100
        _, out = self.send(payload)
        self.assertFalse(self.profile().is_premium)
        self.assertTrue(any("refund received" in line and f"user_id={self.user.pk}" in line for line in out))

    def test_refund_event_with_unknown_payer(self):
        payload = mutate(load("donation_refunded.json"), ["data", "supporter_email"], "nobody@example.com")
        _, out = self.send(payload)
        self.assertTrue(any("refund received" in line and "user_id=None" in line for line in out))

    def test_refund_type_with_created_data_grants_nothing(self):
        self.assertNotGranted(mutate(self.base, ["type"], "donation.refunded"))

    def test_other_types_ignored(self):
        self.assertNotGranted(load("membership_started.json"), "event ignored")
        for t in ("recurring_donation.started", "extra_purchase.created", "unknown.type"):
            self.assertNotGranted(mutate(self.base, ["type"], t), "event ignored")

    # --- payment checks ---------------------------------------------------

    def test_ineligible_payments(self):
        cases = {
            "invalid_payment_id": [mutate(self.base, ["data", "id"], "1"), mutate(self.base, ["data", "id"], True)],
            "unexpected_object": [mutate(self.base, ["data", "object"], "commission")],
            "status_not_succeeded": [
                mutate(self.base, ["data", "status"], "refunded"),
                mutate(self.base, ["data", "status"], "pending"),
                drop(self.base, ["data", "status"]),
            ],
            "refunded": [
                mutate(self.base, ["data", "refunded"], "true"),
                mutate(self.base, ["data", "refunded"], True),
                mutate(self.base, ["data", "refunded"], "yes"),
            ],
            "invalid_amount": [
                drop(self.base, ["data", "amount"]),
                mutate(self.base, ["data", "amount"], "abc"),
                mutate(self.base, ["data", "amount"], True),
                mutate(self.base, ["data", "amount"], "NaN"),
                mutate(self.base, ["data", "amount"], "Infinity"),
                mutate(self.base, ["data", "amount"], 0),
                mutate(self.base, ["data", "amount"], -50),
            ],
            "missing_email": [
                drop(self.base, ["data", "supporter_email"]),
                mutate(self.base, ["data", "supporter_email"], ""),
                mutate(self.base, ["data", "supporter_email"], None),
            ],
        }
        for reason, payloads in cases.items():
            for payload in payloads:
                self.assertNotGranted(payload, reason)

    def test_status_refunded_refund_event(self):
        payload = mutate(self.base, ["type"], "donation.refunded")
        payload = mutate(payload, ["data", "status"], "refunded")
        self.assertNotGranted(payload)

    def test_currency(self):
        for value in ("EUR", None, "", "   "):
            self.assertNotGranted(mutate(self.base, ["data", "currency"], value), "unsupported_currency")
        self.assertNotGranted(drop(self.base, ["data", "currency"]), "unsupported_currency")
        self.send(mutate(self.base, ["data", "currency"], " usd "))
        self.assertTrue(self.profile().is_premium_active())

    def test_currency_log_is_bounded(self):
        _, out = self.send(mutate(self.base, ["data", "currency"], "X" * 50))
        self.assertFalse(any("X" * 20 in line for line in out))

    # --- user lookup ------------------------------------------------------

    def test_email_match_is_case_insensitive(self):
        self.send(mutate(self.base, ["data", "supporter_email"], "Supporter@Example.COM"))
        self.assertTrue(self.profile().is_premium_active())

    def test_unverified_email_not_matched(self):
        EmailAddress.objects.filter(user=self.user).update(verified=False)
        self.assertNotGranted(self.base, "unmatched")

    def test_user_email_without_email_address_row_not_matched(self):
        EmailAddress.objects.filter(user=self.user).delete()
        self.assertNotGranted(self.base, "unmatched")

    def test_inactive_user_not_matched(self):
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertNotGranted(self.base, "unmatched")

    def test_a_payment_that_nobody_gets_is_one_error_with_its_id(self):
        other = self.make_user("other", "other@example.com")
        unmatched = mutate(self.base, ["data", "supporter_email"], "nobody@example.com")

        def errors(payload, reason):
            with self.assertLogs("core", level="DEBUG") as cm:
                self.assertEqual(self.post(payload).status_code, 200)
            self.assertNoSensitive(cm.output)
            (record,) = [r for r in cm.records if r.levelname == "ERROR"]
            self.assertIn(
                f"reason={reason} payment_id={bmc.parse_donation(payload['data']).payment_id}", record.getMessage()
            )
            self.assertNotIn("@", record.getMessage())

        errors(unmatched, "unmatched")
        EmailAddress.objects.create(user=other, email=EMAIL.upper(), verified=True)
        errors(self.base, "ambiguous_email")

    def mails(self, *payloads):
        """The mails that the payloads give, sent one after the other on the same day."""
        cache.clear()
        mail.outbox.clear()
        queued = []
        with (
            override_settings(ERROR_REPORT_EMAIL="owner@example.com"),
            mock.patch.object(logging.StreamHandler, "emit"),
            mock.patch.object(error_reports, "_publish", queued.append),
        ):
            for payload in payloads:
                error_reports.reset()  # as another process, so that only the claim of the day holds a mail back
                self.assertEqual(self.post(payload).status_code, 200)
            for report in queued:
                send_error_report(report)
        error_reports.reset()
        self.assertFalse(self.profile().is_premium)
        sent = [f"{message.subject}\n{message.body}" for message in mail.outbox]
        self.assertNoSensitive(sent)
        for payload in payloads:
            for text in sent:
                self.assertNotIn(str(payload["data"]["id"]), text)
                self.assertNotIn("nobody@example.com", text)
        return len(sent)

    def payment(self, payment_id, **data):
        payload = copy.deepcopy(self.base)
        payload["data"].update(id=payment_id, **data)
        return payload

    def test_one_mail_for_each_unmatched_payment(self):
        first, second = (self.payment(n, supporter_email="nobody@example.com") for n in (41414141, 42424242))
        self.assertEqual(self.mails(first, second), 2)
        self.assertEqual(self.mails(first, first), 1)

    def test_one_mail_for_each_ambiguous_payment(self):
        other = self.make_user("other", "other@example.com")
        EmailAddress.objects.create(user=other, email=EMAIL.upper(), verified=True)
        first, second = self.payment(41414141), self.payment(42424242)
        self.assertEqual(self.mails(first, second, first), 2)

    def test_a_payment_without_an_address_or_not_in_usd_is_mailed(self):
        # The monthly threshold is 5 USD. In another currency the amount can't be compared
        for data in (
            {"supporter_email": "", "amount": 5},
            {"supporter_email": "", "amount": 1, "currency": "EUR"},
            {"currency": "EUR", "amount": 1},
            {"currency": None},
        ):
            with self.subTest(data):
                first, second = self.payment(41414141, **data), self.payment(42424242, **data)
                self.assertEqual(self.mails(first), 1)
                self.assertEqual(self.mails(first, second, first), 2)

    def test_no_mail_where_nothing_was_paid_or_it_is_a_small_tip(self):
        for data in (
            {"supporter_email": "", "amount": 4.99},
            {"supporter_email": "", "amount": 1, "currency": " usd "},
            {"supporter_email": "nobody@example.com", "amount": 4.99},
            {"refunded": "true"},
            {"refunded": "true", "supporter_email": ""},
            {"status": "pending"},
            {"status": "pending", "currency": "EUR"},
            {"object": "commission"},
            {"amount": 0},
        ):
            with self.subTest(data):
                self.assertEqual(self.mails(self.payment(41414141, **data)), 0)

    def test_unknown_email(self):
        self.assertNotGranted(mutate(self.base, ["data", "supporter_email"], "other@example.com"), "unmatched")

    def test_ambiguous_email(self):
        other = self.make_user("other", "other@example.com")
        EmailAddress.objects.create(user=other, email=EMAIL.upper(), verified=True)
        _, out = self.send(self.base)
        self.assertFalse(self.profile(other).is_premium)
        self.assertFalse(self.profile().is_premium)
        self.assertTrue(any("ambiguous_email" in line and "count=2" in line for line in out))

    def test_verified_user_without_profile_gets_one_and_is_granted(self):
        UserProfile.objects.filter(user=self.user).delete()
        self.send(self.base)
        self.assertTrue(self.profile().is_premium_active())

    def test_ambiguous_rows_for_one_user_are_not_ambiguous(self):
        EmailAddress.objects.create(user=self.user, email=EMAIL.upper(), verified=True)
        self.send(self.base)
        self.assertTrue(self.profile().is_premium_active())

    # --- no-shorten guard -------------------------------------------------

    def set_premium(self, plan, expires, source="staff"):
        UserProfile.objects.filter(user=self.user).update(
            is_premium=True, premium_plan=plan, premium_expires_at=expires, premium_payment_source=source
        )

    def test_guard_keeps_longer_yearly(self):
        expires = timezone.now() + timedelta(days=300)
        self.set_premium("yearly", expires, "buymeacoffee")
        _, out = self.send(mutate(self.base, ["data", "amount"], 5))
        p = self.profile()
        self.assertEqual(p.premium_expires_at, expires)
        self.assertEqual(p.premium_plan, "yearly")
        self.assertTrue(any("already_covered" in line for line in out))

    def test_guard_keeps_non_expiring(self):
        self.set_premium("yearly", None, "staff")
        self.send(self.base)
        p = self.profile()
        self.assertIsNone(p.premium_expires_at)
        self.assertEqual(p.premium_payment_source, "staff")

    def test_short_remaining_time_is_extended(self):
        self.set_premium("monthly", timezone.now() + timedelta(days=10))
        self.send(mutate(self.base, ["data", "amount"], 5))
        p = self.profile()
        delta = p.premium_expires_at - (timezone.now() + timedelta(days=30))
        self.assertLess(abs(delta), timedelta(minutes=1))
        self.assertEqual(p.premium_payment_source, "buymeacoffee")

    def test_expired_premium_is_granted_again(self):
        self.set_premium("yearly", timezone.now() - timedelta(days=1))
        self.send(self.base)
        self.assertTrue(self.profile().is_premium_active())

    def test_retry_does_not_change_expiry(self):
        self.send(self.base)
        first = self.profile().premium_expires_at
        resp, _ = self.send(load("donation_created_retry.json"))
        self.assertEqual(resp.status_code, 200)
        self.assertLess(abs(self.profile().premium_expires_at - first), timedelta(seconds=5))

    # --- failures ---------------------------------------------------------

    def test_unexpected_error_is_500(self):
        client = Client(raise_request_exception=False)
        with mock.patch("core.premium.grant_premium", side_effect=RuntimeError("db down")):
            with self.assertNoLogs("core", level="INFO"):
                resp = self.post(self.base, client=client)
        self.assertEqual(resp.status_code, 500)
        self.assertFalse(self.profile().is_premium)


class SecretRedactionTests(SimpleTestCase):
    @override_settings(BUYMEACOFFEE_WEBHOOK_SECRET=SECRET)
    def test_secret_is_redacted(self):
        import logging

        record = logging.LogRecord("core", logging.INFO, __file__, 1, f"leak {SECRET}", None, None)
        RedactSecretsFilter().filter(record)
        self.assertNotIn(SECRET, record.getMessage())
