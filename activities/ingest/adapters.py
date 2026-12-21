"""Adapter protocol for activity sources (ADR-0001, option B)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .track import Track


@runtime_checkable
class ActivityAdapter(Protocol):
    """Turns one provider's activity into a canonical ``Track``.

    Webhook, list-since, delete and write-back hooks get added with the Strava port (#37).
    """

    provider: str

    def fetch(self, user, external_id: str) -> Track: ...
