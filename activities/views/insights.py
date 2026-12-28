import json
import logging
from collections import Counter, defaultdict
from datetime import date, datetime

from django.contrib.auth.decorators import login_required
from django.db import models
from django.db.models import Count, F, Max, Sum
from django.db.models.functions import Round
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import translation

from ..devices import is_garmin
from ..badges import shown
from ..models import Activity, ActivityBadge, ActivitySource
from ..utils.queries import get_filter_query, get_user_activities_base_query
from ..utils.seasons import (
    aware_limits,
    count_ski_days,
    get_season_dates,
    get_seasons,
    local_date,
    parse_season_string,
    user_today,
)
from core.languages import language_of
from core.premium import (
    filter_seasons_for_user,
    get_current_season_label,
    is_premium_user,
    premium_season_required,
)
from core.ratelimit import hit, refund, wait_text

logger = logging.getLogger(__name__)


@login_required
@premium_season_required
def activity_insights(request, season=None):
    """Show comprehensive insights dashboard for user's activities."""

    is_all_seasons = not season
    if is_all_seasons:
        season_start, season_end = get_season_dates(current=True, user=request.user)
        activities = get_user_activities_base_query(request.user)
    else:
        season_start, season_end = aware_limits(*parse_season_string(season, user=request.user), request.user)
        filter_query = get_filter_query(request, season)
        activities = get_user_activities_base_query(request.user).filter(filter_query)
    seasons = filter_seasons_for_user(get_seasons(user=request.user), request.user)

    # Most recent activities (top 5)
    recent_activities = activities.annotate(total_distance_km=Round(F("total_distance") / 1000, 2)).order_by(
        "-timestamp"
    )[:5]

    # Activity with most vertical (total_descent)
    activity_most_vertical = activities.aggregate(max_descent=Max("total_descent"))
    most_vertical_activity = None
    if activity_most_vertical["max_descent"]:
        most_vertical_activity = (
            activities.annotate(total_distance_km=Round(F("total_distance") / 1000, 2))
            .filter(total_descent=activity_most_vertical["max_descent"])
            .first()
        )

    # Activity with most lift rides
    activity_most_lifts = activities.aggregate(max_lifts=Max("num_lift_rides"))
    most_lifts_activity = None
    if activity_most_lifts["max_lifts"]:
        most_lifts_activity = (
            activities.annotate(total_distance_km=Round(F("total_distance") / 1000, 2))
            .filter(num_lift_rides=activity_most_lifts["max_lifts"])
            .first()
        )

    # Badge statistics
    activity_badges = ActivityBadge.objects.filter(shown(), activity__in=activities)

    # Total badges count
    total_badges_count = activity_badges.count()

    # Unique badges with counts - ordered by rarity (legendary first) then by count
    unique_badges = (
        activity_badges.values(
            "badge__natural_key", "badge__name", "badge__description", "badge__icon", "badge__rarity"
        )
        .annotate(count=Count("badge"))
        .order_by(
            # Custom ordering for rarity (legendary=0, platinum=1, gold=2, silver=3, bronze=4)
            models.Case(
                models.When(badge__rarity="legendary", then=0),
                models.When(badge__rarity="platinum", then=1),
                models.When(badge__rarity="gold", then=2),
                models.When(badge__rarity="silver", then=3),
                models.When(badge__rarity="bronze", then=4),
                default=5,
                output_field=models.IntegerField(),
            ),
            "-count",  # Then by count descending
        )
    )

    # Badge rarity breakdown - ordered by rarity (legendary first)
    rarity_breakdown = (
        activity_badges.values("badge__rarity")
        .annotate(count=Count("badge"))
        .order_by(
            models.Case(
                models.When(badge__rarity="legendary", then=0),
                models.When(badge__rarity="platinum", then=1),
                models.When(badge__rarity="gold", then=2),
                models.When(badge__rarity="silver", then=3),
                models.When(badge__rarity="bronze", then=4),
                default=5,
                output_field=models.IntegerField(),
            )
        )
    )

    # Create rarity mapping for display
    rarity_display = {}
    rarity_colors = {
        "bronze": "#cd7f32",
        "silver": "#c0c0c0",
        "gold": "#ffd700",
        "platinum": "#e5e4e2",
        "legendary": "#9400d3",
    }

    for rarity in rarity_breakdown:
        rarity_name = rarity["badge__rarity"]
        rarity_display[rarity_name] = {
            "name": rarity_name.title(),
            "count": rarity["count"],
            "color": rarity_colors.get(rarity_name, "#6c757d"),
        }

    # Overall statistics
    overall_stats = activities.aggregate(
        total_activities=Count("id"),
        total_distance_km=Round(Sum(F("total_distance")) / 1000, 1),
        total_descent=Round(Sum("total_descent"), 0),
        total_lift_rides=Sum("num_lift_rides"),
    )
    for key in overall_stats:
        if overall_stats[key] is None:
            overall_stats[key] = 0

    # Prior season stats for YoY comparison (premium only; skipped for All Seasons view)
    prior_season_stats = None
    if not is_all_seasons and is_premium_user(request.user):
        season_length = season_end - season_start
        prev_start = season_start - season_length
        prev_end = season_end - season_length
        try:
            prior_activities = get_user_activities_base_query(request.user).filter(
                timestamp__gte=prev_start, timestamp__lte=prev_end
            )
            prior_season_stats = prior_activities.aggregate(
                total_activities=Count("id"),
                total_distance_km=Round(Sum(F("total_distance")) / 1000, 1),
                total_descent=Round(Sum("total_descent"), 0),
                total_lift_rides=Sum("num_lift_rides"),
            )
            for key in prior_season_stats:
                if prior_season_stats[key] is None:
                    prior_season_stats[key] = 0
            prior_season_stats["ski_days"] = count_ski_days(prior_activities)
        except Exception:
            prior_season_stats = None

    # Calendar heatmap (date → descent) and monthly bar charts for the current view
    # Grouped in Python: day and month are the local date where each activity happened, not the UTC date
    descent_by_day = defaultdict(float)
    monthly_by_key = defaultdict(lambda: {"descent": 0.0, "lifts": 0})
    # Its own lean query: the base query would load ski area geometry and badge counts for every activity
    calendar_activities = (
        Activity.objects.filter(get_filter_query(request, season), user=request.user)
        .select_related("user__userprofile")
        .only("start_time", "timezone", "total_descent", "num_lift_rides", "user__userprofile__timezone")
    )
    for activity in calendar_activities:
        day = local_date(activity)
        descent_by_day[str(day)] += activity.total_descent or 0
        month = monthly_by_key[day.strftime("%b %Y")]
        month["descent"] += activity.total_descent or 0
        month["lifts"] += activity.num_lift_rides or 0
    calendar_data = {day: round(descent) for day, descent in descent_by_day.items()}
    overall_stats["ski_days"] = len(calendar_data)

    ski_days_by_month = Counter(date.fromisoformat(day).strftime("%b %Y") for day in calendar_data)

    # Build full month range; for all-seasons use the data's own span
    today = user_today(request.user)
    data_months = sorted(datetime.strptime(m, "%b %Y").date() for m in monthly_by_key)
    if is_all_seasons and data_months:
        cur = data_months[0]
        end_month = date(today.year, today.month, 1)
    else:
        cur = date(season_start.year, season_start.month, 1)
        end_cap = min(season_end.date(), today)
        end_month = date(end_cap.year, end_cap.month, 1)
    # A day's own time zone can put it in a month just outside the season: keep it on the chart
    if data_months:
        cur = min(cur, data_months[0])
        end_month = max(end_month, data_months[-1])
    season_months = []
    while cur <= end_month:
        season_months.append(cur.strftime("%b %Y"))
        if cur.month == 12:
            cur = date(cur.year + 1, 1, 1)
        else:
            cur = date(cur.year, cur.month + 1, 1)

    monthly_stats = [
        {
            "month": m,
            "count": ski_days_by_month[m],
            "descent": round(monthly_by_key[m]["descent"]) if m in monthly_by_key else 0,
            "lifts": monthly_by_key[m]["lifts"] if m in monthly_by_key else 0,
        }
        for m in season_months
    ]

    # Determine which season label to use for the share link
    if season:
        share_season = season
    else:
        cs_start, _ = get_season_dates(current=True, user=request.user)
        share_season = f"{cs_start.year}-{cs_start.year + 1}"

    context = {
        "recent_activities": recent_activities,
        "most_vertical_activity": most_vertical_activity,
        "most_lifts_activity": most_lifts_activity,
        "total_badges_count": total_badges_count,
        "unique_badges": unique_badges,
        "rarity_breakdown": rarity_display,
        "overall_stats": overall_stats,
        "prior_season_stats": prior_season_stats,
        "is_all_seasons": is_all_seasons,
        "monthly_stats": json.dumps(monthly_stats),
        "calendar_data": json.dumps(calendar_data),
        "seasons": seasons,
        "selected_season": season,
        "share_season": share_season,
    }

    return render(request, "activities/insights.html", context)


