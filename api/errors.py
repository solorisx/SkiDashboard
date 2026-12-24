"""One JSON error shape. No input values and no exception text ever reach the client."""

import logging
import traceback

import pydantic
from django.core.exceptions import (
    BadRequest,
    PermissionDenied,
    RequestDataTooBig,
    TooManyFieldsSent,
    TooManyFilesSent,
)
from django.db import Error as DatabaseError
from django.http import Http404, JsonResponse
from django.http.multipartparser import MultiPartParserError
from ninja import Schema
from ninja.errors import HttpError, ValidationError

logger = logging.getLogger(__name__)

ERRORS = {
    400: ("bad_request", "The request could not be read."),
    401: ("not_authenticated", "Sign in required."),
    403: ("forbidden", "Not allowed."),
    404: ("not_found", "Not found."),
    405: ("method_not_allowed", "Method not allowed."),
    422: ("validation_error", "Some fields are invalid."),
    429: ("rate_limited", "Too many requests."),
    500: ("server_error", "Something went wrong."),
}


class FieldError(Schema):
    path: list[str]
    code: str


class ErrorBody(Schema):
    code: str
    message: str
    fields: list[FieldError]


class ErrorOut(Schema):
    error: ErrorBody


class ApiError(Exception):
    """Raise from an endpoint for a specific code, e.g. ApiError(403, "plan_limit")."""

    def __init__(self, status, code=None, headers=None):
        super().__init__(status, code)
        self.status, self.code, self.headers = status, code, headers


def error_response(status, code=None, fields=(), headers=None):
    default_code, message = ERRORS.get(status, ("error", "Request failed."))
    body = {"error": {"code": code or default_code, "message": message, "fields": list(fields)}}
    response = JsonResponse(body, status=status, headers=headers)
    response.from_error_response = True
    return response


def is_api_error(response):
    """True for a response built by ``error_response``; any other error response is rebuilt."""
    return getattr(response, "from_error_response", False)


def _validation(request, exc):
    fields = []
    for error in exc.errors:
        loc = [str(part) for part in error["loc"]]
        if error["type"] == "extra_forbidden":
            loc = loc[:-1]  # the last part is a key chosen by the client
        fields.append({"path": loc, "code": error["type"]})
    return error_response(422, fields=fields)


def _unexpected(request, exc):
    if isinstance(exc, pydantic.ValidationError):
        # str(exc) contains the values, i.e. user data: log places and types only
        details = [(e["loc"], e["type"]) for e in exc.errors(include_input=False, include_url=False)]
        route = request.resolver_match.route
        logger.error("API response did not match its schema: %s %s", route, details, extra={"url_pattern": route})
    elif isinstance(exc, DatabaseError):
        # The message can quote row values: log the type, the SQL state and the frames only
        logger.error(
            "Database error %s (SQL state %s): %s\n%s",
            type(exc).__name__,
            getattr(exc.__cause__, "sqlstate", None),
            request.resolver_match.route,
            "".join(traceback.format_tb(exc.__traceback__)),
            extra={"url_pattern": request.resolver_match.route},
        )
    else:
        route = request.resolver_match.route
        logger.error("Unhandled API error: %s", route, exc_info=exc, extra={"url_pattern": route})
    return error_response(500)


# Django raises these while it reads a body, for API calls already in the CSRF check
UNREADABLE = (MultiPartParserError, BadRequest, RequestDataTooBig, TooManyFieldsSent, TooManyFilesSent)


def install_handlers(api):
    for unreadable in UNREADABLE:
        api.add_exception_handler(unreadable, lambda r, e: error_response(400))
    api.add_exception_handler(ApiError, lambda r, e: error_response(e.status, e.code, headers=e.headers))
    api.add_exception_handler(Http404, lambda r, e: error_response(404))
    api.add_exception_handler(PermissionDenied, lambda r, e: error_response(403))
    api.add_exception_handler(HttpError, lambda r, e: error_response(e.status_code))
    api.add_exception_handler(ValidationError, _validation)
    api.add_exception_handler(Exception, _unexpected)
