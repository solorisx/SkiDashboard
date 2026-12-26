"""The pages for everybody that exist below ``/de/`` and ``/fr/`` too (``public_pages`` in core/urls.py).

The address says the language, whatever the browser or the profile says. English has the address without a language.
"""

import gettext as plain_gettext
import unicodedata
from functools import cache
from pathlib import Path

import django_countries
from django.urls import reverse
from django.utils.translation import get_language
from django.utils.translation import gettext as _


def public_path(request, name, language=None):
    """The path of a public page in ``language``, else in the one of the page that is being answered."""
    # Set by ProfileConfirmationMiddleware, only on the public pages of a language the reader may have
    language = language or getattr(request, "public_language", "en")
    return reverse(name if language == "en" else f"{language}:{name}")


def by_name(name):
    """Sorts names as people do: "Österreich" among O. English keeps the order it had."""
    if (get_language() or "en").startswith("en"):
        return name
    letters = unicodedata.normalize("NFKD", name)
    return "".join(letter for letter in letters if not unicodedata.combining(letter)).casefold(), name


@cache
def _countries_in(language):
    """The names django_countries brings. It isn't among the INSTALLED_APPS, so Django doesn't read them."""
    folder = Path(django_countries.__file__).parent / "locale"
    return plain_gettext.translation("django", folder, [language], fallback=True)


def country_name(code):
    """The name of a country in the active language, or "" for a code that is none."""
    if code == "XK":
        return "Kosovo"  # no ISO code, so ``django_countries`` has no name for it
    name = str(django_countries.countries.name(code) or "") if code else ""
    if not name or (get_language() or "en").startswith("en"):
        return name
    if code == "MK":
        return _("North Macedonia")  # not in German there, and in French the name of before 2019
    return _countries_in(get_language()[:2]).gettext(name).replace("'", "’")
