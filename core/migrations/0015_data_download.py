"""Two new tables for the prepared data download (ADR-0017).

Both foreign keys are ON DELETE CASCADE in the database, so that a release that doesn't know the tables can delete
accounts. Django can't declare that: the tables are created without the two constraints, SQL adds them, and only the
state then says that they exist. Creating plain ones and replacing them would lock ``auth_user`` for readers too.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


ADD_CASCADES = """
ALTER TABLE core_datadownload
    ADD CONSTRAINT core_datadownload_user_id_fk_cascade FOREIGN KEY (user_id)
    REFERENCES auth_user (id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE core_datadownloadpart
    ADD CONSTRAINT core_datadownloadpart_download_id_fk_cascade FOREIGN KEY (download_id)
    REFERENCES core_datadownload (id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED;
"""
DROP_CASCADES = """
ALTER TABLE core_datadownloadpart DROP CONSTRAINT core_datadownloadpart_download_id_fk_cascade;
ALTER TABLE core_datadownload DROP CONSTRAINT core_datadownload_user_id_fk_cascade;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0014_delete_users_without_activities"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="DataDownload",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("waiting", "Waiting"),
                            ("ready", "Ready"),
                            ("failed", "Failed"),
                            ("too_large", "Too large"),
                        ],
                        default="waiting",
                        max_length=16,
                    ),
                ),
                ("requested_on", models.DateTimeField()),
                ("expires_on", models.DateTimeField(blank=True, null=True)),
                (
                    "user",
                    models.OneToOneField(
                        db_constraint=False,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="data_download",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="DataDownloadPart",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("number", models.PositiveIntegerField()),
                ("data", models.BinaryField()),
                ("size_bytes", models.PositiveIntegerField()),
                (
                    "download",
                    models.ForeignKey(
                        db_constraint=False,
                        db_index=False,
                        on_delete=django.db.models.deletion.DO_NOTHING,
                        related_name="parts",
                        to="core.datadownload",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=("download", "number"), name="datadownloadpart_unique_number")
                ],
            },
        ),
        migrations.RunSQL(
            ADD_CASCADES,
            DROP_CASCADES,
            state_operations=[
                migrations.AlterField(
                    model_name="datadownload",
                    name="user",
                    field=models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="data_download",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                migrations.AlterField(
                    model_name="datadownloadpart",
                    name="download",
                    field=models.ForeignKey(
                        db_index=False,
                        on_delete=django.db.models.deletion.DO_NOTHING,
                        related_name="parts",
                        to="core.datadownload",
                    ),
                ),
            ],
        ),
    ]
