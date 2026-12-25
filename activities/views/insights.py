import json
import logging
from collections import Counter, defaultdict
from datetime import date, datetime

from django.contrib.auth.decorators import login_required
from django.db import models
from django.db.models import Count, F, Max, Sum
from django.db.models.functions import Round
from django.http import Http404, HttpResponse
from django.shortcuts import render

from ..devices import is_garmin
from ..badges import shown
from ..models import Activity, ActivityBadge
from ..utils.queries import get_filter_query, get_user_activities_base_query
from ..utils.seasons import count_ski_days, get_seasons, get_season_dates, local_date, parse_season_string, user_today
from core.premium import (
    filter_seasons_for_user,
    is_premium_user,
    is_valid_season_label,
    premium_required,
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
        season_start, season_end = parse_season_string(season, user=request.user)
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
    # The season filter uses UTC, so a local month can fall just outside the season: keep it on the chart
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
@premium_required
def generate_season_share_image_view(request, season):
    """Download a season summary PNG image sized for Instagram Stories. Premium only."""
    from ..utils.image_generator import generate_season_share_image_bytes

    if not is_valid_season_label(season):
        raise Http404("Invalid season")

    limit = hit("share_image", request.user)
    if not limit.allowed:
        response = HttpResponse(
            f"Too many requests. Please try again in {wait_text(limit)}.", content_type="text/plain", status=429
        )
        response["Retry-After"] = str(limit.retry_after)
        return response

    season_start, season_end = parse_season_string(season, user=request.user)
    filter_query = get_filter_query(request, season)
    activities = get_user_activities_base_query(request.user).filter(filter_query)

    stats = activities.aggregate(
        total_activities=Count("id"),
        total_distance_km=Round(Sum(F("total_distance")) / 1000, 1),
        total_descent=Round(Sum("total_descent"), 0),
        total_lift_rides=Sum("num_lift_rides"),
    )
    for key in stats:
        if stats[key] is None:
            stats[key] = 0

    # Days, months and days per ski area follow each activity's local date, not the UTC date
    days = set()
    days_by_area = defaultdict(set)
    descent_by_month = defaultdict(float)
    local_activities = (
        Activity.objects.filter(filter_query, user=request.user)
        .select_related("ski_area", "user__userprofile")
        .only("start_time", "timezone", "total_descent", "device_name", "ski_area__name", "user__userprofile__timezone")
    )
    from_garmin = False
    for activity in local_activities:
        from_garmin = from_garmin or is_garmin(activity.device_name)
        day = local_date(activity)
        days.add(day)
        descent_by_month[(day.year, day.month)] += activity.total_descent or 0
        if activity.ski_area:
            days_by_area[activity.ski_area.name].add(day)
    stats["ski_days"] = len(days)
    top_ski_areas = [
        {"ski_area__name": name, "count": len(area_days)}
        for name, area_days in sorted(days_by_area.items(), key=lambda item: (-len(item[1]), item[0] or ""))[:5]
    ]

    best_activity = activities.select_related("ski_area").order_by("-total_descent").first()

    activity_badges = ActivityBadge.objects.filter(shown(), activity__in=activities)
    badges_by_rarity = {
        item["badge__rarity"]: item["count"]
        for item in activity_badges.values("badge__rarity").annotate(count=Count("badge"))
    }
    total_badge_count = activity_badges.count()

    monthly_stats = [
        {"month": date(year, month, 1).strftime("%b"), "descent": round(descent)}
        for (year, month), descent in sorted(descent_by_month.items())
    ]

    try:
        img_bytes = generate_season_share_image_bytes(
            season_label=season,
            season_start=season_start,
            season_end=season_end,
            stats=stats,
            top_ski_areas=top_ski_areas,
            best_activity=best_activity,
            badges_by_rarity=badges_by_rarity,
            total_badge_count=total_badge_count,
            monthly_stats=monthly_stats,
            from_garmin=from_garmin,
        )
    except Exception as e:
        refund(limit)
        logger.error(f"Error generating season share image for user {request.user.id}: {type(e).__name__}")
        return HttpResponse("Error generating share image. Please try again later.", status=500)

    filename = f"slopelog_season_{season}_summary.png"
    response = HttpResponse(img_bytes.read(), content_type="image/png")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response
