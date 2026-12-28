"""Load the pass networks kept in ``osm/networks/``: TopCard, Magic Pass and Tirol Snowcard 2026/27."""

from django.db import migrations

from osm.network_files import load

NETWORK_FILES_DIGEST = "989bacfa95445f09c296914f52e949ce787e7666c452ffd2a4c853b09dae1d1a"


def forward(apps, schema_editor):
    # A new database has no map yet: the networks would be created without any area
    if apps.get_model("osm", "SkiArea").objects.exists():
        load(apps)


class Migration(migrations.Migration):
    dependencies = [
        ("osm", "0029_region_names"),
        ("cost", "0006_tirol_outlines"),
    ]

    operations = [
        migrations.RunPython(forward, migrations.RunPython.noop),
    ]
