import logging
from functools import cache

from celery import shared_task
from django.contrib.auth.models import User

from activities.models import Activity
from .models import user_season_passes

logger = logging.getLogger("core")


@shared_task
def recompute_activity_costs(user_id):
    """Bring the stored cost and value of the user's activities in line with their season passes."""
    # Imported here: cost.prices reads the world map at import time, which app start-up doesn't need
    from .costing import compute_activity_cost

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
            # What the price lookup and set_country() use, leaving out the large geom and tags
            "ski_area__name",
            "ski_area__osm_id",
            "ski_area__way",
            "ski_area__country",
            "ski_area__modified_on",
            "start_time",
            "timezone",
            "cost",
            "cost_currency",
            "value",
            "value_currency",
            "user__userprofile__timezone",
        )
    )
    areas = {}
    prices = {}
    changed = 0
    for activity in activities:
        # One instance per area, asking for its country at most once: the price fallback calls set_country(),
        # an Overpass request, again for each day while the country stays empty
        area = areas.get(activity.ski_area_id)
        if area is None:
            area = areas[activity.ski_area_id] = activity.ski_area
            area.set_country = cache(area.set_country)
        activity.ski_area = area
        cost, value = compute_activity_cost(activity, passes, prices)
        if (activity.cost, activity.value) != (cost, value):
            # update(), not save(): saving an activity re-clusters the user's trips
            Activity.objects.filter(pk=activity.pk).update(cost=cost, value=value)
            changed += 1
    logger.info(f"Recomputed activity costs for user {user_id}: {changed} changed")
