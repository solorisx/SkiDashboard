"""Two new tables and two nullable columns for Polar (ADR-0019).

Both foreign keys are ON DELETE CASCADE in the database, so that a release that doesn't know the tables can delete
accounts and days. As in core/0015: created without the constraints, which SQL adds and only the state then shows.
"""

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


ADD_CASCADES = """
ALTER TABLE activities_polarconnection
    ADD CONSTRAINT activities_polarconnection_user_id_fk_cascade FOREIGN KEY (user_id)
    REFERENCES auth_user (id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE activities_storedtrack
    ADD CONSTRAINT activities_storedtrack_source_id_fk_cascade FOREIGN KEY (source_id)
    REFERENCES activities_activitysource (id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED;
"""
DROP_CASCADES = """
ALTER TABLE activities_storedtrack DROP CONSTRAINT activities_storedtrack_source_id_fk_cascade;
ALTER TABLE activities_polarconnection DROP CONSTRAINT activities_polarconnection_user_id_fk_cascade;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("activities", "0038_area_badges"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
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
        migrations.AlterField(
            model_name="activitysource",
            name="provider",
            field=models.CharField(choices=[("strava", "Strava"), ("file", "File"), ("polar", "Polar")], max_length=16),
        ),
        migrations.AlterField(
            model_name="ignoredsource",
            name="provider",
            field=models.CharField(choices=[("strava", "Strava"), ("file", "File"), ("polar", "Polar")], max_length=16),
        ),
        migrations.CreateModel(
            name="PolarConnection",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("access_token", models.TextField()),
                ("refresh_token", models.TextField()),
                ("expires_at", models.DateTimeField()),
                ("connected_on", models.DateTimeField(default=django.utils.timezone.now)),
                ("last_looked_on", models.DateTimeField(blank=True, null=True)),
                ("history_from", models.DateField(blank=True, null=True)),
                ("reconnect", models.BooleanField(default=False)),
                ("tries", models.JSONField(blank=True, default=dict)),
                (
                    "user",
                    models.OneToOneField(
                        db_constraint=False,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="polar_connection",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="StoredTrack",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("data", models.BinaryField()),
                ("avg_heart_rate", models.PositiveIntegerField(blank=True, null=True)),
                ("max_heart_rate", models.PositiveIntegerField(blank=True, null=True)),
                ("device_name", models.CharField(blank=True, max_length=255, null=True)),
                ("sport_type", models.CharField(blank=True, max_length=255, null=True)),
                (
                    "source",
                    models.OneToOneField(
                        db_constraint=False,
                        on_delete=django.db.models.deletion.DO_NOTHING,
                        related_name="stored_track",
                        to="activities.activitysource",
                    ),
                ),
            ],
        ),
        migrations.RunSQL(
            ADD_CASCADES,
            DROP_CASCADES,
            state_operations=[
                migrations.AlterField(
                    model_name="polarconnection",
                    name="user",
                    field=models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="polar_connection",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                migrations.AlterField(
                    model_name="storedtrack",
                    name="source",
                    field=models.OneToOneField(
                        on_delete=django.db.models.deletion.DO_NOTHING,
                        related_name="stored_track",
                        to="activities.activitysource",
                    ),
                ),
            ],
        ),
    ]
