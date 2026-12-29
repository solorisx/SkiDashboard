"""Custom allauth account adapter with async email support."""

import logging
from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.template.loader import render_to_string
from django.conf import settings
from django.utils import translation

from activities.first_import import queue_first_import
from core.languages import language_of

logger = logging.getLogger(__name__)


class AsyncEmailAccountAdapter(DefaultAccountAdapter):
    """
    Custom account adapter that sends emails asynchronously via Celery
    """

    def send_mail(self, template_prefix, email, context):
        """
        Override to send emails asynchronously via Celery.

        Args:
            template_prefix: Template path prefix (e.g., "account/email/password_reset_key")
            email: Recipient email address
            context: Context dict for rendering the email template
        """
        from core.tasks import send_email_async

        request = context.get("request")

        # Create a simple site object for email context
        class SimpleSite:
            def __init__(self):
                import os

                # Priority: ALLAUTH_SITE_DOMAIN env var > request host > ALLOWED_HOSTS
                allauth_domain = os.getenv("ALLAUTH_SITE_DOMAIN")
                if allauth_domain:
                    self.domain = allauth_domain
                elif request:
                    try:
                        self.domain = request.get_host()
                    except Exception:
                        self.domain = self._get_default_domain()
                else:
                    self.domain = self._get_default_domain()
                self.name = "Slopelog"

            def _get_default_domain(self):
                allowed_hosts = getattr(settings, "ALLOWED_HOSTS", [])
                if allowed_hosts and allowed_hosts[0]:
                    return allowed_hosts[0]
                return "localhost"

        current_site = SimpleSite()

        ctx = {
            "request": request,
            "email": email,
            "current_site": current_site,
        }
        ctx.update(context)

        # In the user's language. Without a user in that of the page, which is all we know about who asked:
        # never look the account up by the address
        user = context.get("user")
        with translation.override(language_of(user) if user else translation.get_language()):
            # Render the email subject
            subject_template = f"{template_prefix}_subject.txt"
            subject = render_to_string(subject_template, ctx).strip()

            # Render the plain text body
            body_template = f"{template_prefix}_message.txt"
            body = render_to_string(body_template, ctx)

            # Try to render HTML version if it exists
            html_body = None
            try:
                html_template = f"{template_prefix}_message.html"
                html_body = render_to_string(html_template, ctx)
            except Exception as e:
                logger.debug(f"No HTML template found for {template_prefix}: {e}")

        # Get sender email
        from_email = self.get_from_email()

        # Send email asynchronously via Celery
        logger.info(f"Queueing email {template_prefix} with subject: {subject}")

        try:
            send_email_async.delay(
                subject=subject, body=body, from_email=from_email, to_emails=[email], html_body=html_body
            )
            logger.info(f"Email {template_prefix} queued successfully")
        except Exception as e:
            logger.error(f"Failed to queue email {template_prefix}: {type(e).__name__}", exc_info=True)
            # Re-raise so allauth knows the email failed
            raise

    def get_client_ip(self, request):
        """Client IP for rate limiting.

        allauth uses the first X-Forwarded-For entry, which the client controls, so bots could
        rotate it to dodge per-IP limits. The last entry is the one appended by our proxy.
        """
        x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
        if x_forwarded_for:
            request.META["HTTP_X_FORWARDED_FOR"] = x_forwarded_for.split(",")[-1].strip()
        return super().get_client_ip(request)

    def is_safe_url(self, url):
        """As allauth, and ``False`` for an address that can't be read."""
        try:
            return super().is_safe_url(url)
        except ValueError:
            return False

    def get_from_email(self):
        """Get the sender email address."""
        return getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@slopelog.com")

    def confirm_email(self, request, email_address):
        """
        Confirm the address. The account's first confirmed address also gets the welcome email, and a Strava account
        linked at sign-up gets its first import.
        """
        user = email_address.user
        # Ask before the parent runs: when an address is changed, allauth removes the old one
        first = not EmailAddress.objects.filter(user=user, verified=True).exclude(pk=email_address.pk).exists()

        confirmed = super().confirm_email(request, email_address)

        if confirmed and first:
            account = SocialAccount.objects.filter(user=user, provider="strava").first()
            if account:
                queue_first_import(user, account.pk)

            logger.info(f"Sending welcome email to user {user.pk}")
            context = {
                "user": user,
                "request": request,
            }
            # The address is confirmed at this point; a mail problem must not fail the page
            try:
                self.send_mail("account/email/welcome", email_address.email, context)
            except Exception as e:
                logger.warning(f"Welcome email not sent to user {user.pk}: {type(e).__name__}")

        return confirmed
