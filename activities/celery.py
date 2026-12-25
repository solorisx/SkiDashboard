import gc
import os
from celery import Celery
from celery.signals import beat_init, setup_logging, worker_init

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")

app = Celery("activities")

app.config_from_object("django.conf:settings", namespace="CELERY")
# No code reads a result. A publish that expects one also waits for the result store
app.conf.task_ignore_result = True


def limit_web_publishes(seconds=5):
    """A web request gives up a publish to a silent or missing broker after ``seconds``, without a second try.

    A retry would take several times as long, and could send a task twice.
    """
    app.conf.broker_transport_options = {
        **app.conf.broker_transport_options,
        "socket_timeout": seconds,
        "socket_connect_timeout": seconds,
        "max_retries": 0,  # one attempt to connect: kombu counts the retries
    }
    app.conf.task_publish_retry = False


@worker_init.connect
@beat_init.connect
def wait_for_the_broker(**kwargs):
    """A worker or beat keeps trying to publish through an outage of the broker, or the task would be lost.

    Both settings are needed: with the retry policy alone, connecting is given up after a few seconds.
    """
    app.conf.broker_transport_options = {**app.conf.broker_transport_options, "connect_retries_timeout": 60}
    app.conf.task_publish_retry_policy = {
        "max_retries": 30,
        "interval_start": 0,
        "interval_step": 0.5,
        "interval_max": 3,
    }


@worker_init.connect
def share_memory_with_processes(**kwargs):
    """Keep what the worker loaded at start shared with the processes forked from it.

    Without the freeze, the garbage collector of each process writes to all inherited objects, and so copies them.
    Nothing here may query, publish or start a thread: the processes are forked afterwards.
    """
    gc.collect()
    gc.freeze()


@setup_logging.connect
def config_loggers(*args, **kwargs):
    from logging.config import dictConfig
    from django.conf import settings
    import logging
    from core.logging_filters import RedactSecretsFilter

    # Apply Django logging config
    dictConfig(settings.LOGGING)

    # Configure Celery's internal loggers to use JSON format
    celery_loggers = ["celery.worker", "celery.task", "celery.redirected"]
    for logger_name in celery_loggers:
        logger = logging.getLogger(logger_name)
        logger.handlers = []
        handler = logging.StreamHandler()

        class JSONFormatter(logging.Formatter):
            def format(self, record):
                import json

                log_data = {
                    "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
                    "level": record.levelname,
                    "logger": record.name,
                    "message": record.getMessage().replace("\n", "\\n"),
                }
                return json.dumps(log_data)

        formatter = JSONFormatter()
        handler.setFormatter(formatter)
        handler.addFilter(RedactSecretsFilter())
        logger.addHandler(handler)
        logger.setLevel(settings.LOG_LEVEL)


app.autodiscover_tasks()
