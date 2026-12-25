import json
import logging

from django.contrib.auth.decorators import login_required
from django.contrib.gis.db.models.functions import AsGeoJSON, Centroid
from django.db import DatabaseError, transaction
from django.db.models import F, Sum, Count
from django.db.models.functions import Round
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_http_methods

from activities.models import Activity, Trip
from activities.trips import recluster_user_trips
from core.text import is_storable
from cost.models import mark_season_pass
from ..utils.queries import get_user_activities_base_query
from ..utils.seasons import count_ski_days

logger = logging.getLogger(__name__)


@login_required
def trip_list(request):
    """Show all trips for the current user."""
    trips = Trip.objects.filter(user=request.user).prefetch_related("activities__ski_area").order_by("-start_date")

    # Annotate each trip with aggregate stats
    trips_annotated = (
        Trip.objects.filter(user=request.user)
        .annotate(
            activity_count=Count("activities"),
            total_descent=Sum("activities__total_descent"),
            total_distance=Sum("activities__total_distance"),
            total_lift_rides=Sum("activities__num_lift_rides"),
        )
        .order_by("-start_date")
    )

    # Build a lookup from fully annotated queryset
    annotated_lookup = {t.id: t for t in trips_annotated}

    # Merge annotations into the prefetch queryset
    trip_list_data = []
    for trip in trips:
        annotated = annotated_lookup.get(trip.id, trip)
        trip.activity_count = annotated.activity_count or 0
        trip.total_descent = annotated.total_descent or 0
        trip.total_distance_km = round((annotated.total_distance or 0) / 1000, 1)
        trip.total_lift_rides = annotated.total_lift_rides or 0

        # Collect unique ski areas
        ski_areas = []
        seen = set()
        for activity in trip.activities.all():
            if activity.ski_area and activity.ski_area.id not in seen:
                seen.add(activity.ski_area.id)
                ski_areas.append(activity.ski_area)
        trip.ski_areas = ski_areas

        trip_list_data.append(trip)

    return render(
        request,
        "trips/trip_list.html",
        {
            "trips": trip_list_data,
        },
    )


@login_required
def trip_detail(request, trip_id):
    """Show details of a single trip with all its activities."""
    trip = get_object_or_404(Trip, pk=trip_id, user=request.user)

    activities = (
        get_user_activities_base_query(request.user)
        .filter(trip=trip)
        .annotate(
            total_distance_km=Round(F("total_distance") / 1000, 2),
            geom_geojson=AsGeoJSON("geom"),
            geom_centroid=Centroid("geom"),
        )
        .order_by("timestamp")
    )
    mark_season_pass(activities, request.user)  # evaluates the queryset; later loops reuse these instances

    # Aggregate stats for the trip
    stats = activities.aggregate(
        total_descent=Sum("total_descent"),
        total_distance=Sum("total_distance"),
        total_lift_rides=Sum("num_lift_rides"),
        activity_count=Count("id"),
    )

    # Unique ski areas + day-by-day stats (one pass over the queryset)
    ski_areas = []
    seen = set()
    daily_stats = []
    for i, act in enumerate(activities):
        if act.ski_area and act.ski_area.id not in seen:
            seen.add(act.ski_area.id)
            ski_areas.append(act.ski_area)
        daily_stats.append(
            {
                "day": i + 1,
                "label": act.timestamp.strftime("%-d %b") if act.timestamp else f"Day {i + 1}",
                "id": act.id,
                "descent": round(act.total_descent) if act.total_descent else 0,
                "lifts": act.num_lift_rides or 0,
                "distance_km": float(act.total_distance_km) if act.total_distance_km else 0,
            }
        )

    best_day_index = max(range(len(daily_stats)), key=lambda i: daily_stats[i]["descent"]) if daily_stats else None

    return render(
        request,
        "trips/trip_detail.html",
        {
            "trip": trip,
            "activities": activities,
            "ski_areas": ski_areas,
            "total_descent": stats.get("total_descent") or 0,
            "total_distance_km": round((stats.get("total_distance") or 0) / 1000, 1),
            "total_lift_rides": stats.get("total_lift_rides") or 0,
            "activity_count": stats.get("activity_count") or 0,
            "ski_days": count_ski_days(Activity.objects.filter(user=request.user, trip=trip)),
            "daily_stats_json": json.dumps(daily_stats),
            "best_day_index": best_day_index,
        },
    )


@login_required
@require_http_methods(["POST"])
def rename_trip(request, trip_id):
    """Rename a trip (JSON API endpoint)."""
    trip = get_object_or_404(Trip, pk=trip_id, user=request.user)

    try:
        data = json.loads(request.body)
        new_name = data.get("name", "").strip()
    except (ValueError, AttributeError, RecursionError):  # also bytes that aren't UTF-8
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    if not is_storable(new_name):
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    if not new_name:
        return JsonResponse({"error": "Name cannot be empty"}, status=400)

    if len(new_name) > 200:
        return JsonResponse({"error": "Name is too long (max 200 characters)"}, status=400)

    trip.name = new_name
    trip.name_modified = True
    try:
        # A savepoint, so that the row can still be looked up after a failed save
        with transaction.atomic():
            trip.save(update_fields=["name", "name_modified", "modified_on"])
    except DatabaseError:
        if Trip.objects.filter(pk=trip.pk).exists():
            raise
        return JsonResponse({"error": "Trip not found"}, status=404)

    return JsonResponse({"id": trip.id, "name": trip.name})


@login_required
@require_http_methods(["POST"])
def recluster_trips(request):
    """Trigger re-clustering of activities into trips for the current user."""
    recluster_user_trips(request.user.pk)
    return JsonResponse({"status": "ok"})
