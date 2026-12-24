"""The 400 and 404 handlers (``core.urls``)."""

from django.core.exceptions import BadRequest, RequestDataTooBig, TooManyFieldsSent, TooManyFilesSent
from django.http import HttpResponseBadRequest, UnreadablePostError
from django.http.multipartparser import MultiPartParserError
from django.template import loader
from django.views import defaults

# Django raises these while it reads a form
FORM_ERRORS = (
    BadRequest,
    MultiPartParserError,
    RequestDataTooBig,
    TooManyFieldsSent,
    TooManyFilesSent,
    UnreadablePostError,
)


def bad_request(request, exception):
    """Django's 400 page, also for a request that was refused before it had a user."""
    if hasattr(request, "user"):
        return defaults.bad_request(request, exception)
    # Without the request: its context processors need the user
    return HttpResponseBadRequest(loader.render_to_string("400.html"))


def page_not_found(request, exception):
    """Django's 404 page, or its 400 page if the request's form can't be read."""
    try:
        request.POST  # Read here: the CSRF check of the 404 page would raise inside the error handling
    except FORM_ERRORS as error:
        return bad_request(request, error)
    return defaults.page_not_found(request, exception)
