"""Serves the new client's page for every path under /app/."""

import logging
from pathlib import Path

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.http import Http404, HttpResponse, HttpResponseNotAllowed

from .new_client import client_enabled_for

logger = logging.getLogger(__name__)

INDEX = Path(settings.BASE_DIR) / "static" / "app" / "index.html"  # written by the client build, not committed
HTML_TAG = '<html lang="en">'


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
    profile = getattr(request.user, "userprofile", None)
    if profile and profile.dark_mode:
        html = html.replace(HTML_TAG, '<html lang="en" class="dark">', 1)
    response = HttpResponse(html)
    response["Cache-Control"] = "private, no-cache"
    return response