@login_required
def generate_season_share_image_view(request, season):
    """A season as a PNG for sharing, with what a ski day cost only with ``?cost=1``.

    The season bounds, the plan and the figures are those of ``GET /api/v1/recap``.
    """
    # Imported here: the API is not needed to load this module
    from api.base import Scope
    from api.errors import ApiError
    from api.recap import cost, recap

    from ..utils.season_image import season_image_bytes

    def answer(body, status=200, content_type="text/plain", **headers):
        headers = {"Cache-Control": "private, no-store", "X-Slopelog-User": str(request.user.pk), **headers}
        return HttpResponse(body, status=status, content_type=content_type, headers=headers)

    scope = Scope(request.user)
    try:
        bounds = scope.season(season)  # 404 for a malformed one
    except ApiError:
        return answer("This season needs a Premium membership.", 403)

    limit = hit("share_image", request.user)
    if not limit.allowed:
        text = f"Too many requests. Please try again in {wait_text(limit)}."
        return answer(text, 429, **{"Retry-After": str(limit.retry_after)})

    try:
        days = scope.mine(Activity).filter(start_time__range=bounds)
        devices = days.values_list("device_name", flat=True)
        polar = ActivitySource.Provider.POLAR
        figures = recap(scope, request.user, season)
        details = {
            "so_far": season == get_current_season_label(request.user),
            "from_garmin": any(map(is_garmin, devices.order_by().distinct())),
            # An attached copy from Polar shows none of its data
            "from_polar": days.filter(sources__provider=polar, sources__canonical=True).exists(),
            "cost": cost(scope, request.user, season) if request.GET.get("cost") == "1" else None,
        }
        with translation.override(language_of(request.user)):
            image = season_image_bytes(season, figures, **details)
    except Exception as e:
        refund(limit)
        logger.error(f"Error generating season share image for user {request.user.id}: {type(e).__name__}")
        return answer("Error generating share image. Please try again later.", 500)

    # The same name with and without money, and no name of the user
    filename = f"slopelog_season_{season}_summary.png"
    return answer(
        image.read(), content_type="image/png", **{"Content-Disposition": f'attachment; filename="{filename}"'}
    )
