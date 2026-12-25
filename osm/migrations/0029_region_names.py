"""Write the corrected names of ``osm/boundaries/regions.jsonl.gz`` to a ``Region`` table that was filled before.

Only rows that differ are written, matched by code, so ids and the areas' links stay. An empty table is left to the
places run, which loads the file then. A failure is logged and doesn't fail the deployment.
"""

import logging

from django.db import migrations

from osm.boundaries.load import load_regions

logger = logging.getLogger("core")


def reload(apps, schema_editor):
    Region = apps.get_model("osm", "Region")
    if not Region.objects.exists():
        return
    try:
        load_regions(Region)  # in a savepoint of its own
    except Exception:
        logger.exception("The names of the regions were not updated")


class Migration(migrations.Migration):
    dependencies = [
        ("osm", "0028_queue_places"),
    ]

    operations = [
        migrations.RunPython(reload, migrations.RunPython.noop),
    ]
