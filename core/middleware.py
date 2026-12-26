from django.conf import settings
from django.http import HttpResponse
from django.utils import translation
from django.utils.cache import patch_vary_headers
import logging

from core.languages import browser_language, language_of, live

logger = logging.getLogger(__name__)

# The pages that exist in every language, by ``resolver_match.view_name`` (with the namespace)
TRANSLATED = frozenset()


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
    Answers the pages in ``TRANSLATED`` in the reader's language; all others stay as they are.

    The class keeps its old name, which the settings have; rename it with the next owner edit of them.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        before = translation.get_language()
        try:
            response = self.get_response(request)
            if language := getattr(request, "page_language", None):
                response["Content-Language"] = language
                patch_vary_headers(response, ("Accept-Language",))
            return response
        finally:
            # The active language belongs to the thread, which answers the next request too
            if hasattr(request, "page_language"):
                if before:
                    translation.activate(before)
                else:
                    translation.deactivate()

    def process_view(self, request, view_func, view_args, view_kwargs):
        if request.resolver_match.view_name not in TRANSLATED:
            return
        user = request.user
        language = language_of(user) if user.is_authenticated else browser_language(request, live())
        translation.activate(language)
        request.page_language = request.LANGUAGE_CODE = language
