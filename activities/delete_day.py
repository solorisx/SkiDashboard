"""Deleting a ski day: the steps the current page and the API share."""

import logging

from django.db import transaction

from .models import Activity
from .sources import ignore_strava_ids, lock_user_imports

logger = logging.getLogger(__name__)


def delete_day(user, pk: int) -> bool:
    """Delete the user's day ``pk`` so that no sync brings it back (ADR-0009); False when the user has no such day."""
    with transaction.atomic():
        # Under the import lock, so an import cannot slip in between recording the ids and deleting
        lock_user_imports(user.id)
        # Locked before its rides are deleted, as a ride edit does, so the two cannot deadlock
        activity = Activity.objects.select_for_update().filter(pk=pk, user=user).first()
        if activity is None:
            return False
        skiarea_id = activity.ski_area_id
        ignore_strava_ids(activity)
        activity.delete()
    from .tasks import recalculate_completeness_task

    try:
        recalculate_completeness_task.delay(user_id=user.id, skiarea_id=skiarea_id)
    except Exception as e:
        # The day is gone: not a failure of the deletion
        logger.error(f"Completeness not queued after deleting a day of user {user.id}: {type(e).__name__}")
    logger.info(f"Activity deleted (ID: {pk}) by user {user.id}")
    return True
