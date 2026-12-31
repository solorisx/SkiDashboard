from celery import Task, shared_task
from django.core.mail import BadHeaderError, EmailMultiAlternatives
from datetime import timedelta
import logging
import re
import smtplib
import traceback
from time import monotonic

try:
    from anymail.exceptions import AnymailError
except ImportError:  # anymail is optional
    AnymailError = None

logger = logging.getLogger(__name__)

_EMAIL_RE = re.compile(r"(?<![^\s<>()\[\]{},;:'\"])[^\s<>()\[\]{},;:'\"]+@[^\s<>()\[\]{},;:'\"]+")


def _redact_addresses(text):
    """Replace anything that looks like an email address with ``[email]``.

    Known, accepted over-redaction: our own sender address is redacted too (e.g. SMTPSenderRefused), and an address
    followed by a literal ``\\r\\n`` inside a bytes repr can swallow the next word. Percent-encoded (%40) addresses
    are not caught.
    """
    return _EMAIL_RE.sub("[email]", text)


def _describe_email_error(exc):
    """Log-safe description of a mail error: type name plus text with addresses redacted."""
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        # str() of this exception is the dict of refused addresses; describe the replies instead
        replies = sorted(
            {
                (code, _redact_addresses(msg.decode(errors="replace") if isinstance(msg, bytes) else str(msg)))
                for code, msg in exc.recipients.values()
            }
        )
        return f"{type(exc).__name__} replies={replies}"
    if isinstance(exc, BadHeaderError):
        return type(exc).__name__  # its text quotes the header, e.g. the subject
    return f"{type(exc).__name__}: {_redact_addresses(str(exc))}"


class RedactedEmailError(Exception):
    """Stand-in for a send failure that carries only its log-safe description, for Celery to retry or report."""


def _is_mail_error(exc):
    mail_errors = (smtplib.SMTPException,) + ((AnymailError,) if AnymailError else ())
    return isinstance(exc, mail_errors)


class HiddenArgumentsTask(Task):
    """A task whose arguments monitoring never gets: its messages describe them with a placeholder.

    A retry is published through ``apply_async`` too. The arguments the worker runs with are not changed.
    """

    def apply_async(self, *args, **options):
        return super().apply_async(*args, **{**options, "argsrepr": "(hidden)", "kwargsrepr": "(hidden)"})


@shared_task(base=HiddenArgumentsTask, bind=True, max_retries=3, default_retry_delay=60)
def send_email_async(self, subject, body, from_email, to_emails, html_body=None):
    """
    Send email asynchronously via Celery to prevent blocking web workers.

    Args:
        subject: Email subject
        body: Plain text email body
        from_email: Sender email address
        to_emails: List of recipient email addresses
        html_body: Optional HTML version of the email body
    """
    try:
        logger.info(f"Sending email to {len(to_emails)} recipient(s), task {self.request.id}")

        msg = EmailMultiAlternatives(subject=subject, body=body, from_email=from_email, to=to_emails)

        if html_body:
            msg.attach_alternative(html_body, "text/html")

        msg.send()

        logger.info(f"Email sent successfully to {len(to_emails)} recipient(s), task {self.request.id}")
        return True

    except Exception as exc:
        if _is_permanent_email_failure(exc):
            # e.g. "554 5.7.1 ... is rbl blacklisted": retrying only repeats the rejection and hurts sender reputation
            logger.warning(
                f"Permanent failure sending email to {len(to_emails)} recipient(s), task {self.request.id}, "
                f"not retrying: {_describe_email_error(exc)}"
            )
            return False
        # No exc_info: the traceback ends with the unredacted exception text. Frames carry no address,
        # so keep them for non-mail errors (backend misconfiguration, code bugs).
        message = (
            f"Failed to send email to {len(to_emails)} recipient(s), task {self.request.id} "
            f"(attempt {self.request.retries + 1} of {self.max_retries + 1}): {_describe_email_error(exc)}"
        )
        if not _is_mail_error(exc):
            message += "\n" + "".join(traceback.format_tb(exc.__traceback__))
        # Another attempt follows until the last one: only then is the mail lost
        logger.log(logging.ERROR if self.request.retries >= self.max_retries else logging.WARNING, message)
        error = RedactedEmailError(_describe_email_error(exc))

    # Outside the except block, so that the original exception is not chained to the one Celery logs
    raise self.retry(exc=error)


