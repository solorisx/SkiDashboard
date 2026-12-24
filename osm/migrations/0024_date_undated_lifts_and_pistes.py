"""Give the lifts and pistes that have no date a "last seen" date (see ``osm/history.py``).

The import leaves gone what a file no longer holds, and refuses a file that holds much less than the dated rows. Both
need dates on the rows that are stored already. This date plus 180 days is 30 May 2026, the end of the season 2025/26:
up to then a day can still be matched with a lift or piste that the next import does not find.
"""

from datetime import datetime, timezone

from django.db import migrations
from django.db.models import F, Value
from django.db.models.functions import Greatest

LAST_SEEN = datetime(2025, 12, 1, tzinfo=timezone.utc)


def date_undated(apps, schema_editor):
    """One UPDATE per table; rows with a date and lifts without a way stay as they are."""
    for name in ("Aerialway", "Piste"):
        model = apps.get_model("osm", name)
        model.objects.filter(way__isnull=False, verified_on__isnull=True).update(
            verified_on=Greatest(F("created_on"), Value(LAST_SEEN))
        )


class Migration(migrations.Migration):
    dependencies = [
        ("osm", "0023_mark_drifted_pistes"),
    ]

    operations = [
        migrations.RunPython(date_undated, migrations.RunPython.noop),
    ]
