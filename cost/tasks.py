import logging

from celery import shared_task
from django.contrib.auth.models import User

from activities.models import Activity
from osm.models import SkiArea
from .models import user_season_passes

logger = logging.getLogger("core")

# A lookup takes up to about 70 s when the services are silent. Then comes a publish per person, and a worker keeps
# trying one for more than a minute while the broker is away. The hard limit leaves room for queuing the retry
COUNTRY_SOFT_TIME_LIMIT = 300
COUNTRY_TIME_LIMIT = 420
COUNTRY_MAX_RETRIES = 5  # after 1, 2, 4, 8 and 16 minutes


# acks_late: a worker stopped halfway leaves the task with the broker, which hands it out again
@shared_task(
    bind=True,
    ignore_result=True,
    acks_late=True,
    max_retries=COUNTRY_MAX_RETRIES,
    soft_time_limit=COUNTRY_SOFT_TIME_LIMIT,
    time_limit=COUNTRY_TIME_LIMIT,
)
def fill_area_country(self, area_id):
    """Look up a ski area's country and bring the costs of its days in line.

    Asks an outside service, so it runs on its own, outside any transaction. Running it again is safe: a stored
    country is not looked up again, and everyone is queued again.
    """
    areas = SkiArea.objects.filter(pk=area_id)
    area = areas.select_related("way").defer("geom", "tags").first()
    if area is None:
        return
    if not area.country:
        area.set_country()
    # Read again: found now, or set by hand meanwhile
    if not areas.values_list("country", flat=True).first():
        # Not a warning: the lookup has warned already if the service failed
        logger.info(f"No country found for ski area {area_id}, its fallback price stays")
        return
    users = Activity.objects.filter(ski_area_id=area_id).order_by("user_id").values_list("user_id", flat=True)
    try:
        for user_id in users.distinct():
            recompute_activity_costs.delay(user_id)
    except Exception as exc:
        # The country is stored by now, so no later analysis follows up for the others: only this task does
        raise self.retry(exc=exc, countdown=60 * 2**self.request.retries)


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
