import calendar
from datetime import datetime, timedelta

from django.utils import timezone


def get_seasons(user):
    """Get available seasons for a user based on their activities."""
    from activities.models import Activity

    # Only fetch start_time and user profile data - avoid loading geometry fields
    activities = (
        Activity.objects.filter(user=user)
        .select_related("user", "user__userprofile")
        .only(
            "start_time",
            "timezone",
            "user__userprofile__season_start_month",
            "user__userprofile__season_start_day",
            "user__userprofile__timezone",
        )
    )
    seasons = get_seasons_from_activities(activities)
    seasons = [f"{a}-{b}" for (a, b) in seasons]
    seasons.sort(reverse=True)
    return seasons


def _season_start_month_day(user=None):
    """Month and day the ski season starts, from the user's profile or the 1 July default. Never raises."""
    profile = getattr(user, "userprofile", None) if user else None
    if profile is not None:
        month = getattr(profile, "season_start_month", None)
        day = getattr(profile, "season_start_day", None)
        if isinstance(month, int) and isinstance(day, int) and 1 <= month <= 12 and day >= 1:
            return month, day
    return 7, 1


def season_start_datetime(year, month, day):
    """Naive datetime for a season start, clamping ``day`` to the last valid day of ``month`` in ``year``.

    A month outside 1-12 or a day below 1 falls back to the 1 July default.
    """
    if not 1 <= month <= 12 or day < 1:
        month, day = 7, 1
    return datetime(year, month, min(day, calendar.monthrange(year, month)[1]))


def get_season_dates_containing(day, user=None):
    """Start and end of the season containing ``day``.

    The end is the last moment before the next season starts, so activities on the season's
    final day are included when filtering with ``timestamp__lte=end``.
    """
    start_month, start_day = _season_start_month_day(user)
    day_date = day.date() if isinstance(day, datetime) else day
    start_year = (
        day.year if day_date >= season_start_datetime(day.year, start_month, start_day).date() else day.year - 1
    )
    season_start = season_start_datetime(start_year, start_month, start_day)
    season_end = season_start_datetime(start_year + 1, start_month, start_day) - timedelta(microseconds=1)
    return season_start, season_end


def get_season_bounds(start_year, user=None):
    """Timezone-aware start and end of the season starting in ``start_year``.

    Uses the user's season start (default 1 July) in the user's profile timezone; the end is the last moment
    before the next season starts, so it can be used with ``__lte`` / ``__range``.
    """
    start_month, start_day = _season_start_month_day(user)
    limits = get_season_dates_containing(season_start_datetime(start_year, start_month, start_day).date(), user)
    return aware_limits(*limits, user)


def aware_limits(start, end, user=None):
    """A season's naive start and end in the user's time zone, for filtering on datetime fields."""
    tz = _user_timezone(user)
    return timezone.make_aware(start, tz), timezone.make_aware(end, tz)


def _user_timezone(user=None):
    """The user's profile timezone, falling back to Django's current timezone."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    name = getattr(getattr(user, "userprofile", None), "timezone", None) if user else None
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return timezone.get_current_timezone()


def user_today(user=None):
    """Today's date in the user's time zone: what decides on the current season and on a season pass."""
    return timezone.localdate(timezone=_user_timezone(user))


def get_season_dates(current=True, user=None):
    """Get start and end dates for current or previous season.

    Args:
        current: If True, get current season dates, otherwise previous season
        user: Optional user object to use custom season boundaries
    """
    season_start, season_end = get_season_dates_containing(user_today(user), user)
    if current:
        return season_start, season_end
    return get_season_dates_containing(season_start.date() - timedelta(days=1), user)


def last_season_until(user, season_start):
    """The last day of the season before ``season_start``'s that the season starting then is compared with.

    While the season runs, that is the same calendar day a year earlier (29 February: 28 February), never before
    the first day of the season before. "Today" is the date in the user's time zone, and it counts; before the
    season's first day it counts as that day. None once the season is over: all of the season before counts.
    """
    first_day, end = (value.date() for value in get_season_dates_containing(season_start, user))
    today = user_today(user)
    if today > end:
        return None
    today = max(today, first_day)
    day = 28 if (today.month, today.day) == (2, 29) else today.day
    previous_first_day = get_season_dates_containing(first_day - timedelta(days=1), user)[0].date()
    return max(today.replace(year=today.year - 1, day=day), previous_first_day)


def until_day(activities, day):
    """The activities whose ``local_date`` is not after ``day``; all of them if ``day`` is None.

    One query to find them, when ``day`` is given.
    """
    if day is None:
        return activities
    dates = local_dates(activities.order_by().values("pk"))
    return activities.filter(pk__in=[pk for pk, when in dates.items() if when <= day])


def parse_season_string(season, user=None):
    """Parse season string (e.g., '2023-2024') into start and end dates."""
    if not season:
        return None, None

    try:
        year1, year2 = map(int, season.split("-"))
    except ValueError:
        raise ValueError("Invalid season format. Use 'YYYY-YYYY'.")

    if year1 >= year2:
        year1, year2 = year2, year1

    # Use the user's custom season start (default 1 July); the season ends just before the next one starts
    start_month, start_day = _season_start_month_day(user)
    start_date = season_start_datetime(year1, start_month, start_day)
    end_date = season_start_datetime(year2, start_month, start_day) - timedelta(microseconds=1)

    return start_date, end_date


def get_season_for_activity(activity):
    """
    Determine which ski season an activity belongs to based on user's season preferences.
    Returns a tuple of (season_start_year, season_end_year).
    For example, an activity on 2023-12-25 might return (2023, 2024) if season starts July 1.
    """
    user = activity.user
    activity_date = local_date(activity)

    # Season start from user preferences or the default; the season ends the day before the next start
    start_month, start_day = _season_start_month_day(user)
    year = activity_date.year
    if activity_date >= season_start_datetime(year, start_month, start_day).date():
        return (year, year + 1)
    return (year - 1, year)


def local_date(activity):
    """The date where the activity happened, so a run just after local midnight isn't counted on the (UTC) day before.

    Load activities with ``select_related("user__userprofile")`` when calling this in a loop.
    """
    return timezone.localtime(activity.start_time, activity_timezone(activity)).date()


def local_dates(activity_ids):
    """Map each of the given activity ids to its local date, in one query."""
    from activities.models import Activity

    activities = (
        Activity.objects.filter(pk__in=activity_ids)
        .select_related("user__userprofile")
        .only("start_time", "timezone", "user", "user__userprofile__timezone")
    )
    return {activity.pk: local_date(activity) for activity in activities}


def count_ski_days(activities):
    """Number of distinct local calendar days with at least one of the given activities."""
    from activities.models import Activity

    # A fresh queryset, so the caller's annotations, joins and prefetches aren't loaded
    lean = (
        Activity.objects.filter(pk__in=activities.values("pk"))
        .select_related("user__userprofile")
        .only("start_time", "timezone", "user", "user__userprofile__timezone")
    )
    return len({local_date(activity) for activity in lean})


def activity_timezone(activity):
    """The activity's own timezone if known, else its user's profile timezone."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    name = getattr(activity, "timezone", None)
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return _user_timezone(getattr(activity, "user", None))


def get_seasons_from_activities(activities):
    """Extract unique seasons from a queryset of activities."""
    seasons = set()
    for activity in activities:
        season = get_season_for_activity(activity)
        seasons.add(season)
    return sorted(seasons)
