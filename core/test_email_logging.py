import smtplib
import time
from datetime import timedelta
from unittest import mock

from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.models import EmailAddress
from anymail.exceptions import AnymailAPIError, AnymailRecipientsRefused
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from core.account_adapter import AsyncEmailAccountAdapter
from core.models import UserProfile
from core.tasks import RedactedEmailError, _redact_addresses, send_email_async, send_premium_expiry_reminders

ADDR = "pii-recipient@example.test"


class LogAssertionsMixin:
    def assertNoAddress(self, cm):
        for line in cm.output:
            self.assertNotIn(ADDR, line)
        for record in cm.records:
            self.assertNotIn(ADDR, record.getMessage())


class SendEmailAsyncLoggingTests(LogAssertionsMixin, TestCase):
    def _run(self, exc=None, retry_raises=False, to=None):
        with mock.patch("core.tasks.EmailMultiAlternatives") as msg_cls:
            msg_cls.return_value.send.side_effect = exc
            with mock.patch(
                "core.tasks.send_email_async.retry", side_effect=RuntimeError("retry") if retry_raises else None
            ):
                with self.assertLogs("core", level="DEBUG") as cm:
                    send_email_async.apply(args=("Subj", "b", "from@example.com", to or [ADDR]))
        return cm

    def _messages(self, cm):
        return [r.getMessage() for r in cm.records]

    def test_success(self):
        cm = self._run()
        self.assertNoAddress(cm)
        messages = self._messages(cm)
        self.assertTrue(any(m.startswith("Sending email to 1 recipient(s), task ") for m in messages))
        self.assertTrue(any(m.startswith("Email sent successfully to 1 recipient(s), task ") for m in messages))
        self.assertFalse(any("Subj" in m for m in messages))

    def test_permanent_failure_with_address_in_text(self):
        cm = self._run(smtplib.SMTPDataError(554, f"5.7.1 {ADDR} is rbl blacklisted".encode()))
        self.assertNoAddress(cm)
        self.assertTrue(any("SMTPDataError" in m and "1 recipient(s), task " in m for m in self._messages(cm)))
        self.assertFalse(any("Subj" in m for m in self._messages(cm)))

    def test_header_error_logs_the_type_only(self):
        with mock.patch("core.tasks.send_email_async.retry", side_effect=RuntimeError("retry")) as retry:
            with self.assertLogs("core", level="DEBUG") as cm:
                send_email_async.apply(args=("Secret\nsubject", "b", "from@example.com", [ADDR]))
        self.assertNoAddress(cm)
        self.assertFalse(any("Secret" in line for line in cm.output))
        self.assertTrue(any("BadHeaderError" in line for line in cm.output))
        self.assertEqual(str(retry.call_args.kwargs["exc"]), "BadHeaderError")

    def test_permanent_failure_recipients_refused(self):
        cm = self._run(smtplib.SMTPRecipientsRefused({ADDR: (550, b"5.1.1 mailbox unavailable")}))
        self.assertNoAddress(cm)
        self.assertTrue(any("SMTPRecipientsRefused" in m and "550" in m for m in self._messages(cm)))

    def test_retryable_failure_recipients_refused(self):
        cm = self._run(smtplib.SMTPRecipientsRefused({ADDR: (450, b"4.2.1 mailbox busy")}), retry_raises=True)
        self.assertNoAddress(cm)
        self.assertEqual([r.levelname for r in cm.records if r.levelname == "ERROR"], [])
        warnings = [r.getMessage() for r in cm.records if r.levelname == "WARNING"]
        self.assertEqual(len(warnings), 1)
        self.assertIn("attempt 1 of 4", warnings[0])
        self.assertNotIn("retrying", warnings[0])
        self.assertTrue(all(r.exc_info is None for r in cm.records))

    def test_permanent_failure_anymail(self):
        cm = self._run(AnymailRecipientsRefused(f"Rejected {ADDR}"))
        self.assertNoAddress(cm)
        self.assertTrue(any("AnymailRecipientsRefused" in m for m in self._messages(cm)))

    def test_retryable_failure_anymail_multiline(self):
        cm = self._run(
            AnymailAPIError(
                f'Mailgun said: {{"to": "{ADDR}"}}\nmore',
                status_code=400,
                esp_name="Mailgun",
                response=mock.Mock(status_code=400, reason="Bad Request", json=lambda: {"to": [ADDR]}),
            ),
            retry_raises=True,
        )
        self.assertNoAddress(cm)
        warnings = [r.getMessage() for r in cm.records if r.levelname == "WARNING"]
        self.assertTrue(any("AnymailAPIError" in m for m in warnings))
        self.assertFalse(any('File "' in m for m in warnings))

    def test_retryable_failure_non_mail_bug_keeps_frames(self):
        cm = self._run(RuntimeError(f"boom {ADDR}"), retry_raises=True)
        self.assertNoAddress(cm)
        warnings = [r.getMessage() for r in cm.records if r.levelname == "WARNING"]
        self.assertTrue(any('File "' in m for m in warnings))

    def test_last_attempt_raises_redacted_exception(self):
        exc = smtplib.SMTPDataError(451, f"try later {ADDR}".encode())
        with mock.patch("core.tasks.EmailMultiAlternatives") as msg_cls:
            msg_cls.return_value.send.side_effect = exc
            with self.assertLogs("core", level="DEBUG") as cm:
                result = send_email_async.apply(args=("Subj", "b", "from@example.com", [ADDR]), retries=3)
        self.assertNoAddress(cm)
        self.assertEqual(result.state, "FAILURE")
        self.assertIsInstance(result.result, RedactedEmailError)
        self.assertNotIn(ADDR, str(result.result))
        errors = [r.getMessage() for r in cm.records if r.levelname == "ERROR"]
        self.assertTrue(any("attempt 4 of 4" in m for m in errors))

    def _attempts(self, side_effect):
        """Send through Celery's own retries; return the logs of the task's logger."""
        with mock.patch("core.tasks.EmailMultiAlternatives") as msg_cls:
            msg_cls.return_value.send.side_effect = side_effect
            with self.assertLogs("core.tasks", level="DEBUG") as cm:
                send_email_async.apply(args=("Subj", "b", "from@example.com", [ADDR]))
        self.assertNoAddress(cm)
        return msg_cls.return_value.send.call_count, [(r.levelname, r.getMessage()) for r in cm.records]

    def test_a_mail_that_fails_then_works_logs_no_error(self):
        attempts, logged = self._attempts([smtplib.SMTPDataError(451, b"later"), None])
        self.assertEqual(attempts, 2)
        self.assertEqual([level for level, _ in logged if level not in ("INFO", "DEBUG")], ["WARNING"])

    def test_a_mail_that_never_works_is_an_error_at_the_last_attempt_only(self):
        attempts, logged = self._attempts(smtplib.SMTPDataError(451, b"later"))
        self.assertEqual(attempts, 4)
        failures = [(level, message.split("(")[2].split(")")[0]) for level, message in logged if "Failed" in message]
        self.assertEqual(
            failures,
            [
                ("WARNING", "attempt 1 of 4"),
                ("WARNING", "attempt 2 of 4"),
                ("WARNING", "attempt 3 of 4"),
                ("ERROR", "attempt 4 of 4"),
            ],
        )

    def test_a_permanent_refusal_is_a_warning(self):
        attempts, logged = self._attempts(smtplib.SMTPDataError(554, b"refused"))
        self.assertEqual(attempts, 1)
        self.assertEqual([level for level, message in logged if "Permanent failure" in message], ["WARNING"])
        self.assertNotIn("ERROR", [level for level, _ in logged])

    def test_many_identical_refusals_give_one_entry(self):
        refused = {f"user{i}@example.test": (550, b"5.1.1 mailbox unavailable") for i in range(50)}
        cm = self._run(smtplib.SMTPRecipientsRefused(refused))
        self.assertNoAddress(cm)
        for line in cm.output:
            self.assertNotIn("@example.test", line)
        warning = [r.getMessage() for r in cm.records if r.levelname == "WARNING"][0]
        self.assertEqual(warning.count("(550,"), 1)


