import logging
import re
import traceback

from django.conf import settings

REDACTED = "[redacted]"
_SECRET_SETTINGS = (
    "STRAVA_WEBHOOK_PATH_TOKEN",
    "STRAVA_VERIFY_TOKEN",
    "STRAVA_WEBHOOK_SIGNING_SECRET",
    "BUYMEACOFFEE_WEBHOOK_SECRET",
)
# The token segment of the summary email unsubscribe link. With a "/" after it, everything up to that "/" is the
# token (a mangled link may hold spaces or quotes); without one, it ends at whitespace or a quote.
_UNSUBSCRIBE_TOKEN = re.compile(r"""(/email/unsubscribe/+)(?:[^/\r\n]+(?=/)|[^/\s'"]+)""", re.IGNORECASE)


def describe_database_error(exc):
    """Type, SQL state and frames of a database error. Its message can quote the failing row, so it is left out."""
    frames = "".join(traceback.format_tb(exc.__traceback__))
    return f"{type(exc).__name__} (SQL state {_sqlstate(exc)})\n{frames}"


def _sqlstate(exc):
    return getattr(exc, "sqlstate", None) or getattr(exc.__cause__, "sqlstate", None)


def without_database_message(exc):
    """The same error without its message, for whoever logs it next (Celery, Django). Raise it ``from None``."""
    redacted = type(exc)(f"SQL state {_sqlstate(exc)}, message left out")
    redacted.sqlstate = _sqlstate(exc)
    return redacted.with_traceback(exc.__traceback__)


class RedactSecretsFilter(logging.Filter):
    """Replace configured webhook secrets and unsubscribe tokens in log messages with a placeholder.

    Settings are read on every call so the filter has no import-order dependency on ``LOGGING``.
    """

    def filter(self, record):
        secrets = [value for name in _SECRET_SETTINGS if (value := getattr(settings, name, ""))]
        try:
            message = record.getMessage()
        except Exception:
            return True
        redacted = _UNSUBSCRIBE_TOKEN.sub(rf"\1{REDACTED}", message)
        for secret in secrets:
            redacted = redacted.replace(secret, REDACTED)
        if redacted != message:
            record.msg = redacted
            record.args = None
        return True
