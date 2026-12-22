from django.conf import settings
from django.http import HttpResponse
import logging

logger = logging.getLogger(__name__)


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
    """No-op: settings are offered on the dashboard instead. Remove from MIDDLEWARE with the next owner edit of settings.py."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)
