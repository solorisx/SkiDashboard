import json
import logging
import re
from collections import defaultdict
from datetime import datetime, timedelta

import requests
from django.contrib.auth.decorators import login_required
from django.db.models import Count, F, Sum
from django.db.models.functions import Round
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.log import log_response
from django.views.decorators.http import require_http_methods

from core.premium import is_premium_user
from core.ratelimit import hit, wait_text
from cost.models import SeasonPass
from osm.models import Aerialway, SkiArea

from .. import ride_edits
from ..utils.completeness import (
    calculate_activity_completeness,
    calculate_batch_activity_completeness,
    calculate_activity_piste_completeness,
    calculate_batch_activity_piste_completeness,
)
from ..models import Activity, Lap, LiftRide, PisteRide
from ..utils.queries import get_user_activities_base_query
from ..utils.seasons import (
    count_ski_days,
    _user_timezone,
    aware_limits,
    get_season_dates,
    get_season_dates_containing,
    last_season_until,
    local_date,
    until_day,
)

logger = logging.getLogger(__name__)


@login_required
def season_stats(request):
    """
    Dedicated API endpoint for season stats AJAX calls.
    """
    if not request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"error": "AJAX requests only"}, status=400)

    # Get season from query parameter
    season_param = request.GET.get("season", "current")
    current = season_param == "current"
    if not current and not is_premium_user(request.user):
        return JsonResponse({"error": "Premium required for past seasons"}, status=403)

    # Calculate season dates
    season_start, season_end = aware_limits(*get_season_dates(current, user=request.user), request.user)

    logger.debug(f"Season: {season_start} to {season_end}")

    # Get activities for the season
    activities = get_user_activities_base_query(request.user).filter(
        timestamp__gte=season_start, timestamp__lte=season_end
    )

    logger.debug(f"Activities count: {activities.count()}")

    # Get most popular ski area
    skiarea = (
        activities.exclude(ski_area__isnull=True)
        .values("ski_area")
        .annotate(count=Count("id", distinct=True))
        .order_by("-count")
        .first()
    )

    # Calculate total stats
    total_stats = activities.aggregate(
        total_distance_km=Round(Sum(F("total_distance")) / 1000, 2),
        total_descent=Sum("total_descent"),
        total_num_laps=Sum("num_laps"),
        total_num_lift_rides=Sum("num_lift_rides"),
        total_num_activities=Count("id"),
    )

    # Handle None values
    for key in total_stats:
        if total_stats[key] is None:
            total_stats[key] = 0

    # Prepare skiarea data
    skiarea_data = None
    if skiarea:
        try:
            ski_area_obj = SkiArea.objects.get(id=skiarea["ski_area"])
            skiarea_data = {
                "id": ski_area_obj.id,
                "name": ski_area_obj.name,
            }
        except SkiArea.DoesNotExist:
            pass

    logger.debug(f"Ski area data: {skiarea_data}")

    return JsonResponse(
        {
            "season": f"{season_start.year}-{season_end.year}",
            "skiarea": skiarea_data,
            "count": skiarea["count"] if skiarea else 0,
            "total_stats": total_stats,
            "current_season": current,
        }
    )


def _descent(metres):
    """Without the noise of adding floats in another order, so that equal descents stay equal."""
    return round(metres or 0, 3)


def _km(metres):
    """Both sides of a comparison are rounded here, so that equal distances stay equal."""
    return round((metres or 0) / 1000, 2)


def _totals(activities):
    """The compared figures of the given activities, and the number of their ski areas, in one query."""
    rows = list(
        Activity.objects.filter(pk__in=activities.order_by().values("pk"))
        .select_related("user__userprofile")
        .only(
            "start_time",
            "timezone",
            "total_distance",
            "total_descent",
            "num_lift_rides",
            "ski_area",
            "user__userprofile__timezone",
        )
    )
    totals = {
        "total_distance_km": _km(sum(row.total_distance or 0 for row in rows)),
        "total_descent": _descent(sum(row.total_descent or 0 for row in rows)),
        "total_num_lift_rides": sum(row.num_lift_rides or 0 for row in rows),
        "total_num_activities": len(rows),
        "total_ski_days": len({local_date(row) for row in rows}),
    }
    return totals, len({row.ski_area_id for row in rows if row.ski_area_id})


