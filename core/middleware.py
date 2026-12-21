from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
import logging

logger = logging.getLogger(__name__)

# Exact matches only (not prefixes). A redirected service worker script fails to register.
EXACT_EXEMPT_PATHS = frozenset({"/sw.js", "/manifest.webmanifest"})


class RequestBodyLimitMiddleware:
    """
    Reject requests whose declared ``Content-Length`` exceeds a limit, before anything reads the body.

    Must be the first entry of ``MIDDLEWARE``. The limit is ``REQUEST_BODY_PATH_MAX_BYTES[path]`` (exact match)
    or else ``REQUEST_BODY_MAX_BYTES``; both settings are read per request. A malformed ``Content-Length``
    gets a 400. A missing header passes: under WSGI a body without ``Content-Length`` (e.g. chunked) is never
    read (Django reads at most ``CONTENT_LENGTH`` bytes, 0 if absent). That guarantee is WSGI-only.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        raw_length = request.META.get("CONTENT_LENGTH")
        if raw_length:
            raw_length = raw_length.strip()
            if not (raw_length.isascii() and raw_length.isdigit()):
                return self._reject(request, 400, "Bad request.", raw_length)
            limits = getattr(settings, "REQUEST_BODY_PATH_MAX_BYTES", {})
            limit = limits.get(request.path_info, settings.REQUEST_BODY_MAX_BYTES)
            # Compare by digit count first: int() on a huge digit string raises ValueError.
            if len(raw_length) > len(str(limit)) or int(raw_length) > limit:
                return self._reject(request, 413, "Request body too large.", raw_length)
        return self.get_response(request)

    @staticmethod
    def _reject(request, status, message, raw_length):
        logger.warning(
            "Request body rejected (%s): path=%.200r content_length=%.40r", status, request.path_info, raw_length
        )
        response = HttpResponse(message, status=status, content_type="text/plain")
        response["Connection"] = "close"
        return response


class ProfileConfirmationMiddleware:
    """
    Middleware to ensure users confirm their profile settings after signup.
    Redirects to profile page if profile is not confirmed, except for specific URLs.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Check if user is authenticated
        if request.user.is_authenticated:
            # Skip check for certain URLs
            exempt_paths = [
                reverse("profile_management"),
                reverse("account_logout"),
                reverse("account_delete"),
                "/admin/",  # Django admin
                "/static/",  # Static files
                "/media/",  # Media files
            ]

            # Check if current path should be skipped
            current_path = request.path
            is_exempt = current_path in EXACT_EXEMPT_PATHS or any(
                current_path.startswith(path) for path in exempt_paths
            )

            if not is_exempt:
                try:
                    profile = request.user.userprofile
                    if not profile.profile_confirmed:
                        logger.info(
                            f"User {request.user.username} has not confirmed profile, redirecting to profile page"
                        )
                        return redirect("profile_management")
                except Exception as e:
                    # If UserProfile doesn't exist or any other error, let it pass
                    # The profile will be created when they visit the profile page
                    logger.debug(f"ProfileConfirmationMiddleware exception: {e}")
                    pass

        response = self.get_response(request)
        return response
