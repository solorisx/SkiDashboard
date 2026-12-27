from django.conf import settings
from django.http import Http404, HttpResponse
from django.utils import translation
from django.utils.cache import patch_vary_headers
from django.utils.functional import Promise
import logging

from core.languages import KNOWN, browser_language, language_of, live, offered

logger = logging.getLogger(__name__)

# The pages that exist in every language, by ``resolver_match.view_name`` (with the namespace). The other addresses under
# /accounts/ stand in core/tests_translations.py, each with the reason
TRANSLATED = frozenset(
    {
        "account_change_password",
        "account_confirm_email",
        "account_confirm_login_code",
        "account_confirm_reauthentication_code",
        "account_delete",
        "account_email",
        "account_email_verification_sent",
        "account_inactive",
        "account_login",
        "account_logout",
        "account_reauthenticate",
        "account_request_reauthentication_code",
        "account_reset_password",
        "account_reset_password_done",
        "account_reset_password_from_key",
        "account_reset_password_from_key_done",
        "account_set_password",
        "account_signup",
        "data_export",
        "data_export_files",
        "data_export_part",
        "data_export_polar",
        "socialaccount_login_cancelled",
        "socialaccount_login_error",
        "socialaccount_signup",
        # Only their error pages and messages
        "strava_callback",
        "strava_login",
    }
)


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
    Answers the pages in ``TRANSLATED`` in the reader's language, and those below ``/de/`` in German; all others stay as
    they are.

    The class keeps its old name, which the settings have; rename it with the next owner edit of them.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        before = translation.get_language()
        try:
            response = self.get_response(request)
            if language := getattr(request, "page_language", None):
                # The 500 page is English whatever the page was to be
                response["Content-Language"] = "en" if response.status_code == 500 else language
                patch_vary_headers(response, ("Accept-Language",))
                self._write_out_messages(request)
            return response
        finally:
            # The active language belongs to the thread, which answers the next request too
            if hasattr(request, "page_language"):
                if before:
                    translation.activate(before)
                else:
                    translation.deactivate()

    @staticmethod
    def _write_out_messages(request):
        """allauth leaves some messages as lazy texts, which are stored only after the language has been restored."""
        for message in getattr(getattr(request, "_messages", None), "_queued_messages", ()):
            if isinstance(message.message, Promise):
                message.message = str(message.message)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        if match.namespace in KNOWN:  # a public page below /de/ or /fr/ (core/urls.py): its address says the language
            language = match.namespace
            if language not in offered(request.user):
                raise Http404
            request.public_language = language
        elif match.view_name in TRANSLATED:
            user = request.user
            language = language_of(user) if user.is_authenticated else browser_language(request, live())
        else:
            return
        translation.activate(language)
        request.page_language = request.LANGUAGE_CODE = language
