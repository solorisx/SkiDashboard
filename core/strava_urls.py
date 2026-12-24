"""Custom Strava OAuth URLs with dynamic scope support."""

from allauth.socialaccount.providers.oauth2.views import (
    OAuth2CallbackView,
    OAuth2LoginView,
)
from functools import wraps
from allauth.utils import get_request_param
from django.urls import path
from activities.strava_link import SETTINGS_PATH, connected, end_write_wish
from core.confirm_first import before_connecting
from core.strava_adapter import CustomStravaOAuth2Adapter
import logging

logger = logging.getLogger(__name__)
logger.info("=" * 80)
logger.info("LOADING core.strava_urls module")
logger.info("=" * 80)


# Create view instances using our custom adapter
oauth2_login = OAuth2LoginView.adapter_view(CustomStravaOAuth2Adapter)
oauth2_callback = OAuth2CallbackView.adapter_view(CustomStravaOAuth2Adapter)

logger.info(f"Created oauth2_login view: {oauth2_login}")
logger.info(f"Created oauth2_callback view: {oauth2_callback}")


@wraps(oauth2_login)
def login(request, *args, **kwargs):
    # A wish to write is for the way the client started; any other way of connecting ends it
    if (request.POST.get("next") or request.GET.get("next")) != SETTINGS_PATH:
        end_write_wish(request)
    # Asked here too, to spare the way to Strava and back. With a link, only Strava can tell whether it is another one
    user = request.user
    if get_request_param(request, "process") == "connect" and user.is_authenticated and not connected(user):
        answer = before_connecting(request, get_request_param(request, "next"))
        if answer:
            return answer
    return oauth2_login(request, *args, **kwargs)


@wraps(oauth2_callback)
def callback(request, *args, **kwargs):
    # Without a code: cancelled at Strava, or refused there
    if "code" not in request.GET:
        end_write_wish(request)
    return oauth2_callback(request, *args, **kwargs)


urlpatterns = [
    path("", login, name="strava_login"),
    path("callback/", callback, name="strava_callback"),
]
