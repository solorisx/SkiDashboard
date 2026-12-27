"""The user's connection to Polar (``activities.polar_link``). 404 while Polar isn't set up."""

from datetime import datetime

from django.http import Http404
from ninja import Schema, Status

from activities import polar_link
from activities.models import PolarConnection

from .base import ScopedRouter

router = ScopedRouter()


class PolarOut(Schema):
    connected: bool
    connected_on: datetime | None = None
    last_looked_on: datetime | None = None
    reconnect: bool = False


class PolarAddress(Schema):
    url: str


def own_connection(request):
    if not polar_link.configured():
        raise Http404
    return request.scope.mine(PolarConnection)


@router.get("/polar", response=PolarOut)
def polar(request):
    """Whether Polar is connected. ``reconnect``: Polar has ended the access, so the user has to connect again."""
    row = own_connection(request).values("connected_on", "last_looked_on", "reconnect").first()
    return {"connected": row is not None, **(row or {})}


@router.post("/polar/connect", response=PolarAddress)
def connect_polar(request):
    """The address at Polar to send the browser to. It comes back to ``/app/settings?polar=``: ``connected``,
    ``cancelled`` or ``failed``."""
    own_connection(request)
    return {"url": polar_link.start(request)}


@router.delete("/polar", response={204: None})
def disconnect_polar(request):
    """Delete the connection and its tokens. Days stay."""
    own_connection(request).delete()
    return Status(204, None)
