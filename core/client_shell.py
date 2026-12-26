"""Serves the new client's page for every path under /app/, its manifest, its service worker and the share address."""

import hashlib
import json
import logging
import os
import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.contrib.messages import get_messages
from django.http import Http404, HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from .csp import policy_header
from .languages import KNOWN, language_of
from .moved import uses_new, way_back
from .new_client import client_enabled_for, worker_enabled
from .shell_texts import SHELL_TEXTS

logger = logging.getLogger(__name__)

INDEX = Path(settings.BASE_DIR) / "static" / "app" / "index.html"  # written by the client build, not committed
# As the build of each language writes it: English is index.html, the others <language>.html beside it
HTML_TAG = {language: f'<html lang="{language}">' for language in KNOWN}
MARKS = Path(settings.BASE_DIR) / "static" / "brand"  # served from /static/brand/, outside the client build
PAGE_COLOURS = {False: "#f8fafc", True: "#0f172a"}  # --sl-bg-page of static/css/design-tokens.css, by dark mode
MANIFEST_URL = "/app/manifest.webmanifest"
ROOT = '<div id="root"></div>'
# What is read of a client that doesn't start, or not yet: JavaScript off, a file blocked, a browser too old. CSS alone shows it,
# after 8 s, and until then it is hidden from screen readers too. The first render replaces it.
BOOT_NOTE = {
    language: "<style>.boot-note{visibility:hidden;animation:boot-note 0s 8s forwards;max-width:24rem;margin:0 auto;"
    "padding:3rem 1rem;text-align:center;font:1.125rem/1.5 system-ui,sans-serif;overflow-wrap:anywhere}"
    "@keyframes boot-note{to{visibility:visible}}"
    ".boot-note img{display:block;margin:0 auto}.boot-note p{margin:1.5rem 0}"
    ".boot-note .on-dark,.dark .boot-note .on-light{display:none}.dark .boot-note .on-dark{display:block}"
    ".boot-note a{display:inline-block;box-sizing:border-box;min-height:2.75rem;padding:.5rem 1.5rem;"
    "border:1px solid;border-radius:.5rem;color:inherit;font-weight:700}</style>"
    '<div class="boot-note"><img class="on-light" src="/static/brand/mark.svg" alt="" width="48" height="48">'
    '<img class="on-dark" src="/static/brand/mark-dark.svg" alt="" width="48" height="48">'
    f"<p>{texts['slow']}</p>"
    f'<p><a href="/old-app/">{texts["old_app"]}</a></p></div>'
    for language, texts in SHELL_TEXTS.items()
}


def _index(language):
    return INDEX if language == "en" else INDEX.with_name(f"{language}.html")


def _built(language):
    """``language`` if there is a build in it, else English. Not whether it is live: staff have it before."""
    return language if language in KNOWN and _index(language).is_file() else "en"


def _commit_tag():
    """The commit the app runs, for More (ADR-0018). Nothing if the hosting names none."""
    commit = os.getenv("RAILWAY_GIT_COMMIT_SHA", "")
    return f'<meta name="app-commit" content="{commit[:8]}" />' if re.fullmatch("[0-9a-fA-F]+", commit) else ""


def _page(language, dark=False):
    """A built page and what Django adds: manifest, theme colour, commit, dark mode, the note for a failed start."""
    html = _index(language).read_text(encoding="utf-8")
    head = f'<link rel="manifest" href="{MANIFEST_URL}" /><meta name="theme-color" content="{PAGE_COLOURS[dark]}" />'
    html = html.replace("</head>", f"{head}{_commit_tag()}</head>", 1)
    html = html.replace(ROOT, f'<div id="root">{BOOT_NOTE[language]}</div>', 1)
    if dark:
        html = html.replace(HTML_TAG[language], f'<html lang="{language}" class="dark">', 1)
    return html


