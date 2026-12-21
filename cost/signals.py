from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .models import SeasonPass
from .tasks import recompute_activity_costs


@receiver(post_save, sender=SeasonPass)
@receiver(post_delete, sender=SeasonPass)
def refresh_activity_costs(sender, instance, **kwargs):
    user_id = instance.user_id
    # After commit, so the worker sees the change; robust, so an unreachable broker doesn't fail the request
    transaction.on_commit(lambda: recompute_activity_costs.delay(user_id), robust=True)
