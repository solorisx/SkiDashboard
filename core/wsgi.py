# core/wsgi.py
import os
from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")

django_application = get_wsgi_application()

from django.core.exceptions import BadRequest  # noqa: E402
from django.core.handlers.wsgi import WSGIRequest, get_str_from_wsgi  # noqa: E402
from django.http import RawPostDataException  # noqa: E402
from django.http.cookie import parse_cookie  # noqa: E402
from django.utils.http import parse_header_parameters  # noqa: E402

# Only charsets Django can read
CHARSETS = {"utf-8", "utf8", "us-ascii", "iso-8859-1"}
# For URL-encoded forms
FORM_CHARSETS = {"utf-8"}


class Request(WSGIRequest):
    """Django's request: forms and queries are UTF-8, and a form or body that can't be read is a bad request."""

    def _set_content_type_params(self, meta):
        # Django's version also takes the encoding from the charset
        self.content_type, self.content_params = parse_header_parameters(meta.get("CONTENT_TYPE", ""))

    @property
    def body(self):
        try:
            return super().body
        except RawPostDataException:
            # A multipart form is already read, by the CSRF check: an address that expects something else got one
            raise BadRequest("Unexpected form") from None

    def _load_post_and_files(self):
        try:
            super()._load_post_and_files()
        except Exception as error:
            self._mark_post_parse_error()  # Error pages see an empty form
            if isinstance(error, (TypeError, ValueError, LookupError, AttributeError)):
                raise BadRequest("Unreadable form") from None
            raise


django_application.request_class = Request

from activities.celery import limit_web_publishes  # noqa: E402

# Only the web server loads this module
limit_web_publishes()


def headers_are_readable(environ):
    """Whether Django can work with the request's content type and cookies."""
    try:
        content_type, params = parse_header_parameters(environ.get("CONTENT_TYPE", ""))
        if "charset" in params:
            allowed = FORM_CHARSETS if content_type == "application/x-www-form-urlencoded" else CHARSETS
            if params["charset"].lower() not in allowed:
                return False
        cookie = get_str_from_wsgi(environ, "HTTP_COOKIE", "")  # as request.COOKIES reads it
        # Values the session store can't hold: a NUL, written as is or as an escape
        if ("\\000" in cookie or "\x00" in cookie) and any("\x00" in value for value in parse_cookie(cookie).values()):
            return False
    except Exception:  # Whatever the parsers raise
        return False
    return True


def application(environ, start_response):
    """Django's application, behind a check of the two headers above. It never reads the body or logs."""
    if headers_are_readable(environ):
        return django_application(environ, start_response)
    body = b"Bad request."
    headers = [("Content-Type", "text/plain"), ("Content-Length", str(len(body))), ("Connection", "close")]
    start_response("400 Bad Request", headers)
    return [body]
