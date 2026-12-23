"""Weekly usage figures for the staff page, from data already stored. Counts only, no user data."""

from datetime import timedelta, timezone as dt_timezone

from django.contrib.auth.models import User
from django.db.models import Q

from activities.models import Activity
from activities.utils.seasons import local_date

WEEKS = 26
ACTIVATION_WINDOW = timedelta(days=7)
# "Gone quiet" is only meaningful while lifts run
QUIET_MONTHS = {12, 1, 2, 3, 4}


def _week_of(moment):
    """Monday of the ISO week (UTC) that ``moment`` falls in."""
    day = moment.astimezone(dt_timezone.utc).date()
    return day - timedelta(days=day.weekday())


def usage_stats(now):
    """Totals and one row per ISO week, newest first. Two queries, whatever the number of users."""
    counted = User.objects.filter(
        Q(emailaddress__verified=True) | Q(socialaccount__provider="strava"),
        is_staff=False,
        is_superuser=False,
    )
    joined = dict(counted.values_list("id", "date_joined").distinct())

    # No geometry: only what the figures need
    activities = (
        Activity.objects.filter(user__in=counted.values("id"))
        .select_related("user__userprofile")
        .only("user", "start_time", "timezone", "created_on", "user__userprofile__timezone")
    )

    with_activity, activated = set(), set()
    ski_dates = {}  # user id -> local dates skied since joining
    skiers = {}  # week -> user ids
    for activity in activities:
        user_id = activity.user_id
        with_activity.add(user_id)
        if activity.created_on <= joined[user_id] + ACTIVATION_WINDOW:
            activated.add(user_id)
        # A history import brings days from before the account: they don't count
        if activity.start_time >= joined[user_id]:
            ski_dates.setdefault(user_id, set()).add(local_date(activity))
            skiers.setdefault(_week_of(activity.start_time), set()).add(user_id)

    def skied_in(week, first, last):
        """Users who skied between ``first`` and ``last`` weeks before ``week``."""
        return set().union(*(skiers.get(week - timedelta(weeks=n), set()) for n in range(first, last + 1)))

    this_week = _week_of(now)
    rows = []
    for offset in range(WEEKS):
        week = this_week - timedelta(weeks=offset)
        signed_up = {user_id for user_id, date_joined in joined.items() if _week_of(date_joined) == week}
        gone_quiet = None
        # The week's Thursday decides its month, as it decides its ISO year
        if (week + timedelta(days=3)).month in QUIET_MONTHS:
            gone_quiet = len(skied_in(week, 4, 7) - skied_in(week, 0, 3))
        rows.append(
            {
                "year": week.isocalendar().year,
                "week": week.isocalendar().week,
                "monday": week,
                # Someone who joined on the week's last day can still activate
                "so_far": _week_of(now - ACTIVATION_WINDOW) <= week,
                "signed_up": len(signed_up),
                "activated": len(signed_up & activated),
                "skied": len(skiers.get(week, ())),
                "gone_quiet": gone_quiet,
            }
        )

    return {
        "signed_up": len(joined),
        "activated": len(activated),
        "second_day": sum(len(dates) >= 2 for dates in ski_dates.values()),
        "with_activity": len(with_activity),
        "weeks": rows,
    }
