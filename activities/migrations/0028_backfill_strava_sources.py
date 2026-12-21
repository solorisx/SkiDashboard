from django.db import migrations

from activities.sources import backfill_strava_sources


def forward(apps, schema_editor):
    backfill_strava_sources(apps.get_model("activities", "Activity"), apps.get_model("activities", "ActivitySource"))


class Migration(migrations.Migration):
    dependencies = [
        ("activities", "0027_activitysource"),
    ]

    operations = [
        migrations.RunPython(forward, migrations.RunPython.noop),
    ]
