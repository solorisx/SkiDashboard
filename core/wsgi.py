# core/wsgi.py
import os
from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")

django_application = get_wsgi_application()

from django.http.cookie import parse_cookie  # noqa: E402
from django.utils.http import parse_header_parameters  # noqa: E402

# A fixed list: codecs.lookup() also knows names that are no text encoding and fail later
CHARSETS = {"utf-8", "utf8", "us-ascii", "iso-8859-1"}
# Django reads forms as UTF-8 only
FORM_CHARSETS = {"utf-8"}


def headers_are_readable(environ):
    """Whether Django can work with the request's content type and cookies."""
    try:
        content_type, params = parse_header_parameters(environ.get("CONTENT_TYPE", ""))
        if "charset" in params:
            allowed = FORM_CHARSETS if content_type == "application/x-www-form-urlencoded" else CHARSETS
            if params["charset"].lower() not in allowed:
                return False
        cookie = environ.get("HTTP_COOKIE", "")
        # "\000" is the escape of a NUL in a quoted value, which the database refuses
        if "\\000" in cookie and any("\x00" in value for value in parse_cookie(cookie).values()):
            return False
    except Exception:  # The parsers raise more than ValueError, and nothing may get out of here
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
