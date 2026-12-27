"""Start and end of a deleted day (ADR-0019), on their own so that this table isn't locked while 0040 waits for others."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("activities", "0038_area_badges"),
    ]

    operations = [
        migrations.AddField(
            model_name="ignoredsource",
            name="end",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="ignoredsource",
            name="start",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
