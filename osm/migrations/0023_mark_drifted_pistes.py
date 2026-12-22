"""Mark the downhill pistes whose stored line no longer matches their way's nodes, and queue their rebuild."""

import logging

from celery import current_app
from django.db import connection, migrations, transaction

logger = logging.getLogger("core")


def mark_drifted_pistes(piste_model, waynode_model, node_model):
    """Set-based form of osm.osm_segments.mark_outdated_pistes; return how many pistes are newly marked."""
    pistes, waynodes, nodes = (model._meta.db_table for model in (piste_model, waynode_model, node_model))
    with connection.cursor() as cursor:
        cursor.execute(f"""
            WITH lines AS (
                SELECT wn.way_id, ST_MakeLine(n.geom ORDER BY wn.sequence) AS geom
                FROM {waynodes} wn JOIN {nodes} n ON n.id = wn.node_id
                WHERE wn.way_id IN (
                    SELECT way_id FROM {pistes} WHERE piste_type = 'downhill' AND geom_updated_on IS NOT NULL
                )
                GROUP BY wn.way_id
                HAVING count(*) >= 2
            )
            UPDATE {pistes} p SET geom_updated_on = NULL FROM lines l
            WHERE p.way_id = l.way_id AND p.piste_type = 'downhill' AND p.geom_updated_on IS NOT NULL
                AND (p.geom IS NULL
                     OR NOT ST_OrderingEquals(ST_SnapToGrid(p.geom, 1e-7), ST_SnapToGrid(l.geom, 1e-7)))
            """)
        return cursor.rowcount


def queue_rebuild():
    try:
        # By name, delayed: the worker still runs the previous code while this deploy is in progress
        current_app.send_task("osm.tasks.update_piste_segments_task", countdown=600)
    except Exception:
        # A broker outage must not fail the deploy. No exception text: it can contain the broker URL
        logger.warning(
            "piste segment rebuild not queued; marked pistes stay marked, "
            "run 'update segments' from the OSM admin page"
        )


def forward(apps, schema_editor):
    marked = mark_drifted_pistes(*(apps.get_model("osm", name) for name in ("Piste", "WayNode", "Node")))
    print(f"\n    Marked {marked} pistes as outdated")
    if marked:
        transaction.on_commit(queue_rebuild, robust=True)


class Migration(migrations.Migration):
    dependencies = [
        ("osm", "0022_piste_length_geodesic"),
    ]

    operations = [
        migrations.RunPython(forward, migrations.RunPython.noop),
    ]
