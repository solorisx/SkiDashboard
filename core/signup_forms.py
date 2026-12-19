"""Signup form with an optional Cloudflare Turnstile bot check.

Kept out of core/forms.py because allauth imports ACCOUNT_FORMS classes lazily and
importing allauth.account.forms from a module loaded at startup can be circular.
"""

import logging

import requests
from allauth.account.forms import SignupForm
from django import forms
from django.conf import settings
from django.utils.translation import gettext_lazy as _

logger = logging.getLogger(__name__)

TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
TURNSTILE_RESPONSE_FIELD = "cf-turnstile-response"


def turnstile_enabled():
    return bool(settings.TURNSTILE_SITE_KEY and settings.TURNSTILE_SECRET_KEY)


def _client_ip():
    try:
        from allauth.core import context
        from core.account_adapter import AsyncEmailAccountAdapter

        request = context.request
        return AsyncEmailAccountAdapter(request).get_client_ip(request) if request else None
    except Exception:
        return None


def verify_turnstile(token, remote_ip=None):
    """True if Cloudflare accepts the token.

    Fails open only when Cloudflare can't be reached, so an outage doesn't block every signup;
    the honeypot, rate limit and unverified-user purge still apply then.
    """
    if not token:
        return False
    data = {"secret": settings.TURNSTILE_SECRET_KEY, "response": token}
    if remote_ip:
        data["remoteip"] = remote_ip
    try:
        resp = requests.post(TURNSTILE_VERIFY_URL, data=data, timeout=5)
        resp.raise_for_status()
        result = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning(f"Turnstile verification unavailable, allowing signup: {exc}")
        return True
    if not result.get("success"):
        logger.info(f"Turnstile rejected signup: {result.get('error-codes')}")
        return False
    return True


class TurnstileSignupForm(SignupForm):
    @property
    def turnstile_site_key(self):
        return settings.TURNSTILE_SITE_KEY if turnstile_enabled() else ""

    def clean(self):
        cleaned_data = super().clean()
        if turnstile_enabled() and not verify_turnstile(self.data.get(TURNSTILE_RESPONSE_FIELD), _client_ip()):
            raise forms.ValidationError(_("Please complete the bot check and try again."))
        return cleaned_data
