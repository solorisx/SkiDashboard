"""Queue the first run of ``osm.tasks.update_places_task`` for the stored ski areas (ADR-0015).

A worker of the previous release, still running during the deploy, does not know the task and drops it. A new worker
therefore also queues it when it starts, until one run has succeeded (``osm.tasks``).
"""

import logging

from celery import current_app
from django.db import migrations, transaction

logger = logging.getLogger("core")


def queue_first_run():
    try:
        # By name, delayed: the worker may still run the previous code while this deploy is in progress
        current_app.send_task("osm.tasks.update_places_task", kwargs={"first_run": True}, countdown=600)
    except Exception:
        # A broker outage must not fail the deploy. No exception text: it can contain the broker URL
        logger.warning("The places of the ski areas were not queued; a worker queues them when it starts")


def forward(apps, schema_editor):
    if apps.get_model("osm", "SkiArea").objects.exists():
        transaction.on_commit(queue_first_run, robust=True)


class Migration(migrations.Migration):
    dependencies = [
        ("osm", "0027_load_regions"),
    ]

    operations = [
        migrations.RunPython(forward, migrations.RunPython.noop),
    ]
