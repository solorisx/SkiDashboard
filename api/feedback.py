"""Feedback from a user, mailed to the owner within the request: "sent" is answered only once the mail was taken.

The text travels in the body only, under the lines that the server writes itself.
"""

import logging
import os
from typing import Annotated

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage, get_connection
from django.core.validators import validate_email
from ninja import Field, Schema, Status
from pydantic import ConfigDict, StringConstraints

from core.ratelimit import hit

from .base import ScopedRouter, user_agent
from .errors import ApiError, ErrorOut

router = ScopedRouter()
logger = logging.getLogger(__name__)

TO = "contact@slopelog.com"
LIMITS = [(5, 3600), (20, 86400)]
TIMEOUT = 5  # seconds for each step of the mail server's or the mail service's answer


class FeedbackIn(Schema):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    page: str | None = Field(pattern=r"^/[a-z0-9/-]{0,100}$")


def _reply_to(address):
    try:
        validate_email(address)
    except ValidationError:
        return []
    return [address]


def _mail(request, body):
    user = request.user
    lines = [
        f"User: {user.pk}",
        f"Page: {body.page or '-'}",
        f"Commit: {os.getenv('RAILWAY_GIT_COMMIT_SHA', '-')}",
        f"Browser: {user_agent(request) or '-'}",
        "-" * 40,
        body.text,
    ]
    # Both names: the SMTP backend reads the first, the Mailgun backend the second
    backend = get_connection(timeout=TIMEOUT, requests_timeout=TIMEOUT)
    subject = f"[Slopelog] Feedback from user {user.pk}" + (f" on {body.page}" if body.page else "")
    return EmailMessage(
        subject, "\n".join(lines), settings.DEFAULT_FROM_EMAIL, [TO], reply_to=_reply_to(user.email), connection=backend
    )


@router.post("/feedback", response={204: None, 503: ErrorOut})
def send_feedback(request, body: FeedbackIn):
    allowance = hit("feedback", request.user, limits=LIMITS)
    if not allowance.allowed:
        raise ApiError(429, headers={"Retry-After": str(allowance.retry_after)})
    try:
        if not _mail(request, body).send():
            raise RuntimeError("not sent")
    except Exception as exc:
        # The type only: the message of a mail error can quote addresses and text
        logger.warning("Feedback not mailed: %s", type(exc).__name__)
        raise ApiError(503, "mail_failed")
    return Status(204, None)