def home_stats(request):
    """Generate statistics for the home page including YoY comparison and chart data."""

    season_start, season_end = aware_limits(*get_season_dates(current=True, user=request.user), request.user)

    # Between seasons the current one is still empty, so show the latest season with activities instead
    showing_latest_season = False
    if not Activity.objects.filter(user=request.user, timestamp__gte=season_start, timestamp__lte=season_end).exists():
        latest = (
            Activity.objects.filter(user=request.user)
            .order_by("-timestamp")
            .values_list("timestamp", flat=True)
            .first()
        )
        if latest is not None:
            latest_day = timezone.localtime(latest, _user_timezone(request.user)).date()
            season_start, season_end = aware_limits(
                *get_season_dates_containing(latest_day, request.user), request.user
            )
            showing_latest_season = True

    prev_start, prev_end = aware_limits(
        *get_season_dates_containing(season_start.date() - timedelta(days=1), request.user), request.user
    )

    activities = get_user_activities_base_query(request.user).filter(
        timestamp__gte=season_start, timestamp__lte=season_end
    )
    prev_activities = get_user_activities_base_query(request.user).filter(
        timestamp__gte=prev_start, timestamp__lte=prev_end
    )

    skiarea = (
        activities.exclude(ski_area__isnull=True)
        .values("ski_area")
        .annotate(count=Count("id", distinct=True))
        .order_by("-count")
        .first()
    )

    total_stats = activities.aggregate(
        total_distance_km=Sum("total_distance"),
        total_descent=Sum("total_descent"),
        total_num_laps=Sum("num_laps"),
        total_num_lift_rides=Sum("num_lift_rides"),
        total_num_activities=Count("id"),
    )
    for key in total_stats:
        if total_stats[key] is None:
            total_stats[key] = 0
    total_stats["total_distance_km"] = _km(total_stats["total_distance_km"])
    total_stats["total_descent"] = _descent(total_stats["total_descent"])
    total_stats["total_ski_days"] = count_ski_days(activities)

    # Prior season totals for YoY deltas
    prev_stats = prev_activities.aggregate(
        total_distance_km=Sum("total_distance"),
        total_descent=Sum("total_descent"),
        total_num_lift_rides=Sum("num_lift_rides"),
        total_num_activities=Count("id"),
    )
    for key in prev_stats:
        if prev_stats[key] is None:
            prev_stats[key] = 0
    prev_stats["total_distance_km"] = _km(prev_stats["total_distance_km"])
    prev_stats["total_descent"] = _descent(prev_stats["total_descent"])
    prev_stats["total_ski_days"] = count_ski_days(prev_activities)

    # Weekly descent for line chart (current + prior season)
    def weekly_descent_series(qs, start):
        # Grouped in Python: the week is that of the activity's local date, not the UTC date
        lean = (
            Activity.objects.filter(pk__in=qs.order_by().values("pk"))
            .select_related("user__userprofile")
            .only("start_time", "timezone", "total_descent", "user__userprofile__timezone")
        )
        descent_by_week = defaultdict(float)
        for activity in lean:
            day = local_date(activity)
            descent_by_week[day - timedelta(days=day.weekday())] += activity.total_descent or 0
        return [
            {"offset": (monday - start.date()).days, "descent": round(descent)}
            for monday, descent in sorted(descent_by_week.items())
        ]

    weekly_current = weekly_descent_series(activities, season_start)
    weekly_prior = weekly_descent_series(prev_activities, prev_start)

    # Descent by ski area (top 6 areas, no Other) for donut chart
    area_breakdown_qs = (
        activities.exclude(ski_area__isnull=True)
        .values("ski_area__name")
        .annotate(descent=Sum("total_descent"))
        .order_by("-descent")[:6]
    )
    area_breakdown = [
        {"name": row["ski_area__name"], "descent": round(row["descent"] or 0)} for row in area_breakdown_qs
    ]

    # Season pass statistics
    season_passes = SeasonPass.objects.filter(
        user=request.user, valid_from__lte=season_end.date(), valid_until__gte=season_start.date()
    )
    season_pass_stats = {}
    ski_days_with_pass = set()
    for sp in season_passes:
        usage = sp.usage(season_start, season_end)
        if usage.activities:
            # Per-day figures divide the full price, so they count the pass's days in every season it spans
            ski_days_with_pass |= usage.all_days
            season_pass_stats[sp] = {
                "name": sp.skiarea.name if sp.skiarea else str(sp.skiarea_network),
                "activities": len(usage.activities),
                "cost_per_day": {
                    "amount": float(usage.cost_per_day.amount),
                    "currency": str(usage.cost_per_day.currency),
                },
            }

    unmatched_activities = activities.filter(ski_area__isnull=True).count()

    # Unique ski areas this season and prior
    unique_areas = activities.exclude(ski_area__isnull=True).values("ski_area").distinct().count()
    prev_unique_areas = prev_activities.exclude(ski_area__isnull=True).values("ski_area").distinct().count()

    # A running season is compared with the one before up to the same day, a finished one with all of it
    compare_until = last_season_until(request.user, season_start)
    compare_stats, compare_unique_areas = prev_stats, prev_unique_areas
    if compare_until and prev_stats["total_num_activities"]:
        compare_stats, compare_unique_areas = _totals(until_day(prev_activities, compare_until))

    # Average cost per ski day across active season passes
    avg_cost_per_day = None
    if season_pass_stats:
        total_amount = 0.0
        currency = None
        for sp, sp_data in season_pass_stats.items():
            total_amount += float(sp.price.amount)
            currency = str(sp.price.currency)
        if ski_days_with_pass:
            avg_cost_per_day = {
                "amount": round(total_amount / len(ski_days_with_pass), 2),
                "currency": currency,
            }

    def fmt_delta(val, prev, decimals=0):
        d = round(val - prev, decimals)
        return f"+{d}" if d > 0 else str(d)

    deltas = {
        "descent": fmt_delta(total_stats["total_descent"], compare_stats["total_descent"]),
        "distance_km": fmt_delta(total_stats["total_distance_km"], compare_stats["total_distance_km"], 1),
        "lift_rides": fmt_delta(total_stats["total_num_lift_rides"], compare_stats["total_num_lift_rides"]),
        "days": fmt_delta(total_stats["total_ski_days"], compare_stats["total_ski_days"]),
        "areas": fmt_delta(unique_areas, compare_unique_areas),
    }

    return {
        "season": f"{season_start.year}-{season_end.year}",
        "prev_season": f"{prev_start.year}-{prev_end.year}",
        "showing_latest_season": showing_latest_season,
        "skiarea": SkiArea.objects.get(id=skiarea["ski_area"]) if skiarea else None,
        "count": skiarea["count"] if skiarea else 0,
        "total_stats": total_stats,
        "prev_stats": prev_stats,
        "compare_stats": compare_stats,
        "compare_unique_areas": compare_unique_areas,
        "compare_until": compare_until,
        # Last season had ski days, but none as early as this
        "no_days_by_then": bool(prev_stats["total_ski_days"] and not compare_stats["total_ski_days"]),
        "deltas": deltas,
        "unmatched_activities": unmatched_activities,
        "unique_areas": unique_areas,
        "prev_unique_areas": prev_unique_areas,
        "weekly_current": weekly_current,
        "weekly_prior": weekly_prior,
        "area_breakdown": area_breakdown,
        "season_passes": season_pass_stats,
        "avg_cost_per_day": avg_cost_per_day,
    }


