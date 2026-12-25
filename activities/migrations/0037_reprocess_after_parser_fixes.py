from django.db import migrations


class Migration(migrations.Migration):
    """Changes nothing. Applying it starts the background reprocess in ``activities.reprocess_campaign``."""

    dependencies = [
        ("activities", "0036_alter_ridecorrection_kind"),
    ]

    operations = []
