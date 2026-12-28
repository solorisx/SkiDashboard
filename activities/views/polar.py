from django.http import Http404, HttpResponseRedirect

from activities import polar_link


def polar_callback(request):
    """Where Polar sends the browser back to. Signed out it doesn't ask for a login: ``next`` would hold the code."""
    if not polar_link.configured():
        raise Http404
    return HttpResponseRedirect(f"/app/settings/polar?polar={polar_link.finish(request)}")
