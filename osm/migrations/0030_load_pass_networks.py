"""Load the pass networks kept in ``osm/networks/``: the five pass networks 2026/27."""

from django.db import migrations

from activities.celery import limit_web_publishes
from osm.network_files import load

NETWORK_FILES_DIGEST = "2f4727293e714bf737c3e6847a518967ba677436eac0761aca740899bff7ea51"


def forward(apps, schema_editor):
    # A new database has no map yet: the networks would be created without any area
    if apps.get_model("osm", "SkiArea").objects.exists():
        # Without limits, a broker that accepts the connection and stays silent would hold up the deploy for good
        limit_web_publishes()
        load(apps)


class Migration(migrations.Migration):
    dependencies = [
        ("osm", "0029_region_names"),
        ("cost", "0006_tirol_outlines"),
    ]

    operations = [
        migrations.RunPython(forward, migrations.RunPython.noop),
    ]
