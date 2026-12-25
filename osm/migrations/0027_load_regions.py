"""Fill ``Region`` from ``osm/boundaries/regions.jsonl.gz`` (ADR-0015). No outside request.

A failure is logged and leaves the table as it was: a deployment doesn't fail because of it, and
``osm.boundaries.load.load_regions`` can be called again at any time.
"""

import logging

from django.db import migrations

from osm.boundaries.load import load_regions

logger = logging.getLogger("core")


def load(apps, schema_editor):
    try:
        load_regions(apps.get_model("osm", "Region"))  # in a savepoint of its own
    except Exception:
        logger.exception("The regions were not loaded")


class Migration(migrations.Migration):
    dependencies = [
        ("osm", "0026_regions"),
    ]

    operations = [
        migrations.RunPython(load, migrations.RunPython.noop),
    ]