@login_required
def activity_completeness_api(request, activity_id):
    """API endpoint to get completeness data for a specific activity."""
    if not request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"error": "AJAX requests only"}, status=400)

    try:
        activity = Activity.objects.get(id=activity_id, user=request.user)
        completeness_data = calculate_activity_completeness(activity)
        return JsonResponse(completeness_data)
    except Activity.DoesNotExist:
        return JsonResponse({"error": "Activity not found"}, status=404)
    except Exception as e:
        logger.error(f"Error calculating completeness for activity {activity_id}: {e}")
        return JsonResponse({"error": "Error calculating completeness"}, status=500)


def _read_activity_ids(request):
    """The list of ids in a JSON object body (``[]`` without one), or None if the body holds no such thing.

    An id is a whole number; the activity list sends them as text.
    """
    try:
        data = json.loads(request.body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    ids = data.get("activity_ids", [])
    if not isinstance(ids, list):
        return None
    for value in ids:
        text = isinstance(value, str) and len(value) <= 18 and value.isascii() and value.isdigit()
        if not (type(value) is int or text):
            return None
    return ids


@login_required
def activity_completeness_batch_api(request):
    """Batch API endpoint to get completeness data for multiple activities."""
    if not request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"error": "AJAX requests only"}, status=400)

    if request.method != "POST":
        return JsonResponse({"error": "POST requests only"}, status=405)

    # Outside the try, so that a body that can't be read stays a bad request
    activity_ids = _read_activity_ids(request)
    if activity_ids is None:
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    try:
        if not activity_ids:
            return JsonResponse({"error": "No activity IDs provided"}, status=400)

        if len(activity_ids) > 100:  # Reasonable limit
            return JsonResponse({"error": "Too many activity IDs (max 100)"}, status=400)

        # Get activities for user with related data
        activities = (
            Activity.objects.filter(id__in=activity_ids, user=request.user)
            .select_related("ski_area")
            .prefetch_related("laps__lift_rides")
        )

        # Calculate completeness for batch of activities efficiently
        results = calculate_batch_activity_completeness(list(activities), request.user)

        return JsonResponse({"results": results})

    except Exception as e:
        logger.error(f"Error in batch completeness API: {e}")
        return JsonResponse({"error": "Server error"}, status=500)


