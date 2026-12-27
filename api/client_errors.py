"""Errors of the new client, mailed like server errors (core/error_reports.py).

A report holds the error's built-in name, the route pattern and a position in a built asset. It holds no text from the
browser: every string is one of a fixed list, except the asset name, which must be a file of the client build.
"""

import logging
from typing import Literal

from django.conf import settings
from ninja import Field, Schema, Status
from pydantic import ConfigDict

from core import error_reports
from core.ratelimit import hit

from .base import ScopedRouter
from .errors import ApiError

router = ScopedRouter()
logger = logging.getLogger(__name__)


class ClientErrorIn(Schema):
    model_config = ConfigDict(extra="forbid")

    name: Literal[
        "AggregateError",
        "Error",
        "EvalError",
        "RangeError",
        "ReferenceError",
        "SyntaxError",
        "TypeError",
        "URIError",
        "Other",
    ]
    # The patterns of web/src/app/routes.tsx
    route: Literal[
        "/",
        "/days/:id",
        "/days/:id/fix",
        "/days/:id/pistes",
        "/season",
        "/areas",
        "/areas/badges",
        "/areas/most-ridden",
        "/areas/:id",
        "/areas/:id/days",
        "/areas/:id/lifts/:line",
        "/areas/:id/pistes/:line",
        "/next",
        "/passes",
        "/passes/without",
        "/passes/compare",
        "/passes/next",
        "/passes/new",
        "/passes/:id",
        "/passes/:id/edit",
        "/trips",
        "/trips/:id",
        "/import",
        "/more",
        "/feedback",
        "/settings",
        "/settings/deleted-days",
        "/settings/strava",
        "/settings/polar",
        "*",
    ]
    # The folders of a language and of what isn't stored, and no other "/": the name cannot leave the asset folder
    asset: str = Field(max_length=100, pattern=r"^(?:(?:de|fr)/)?(?:online/)?[A-Za-z0-9_.-]+\.m?js$")
    line: int = Field(strict=True, ge=1, le=1_000_000)
    column: int = Field(strict=True, ge=1, le=10_000_000)


@router.post("/client-errors", response={204: None})
def report_client_error(request, body: ClientErrorIn):
    if not (settings.BASE_DIR / "static" / "app" / "assets" / body.asset).is_file():
        raise ApiError(422)
    allowance = hit("client_error", request.user)
    if not allowance.allowed:
        raise ApiError(429, headers={"Retry-After": str(allowance.retry_after)})
    if settings.ERROR_REPORT_EMAIL:
        with error_reports.reporting():
            try:
                error_reports.enqueue(error_reports.client_payload(**body.dict()))
            except Exception as exc:
                logger.warning("Client error report not queued: %s", type(exc).__name__)
    return Status(204, None)
