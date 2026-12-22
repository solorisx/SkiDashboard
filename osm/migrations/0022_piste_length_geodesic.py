"""Store piste and segment lengths as geodesic metres, set-based: it runs while the site is down during a deploy."""

from time import monotonic

from django.db import connection, migrations, models

WGS84 = 'SPHEROID["WGS 84",6378137,298.257223563]'


def recompute_lengths(piste_model, segment_model, waynode_model):
    """The rules of Piste.save and PisteSegment.save; return how many pistes and segments changed."""
    pistes, segments, waynodes = (model._meta.db_table for model in (piste_model, segment_model, waynode_model))
    with connection.cursor() as cursor:
        # A closed way (3+ nodes, first is last) is an area and has no length
        cursor.execute(
            f"""
            WITH closed AS (
                SELECT way_id FROM {waynodes}
                WHERE way_id IN (SELECT way_id FROM {pistes})
                GROUP BY way_id
                HAVING count(*) >= 3
                    AND (array_agg(node_id ORDER BY sequence))[1] = (array_agg(node_id ORDER BY sequence))[count(*)]
            ), target AS (
                SELECT p.id, CASE WHEN c.way_id IS NULL AND NOT ST_IsEmpty(p.geom)
                    THEN ST_LengthSpheroid(p.geom, %s::spheroid) END AS metres
                FROM {pistes} p LEFT JOIN closed c ON c.way_id = p.way_id
            )
            UPDATE {pistes} p SET length = t.metres FROM target t
            WHERE p.id = t.id AND p.length IS DISTINCT FROM t.metres
                AND (p.length IS NULL OR t.metres IS NULL OR abs(p.length - t.metres) > 1e-6)
            """,
            [WGS84],
        )
        changed_pistes = cursor.rowcount
        cursor.execute(
            f"""
            WITH target AS (
                SELECT id, ST_LengthSpheroid(geom, %s::spheroid) AS metres FROM {segments}
                WHERE NOT ST_IsEmpty(geom)
            )
            UPDATE {segments} s SET length = t.metres FROM target t
            WHERE s.id = t.id AND (s.length IS NULL OR abs(s.length - t.metres) > 1e-6)
            """,
            [WGS84],
        )
        return changed_pistes, cursor.rowcount


def forward(apps, schema_editor):
    started = monotonic()
    pistes, segments = recompute_lengths(
        *(apps.get_model("osm", name) for name in ("Piste", "PisteSegment", "WayNode"))
    )
    print(f"\n    Updated {pistes} pistes and {segments} segments in {monotonic() - started:.1f}s")


class Migration(migrations.Migration):
    dependencies = [
        ("osm", "0021_populate_piste_name"),
    ]

    operations = [
        migrations.AlterField(
            model_name="piste",
            name="length",
            field=models.FloatField(blank=True, help_text="Geodesic length in metres (WGS84)", null=True),
        ),
        migrations.RunPython(forward, migrations.RunPython.noop),
    ]
