"""Load the pass networks kept in ``osm/networks/``: the five pass networks 2026/27."""

from django.db import migrations

from osm.network_files import load

NETWORK_FILES_DIGEST = "26b6f893d9282615f3d5fb437d4c17d255dce9f024ddcfb0d9adb6307ac0ddc8"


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