@login_required
def activity_piste_completeness_api(request, activity_id):
    """API endpoint to get piste completeness data for a specific activity."""
    if not request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"error": "AJAX requests only"}, status=400)

    try:
        activity = Activity.objects.get(id=activity_id, user=request.user)

        # Check if activity has a ski area
        if not activity.ski_area:
            return JsonResponse(
                {
                    "distance_skied_today": 0,
                    "total_distance_available": 0,
                    "daily_completion_percentage": 0,
                    "new_pistes_discovered": 0,
                    "new_distance_discovered": 0,
                }
            )

        completeness_data = calculate_activity_piste_completeness(activity)
        return JsonResponse(completeness_data)
    except Activity.DoesNotExist:
        return JsonResponse({"error": "Activity not found"}, status=404)
    except Exception as e:
        logger.error(f"Error calculating piste completeness for activity {activity_id}: {e}")
        return JsonResponse({"error": "Error calculating piste completeness"}, status=500)


@login_required
@require_http_methods(["POST"])
def activity_piste_completeness_batch_api(request):
    """Batch API endpoint to get piste completeness data for multiple activities."""
    if not request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"error": "AJAX requests only"}, status=400)

    # Outside the try, so that a body that can't be read stays a bad request
    activity_ids = _read_activity_ids(request)
    if activity_ids is None:
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    try:
        if not activity_ids:
            return JsonResponse({"error": "No activity IDs provided"}, status=400)

        if len(activity_ids) > 100:  # Reasonable limit
            return JsonResponse({"error": "Too many activity IDs (max 100)"}, status=400)

        # Get activities for user with related data
        activities = (
            Activity.objects.filter(id__in=activity_ids, user=request.user)
            .select_related("ski_area")
            .prefetch_related("laps__pisteride_set")
        )

        # Calculate piste completeness for batch of activities efficiently
        results = calculate_batch_activity_piste_completeness(list(activities), request.user)

        return JsonResponse({"results": results})

    except Exception as e:
        logger.error(f"Error in batch piste completeness API: {e}")
        return JsonResponse({"error": "Server error"}, status=500)


