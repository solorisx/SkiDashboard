"""Serves the new client's page for every path under /app/, and its service worker."""

import hashlib
import json
import logging
from pathlib import Path

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.contrib.messages import get_messages
from django.http import Http404, HttpResponse, HttpResponseNotAllowed
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_http_methods

from .new_client import client_enabled_for, worker_enabled

logger = logging.getLogger(__name__)

INDEX = Path(settings.BASE_DIR) / "static" / "app" / "index.html"  # written by the client build, not committed
HTML_TAG = '<html lang="en">'
MARKS = Path(settings.BASE_DIR) / "static" / "brand"  # served from /static/brand/, outside the client build


def client_shell(request):
    """The built page with the user's theme set, so dark mode doesn't flash. Same gate as /api/v1/."""
    if not settings.NEW_CLIENT_ENABLED:
        raise Http404
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    if not client_enabled_for(request.user):
        raise Http404
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(["GET", "HEAD"])
    try:
        html = INDEX.read_text(encoding="utf-8")
    except FileNotFoundError:
        logger.error("The client has not been built (see docs/dev-guide.md)")
        return HttpResponse("The app is not built.", status=503, content_type="text/plain")
    # The client shows no messages: left waiting, they would turn up on some later page, for whoever is there
    list(get_messages(request))
    profile = getattr(request.user, "userprofile", None)
    if profile and profile.dark_mode:
        html = html.replace(HTML_TAG, '<html lang="en" class="dark">', 1)
    response = HttpResponse(html)
    response["Cache-Control"] = "private, no-cache"
    return response


def _worker_values():
    """What app-sw.js needs: the built page, the addresses it stores and a name for the two."""
    shell = INDEX.read_text(encoding="utf-8")
    built = INDEX.parent / "assets"
    # .gz and .br are the same files again, compressed for the server to pick
    assets = [p for p in sorted(built.rglob("*")) if p.is_file() and p.suffix not in (".gz", ".br")]
    marks = sorted(MARKS.glob("mark*.svg"))
    addresses = [f"{settings.STATIC_URL}app/assets/{p.relative_to(built).as_posix()}" for p in assets]
    addresses += [f"{settings.STATIC_URL}brand/{p.name}" for p in marks]
    # The built files carry a hash in their names; the marks don't, so their content counts
    digest = hashlib.sha256(json.dumps([shell, addresses]).encode())
    for mark in marks:
        digest.update(mark.read_bytes())
    values = {"cache": f"slopelog-app-{digest.hexdigest()[:16]}", "shell": shell, "assets": addresses}
    return {name: mark_safe(json.dumps(value)) for name, value in values.items()}  # a script, not HTML


@require_http_methods(["GET", "HEAD"])
def client_worker(request):
    """The client's service worker, scope /app/. The same for everyone, signed in or not.

    Switched off, it is the worker that removes itself: never a 404, which would leave the old one on the devices.
    """
    if worker_enabled():
        try:
            body = render_to_string("pwa/app-sw.js", _worker_values())
        except FileNotFoundError:
            logger.error("The client has not been built (see docs/dev-guide.md)")
            return HttpResponse("The app is not built.", status=503, content_type="text/plain")
    else:
        body = render_to_string("pwa/app-sw-off.js")
    response = HttpResponse(body, content_type="application/javascript")
    response["Cache-Control"] = "no-cache"
    return response
