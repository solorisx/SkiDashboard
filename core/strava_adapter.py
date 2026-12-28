"""Custom Strava provider adapter with dynamic scope support."""

import logging
from django.http import HttpResponseRedirect
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter, get_adapter
from allauth.socialaccount.providers.base.constants import AuthError
from allauth.socialaccount.providers.oauth2.client import OAuth2Error
from allauth.socialaccount.providers.strava.provider import StravaProvider
from allauth.socialaccount.providers.strava.views import StravaOAuth2Adapter
from core.moved import uses_new
from core.strava_app import fill_from_settings

logger = logging.getLogger(__name__)
logger.info("=" * 80)
logger.info("LOADING core.strava_adapter module")
logger.info("=" * 80)


def _refuses_application(exception):
    """
    True if the answer that allauth quotes in its error says that Strava refuses our app. There is no status, so a
    rate limit answer, which names the application too, is told apart by its code. The text is never logged.
    """
    if not isinstance(exception, OAuth2Error):
        return False
    text = str(exception)
    return '"Application"' in text and "exceeded" not in text.lower()


class CustomStravaProvider(StravaProvider):
    """Custom Strava provider with dynamic scopes."""

    id = "strava"

    def get_default_scope(self):
        """Return default scopes - will be overridden by adapter."""
        logger.debug("CustomStravaProvider.get_default_scope called")
        return ["read", "activity:read"]

    def get_scope(self):
        """Override to return dynamic scopes based on user preferences as comma-separated string."""
        logger.debug("CustomStravaProvider.get_scope called")
        # The provider has self.request available from __init__
        scopes = get_dynamic_strava_scope(self.request)
        # Return as comma-separated string for Strava (not a list!)
        scope_str = ",".join(scopes)
        logger.info(f"CustomStravaProvider.get_scope returning string: {scope_str}")
        return [scope_str]

    def get_scope_delimiter(self):
        """Override to use comma instead of space for Strava."""
        logger.debug("CustomStravaProvider.get_scope_delimiter called - returning comma")
        return ","


class CustomStravaOAuth2Adapter(StravaOAuth2Adapter):
    """Custom OAuth2 adapter for Strava with dynamic scopes."""

    def get_provider(self):
        """Return custom provider instance."""
        # Get the app from the parent class method
        provider = super().get_provider()
        # Return our custom provider with the same request and app
        return CustomStravaProvider(self.request, app=provider.app)

    def complete_login(self, request, app, token, **kwargs):
        """
        As in allauth, but a refused profile request (401, 429) ends on the error page: allauth would read the
        athlete id from the refusal and fail with a KeyError.
        """
        with get_adapter().get_requests_session() as session:
            response = session.get(self.profile_url, headers={"Authorization": f"Bearer {token.token}"})
        if response.status_code != 200:
            raise OAuth2Error(f"Strava profile request answered {response.status_code}")
        athlete = response.json()  # not JSON: a RequestException, which allauth handles
        if not isinstance(athlete, dict) or not athlete.get("id"):
            raise OAuth2Error("Strava profile has no athlete id")
        return self.get_provider().sociallogin_from_response(request, athlete)

    def get_scope_delimiter(self):
        """Override to use comma instead of space for Strava."""
        logger.debug("CustomStravaOAuth2Adapter.get_scope_delimiter called - returning comma")
        return ","

    def get_auth_params(self, request, action):
        """Override auth params to set comma-separated scopes."""
        logger.debug("=" * 80)
        logger.debug("CustomStravaOAuth2Adapter.get_auth_params called!")

        params = super().get_auth_params(request, action)

        logger.debug(f"Params from super: {params}")

        # Get dynamic scopes
        scopes = get_dynamic_strava_scope(request)
        scope_str = ",".join(scopes)

        logger.debug(f"Dynamic scopes: {scopes}")
        logger.debug(f"Scope string: {scope_str}")

        # Override scope
        params["scope"] = scope_str

        logger.debug(f"Final params: {params}")
        logger.debug("=" * 80)

        return params


class CustomSocialAccountAdapter(DefaultSocialAccountAdapter):
    """
    Custom adapter that modifies Strava scopes based on user preferences.
    """

    def list_apps(self, request, provider=None, client_id=None):
        """As in allauth, with the Strava app's settings from the environment. Every lookup of an app comes here."""
        apps = super().list_apps(request, provider=provider, client_id=client_id)
        for app in apps:
            if app.provider == "strava":
                fill_from_settings(app)
        return apps

    def on_authentication_error(self, request, provider, error=None, exception=None, extra_context=None):
        """
        Log a cancelled or failed sign-in; allauth then shows its own page. Connecting that was cancelled from the
        client's import screen goes back there instead.

        Types and codes only: the exception text can quote Strava's response.
        """
        level = logging.INFO if error == AuthError.CANCELLED else logging.WARNING
        if _refuses_application(exception):
            level = logging.ERROR  # nobody can sign in with Strava: mailed
        logger.log(
            level,
            f"Strava authentication error: provider={provider.id}, error={error}, exception={type(exception).__name__}",
        )
        state = (extra_context or {}).get("state") or {}
        if (
            error == AuthError.CANCELLED
            and state.get("process") == "connect"
            and state.get("next") == "/app/import"
            and uses_new(request)
        ):
            raise ImmediateHttpResponse(HttpResponseRedirect("/app/import?strava=cancelled"))

    def pre_social_login(self, request, sociallogin):
        """
        Called after successful social login, before the login is processed.
        Clear reauth flags if present.
        """
        super().pre_social_login(request, sociallogin)

        # Clear reauth session flags after successful reauth
        if sociallogin.account.provider == "strava":
            if "strava_reauth_needed" in request.session:
                del request.session["strava_reauth_needed"]
                logger.info("Cleared strava_reauth_needed flag")
            if "strava_reauth_write_scope" in request.session:
                del request.session["strava_reauth_write_scope"]
                logger.info("Cleared strava_reauth_write_scope flag")
            request.session.pop("strava_ask_private", None)


def get_dynamic_strava_scope(request):
    """
    Determine Strava scope dynamically based on user preferences.
    Returns a list of scopes (NOT a string).
    """
    # Base scopes that are always required
    scopes = ["read", "activity:read"]

    # Check what the user has switched on
    if request and hasattr(request, "user") and request.user.is_authenticated:
        try:
            from core.models import UserProfile

            profile = UserProfile.objects.get(user=request.user)
            if profile.opt_in_strava_write:
                scopes.append("activity:write")
                logger.info(f"Adding activity:write scope for user {request.user.id}")
            if profile.strava_read_private:
                scopes.append("activity:read_all")
        except UserProfile.DoesNotExist:
            logger.debug("No profile found for user")
        except Exception as e:
            logger.warning(f"Could not check user profile for Strava scopes: {type(e).__name__}")

    # Also check session for reauth scenario
    if request and hasattr(request, "session"):
        if request.session.get("strava_reauth_write_scope", False):
            if "activity:write" not in scopes:
                scopes.append("activity:write")
            logger.info("Adding activity:write scope from session reauth flag")
        # Asked for in the settings (activities.strava_link)
        if request.session.get("strava_ask_private", False) and "activity:read_all" not in scopes:
            scopes.append("activity:read_all")

    logger.info(f"Strava scopes (list): {scopes}")
    return scopes
