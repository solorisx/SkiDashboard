import logging

from django.apps import AppConfig
from django.conf import settings


class core(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"

    def ready(self):
        import core.signals  # noqa: F401  Import signals when the app is ready
        import core.status  # noqa: F401  Web, worker and beat record what the status address answers

        if settings.IGNORED_SWITCHES:
            names = ", ".join(settings.IGNORED_SWITCHES)
            logging.getLogger(__name__).warning("Ignored on the cloud: %s", names)
