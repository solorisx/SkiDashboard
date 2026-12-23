from django.db import connection, migrations

BATCH_SIZE = 500

# Rows another transaction holds are skipped, not waited for
UPDATE_BATCH = r"""
    WITH batch AS MATERIALIZED (
        SELECT id FROM activities_activity
        WHERE type ~ '^root=''[A-Za-z]+''$'
        ORDER BY id
        LIMIT %s
        FOR UPDATE SKIP LOCKED
    )
    UPDATE activities_activity AS activity
    SET type = substring(activity.type FROM '^root=''([A-Za-z]+)''$')
    FROM batch
    WHERE activity.id = batch.id
"""


def store_plain_types(apps, schema_editor):
    """Turn ``root='X'`` in ``Activity.type`` into ``X``, one short transaction per batch."""
    changed = 0
    with connection.cursor() as cursor:
        while True:
            cursor.execute(UPDATE_BATCH, [BATCH_SIZE])
            if not cursor.rowcount:
                break
            changed += cursor.rowcount
    print(f" {changed} activity types changed", end="")


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("activities", "0034_keep_completeness_badges"),
    ]

    operations = [migrations.RunPython(store_plain_types, migrations.RunPython.noop, elidable=True)]