@override_settings(PREMIUM_ENABLED=True)
class ExpiryReminderLoggingTests(LogAssertionsMixin, TestCase):
    def test_reminders_log_user_id_only(self):
        user = User.objects.create_user("pii-user", email=ADDR)
        UserProfile.objects.update_or_create(
            user=user,
            defaults={
                "is_premium": True,
                "premium_expires_at": timezone.now() + timedelta(days=5),
                "premium_expiry_30d_notified": False,
                "premium_expiry_7d_notified": False,
            },
        )
        with mock.patch("core.tasks.send_email_async.delay") as delay:
            with self.assertLogs("core", level="DEBUG") as cm:
                send_premium_expiry_reminders()
        self.assertNoAddress(cm)
        messages = [r.getMessage() for r in cm.records]
        self.assertIn(f"Queued 30-day expiry reminder for user {user.id}", messages)
        self.assertIn(f"Queued 7-day expiry reminder for user {user.id}", messages)
        self.assertEqual(delay.call_count, 2)
        for call in delay.call_args_list:
            self.assertEqual(call.args[3], [ADDR])


class AdapterLoggingTests(LogAssertionsMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user("pii-adapter", email=ADDR)

    def _send(self):
        return AsyncEmailAccountAdapter().send_mail("account/email/welcome", ADDR, {"user": self.user, "request": None})

    def test_queue_success(self):
        with mock.patch("core.tasks.send_email_async.delay") as delay:
            with self.assertLogs("core", level="DEBUG") as cm:
                self._send()
        self.assertNoAddress(cm)
        messages = [r.getMessage() for r in cm.records]
        self.assertTrue(any("account/email/welcome" in m and "Queueing" in m for m in messages))
        self.assertEqual(delay.call_args.kwargs["to_emails"], [ADDR])

    def test_queue_failure_reraises_without_address(self):
        with mock.patch("core.tasks.send_email_async.delay", side_effect=ConnectionError("broker down")):
            with self.assertLogs("core", level="DEBUG") as cm:
                with self.assertRaises(ConnectionError):
                    self._send()
        self.assertNoAddress(cm)
        self.assertTrue(any("ConnectionError" in r.getMessage() for r in cm.records))

    def test_confirm_email_logs_user_id(self):
        email_address = EmailAddress.objects.create(user=self.user, email=ADDR)
        with mock.patch.object(DefaultAccountAdapter, "confirm_email", return_value=True):
            with mock.patch("core.tasks.send_email_async.delay"):
                with self.assertLogs("core", level="DEBUG") as cm:
                    AsyncEmailAccountAdapter().confirm_email(None, email_address)
        self.assertNoAddress(cm)
        self.assertIn(f"Sending welcome email to user {self.user.pk}", [r.getMessage() for r in cm.records])


class RedactAddressesTests(TestCase):
    def test_redacts_bracketed_quoted_and_bare(self):
        text = f"to <{ADDR}> and '{ADDR}' and \"{ADDR}\" and {ADDR} done"
        out = _redact_addresses(text)
        self.assertNotIn(ADDR, out)
        self.assertEqual(out, "to <[email]> and '[email]' and \"[email]\" and [email] done")

    def test_long_input_without_separators_is_fast(self):
        start = time.monotonic()
        out = _redact_addresses("a" * 100_000 + "@example.test")
        self.assertLess(time.monotonic() - start, 1)
        self.assertEqual(out, "[email]")
