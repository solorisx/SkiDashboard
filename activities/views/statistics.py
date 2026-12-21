import logging
from django.contrib.auth.decorators import login_required
from django.db.models import Count
from django.http import HttpResponse
from django.shortcuts import redirect, render
from collections import defaultdict

from activities.models import LiftRide
from osm.models import Aerialway

from ..utils.seasons import get_season_bounds, get_seasons
from core.premium import filter_seasons_for_user, is_premium_user, premium_season_required

logger = logging.getLogger(__name__)


@login_required
def lift_ride_list(request, year=None):
    """Show lift ride statistics by year. Premium only; free users see the current season instead."""
    if not is_premium_user(request.user):
        return redirect("lift_ride_list")
    rides = LiftRide.objects.filter(lap__activity__user=request.user)
    years = set(rides.dates("lap__activity__timestamp", "year", order="DESC"))
    years = [y.year for y in years]
    years.sort(reverse=True)

    if year:
        rides = rides.filter(lap__activity__timestamp__year=year)

    # Get sort parameter
    sort_by = request.GET.get("sort", "rides")  # 'rides' or 'area'

    # Aggregation by aerialway id
    lift_stats = rides.values("aerialway").annotate(total_rides=Count("id"))

    # Prefetch aerialways with their ski areas
    aerialways = (
        Aerialway.objects.filter(pk__in=[s["aerialway"] for s in lift_stats])
        .select_related("way")
        .prefetch_related("way__ski_areas")
    )
    aw_map = {aw.pk: aw for aw in aerialways}

    # Enrich lift stats with aerialway information
    for stat in lift_stats:
        aw = aw_map[stat["aerialway"]]
        stat["aerialway_name"] = aw.name
        stat["location_name"] = aw.get_location.name if aw.get_location else None

    if sort_by == "area":
        # 1) Per-area totals
        area_totals = defaultdict(int)
        for lift in lift_stats:
            area = lift.get("location_name") or ""
            area_totals[area] += lift.get("total_rides", 0)

        # 2) Add area total to each lift
        for lift in lift_stats:
            area = lift.get("location_name") or ""
            lift["total_rides_area"] = area_totals[area]

        # Helper to get a lift's display name for sorting within area
        def lift_name(l):
            return l.get("lift_name") or l.get("name") or ""

        # 3) Sort: by area total (desc), then area name (asc), then lift name (asc)
        lift_stats = sorted(
            lift_stats,
            key=lambda x: (
                -x.get("total_rides_area", 0),
                (x.get("location_name") or ""),
                -(x.get("total_rides") or 0),
            ),
        )

        # 4) Build ski_area_totals (count + total rides)
        #    Using the already computed area_totals for totals, and a count pass.
        area_counts = defaultdict(int)
        for lift in lift_stats:
            area_counts[lift.get("location_name") or ""] += 1

        ski_area_totals = {
            area: {
                "lift_count": area_counts[area],
                "total_rides": total,
            }
            for area, total in area_totals.items()
        }

    else:
        lift_stats = sorted(lift_stats, key=lambda x: -x.get("total_rides", 0))
        ski_area_totals = {}

    # Calculate additional statistics
    total_rides = sum(stat["total_rides"] for stat in lift_stats)
    unique_resorts = len(set(stat["location_name"] for stat in lift_stats if stat["location_name"]))
    top_lift = lift_stats[0] if lift_stats else None

    context = {
        "lift_stats": lift_stats,
        "selected_year": year,
        "years": years,
        "sort_by": sort_by,
        "group_by_area": sort_by == "area",
        "total_rides": total_rides,
        "unique_resorts": unique_resorts,
        "top_lift": top_lift,
        "ski_area_totals": ski_area_totals,
    }

    return render(request, "liftrides/statistics.html", context)


@login_required
@premium_season_required
def lift_ride_list_season(request, season=None):
    """Show lift ride statistics by season."""
    rides = LiftRide.objects.filter(lap__activity__user=request.user)
    seasons = filter_seasons_for_user(get_seasons(request.user), request.user)

    if season:
        try:
            year1, year2 = map(int, season.split("-"))
        except ValueError:
            return HttpResponse("Invalid season format. Use 'YYYY-YYYY'.")
        if year1 >= year2:
            year1, year2 = year2, year1
        start_date, end_date = get_season_bounds(year1, request.user)
        rides = rides.filter(lap__activity__timestamp__range=(start_date, end_date))

    # Get sort parameter
    sort_by = request.GET.get("sort", "rides")  # 'rides' or 'area'

    # Aggregation by aerialway id
    lift_stats = rides.values("aerialway").annotate(total_rides=Count("id"))

    # Prefetch aerialways with their ski areas
    aerialways = (
        Aerialway.objects.filter(pk__in=[s["aerialway"] for s in lift_stats])
        .select_related("way")
        .prefetch_related("way__ski_areas")
    )
    aw_map = {aw.pk: aw for aw in aerialways}

    # Enrich lift stats with aerialway information
    for stat in lift_stats:
        aw = aw_map[stat["aerialway"]]
        stat["aerialway_name"] = aw.name
        stat["location_name"] = aw.get_location.name if aw.get_location else None
        stat["usage_percentage"] = 0  # Will be calculated after sorting

    # Apply sorting
    if sort_by == "area":
        lift_stats = sorted(lift_stats, key=lambda x: (x["location_name"] or "", -x["total_rides"]))
        # Add ski area totals for grouped view
        from itertools import groupby

        ski_area_totals = {}
        for location, group in groupby(lift_stats, key=lambda x: x["location_name"]):
            group_list = list(group)
            ski_area_totals[location] = {
                "lift_count": len(group_list),
                "total_rides": sum(lift["total_rides"] for lift in group_list),
            }
    else:
        lift_stats = sorted(lift_stats, key=lambda x: -x["total_rides"])
        ski_area_totals = {}

    # Calculate additional statistics
    total_rides = sum(stat["total_rides"] for stat in lift_stats)
    unique_resorts = len(set(stat["location_name"] for stat in lift_stats if stat["location_name"]))
    top_lift = lift_stats[0] if lift_stats else None

    # Calculate usage percentages
    if total_rides > 0:
        for stat in lift_stats:
            stat["usage_percentage"] = round((stat["total_rides"] / total_rides) * 100, 1)

    context = {
        "lift_stats": lift_stats,
        "selected_season": season,
        "seasons": seasons,
        "sort_by": sort_by,
        "group_by_area": sort_by == "area",
        "total_rides": total_rides,
        "unique_resorts": unique_resorts,
        "top_lift": top_lift,
        "ski_area_totals": ski_area_totals,
    }

    return render(request, "liftrides/statistics_season.html", context)
