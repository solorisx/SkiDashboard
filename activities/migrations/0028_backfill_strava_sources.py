from django.db import migrations


def backfill_strava_sources(activity_model, source_model, batch_size=1000):
    """Frozen copy of the backfill: later changes to activities.sources must not alter this migration."""
    while True:
        batch = list(
            activity_model.objects.filter(strava_id__isnull=False)
            .exclude(sources__provider="strava")
            .exclude(sources__canonical=True)
            .order_by("id")[:batch_size]
        )
        if not batch:
            return
        source_model.objects.bulk_create(
            [
                source_model(
                    activity=activity,
                    user_id=activity.user_id,
                    provider="strava",
                    external_id=str(activity.strava_id),
                    canonical=True,
                    imported_on=activity.created_on,
                    last_synced_on=activity.processed_on,
                )
                for activity in batch
            ]
        )


def forward(apps, schema_editor):
    backfill_strava_sources(apps.get_model("activities", "Activity"), apps.get_model("activities", "ActivitySource"))


class Migration(migrations.Migration):
    dependencies = [
        ("activities", "0027_activitysource"),
    ]

    operations = [
        migrations.RunPython(forward, migrations.RunPython.noop),
    ]