@login_required
@require_http_methods(["POST"])
def update_strava_description_api(request, activity_id):
    """API endpoint to update the Strava description for an activity."""
    try:
        # Get the activity
        activity = Activity.objects.select_related("user").get(id=activity_id, user=request.user)

        # Check if user has opted in to Strava write
        try:
            user_profile = request.user.userprofile
            if not user_profile.opt_in_strava_write:
                return JsonResponse(
                    {"error": "You must opt in to Strava write access in settings to update descriptions"}, status=403
                )
        except Exception:
            return JsonResponse({"error": "User profile not found"}, status=500)

        # Check if activity has been manually modified
        if not activity.manually_modified:
            return JsonResponse(
                {
                    "error": "Activity must be manually modified (add/edit lift rides) before updating Strava description"
                },
                status=400,
            )

        # Check if activity has a Strava ID
        if not activity.strava_id:
            return JsonResponse({"error": "Activity does not have a Strava ID"}, status=400)

        limit = hit("strava_description", request.user)
        if not limit.allowed:
            response = JsonResponse(
                {"error": f"Too many requests. Please try again in {wait_text(limit)}."}, status=429
            )
            response["Retry-After"] = str(limit.retry_after)
            return response

        # Import and use the activity parser to update description
        from ..activity_parser import ActivityParser
        from ..strava_interface import DESCRIPTION_BUTTON_TIMEOUT, StravaWritePermissionError
        from ..strava_quota import is_rate_limited

        parser = ActivityParser()

        failed = "Failed to update Strava description. Check logs for details."
        try:
            success = parser.update_strava_description(activity, timeout=DESCRIPTION_BUTTON_TIMEOUT)
        except StravaWritePermissionError:
            return JsonResponse(
                {
                    "error": (
                        "Strava write permission is missing. "
                        "Your profile has been reset to read-only. "
                        "Please reconnect Strava with write access to use this feature."
                    )
                },
                status=403,
            )
        except Exception as e:
            # Strava's message is neither logged nor shown: it can quote the request
            status = getattr(getattr(e, "response", None), "status_code", None)
            what = f"Strava description update of activity {activity_id}: {type(e).__name__}, status {status}"
            if is_rate_limited(e):
                logger.warning(what)
                return JsonResponse({"error": "Strava is busy, please try again later"}, status=429)
            response = JsonResponse({"error": failed}, status=500)
            # Instead of Django's own ERROR line for a 500, which mails the owner also when Strava is down.
            # No traceback: its last line quotes the message, and a rejected model holds the user's Strava text.
            level = "warning" if isinstance(e, requests.RequestException) else "error"
            log_response(what, response=response, request=request, logger=logger, level=level)
            return response

        if success:
            activity.strava_description_updated = True
            activity.save(update_fields=["strava_description_updated"])
            return JsonResponse({"success": True, "message": "Strava description updated successfully"})
        else:
            return JsonResponse({"error": failed}, status=500)

    except Activity.DoesNotExist:
        return JsonResponse({"error": "Activity not found"}, status=404)
    except Exception as e:
        logger.error(f"Error updating Strava description for activity {activity_id}: {e}", exc_info=True)
        return JsonResponse({"error": f"Server error: {str(e)}"}, status=500)


