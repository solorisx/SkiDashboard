"""Days that only their user can see on Strava: imported only while the user has that switched on (ADR-0016).

Strava's permission alone doesn't decide, as it outlives the setting. Every way of importing from Strava goes through
``sync_strava_activity_task``, which checks this; the listings only leave such days out earlier.
"""

from datetime import timedelta

from django.utils import timezone

from core.models import UserProfile

# A private day older than this sends no mail and writes nothing to Strava when it arrives
QUIET_AFTER = timedelta(days=7)


def is_private(activity) -> bool:
    """Whether Strava marks ``activity``, from a listing or on its own, as private."""
    return getattr(activity, "private", None) is True


def wanted(user_id) -> bool:
    """Whether the user has private days switched on. Read fresh each time, as it can go off during an import."""
    return UserProfile.objects.filter(user_id=user_id, strava_read_private=True).exists()


def arrives_quietly(activity) -> bool:
    return is_private(activity) and timezone.now() - activity.start_date > QUIET_AFTER