def _is_permanent_email_failure(exc):
    """True for rejections that will not succeed on retry (SMTP 5xx, refused recipients, invalid addresses)."""
    import smtplib

    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        # Maps each refused recipient to (code, message); a 4xx (e.g. 450 mailbox busy) may succeed later
        replies = exc.recipients.values()
        return bool(replies) and all(500 <= code < 600 for code, _ in replies)
    if isinstance(exc, smtplib.SMTPResponseException) and 500 <= exc.smtp_code < 600:
        return True
    try:
        from anymail.exceptions import AnymailInvalidAddress, AnymailRecipientsRefused
    except ImportError:
        return False
    return isinstance(exc, (AnymailInvalidAddress, AnymailRecipientsRefused))


@shared_task
def send_premium_expiry_reminders():
    """Daily task: send 30-day and 7-day expiry warning emails to expiring premium users."""
    from django.utils import timezone
    from django.conf import settings
    from core.models import UserProfile

    if not settings.PREMIUM_ENABLED:
        return

    now = timezone.now()
    from_email = getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@example.com")

    # 30-day reminders
    for profile in UserProfile.objects.filter(
        is_premium=True,
        premium_expiry_30d_notified=False,
        premium_expires_at__range=(now, now + timedelta(days=31)),
    ).select_related("user"):
        subject = "Your Slopelog Premium expires in 30 days"
        body = (
            f"Hi {profile.user.get_full_name() or profile.user.username},\n\n"
            f"Your Slopelog Premium membership expires on "
            f"{profile.premium_expires_at.strftime('%B %d, %Y')}.\n\n"
            "To keep full access to all seasons and unlimited sync history, "
            "consider supporting the project again at https://buymeacoffee.com/slopelog\n\n"
            "Thanks for being a supporter!\nThe Slopelog Team"
        )
        send_email_async.delay(subject, body, from_email, [profile.user.email])
        profile.premium_expiry_30d_notified = True
        profile.save(update_fields=["premium_expiry_30d_notified"])
        logger.info(f"Queued 30-day expiry reminder for user {profile.user_id}")

    # 7-day reminders
    for profile in UserProfile.objects.filter(
        is_premium=True,
        premium_expiry_7d_notified=False,
        premium_expires_at__range=(now, now + timedelta(days=8)),
    ).select_related("user"):
        subject = "Your Slopelog Premium expires in 7 days"
        body = (
            f"Hi {profile.user.get_full_name() or profile.user.username},\n\n"
            f"Your Slopelog Premium expires on "
            f"{profile.premium_expires_at.strftime('%B %d, %Y')} — that's in about 7 days.\n\n"
            "Support the project to keep full access: https://buymeacoffee.com/slopelog\n\n"
            "Thanks!\nThe Slopelog Team"
        )
        send_email_async.delay(subject, body, from_email, [profile.user.email])
        profile.premium_expiry_7d_notified = True
        profile.save(update_fields=["premium_expiry_7d_notified"])
        logger.info(f"Queued 7-day expiry reminder for user {profile.user_id}")


# Each of these calls Strava
UNCONFIRMED_SIGN_UPS_PER_RUN = 20


@shared_task
def purge_unverified_users():
    """Daily task: delete sign-ups that were never confirmed.

    Takes accounts older than UNVERIFIED_USER_RETENTION_DAYS that have no verified email address and no activities:
    those without a Strava link, and Strava sign-ups that have an address and never signed in. At most
    UNCONFIRMED_SIGN_UPS_PER_RUN of the latter go in one run, each like a deleted account, which disconnects Strava.
    Staff, superusers and premium users are kept.
    """
    from django.conf import settings
    from django.contrib.auth.models import User
    from django.utils import timezone

    cutoff = timezone.now() - timedelta(days=settings.UNVERIFIED_USER_RETENTION_DAYS)
    unconfirmed = (
        User.objects.filter(date_joined__lt=cutoff, is_staff=False, is_superuser=False, activity__isnull=True)
        .exclude(emailaddress__verified=True)
        .exclude(userprofile__is_premium=True)
    )
    stale = unconfirmed.filter(socialaccount__isnull=True)

    deleted, per_model = User.objects.filter(pk__in=list(stale.values_list("pk", flat=True))).delete()
    logger.info(f"Purged unverified users older than {settings.UNVERIFIED_USER_RETENTION_DAYS} days ({deleted} rows)")
    sign_ups, found = _purge_strava_sign_ups(unconfirmed)
    # Totals only: core/status.py shows them
    return {"accounts": per_model.get("auth.User", 0), "strava_sign_ups": sign_ups, "strava_sign_ups_found": found}