def _parse_int_id(value):
    """Parse a client-supplied id; raises TypeError/ValueError for anything that isn't an integer."""
    if isinstance(value, (bool, float)):
        raise TypeError("id must be an integer")
    if not value:
        raise ValueError("id must not be empty")
    return int(value)


def _is_blank(value):
    """True for the "not supplied" markers: absent (None) or an empty string."""
    return value is None or (isinstance(value, str) and value == "")


def _parse_hhmm(value):
    """Parse an "HH:MM" string into a time; raises ValueError for anything else."""
    if not isinstance(value, str):
        raise ValueError("timestamp must be a string")
    if not re.fullmatch(r"[0-9]{2}:[0-9]{2}", value):
        raise ValueError("timestamp must be HH:MM")
    return datetime.strptime(value, "%H:%M").time()


def _parse_uphill(value):
    """Accept JSON booleans and the strings "true"/"false" (any case); raises ValueError otherwise."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in ("true", "false"):
        return value.lower() == "true"
    raise ValueError("invalid uphill value")


def _lift_ride_not_found():
    return JsonResponse({"error": "Lift ride not found or does not belong to user."}, status=404)


def _piste_ride_not_found():
    return JsonResponse({"error": "Piste ride not found or does not belong to user."}, status=404)


def _lap_not_found():
    return JsonResponse({"error": "Lap not found or does not belong to user."}, status=404)


def _move_target_not_found():
    return JsonResponse({"error": "Lap not found or does not belong to this activity."}, status=404)


def _added_lap_there():
    return JsonResponse({"error": "There is an added lap at that time."}, status=400)


def _day_busy():
    return JsonResponse({"error": "This day is being updated. Please try again in a moment."}, status=409)


@require_http_methods(["POST", "PATCH", "DELETE"])
@login_required
def lift_ride_api(request, lift_ride_id=None):
    """API endpoint to get, delete, or modify a lift ride by ID."""
    if request.method in ("PATCH", "DELETE") and not lift_ride_id:
        return JsonResponse({"error": "Lift ride id is required."}, status=400)
    if lift_ride_id:
        lift_ride = (
            LiftRide.objects.filter(id=lift_ride_id, lap__activity__user=request.user).select_related("lap").first()
        )
        if not lift_ride:
            return _lift_ride_not_found()

    data = None
    if request.method in ("PATCH", "POST"):
        try:
            data = json.loads(request.body)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            return JsonResponse({"error": "Request body must be a JSON object."}, status=400)

    if request.method == "DELETE":
        try:
            ride_edits.delete_lift_ride(request.user, lift_ride.lap.activity_id, lift_ride.pk)
        except ride_edits.Busy:
            return _day_busy()
        except ride_edits.Gone:
            return _lift_ride_not_found()
        return HttpResponse(status=204)

    elif request.method == "PATCH":
        logger.debug("Received PATCH fields: %s", sorted(data))
        # Parse and validate every field before looking anything up, assigning or saving.
        # Absent, null and "" all mean "leave unchanged".
        aerialway_id = None
        if not _is_blank(data.get("aerialway")):
            try:
                aerialway_id = _parse_int_id(data["aerialway"])
            except (TypeError, ValueError):
                return JsonResponse({"error": "Invalid aerialway id."}, status=400)
        requested_lap_id = None
        if not _is_blank(data.get("lap")):
            try:
                requested_lap_id = _parse_int_id(data["lap"])
            except (TypeError, ValueError):
                return JsonResponse({"error": "Invalid lap id."}, status=400)
        time_of_day = None
        if not _is_blank(data.get("timestamp")):
            try:
                time_of_day = _parse_hhmm(data["timestamp"])
            except ValueError:
                return JsonResponse({"error": "Invalid timestamp, expected HH:MM."}, status=400)
        uphill = None
        if not _is_blank(data.get("uphill")):
            try:
                uphill = _parse_uphill(data["uphill"])
            except ValueError:
                return JsonResponse({"error": "Invalid uphill value."}, status=400)

        aerialway = None
        if aerialway_id is not None:
            aerialway = Aerialway.objects.filter(id=aerialway_id).first()
            if not aerialway:
                return JsonResponse({"error": "Aerialway not found."}, status=404)
        target_lap_id = None
        if requested_lap_id is not None:
            # Same-activity moves only; foreign and missing laps get an identical response.
            target_lap = Lap.objects.filter(
                id=requested_lap_id,
                activity_id=lift_ride.lap.activity_id,
                activity__user=request.user,
            ).first()
            if not target_lap:
                # The whole day may have gone since the ride was read: then it is the ride that is not found
                if not LiftRide.objects.filter(pk=lift_ride.pk).exists():
                    return _lift_ride_not_found()
                return _move_target_not_found()
            target_lap_id = target_lap.id

        try:
            ride_edits.edit_lift_ride(
                request.user,
                lift_ride.lap.activity_id,
                lift_ride.pk,
                aerialway=aerialway,
                time_of_day=time_of_day,
                uphill=uphill,
                lap_id=target_lap_id,
            )
        except ride_edits.Busy:
            return _day_busy()
        except ride_edits.NoRoom:
            return _added_lap_there()
        except ride_edits.Gone as gone:
            return _move_target_not_found() if str(gone) == "target" else _lift_ride_not_found()
        return HttpResponse(status=204)

    elif request.method == "POST":
        logger.debug("Received lift ride fields: %s", sorted(data))
        required = ("aerialway", "lap", "timestamp", "uphill")
        missing = [name for name in required if _is_blank(data.get(name))]
        if missing:
            return JsonResponse({"error": f"Missing required field(s): {', '.join(missing)}."}, status=400)

        try:
            aerialway_id = _parse_int_id(data["aerialway"])
        except (TypeError, ValueError):
            return JsonResponse({"error": "Invalid aerialway id."}, status=400)
        try:
            lap_id = _parse_int_id(data["lap"])
        except (TypeError, ValueError):
            return JsonResponse({"error": "Invalid lap id."}, status=400)
        try:
            time_of_day = _parse_hhmm(data["timestamp"])
        except ValueError:
            return JsonResponse({"error": "Invalid timestamp, expected HH:MM."}, status=400)
        try:
            uphill = _parse_uphill(data["uphill"])
        except ValueError:
            return JsonResponse({"error": "Invalid uphill value."}, status=400)

        aerialway = Aerialway.objects.filter(id=aerialway_id).first()
        if not aerialway:
            return JsonResponse({"error": "Aerialway not found."}, status=404)
        lap = Lap.objects.filter(id=lap_id, activity__user=request.user).first()
        if not lap:
            return _lap_not_found()

        try:
            ride_edits.add_lift_ride(request.user, lap.activity_id, lap.pk, aerialway, time_of_day, uphill)
        except ride_edits.Busy:
            return _day_busy()
        except ride_edits.NoRoom:
            return _added_lap_there()
        except ride_edits.Gone:
            return _lap_not_found()
        return HttpResponse(status=201)


@require_http_methods(["DELETE"])
@login_required
def piste_ride_api(request, piste_ride_id):
    """API endpoint to delete a piste ride by ID."""
    piste_ride = (
        PisteRide.objects.filter(id=piste_ride_id, lap__activity__user=request.user).select_related("lap").first()
    )
    if not piste_ride:
        return _piste_ride_not_found()

    try:
        ride_edits.delete_piste_ride(request.user, piste_ride.lap.activity_id, piste_ride.pk)
    except ride_edits.Busy:
        return _day_busy()
    except ride_edits.Gone:
        return _piste_ride_not_found()
    return HttpResponse(status=204)
