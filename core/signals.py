import logging
from django.dispatch import receiver
from allauth.account.internal.flows.login import record_authentication
from allauth.account.signals import user_signed_up
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.mfa.models import Authenticator
from allauth.mfa.signals import authenticator_added
from allauth.socialaccount.signals import pre_social_login
from django.contrib import messages
from django.contrib.auth.models import User
from django.core.mail import send_mail
from django.conf import settings
from django.http import HttpResponseRedirect
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from activities.strava_link import connected
from .confirm_first import CLIENT_CONNECT_PAGES, before_connecting
from .languages import browser_language
from .models import UserProfile
from .moved import uses_new

logger = logging.getLogger(__name__)


@receiver(user_signed_up)
def create_user_profile(request, user, **kwargs):
    """
    This signal is triggered when a new user signs up via allauth.
    It automatically creates a UserProfile instance, in the browser's language also if that one isn't live yet.
    A profile that is there keeps what it has. Connected first, as "core" is the first app.
    """
    UserProfile.objects.get_or_create(user=user, defaults={"language": browser_language(request)})


@receiver(user_signed_up)
def notify_admin_new_user(request, user, **kwargs):
    """
    Send email notification to admin when a new user signs up via allauth
    """
    try:
        # Get user details
        user_id = user.id
        user_profile_id = UserProfile.objects.get(user=user).id
        date_joined = user.date_joined.strftime("%Y-%m-%d %H:%M:%S UTC")

        # Get signup method (email vs social)
        signup_method = "Email Registration"
        if hasattr(request, "session") and "socialaccount_sociallogin" in request.session:
            signup_method = "Social Account (Strava)"

        # Email subject
        subject = f"New Slopelog User: {user_id}"

        # Email content
        message = f"""
A new user has joined Slopelog!
User ID: {user_id}
User Profile ID: {user_profile_id}
Date Joined: {date_joined}
Signup Method: {signup_method}

Number of Users now: {User.objects.count()}

🔗 Admin Links:
   • View User: /admin/auth/user/{user.id}/change/
   • User Profile: /admin/core/userprofile/{user_profile_id}/change/
    """.strip()

        # Send email to admin
        admin_email = getattr(settings, "DEFAULT_FROM_EMAIL")
        if not admin_email:
            logger.warning("DEFAULT_FROM_EMAIL is not set in settings. Cannot send admin notification.")
            return
        send_mail(
            subject=subject,
            message=message,
            from_email=admin_email,
            recipient_list=[admin_email],
            fail_silently=False,
        )
        logger.info(f"Admin notification sent for new user: {user_id}")

    except Exception as e:
        logger.warning(f"Failed to send admin notification for new user {user_id}: {type(e).__name__}")


def _refuse_second_link(request, came_from):
    """Where to send a user who is signed in at Strava with another account than the one connected."""
    if came_from in CLIENT_CONNECT_PAGES and uses_new(request):
        # A fixed address: the import card says why
        return HttpResponseRedirect("/app/import?strava=second")
    messages.error(
        request,
        _(
            "You're signed in at Strava with another account than the one connected here. "
            "Sign in there with that one, or disconnect Strava here first."
        ),
    )
    return redirect("strava-connection")


@receiver(pre_social_login)
def ask_before_another_athlete(sender, request, sociallogin, **kwargs):
    """Back from Strava with an athlete to be connected. One linked to nobody: ask first, nothing is stored before,
    and refuse it if the user has a link already, as there is only ever one.
    One linked to another account: allauth refuses, and the client's import card says why.
    """
    if sociallogin.account.provider != "strava" or sociallogin.state.get("process") != "connect":
        return
    if not request.user.is_authenticated:
        return
    # "Existing": linked already, to this user or to another one
    if not sociallogin.is_existing:
        # Before the question: nobody is asked to confirm what is refused anyway
        if connected(request.user):
            raise ImmediateHttpResponse(_refuse_second_link(request, sociallogin.state.get("next")))
        answer = before_connecting(request, sociallogin.state.get("next"))
        if answer:
            raise ImmediateHttpResponse(answer)
    # "!=", not "is not": request.user is a lazy wrapper
    elif (
        sociallogin.user != request.user and sociallogin.state.get("next") in CLIENT_CONNECT_PAGES and uses_new(request)
    ):
        # A fixed address: allauth goes on there after refusing
        sociallogin.state["next"] = "/app/import?strava=other"


@receiver(authenticator_added)
def setting_up_confirms(request, user, authenticator, **kwargs):
    """A code of the app was just entered to set it up: the recovery codes come next, not the same question again."""
    if authenticator.type == Authenticator.Type.TOTP:
        record_authentication(request, user, "mfa", id=authenticator.pk, type=authenticator.type)
