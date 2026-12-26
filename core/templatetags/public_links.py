"""Links between the public pages (core/public_pages.py), and between the languages of one."""

from urllib.parse import quote

from django import template
from django.utils.html import format_html_join

from core.languages import KNOWN, live
from core.public_pages import public_path

register = template.Library()

NAMES = {"en": "English", "de": "Deutsch", "fr": "Français"}


@register.simple_tag(takes_context=True)
def public_url(context, name):
    """Like ``{% url %}`` for a public page, and stays in the language of the page."""
    return public_path(context.get("request"), name)


@register.simple_tag(takes_context=True)
def page_addresses(context):
    """For search engines: the page's own address, and the same page in every live language."""
    request = context["request"]
    if not request.resolver_match:  # a page rendered without its address
        return ""
    name = request.resolver_match.url_name
    links = [("canonical", "", public_path(request, name))]
    languages = live()
    if len(languages) > 1:
        links += [("alternate", language, public_path(request, name, language)) for language in languages]
        links.append(("alternate", "x-default", public_path(request, name, "en")))
    return format_html_join(
        "\n    ",
        '<link rel="{}"{} href="{}">',
        (
            (
                rel,
                format_html_join("", ' hreflang="{}"', [(language,)] if language else []),
                request.build_absolute_uri(path),
            )
            for rel, language, path in links
        ),
    )


@register.inclusion_tag("includes/languages.html", takes_context=True)
def language_switch(context):
    """The same page in the other live languages. With one language there is nothing to choose."""
    request = context["request"]
    current = getattr(request, "public_language", "en")
    if len(live()) < 2 or not request.resolver_match:
        return {}
    # What was entered in the calculator stands in the address and stays. WSGI gives its bytes as latin-1
    query = "?" + quote(request.META["QUERY_STRING"].encode("latin-1"), safe="=&:%+") if context.get("inputs") else ""
    languages = [
        {
            "code": language,
            "name": NAMES[language],
            "address": public_path(request, request.resolver_match.url_name, language) + query,
            "current": language == current,
        }
        for language in KNOWN
        if language in live()
    ]
    return {"languages": languages}
