"""Old addresses lead to the new client for those who have it, and the client's addresses lead back for the rest.

``NEW_CLIENT_USER_IDS`` is the one switch (see core/new_client.py). Redirects are 302 and never stored: browsers keep
a 301 for good. Pages only: a POST and the old JSON addresses answer as before.
"""

import re
from functools import wraps

from django.conf import settings
from django.contrib.messages import get_messages
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from .new_client import client_enabled_for

# Set in one browser by /old-app/: the old app there, whatever the account has
OLD_APP_COOKIE = "slopelog-old-app"
OLD_APP_COOKIE_SECONDS = 30 * 24 * 3600

# Where the pages that are not ported lead: the client says there that the page is gone (areas/MovedNote.tsx)
STATISTICS = "/app/areas?from=statistics"

# Old URL name -> the client's address, filled from the URL's values
NEW = {
    "landing": "/app/",
    "home": "/app/",
    "activity_list": "/app/",
    "activity_detail": "/app/days/{activity_id}",
    "activity_upload": "/app/import",
    "trip_list": "/app/trips",
    "trip_detail": "/app/trips/{trip_id}",
    "skiarea_detail": "/app/areas/{ski_area_id}",
    "skiarea_detail_season": "/app/areas/{ski_area_id}",
    "ski_area_completeness_detail": "/app/areas/{ski_area_id}",
    "ski_area_completeness_detail_season": "/app/areas/{ski_area_id}",
    "ski_area_piste_completeness_detail": "/app/areas/{ski_area_id}",
    "ski_area_piste_completeness_detail_season": "/app/areas/{ski_area_id}",
    "ski_area_completeness_all": "/app/areas",
    "ski_area_completeness_all_season": "/app/areas",
    "ski_area_piste_completeness_all": "/app/areas",
    "ski_area_piste_completeness_all_season": "/app/areas",
    # The insights pages are not ported (ADR-0012 §1): the nearest page answers, and says so
    "activity_insights": STATISTICS,
    "activity_insights_season": STATISTICS,
    "lift_insights": STATISTICS,
    "lift_insights_season": STATISTICS,
    "piste_insights": STATISTICS,
    "piste_insights_season": STATISTICS,
    "lift_ride_list": STATISTICS,
    "lift_ride_list_season_all": STATISTICS,
    "lift_ride_list_all": STATISTICS,
    "lift_ride_list_year": STATISTICS,
    "lift_ride_list_season": STATISTICS,
    "cost": "/app/passes",
    "cost_home": "/app/passes",
    "season_pass_detail": "/app/passes/{pass_id}",
    "profile_management": "/app/settings",
    "strava-connection": "/app/settings/strava",
}

ID = "([0-9]{1,15})"
# The client's path after /app/ -> old URL name, with the id if the pattern has one. Anything else: home
BACK = [
    (rf"days/{ID}(?:/fix)?", "activity_detail"),
    (r"areas", "ski_area_completeness_all"),
    (rf"areas/{ID}(?:/days|/(?:lifts|pistes)/[0-9]{{1,15}})?", "ski_area_completeness_detail"),
    (r"passes(?:/new|/without|/compare)?", "cost"),
    (rf"passes/{ID}(?:/edit)?", "season_pass_detail"),
    (r"import", "activity_upload"),
    (r"trips", "trip_list"),
    (rf"trips/{ID}", "trip_detail"),
    (r"settings", "profile_management"),
    (r"settings/(?:strava|deleted-days)", "strava-connection"),
]


def uses_new(request):
    """True if this request gets the new client. Every redirect asks only this, so there is no loop."""
    return client_enabled_for(request.user) and OLD_APP_COOKIE not in request.COOKIES


def _redirect(address):
    response = HttpResponseRedirect(address)
    response["Cache-Control"] = "no-store"
    return response


def moved(view):
    """An old page: a GET leads to the client. Outside every other wrapper of the view."""

    @wraps(view)
    def inner(request, *args, **kwargs):
        if request.method in ("GET", "HEAD") and uses_new(request):
            # The client shows no messages, so a waiting one is shown here first. len() leaves them waiting
            if not len(get_messages(request)):
                address = NEW[request.resolver_match.url_name]
                # A longer number is no id: the old view answers
                if all(len(str(value)) <= 15 for value in kwargs.values()):
                    return _redirect(address.format(**kwargs))
        return view(request, *args, **kwargs)

    return inner


def way_back(path):
    """The old address for a path of the client (what follows /app/). Nothing else of the request goes into it."""
    path = path.removesuffix("/")
    for pattern, name in BACK:
        if found := re.fullmatch(pattern, path):
            return _redirect(reverse(name, args=[int(value) for value in found.groups()]))
    return _redirect(reverse("home"))


@require_http_methods(["GET", "HEAD"])
def old_app(request):
    """Keep the old app in this browser."""
    response = _redirect(reverse("home"))
    response.set_cookie(
        OLD_APP_COOKIE,
        "1",
        max_age=OLD_APP_COOKIE_SECONDS,
        secure=settings.SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="Lax",
    )
    return response


@require_http_methods(["GET", "HEAD"])
def old_app_off(request):
    response = _redirect("/app/")
    response.delete_cookie(OLD_APP_COOKIE, samesite="Lax")
    return response


@csrf_exempt  # nothing is done with the request
def closed_connections(request):
    """allauth's page of connected accounts: connecting and unlinking have a page of their own."""
    return _redirect(reverse("strava-connection"))
