from django.db import migrations


class Migration(migrations.Migration):
    """Changes nothing. Applying it starts the background backfill in ``activities.area_backfill``."""

    dependencies = [
        ("activities", "0037_reprocess_after_parser_fixes"),
    ]

    operations = []
