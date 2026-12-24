"""Feedback from a user, mailed to the owner within the request: "sent" is answered only once the mail was taken.

A failure is ``mail_failed`` only where the mail can't have gone out; else it is ``mail_unclear``.
The text travels in the body only, under the lines that the server writes itself.
"""

import logging
import os
import threading
from typing import Annotated

import requests

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage
from django.core.mail.backends.smtp import EmailBackend as SMTPBackend
from django.core.validators import validate_email
from django.utils.module_loading import import_string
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
DEADLINE = 10  # seconds for all steps together; the web server ends a request after 30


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


class _Abandoned(Exception):
    pass


class _Exchange:
    """How far a talk with a mail server got, so that a lost answer is not read as a refusal."""

    def __init__(self):
        self.lock = threading.Lock()
        self.abandoned = False
        self.handed_over = False  # the server asked for the message, which follows at once
        self.answer = None  # its answer to the message

    def reply(self, code):
        with self.lock:
            if self.handed_over:
                self.answer = self.answer or code
            elif self.abandoned:
                raise _Abandoned
            else:
                self.handed_over = code == 354

    def give_up(self):
        """From here on the message is not handed over, unless it already was."""
        with self.lock:
            self.abandoned = True


def _watched(backend, exchange):
    """The SMTP backend, telling ``exchange`` each reply of the server."""

    class Watched(backend):
        @property
        def connection_class(self):
            class Connection(super().connection_class):
                def getreply(self):
                    code, message = super().getreply()
                    try:
                        exchange.reply(code)
                    except _Abandoned:
                        self.close()
                        raise
                    return code, message

            return Connection

    return Watched


def _no_refusal(exc):
    """Whether a mail service may have taken the message although the send failed."""
    if isinstance(exc, requests.ConnectTimeout):
        return False
    status = getattr(exc, "status_code", None)
    return isinstance(exc, requests.RequestException) and (status is None or status >= 500)


def _send(message, exchange):
    """None once the mail was taken, else the error's code and the type of what happened."""
    outcome = {}

    def run():
        try:
            outcome["sent"] = message.send()
        except Exception as exc:
            outcome["error"] = exc

    # A thread, as a server that answers slowly stays within the timeout of each step
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(DEADLINE)
    late = thread.is_alive()
    if late:
        exchange.give_up()
    if outcome.get("sent") or exchange.answer == 250:
        return None
    error = outcome.get("error")
    kind = "Deadline" if late else type(error).__name__
    if isinstance(message.get_connection(), SMTPBackend):
        unclear = exchange.handed_over and exchange.answer in (None, -1)
    else:
        unclear = late or _no_refusal(error)
    return ("mail_unclear" if unclear else "mail_failed"), kind


def _mail(request, body, exchange):
    user = request.user
    lines = [
        f"User: {user.pk}",
        f"Page: {body.page or '-'}",
        f"Commit: {os.getenv('RAILWAY_GIT_COMMIT_SHA', '-')}",
        f"Browser: {user_agent(request) or '-'}",
        "-" * 40,
        body.text,
    ]
    backend = import_string(settings.EMAIL_BACKEND)
    if issubclass(backend, SMTPBackend):
        backend = _watched(backend, exchange)
    subject = f"[Slopelog] Feedback from user {user.pk}" + (f" on {body.page}" if body.page else "")
    return EmailMessage(
        subject,
        "\n".join(lines),
        settings.DEFAULT_FROM_EMAIL,
        [TO],
        reply_to=_reply_to(user.email),
        # Both names: the SMTP backend reads the first, the Mailgun backend the second
        connection=backend(timeout=TIMEOUT, requests_timeout=TIMEOUT),
    )


@router.post("/feedback", response={204: None, 503: ErrorOut})
def send_feedback(request, body: FeedbackIn):
    allowance = hit("feedback", request.user, limits=LIMITS)
    if not allowance.allowed:
        raise ApiError(429, headers={"Retry-After": str(allowance.retry_after)})
    exchange = _Exchange()
    try:
        failure = _send(_mail(request, body, exchange), exchange)
    except Exception as exc:  # the message could not be built
        failure = "mail_failed", type(exc).__name__
    if failure:
        code, kind = failure
        # The type only: the message of a mail error can quote addresses and text
        logger.warning("Feedback not mailed: %s", kind)
        raise ApiError(503, code)
    return Status(204, None)
