"""Before the ways to sign in change, a signed-in user confirms with the password or a code by email.

That includes connecting a Strava account to an account that has days (``before_connecting``).
"""

from functools import wraps
from urllib.parse import urlencode

from allauth.account.adapter import get_adapter
from allauth.account.internal.flows.reauthentication import STATE_SESSION_KEY, did_recently_reauthenticate
from django.contrib.auth import REDIRECT_FIELD_NAME
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from activities.models import Activity

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
# The client's pages with a "Connect" button; the current app's is the connection page. The question's pages name them
CLIENT_CONNECT_PAGES = ("/app/settings/strava", "/app/import")


def question(request, back, allow_without=False):
    """What to answer instead of going on, or None if the user may go on.

    ``back`` is a path of this site, never one from the request. ``allow_without`` lets a user go on who has nothing
    to be asked for: no password and no confirmed address. Otherwise they are refused.
    """
    if did_recently_reauthenticate(request):
        return None
    methods = get_adapter(request).get_reauthentication_methods(request.user)
    if not methods and allow_without:
        return None
    # allauth can keep a request and run it once the user has confirmed. Nothing is to be run by the answer
    request.session.pop(STATE_SESSION_KEY, None)
    if not methods:
        return render(request, "account/confirm_first_refused.html", status=403)
    return HttpResponseRedirect(f"{methods[0]['url']}?{urlencode({REDIRECT_FIELD_NAME: back})}")


def before_connecting(request, came_from):
    """``question`` for a signed-in user about to connect a Strava account that is new to them; None without days.

    ``came_from`` is the ``next`` of the way to Strava. Only the pages with a button are gone back to, never elsewhere.
    """
    if not Activity.objects.filter(user=request.user).exists():
        return None
    back = came_from if came_from in CLIENT_CONNECT_PAGES else reverse("strava-connection")
    return question(request, back)


def confirm_first(back, *, asked=lambda request: True, allow_without=lambda request: False):
    """Puts the question before a view, for signed-in users; after it they open ``back`` (a URL name) by GET.

    ``asked`` says which requests are asked about, ``allow_without`` which of them may go on with nothing to ask for.
    """

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if request.user.is_authenticated and asked(request):
                answer = question(request, reverse(back), allow_without(request))
                if answer:
                    return answer
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


def has_no_password(request):
    """With a password there is none to set: the view sends on to changing it, which asks for the old one."""
    return not request.user.has_usable_password()


def changes(request):
    return request.method not in SAFE_METHODS


def only_sends_the_confirmation(request):
    """A POST that can do nothing but send the confirmation mail again: the view looks at ``action_add`` first."""
    return request.method == "POST" and [key for key in request.POST if key.startswith("action_")] == ["action_send"]
