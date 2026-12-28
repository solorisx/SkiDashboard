"""Load the pass networks kept in ``osm/networks/`` again: four more for 2026/27 are new, and places the map has as relations."""

from django.db import migrations

from activities.celery import limit_web_publishes
from osm.network_files import load

NETWORK_FILES_DIGEST = "bb80e7656449a8560e9c6da39a531fdf263d1d3d9f21c03f8302ffefd91f874f"


def forward(apps, schema_editor):
    # A new database has no map yet: the networks would be created without any area
    if apps.get_model("osm", "SkiArea").objects.exists():
        # Without limits, a broker that accepts the connection and stays silent would hold up the deploy for good
        limit_web_publishes()
        load(apps)


class Migration(migrations.Migration):
    dependencies = [
        ("osm", "0030_load_pass_networks"),
        ("cost", "0006_tirol_outlines"),
    ]

    operations = [
        migrations.RunPython(forward, migrations.RunPython.noop),
    ]
