"""The language of an error page. They are drawn before any page is chosen, or after one failed."""

import logging

from django import template

from core.languages import browser_language, language_of, live

register = template.Library()
logger = logging.getLogger(__name__)


@register.simple_tag(takes_context=True)
def page_language(context):
    """The reader's: of the profile, else of the browser. English without a request, and if the profile can't be read."""
    request = context.get("request")
    if not hasattr(request, "user"):
        return "en"
    language = "en"
    try:
        if request.user.is_authenticated:
            language = language_of(request.user)
        else:
            language = browser_language(request, live())
    except Exception as exc:
        logger.warning("No language for an error page: %s", type(exc).__name__)
        # The page would ask for the profile again, for the dark mode. This is a user without one
        context["user"] = {"is_authenticated": request.user.is_authenticated}
    request.page_language = language  # ProfileConfirmationMiddleware says it in the headers
    return language
