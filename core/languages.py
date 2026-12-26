"""Which language a person gets. The one place that says so."""

import os

from django.utils.translation.trans_real import parse_accept_lang_header

# Every language there is text for. English is always live
KNOWN = ("en", "de", "fr")


def live():
    """English and the languages named in ``APP_LANGUAGES`` ("de,fr"). Other names are dropped."""
    named = {name.strip().lower() for name in os.getenv("APP_LANGUAGES", "").split(",")}
    return tuple(language for language in KNOWN if language == "en" or language in named)


def offered(user):
    """The languages ``user`` may have. Staff read a language before it goes live."""
    return KNOWN if user.is_staff else live()


def language_of(user):
    """The language of the profile if it is offered to the user, else English."""
    profile = getattr(user, "userprofile", None)
    return profile.language if profile and profile.language in offered(user) else "en"


def browser_language(request, among=KNOWN):
    """The first of the browser's languages, by its weights, that is in ``among`` ("de-CH" is "de"), else English."""
    for name, weight in parse_accept_lang_header(request.headers.get("Accept-Language", "")):
        language = name.split("-")[0]
        if weight > 0 and language in among:
            return language
    return "en"