def _purge_strava_sign_ups(unconfirmed):
    """Delete the oldest of the ``unconfirmed`` users who signed up through Strava and never signed in.

    Returns how many were deleted and how many there were.
    """
    from allauth.account.models import EmailAddress
    from allauth.socialaccount.models import SocialAccount
    from django.db import OperationalError
    from django.db.models import Exists, OuterRef

    from core.account_deletion import delete_account, disconnect_strava, is_busy

    sign_ups = unconfirmed.filter(
        Exists(SocialAccount.objects.filter(user_id=OuterRef("pk"), provider="strava")),
        Exists(EmailAddress.objects.filter(user_id=OuterRef("pk"))),
        last_login__isnull=True,
    )
    user_ids = list(sign_ups.order_by("date_joined", "pk").values_list("pk", flat=True))
    count = 0
    for user_id in user_ids[:UNCONFIRMED_SIGN_UPS_PER_RUN]:
        try:
            # Again: the user may have confirmed or signed in since the list was made
            if not sign_ups.filter(pk=user_id).exists():
                continue
            started = monotonic()
            link = delete_account(user_id)
            if link is None:
                continue
            count += 1
            disconnect_strava(user_id, link, started)
            try:
                clean_up_deleted_user.delay(user_id)
            except Exception as exc:
                logger.warning("Clean-up of user %s not queued: %s", user_id, type(exc).__name__)
        except Exception as exc:
            busy = isinstance(exc, OperationalError) and is_busy(exc)
            logger.log(
                logging.WARNING if busy else logging.ERROR,
                "Purge of the Strava sign-up of user %s failed: %s",
                user_id,
                type(exc).__name__,
            )
    logger.info("Purged %s of %s unconfirmed Strava sign-ups", count, len(user_ids))
    return count, len(user_ids)


@shared_task(ignore_result=True)
def clean_up_deleted_user(user_id):
    """Remove what a deleted account leaves behind: sessions, cache entries and admin log entries about it.

    Does nothing while the user exists. Safe to run twice.
    """
    from django.contrib.auth import SESSION_KEY
    from django.contrib.auth.models import User
    from django.contrib.sessions.models import Session
    from django.core.cache import cache
    from django.utils import timezone

    from activities import history_import, polar_history, sync_status
    from activities.utils import completeness_cache
    from core import admin_log

    if User.objects.filter(pk=user_id).exists():
        return
    # A session does not say whose it is without being decoded
    sessions = Session.objects.filter(expire_date__gt=timezone.now())
    keys = [s.pk for s in sessions.iterator() if s.get_decoded().get(SESSION_KEY) == str(user_id)]
    Session.objects.filter(pk__in=keys).delete()
    cache.delete(sync_status.key(user_id))
    history_import.forget(user_id)
    polar_history.forget(user_id)
    completeness_cache.forget(user_id)
    admin_log.delete_entries_about_missing_objects()


@shared_task(ignore_result=True)
def clear_expired_sessions_and_admin_log():
    """Daily task: delete expired sessions, which Django leaves in the database, and admin log entries about
    objects that are gone (core/admin_log.py)."""
    from django.core.management import call_command

    from core import admin_log

    call_command("clearsessions")
    admin_log.delete_entries_about_missing_objects()


@shared_task(ignore_result=True)
def check_database():
    """Daily task: report a database that needs a repair by hand (core/database_check.py)."""
    from core import database_check

    return database_check.run()


@shared_task(name="core.tasks.send_error_report", ignore_result=True)
def send_error_report(payload):
    """Mail an error report (core/error_reports.py). Never fails and never retries: that could loop."""
    from core import error_reports

    with error_reports.reporting():
        try:
            error_reports.deliver(payload)
        except Exception as exc:
            logger.warning("Error report not sent: %s", type(exc).__name__)


@shared_task(bind=True, max_retries=None, soft_time_limit=300, time_limit=360)
def prepare_data_download(self, download_id, requested_on, keys):
    """Prepare a user's data download; one at a time over all users, others try again."""
    from core import data_download

    if not data_download.prepare(download_id, requested_on, keys):
        raise self.retry(countdown=data_download.RETRY_SECONDS)


@shared_task
def clean_up_data_downloads():
    """Hourly task: delete data downloads that are over."""
    from core import data_download

    return data_download.clean_up()
