import logging

from django.conf import settings

REDACTED = "[redacted]"
_SECRET_SETTINGS = (
    "STRAVA_WEBHOOK_PATH_TOKEN",
    "STRAVA_VERIFY_TOKEN",
    "STRAVA_WEBHOOK_SIGNING_SECRET",
    "BUYMEACOFFEE_WEBHOOK_SECRET",
)


class RedactSecretsFilter(logging.Filter):
    """Replace configured webhook secrets in log messages with a placeholder.

    Settings are read on every call so the filter has no import-order dependency on ``LOGGING``.
    """

    def filter(self, record):
        secrets = [value for name in _SECRET_SETTINGS if (value := getattr(settings, name, ""))]
        if not secrets:
            return True
        try:
            message = record.getMessage()
        except Exception:
            return True
        redacted = message
        for secret in secrets:
            redacted = redacted.replace(secret, REDACTED)
        if redacted != message:
            record.msg = redacted
            record.args = None
        return True
