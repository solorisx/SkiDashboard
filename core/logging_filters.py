import logging
import re
import sys
import traceback

import psycopg
from django.conf import settings
from django.db import DatabaseError, IntegrityError

_DATABASE_ERRORS = (DatabaseError, psycopg.Error)
REDACTED = "[redacted]"
_SECRET_SETTINGS = (
    "STRAVA_CLIENT_SECRET",
    "STRAVA_WEBHOOK_PATH_TOKEN",
    "STRAVA_VERIFY_TOKEN",
    "STRAVA_WEBHOOK_SIGNING_SECRET",
    "BUYMEACOFFEE_WEBHOOK_SECRET",
    "POLAR_CLIENT_SECRET",
)
# The token segment of the summary email unsubscribe link. With a "/" after it, everything up to that "/" is the
# token (a mangled link may hold spaces or quotes); without one, it ends at whitespace or a quote.
_UNSUBSCRIBE_TOKEN = re.compile(r"""(/email/unsubscribe/+)(?:[^/\r\n]+(?=/)|[^/\s'"]+)""", re.IGNORECASE)


def describe_database_error(exc):
    """Type, SQL state and frames of a database error. Its message can quote the failing row, so it is left out."""
    frames = "".join(traceback.format_tb(exc.__traceback__))
    return f"{_summary(exc)}{_constraint(exc)}\n{frames}"


def _sqlstate(exc):
    return getattr(exc, "sqlstate", None) or getattr(exc.__cause__, "sqlstate", None)


def _summary(exc):
    return f"{type(exc).__name__} (SQL state {_sqlstate(exc)})"


def _constraint(exc):
    """The name of the violated constraint, if Postgres gave one. It holds no row data."""
    for error in (exc, exc.__cause__):
        if name := getattr(getattr(error, "diag", None), "constraint_name", None):
            return f" constraint {name}"
    return ""


def without_database_message(exc):
    """The same error without its message, for whoever logs it next (Celery, Django). Raise it ``from None``."""
    message = f"SQL state {_sqlstate(exc)}, message left out"
    try:
        redacted = type(exc)(message)
    except TypeError:  # ProtectedError and RestrictedError need a second argument
        redacted = IntegrityError(message)
    redacted.sqlstate = _sqlstate(exc)
    return redacted.with_traceback(exc.__traceback__)


def _chain(exc):
    """``exc`` and every exception behind it, each once, outermost first."""
    seen, chain, todo = set(), [], [exc]
    while todo:
        exc = todo.pop(0)
        if exc is not None and id(exc) not in seen:
            seen.add(id(exc))
            chain.append(exc)
            todo += [exc.__cause__, exc.__context__]
    return chain


def _text(function, exc):
    try:
        return function(exc)
    except Exception:
        return ""


def _without_database_text(message, chain):
    """``message`` with every database text of ``chain`` replaced by the error's type and SQL state."""
    errors = [exc for exc in chain if isinstance(exc, _DATABASE_ERRORS)]
    reprs = [(_text(repr, exc), _summary(exc)) for exc in errors]
    strs = [(_text(str, exc), _summary(exc)) for exc in errors]
    texts = [text for text, _ in reprs + strs if text]
    # The repr() of an error that quotes a database text holds it escaped, so it has to be replaced as a whole
    wrappers = [
        (_text(repr, exc), f"{type(exc).__name__} (quoting {_summary(errors[0])})")
        for exc in chain
        if exc not in errors and any(text in _text(str, exc) for text in texts)
    ]
    # Every repr() before any str(), which may be part of it
    for text, replacement in wrappers + reprs + sorted(strs, key=lambda pair: len(pair[0]), reverse=True):
        if text:
            message = message.replace(text, replacement)
    return message


def _traceback_without_messages(chain, top_traceback):
    """Types, SQL states and frames of the whole chain, the innermost error first as Python prints it."""
    parts = []
    for exc in reversed(chain):
        name = f"{_summary(exc)}{_constraint(exc)}" if isinstance(exc, _DATABASE_ERRORS) else type(exc).__name__
        try:
            frames = "".join(traceback.format_tb(top_traceback if exc is chain[0] else exc.__traceback__))
        except Exception:
            frames = "  (frames left out)\n"
        parts.append(f"Traceback (most recent call last):\n{frames}{name}")
    return "\n\nwhich led to:\n\n".join(parts)


def _database_error_chain(record):
    """The chain of the error being logged if a database error is part of it, and its traceback."""
    # Without exc_info, a call inside ``except`` can still hold the error in its message
    _, exc, trace = record.exc_info or sys.exc_info()
    if exc is None:
        return [], None
    chain = _chain(exc)
    if not any(isinstance(error, _DATABASE_ERRORS) for error in chain):
        return [], None
    return chain, trace


class RedactSecretsFilter(logging.Filter):
    """Replace configured webhook secrets and unsubscribe tokens in log messages with a placeholder.

    Database error texts, which can quote the failing row, are replaced too, and the traceback is written to
    ``record.exc_text`` without messages. ``record.exc_info`` is left alone for other handlers. A shortened error text,
    or one logged after its ``except`` block without ``exc_info``, isn't recognised: that includes the retry line of
    ``self.retry(exc=…)`` called after the ``except`` block.

    Settings are read on every call so the filter has no import-order dependency on ``LOGGING``.
    """

    def filter(self, record):
        secrets = [value for name in _SECRET_SETTINGS if (value := getattr(settings, name, ""))]
        try:
            chain, trace = _database_error_chain(record)
        except Exception:
            chain, trace = [], None
        if chain and record.exc_info:
            try:
                record.exc_text = _traceback_without_messages(chain, trace)
            except Exception:
                record.exc_text = "Traceback left out: the log filter failed"
        try:
            message = record.getMessage()
        except Exception:
            return True
        redacted = _UNSUBSCRIBE_TOKEN.sub(rf"\1{REDACTED}", message)
        for secret in secrets:
            redacted = redacted.replace(secret, REDACTED)
        if chain:
            try:
                redacted = _without_database_text(redacted, chain)
            except Exception:
                # The line stays, but without a text that may quote a row
                redacted = "Message left out: the log filter failed on a database error"
        if redacted != message:
            record.msg = redacted
            record.args = None
        return True
