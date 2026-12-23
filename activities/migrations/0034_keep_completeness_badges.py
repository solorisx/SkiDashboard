from django.db import migrations


class Migration(migrations.Migration):
    """Changes nothing. When it was applied tells ``activities.badges`` which completeness badges predate it."""

    dependencies = [
        ("activities", "0033_uploadedfile_bulk_details"),
    ]

    operations = []
