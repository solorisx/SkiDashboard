import logging

from celery import shared_task
from django.contrib.auth.models import User

from activities.models import Activity
from .models import user_season_passes

logger = logging.getLogger("core")


@shared_task
def recompute_activity_costs(user_id):
    """Bring the stored cost and value of the user's activities in line with their season passes."""
    # Imported here: app start-up doesn't need the costing code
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
