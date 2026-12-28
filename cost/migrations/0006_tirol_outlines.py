"""Five areas of the Tirol Snowcard are in it as an OpenStreetMap relation, while their days are put on the outline of
the same area: add the outline on the same terms. The relation's rows stay, as older days are on it.
"""

import logging

from celery import current_app
from django.db import connection, migrations, transaction

from activities.celery import limit_web_publishes

logger = logging.getLogger("core")

NETWORK = "Tirol Snowcard"
# OpenStreetMap ids: (relation in the network, outline to add)
PAIRS = (
    (5675207, 1468673583),  # Hochzillertal-Hochfügen, Hochfügen - Zillertal
    (9068423, 1577017421),  # Hoch-Imst, Hoch-Imst in Tirol
    (6151487, 539205777),  # Axamer Lizum - Muttereralm, Muttereralm - Mutters/Götzens
    (9068573, 660590648),  # Skigebiet Ehrwalder Wettersteinbahnen, Ehrwald Wettersteinbahnen
    (14291651, 1577430759),  # Kolsassberg, Kolsassberglift
)


def _copy(Member, rows, outline_id):
    for row in rows:
        Member.objects.create(
            ski_area_network_id=row.ski_area_network_id,
            member_id=outline_id,
            valid_from=row.valid_from,
            valid_to=row.valid_to,
            max_days=row.max_days,
            valid_during=row.valid_during,
        )


def _add(apps, network_id, relation, outline):
    """Whether rows were added for the pair."""
    Member = apps.get_model("osm", "SkiAreaNetworkMember")
    members = Member.objects.filter(ski_area_network_id=network_id)
    label = f"{NETWORK}, relation {relation}, outline {outline}"

    rows = list(members.filter(member__osm_id=relation).order_by("pk"))
    if not rows:
        logger.warning("%s: skipped, the relation is not in the network", label)
        return False
    areas = apps.get_model("osm", "SkiArea").objects.filter(osm_id=outline, geom__isnull=False)
    outline_id = areas.values_list("pk", flat=True).first()
    if outline_id is None:
        logger.warning("%s: skipped, no such outline or without a boundary", label)
        return False
    if members.filter(member_id=outline_id).exists():
        logger.info("%s: the outline is already there", label)
        return False

    _copy(Member, rows, outline_id)
    # The constraints are deferred: broken, they would fail at the commit, past the savepoint
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")
    logger.info("%s: %s rows added", label, len(rows))
    return True


def queue_recompute(user_ids):
    # Without limits, a broker that accepts the connection and stays silent would hold up the deploy for good
    limit_web_publishes()
    for queued, user_id in enumerate(user_ids):
        try:
            # By name, delayed: the worker may still run the previous code while this deploy is in progress
            current_app.send_task("cost.tasks.recompute_activity_costs", args=[user_id], countdown=600)
        except Exception:
            # A broker outage must not fail the deploy. No exception text: it can contain the broker URL
            lost = len(user_ids) - queued
            logger.warning("%s: %s of %s cost recalculations were not queued", NETWORK, lost, len(user_ids))
            return


def forward(apps, schema_editor):
    networks = apps.get_model("osm", "SkiAreaNetwork").objects.filter(name__iexact=NETWORK)
    network_id = networks.order_by("pk").values_list("pk", flat=True).first()
    if network_id is None:
        logger.info("%s: no such network, nothing to add", NETWORK)
        return

    added = False
    for relation, outline in PAIRS:
        try:
            with transaction.atomic():
                added |= _add(apps, network_id, relation, outline)
        except Exception:
            logger.exception("%s, relation %s, outline %s: failed, not added", NETWORK, relation, outline)
    if added:
        holders = apps.get_model("cost", "SeasonPass").objects.filter(skiarea_network_id=network_id)
        user_ids = sorted(set(holders.values_list("user_id", flat=True)))
        transaction.on_commit(lambda: queue_recompute(user_ids), robust=True)


class Migration(migrations.Migration):
    dependencies = [
        ("cost", "0005_listed_prices"),
        ("osm", "0029_region_names"),
    ]

    operations = [
        migrations.RunPython(forward, migrations.RunPython.noop),
    ]
