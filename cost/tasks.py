import logging

from celery import shared_task
from django.contrib.auth.models import User

from activities.models import Activity
from osm.models import SkiArea
from .models import user_season_passes

logger = logging.getLogger("core")

# A lookup takes up to about 70 s when the services are silent; this ends one that trickles on
COUNTRY_SOFT_TIME_LIMIT = 90
COUNTRY_TIME_LIMIT = 120


@shared_task(ignore_result=True, soft_time_limit=COUNTRY_SOFT_TIME_LIMIT, time_limit=COUNTRY_TIME_LIMIT)
def fill_area_country(area_id):
    """Look up a ski area's country and bring the costs of its days in line.

    Asks an outside service, so it runs on its own, outside any transaction.
    """
    areas = SkiArea.objects.filter(pk=area_id)
    area = areas.select_related("way").defer("geom", "tags").first()
    if area is None:
        return
    if not area.country:
        area.set_country()
    # Read again: found now, or set by hand meanwhile
    if not areas.values_list("country", flat=True).first():
        logger.warning(f"No country found for ski area {area_id}, its fallback price stays")
        return
    users = Activity.objects.filter(ski_area_id=area_id).order_by("user_id").values_list("user_id", flat=True)
    for user_id in users.distinct():
        recompute_activity_costs.delay(user_id)


@shared_task
def recompute_activity_costs(user_id):
    """Bring the stored cost and value of the user's activities in line with their season passes."""
    # Imported here: cost.prices reads the world map at import time, which app start-up doesn't need
    from .costing import compute_activity_cost, queue_country_follow_up

    user = User.objects.filter(pk=user_id).first()
    if user is None:
        return

    passes = user_season_passes(user)
    activities = (
        Activity.objects.filter(user_id=user_id, ski_area__isnull=False)
        .select_related("ski_area", "user__userprofile")
        .only(
            "user",
            "ski_area",
            # What the price lookup uses, leaving out the large geom and tags
            "ski_area__country",
            "start_time",
            "timezone",
            "cost",
            "cost_currency",
            "value",
            "value_currency",
            "user__userprofile__timezone",
        )
    )
    prices = {}
    unpriced = set()
    changed = 0
    for activity in activities:
        cost, value = compute_activity_cost(activity, passes, prices, unpriced)
        if (activity.cost, activity.value) != (cost, value):
            # update(), not save(): saving an activity re-clusters the user's trips
            Activity.objects.filter(pk=activity.pk).update(cost=cost, value=value)
            changed += 1
    logger.info(f"Recomputed activity costs for user {user_id}: {changed} changed")
    # Only now: a recompute queued from here must not be overtaken by the older amounts written above
    for area_id in unpriced:
        queue_country_follow_up(user_id, area_id)