def client_shell(request):
    """The built page in the user's language, with the user's theme set, so dark mode doesn't flash.

    Who doesn't get the client is led back to the old page (core/moved.py), signed out by way of sign-in.
    """
    reading = request.method in ("GET", "HEAD")
    if not reading and not settings.NEW_CLIENT_ENABLED:
        raise Http404
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    if reading and not uses_new(request):
        return way_back(request.path_info.removeprefix("/app/"))
    if not client_enabled_for(request.user):
        raise Http404
    if not reading:
        return HttpResponseNotAllowed(["GET", "HEAD"])
    profile = getattr(request.user, "userprofile", None)
    wanted = language_of(request.user)
    language = _built(wanted)
    if language != wanted:
        logger.error("The client has no build in %s", wanted)
    try:
        html = _page(language, dark=bool(profile and profile.dark_mode))
    except FileNotFoundError:
        logger.error("The client has not been built (see docs/dev-guide.md)")
        return HttpResponse("The app is not built.", status=503, content_type="text/plain")
    # The client shows no messages: left waiting, they would turn up on some later page, for whoever is there
    list(get_messages(request))
    response = HttpResponse(html, headers=policy_header())
    response["Cache-Control"] = "private, no-cache"
    response["Content-Language"] = language  # before LocaleMiddleware, which only fills in a missing one
    return response


@csrf_exempt
@require_http_methods(["GET", "HEAD", "POST"])
def client_share(request):
    """Where another app's files go if no worker takes them. Nothing of the request is read or kept."""
    user = request.user
    if not settings.NEW_CLIENT_ENABLED or (user.is_authenticated and not client_enabled_for(user)):
        address = "/activities/upload/"
    else:
        address = "/app/import?shared=0" if request.method == "POST" else "/app/import"
    response = HttpResponseRedirect(address)
    response.status_code = 303
    return response


def _worker_values(language, policy):
    """What app-sw.js needs: the built page, the addresses it stores, a name for the two, the page's policy and texts."""
    shell = _page(language)
    built = INDEX.parent / "assets"
    if language != "en":
        built /= language
    # The folders in it are the other languages'. .gz and .br are the same files again, compressed for the server to pick
    assets = [p for p in sorted(built.glob("*")) if p.is_file() and p.suffix not in (".gz", ".br")]
    marks = sorted(MARKS.glob("mark*.svg"))
    addresses = [f"{settings.STATIC_URL}app/{p.relative_to(INDEX.parent).as_posix()}" for p in assets]
    addresses += [f"{settings.STATIC_URL}brand/{p.name}" for p in marks]
    # The built files carry a hash in their names; the marks don't, so their content counts
    digest = hashlib.sha256(json.dumps([shell, addresses]).encode())
    for mark in marks:
        digest.update(mark.read_bytes())
    values = {
        "cache": f"slopelog-app-{digest.hexdigest()[:16]}",
        "shell": shell,
        "assets": addresses,
        "policy": policy,
        "language": language,
        "texts": SHELL_TEXTS[language],
    }
    return {name: mark_safe(json.dumps(value)) for name, value in values.items()}  # a script, not HTML


@require_http_methods(["GET", "HEAD"])
def client_manifest(request):
    """What a browser needs to install the client. Public and the same for everyone, also with the client off."""
    response = HttpResponse(render_to_string("pwa/app.webmanifest"), content_type="application/manifest+json")
    response["Cache-Control"] = "public, max-age=3600"
    return response


@require_http_methods(["GET", "HEAD"])
def client_worker(request):
    """The client's service worker, scope /app/. The same for everyone, signed in or not: the address names the language.

    Switched off, it is the worker that removes itself: never a 404, which would leave the old one on the devices.
    """
    policy = policy_header()
    # The one that removes itself has no sentences of its own
    language = "en"
    if worker_enabled():
        language = _built(request.GET.get("lang", "en"))
        try:
            body = render_to_string("pwa/app-sw.js", _worker_values(language, policy))
        except FileNotFoundError:
            logger.error("The client has not been built (see docs/dev-guide.md)")
            return HttpResponse("The app is not built.", status=503, content_type="text/plain")
    else:
        body = render_to_string("pwa/app-sw-off.js")
    response = HttpResponse(body, content_type="application/javascript", headers=policy)
    response["Cache-Control"] = "no-cache"
    response["Content-Language"] = language
    return response
