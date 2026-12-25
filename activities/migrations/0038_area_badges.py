"""Queue the area badges of the days that are there already, one task per user (``area_badges.backfill``).

Changes no schema. Running it again queues the tasks again; they add nothing that is there.
"""

from django.db import migrations

DELAY_SECONDS = 10 * 60  # until no worker with the old code, which doesn't know the task, is left to drop it


def queue(apps, schema_editor):
    from activities.tasks import backfill_area_badges_task

    Activity = apps.get_model("activities", "Activity")
    for user_id in Activity.objects.order_by("user_id").values_list("user_id", flat=True).distinct():
        # Not after the commit: without a broker the migration has to fail, or nothing would queue them again
        backfill_area_badges_task.apply_async(args=[user_id], countdown=DELAY_SECONDS)


class Migration(migrations.Migration):
    dependencies = [
        ("activities", "0037_reprocess_after_parser_fixes"),
    ]

    operations = [migrations.RunPython(queue, migrations.RunPython.noop)]
