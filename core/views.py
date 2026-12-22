from datetime import datetime, timedelta
from itertools import groupby
import json
import logging
import re
import tempfile
from time import monotonic
import pytz
from django.shortcuts import render, redirect
from django.core.cache import cache
from django.db import connection
from django_countries import countries
from django.http import FileResponse, HttpResponse, HttpResponseNotAllowed
from activities.models import LiftRide, Lap, PisteRide
from osm.models import SkiArea, Aerialway, LiftFilterConfig
from cost.forms import SeasonPassAPIForm
from cost.models import SeasonPass


from .core.skiarea_manager import init_networks
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_http_methods
from django.contrib.admin.views.decorators import staff_member_required
from activities.views import home_stats, season_stats

from activities.strava_interface import deauthorize_strava
from activities.tasks import reassign_badges_task
from activities.trips import cluster_activities_into_trips
from activities.utils import completeness_cache
from cost.tasks import recompute_activity_costs

from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib import messages
from django.contrib.auth import logout
from django.db import transaction
from django.urls import reverse
from django.views.generic import View
from django.views.decorators.csrf import csrf_exempt
from django.http import JsonResponse
from allauth.socialaccount.models import SocialAccount, SocialToken

from .export import EXPORT_SECONDS, ExportTooLarge, build_export
from .forms import UserDeleteForm, UserProfileForm, timezone_names
from .models import UserProfile
from .ratelimit import hit, refund, wait_text
from .unsubscribe import read_token

logger = logging.getLogger(__name__)


@require_http_methods(["GET", "HEAD"])
def service_worker(request):
    """Serve the PWA service worker from the site root so its scope is "/".

    The body must not depend on the user: it is identical for everyone.
    """
    response = render(request, "pwa/sw.js", content_type="application/javascript")
    response["Cache-Control"] = "no-cache"
    return response


@require_http_methods(["GET", "HEAD"])
def web_manifest(request):
    """Serve the web app manifest with its proper media type (WhiteNoise would send octet-stream)."""
    response = render(request, "pwa/manifest.webmanifest", content_type="application/manifest+json")
    response["Cache-Control"] = "public, max-age=3600"
    return response


COVERED_AREAS_CACHE_KEY = "covered_ski_areas"
COVERED_AREA_COUNT_CACHE_KEY = "covered_ski_area_count"

# One spatial join over all stations, grouped by area. A subquery per area takes too long on the full data.
# MATERIALIZED, so that only station nodes are ever tested against the areas, not all OSM nodes.
# A lift belongs to an area if one of its stations is inside; OSM imports leave Aerialway.geom empty.
LIFTS_PER_AREA_SQL = """
    WITH lift_station AS MATERIALIZED (
        SELECT lift.id AS lift_id, node.geom
        FROM osm_station station
        JOIN osm_node node ON node.id = station.node_id
        JOIN osm_aerialway_station_nodes link ON link.station_id = station.id
        JOIN osm_aerialway lift ON lift.id = link.aerialway_id
        WHERE NOT (lift.aerialway = ANY(%s))
    )
    SELECT area.id, COUNT(DISTINCT lift_station.lift_id)
    FROM lift_station
    JOIN osm_skiarea area ON ST_Within(lift_station.geom, area.geom)
    GROUP BY area.id
"""


def _named_areas():
    return SkiArea.objects.filter(geom__isnull=False, name__gt="").exclude(name__icontains="unnamed")


def _covered_areas():
    """Named ski areas with a boundary and their lift counts, cached for an hour (two queries)."""
    areas = cache.get(COVERED_AREAS_CACHE_KEY)
    if areas is None:
        with connection.cursor() as cursor:
            cursor.execute(LIFTS_PER_AREA_SQL, [list(LiftFilterConfig.get_excluded_lift_types())])
            lift_counts = dict(cursor.fetchall())
        areas = [
            {**area, "lift_count": lift_counts.get(area["id"], 0)}
            for area in _named_areas().order_by("name").values("id", "name", "country")
        ]
        cache.set(COVERED_AREAS_CACHE_KEY, areas, 3600)
    return areas


def landing(request):
    if request.user.is_authenticated:
        return redirect("home")
    # Only the number is shown, so the lifts are not counted here
    count = cache.get_or_set(COVERED_AREA_COUNT_CACHE_KEY, lambda: _named_areas().count(), 3600)
    return render(request, "landing.html", {"area_count": f"{count // 10 * 10}+" if count >= 10 else count})


@require_http_methods(["GET", "HEAD"])
def coverage(request):
    """Public list of the covered ski areas, grouped by country."""

    def country_name(area):
        return str(countries.name(area["country"]) or "") if area["country"] else ""

    # Areas without a country go last, under "Other"
    ordered = sorted(_covered_areas(), key=lambda area: (not country_name(area), country_name(area)))
    grouped = [(name or "Other", list(areas)) for name, areas in groupby(ordered, key=country_name)]
    return render(request, "base/coverage.html", {"countries": grouped})


@login_required
def home(request):
    return home_stats(request)


@staff_member_required
@require_http_methods(["POST"])
def initialize_ski_area_networks(request):
    init_networks(request)
    return HttpResponse("Ski area networks initialized.")


class UserDeleteView(LoginRequiredMixin, View):
    """
    Deletes the currently signed-in user and all associated data.
    """

    def get(self, request, *args, **kwargs):
        form = UserDeleteForm()
        return render(request, "account/user_deletion.html", {"form": form})

    def post(self, request, *args, **kwargs):
        form = UserDeleteForm(request.POST)
        # Form will be valid if checkbox is checked.
        if form.is_valid():
            user = request.user
            if SocialAccount.objects.filter(user=user, provider="strava").exists():
                # Try to deauthorize Strava if the user has a connected account
                try:
                    deauthorize_strava(user)
                except Exception as e:
                    import logging

                    logger = logging.getLogger(__name__)
                    logger.warning(f"Failed to deauthorize Strava for user {user.username}: {e}")
            logout(request)
            user.delete()
            messages.success(request, "Account successfully deleted")
            return redirect(reverse("home"))
        return render(request, "account/user_deletion.html", {"form": form})


@login_required
def strava_connection_view(request):
    sa = SocialAccount.objects.filter(user=request.user, provider="strava").first()

    # Get current scopes from account extra_data if connected
    current_scopes = []
    if sa and sa.extra_data:
        # Strava returns scope in the token response, stored in extra_data
        scope_str = sa.extra_data.get("scope")
        if scope_str:
            current_scopes = scope_str.split(",")

    # Get what scopes will be requested based on user preferences
    from core.strava_adapter import get_dynamic_strava_scope

    requested_scopes = get_dynamic_strava_scope(request)

    context = {
        "strava_account": sa,
        "current_scopes": current_scopes,
        "requested_scopes": requested_scopes,
    }
    return render(request, "account/strava.html", context)


@login_required
@require_http_methods(["POST"])
def strava_unlink_view(request):
    sa = SocialAccount.objects.filter(user=request.user, provider="strava").first()
    if not sa:
        messages.info(request, "Your account is not linked to Strava.")
        return redirect("strava-connection")
    try:
        deauthorize_strava(request.user)
    except Exception:
        messages.warning(request, "Could not reach Strava to revoke; unlinking locally.")

    logger.debug("Deleting Strava SocialAccount and SocialToken for user %s", request.user.username)
    SocialToken.objects.filter(account=sa).delete()
    sa.delete()
    messages.success(request, "Strava has been unlinked.")
    return redirect("strava-connection")


EXPORT_LOCK_KEY = "zz-lock:data_export"  # "zz-": culled last, see core/ratelimit.py
EXPORT_LOCK_SECONDS = 60  # outlives a worker that gunicorn kills, so the lock cannot stick


def _export_page(request, error=None, status=200):
    return render(request, "account/data_export.html", {"error": error}, status=status)


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def data_export(request):
    """Download all of the signed-in user's data as a ZIP, built within the request."""
    if request.method != "POST":
        return _export_page(request)
    # One export at a time, so that the other web worker stays free
    if not cache.add(EXPORT_LOCK_KEY, 1, EXPORT_LOCK_SECONDS):
        return _export_page(request, "Another export is running. Please try again in a minute.", 429)
    try:
        allowance = hit("data_export", request.user)
        if not allowance.allowed:
            return _export_page(request, f"You can export again in {wait_text(allowance)}.", 429)
        archive = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
        try:
            build_export(request.user, archive, monotonic() + EXPORT_SECONDS)
        except ExportTooLarge:
            archive.close()
            refund(allowance)
            return _export_page(request, "Your export is too large to build here. Please contact us.", 503)
        except Exception as exc:
            archive.close()
            refund(allowance)
            # Type only: exception texts can carry personal data
            logger.error("Data export failed for user %s: %s", request.user.id, type(exc).__name__)
            return _export_page(request, "The export failed. Please try again.", 500)
        archive.seek(0)
        response = FileResponse(
            archive,
            as_attachment=True,
            filename=f"slopelog-export-{datetime.now(pytz.utc):%Y-%m-%d}.zip",
            content_type="application/zip",
        )
        response["Cache-Control"] = "no-store"
        return response
    finally:
        cache.delete(EXPORT_LOCK_KEY)


def privacy_policy(request):
    return render(request, "base/privacy.html")


def terms_of_service(request):
    return render(request, "base/terms.html")


def _refresh_date_dependent_data(user, timezone_changed):
    """Refresh what depends on the profile time zone or the season start."""
    # UserProfile.save() already bumps the completeness cache when the season start changes
    if timezone_changed:
        completeness_cache.bump(user.id)
    cluster_activities_into_trips(user)
    user_id = user.id
    # Local dates and seasons shift for every activity, so the badges are all reassigned
    transaction.on_commit(lambda: reassign_badges_task.delay(user_id), robust=True)
    # Robust, so an unreachable broker doesn't fail the save
    transaction.on_commit(lambda: recompute_activity_costs.delay(user_id), robust=True)


@csrf_exempt  # RFC 8058 one-click POSTs carry no token. The POST may only ever switch this one opt-in off.
def summary_email_unsubscribe(request, token):
    """Turn off activity summary emails from the signed link in the email. No login; GET changes nothing."""
    user_id = read_token(token)
    profiles = UserProfile.objects.filter(user_id=user_id)
    if request.method not in ("GET", "HEAD", "POST"):
        return HttpResponseNotAllowed(["GET", "HEAD", "POST"])
    elif user_id is None or not profiles.exists():
        return render(request, "404.html", status=404)
    elif request.method == "POST":
        profiles.update(opt_in_summary_email=False)
        return render(request, "emails/unsubscribe_done.html")
    else:
        return render(request, "emails/unsubscribe.html")


@login_required
def profile_management(request):
    """User profile management view."""
    try:
        profile = request.user.userprofile
    except UserProfile.DoesNotExist:
        profile = UserProfile.objects.create(user=request.user)

    # Check if this is first-time profile setup
    is_first_time = not profile.profile_confirmed

    if request.method == "POST":
        logger.debug("Received profile update POST data: %s", request.POST)

        # Store original opt_in_strava_write value
        original_strava_write = profile.opt_in_strava_write

        form = UserProfileForm(request.POST, instance=profile)
        if form.is_valid():
            updated_profile = form.save()

            if {"timezone", "season_start_month", "season_start_day"} & set(form.changed_data):
                _refresh_date_dependent_data(request.user, timezone_changed="timezone" in form.changed_data)

            # Mark profile as confirmed on first save
            if is_first_time:
                updated_profile.profile_confirmed = True
                updated_profile.save()
                messages.success(request, "Welcome! Your profile has been set up successfully.")
            else:
                messages.success(request, "Profile settings updated successfully.")

            # Check if opt_in_strava_write changed
            strava_write_changed = original_strava_write != updated_profile.opt_in_strava_write

            if strava_write_changed:
                # Check if user has Strava connected
                strava_account = SocialAccount.objects.filter(user=request.user, provider="strava").first()

                if strava_account:
                    # Store that reauth is needed in session
                    request.session["strava_reauth_needed"] = True
                    request.session["strava_reauth_write_scope"] = updated_profile.opt_in_strava_write
                    messages.warning(
                        request,
                        "Strava write access changed. Please reconnect your Strava account to apply the new permissions.",
                    )
                    return redirect("strava-connection")

            # Redirect to home after successful save
            return redirect("home")
        else:
            logger.warning("UserProfileForm is not valid: %s", form.errors)
            messages.error(request, "Please correct the errors below.")
    else:
        form = UserProfileForm(instance=profile)

    # Check if user has Strava connected
    has_strava = SocialAccount.objects.filter(user=request.user, provider="strava").exists()

    return render(
        request,
        "account/profile.html",
        {
            "form": form,
            "profile": profile,
            "is_first_time": is_first_time,
            "has_strava": has_strava,
        },
    )


# API endpoints


@login_required
def season_stats_api(request):
    return season_stats(request)


@require_http_methods(["POST"])
@login_required
def toggle_dark_mode(request):
    """Toggle dark mode preference for the user."""
    try:
        profile = request.user.userprofile
    except UserProfile.DoesNotExist:
        profile = UserProfile.objects.create(user=request.user)
    profile.dark_mode = not profile.dark_mode
    profile.save(update_fields=["dark_mode"])
    return JsonResponse({"dark_mode": profile.dark_mode})


# Storing one of these would end detection while the profile is effectively still on UTC
UTC_ALIASES = frozenset({"UTC", "Etc/UTC", "Etc/UCT", "Etc/Universal", "Etc/Zulu", "UCT", "Universal", "Zulu"})


@require_http_methods(["POST"])
@login_required
def detect_timezone(request):
    """Store the browser's time zone for a user who is still on UTC and hasn't saved their settings."""
    try:
        zone = json.loads(request.body)["timezone"]
    except (ValueError, KeyError, TypeError):
        zone = None
    if not isinstance(zone, str) or zone in UTC_ALIASES or zone not in timezone_names():
        return JsonResponse({"error": "invalid timezone"}, status=400)
    # One conditional update, so a settings save that lands first is not overwritten
    updated = UserProfile.objects.filter(user=request.user, timezone="UTC", profile_confirmed=False).update(
        timezone=zone
    )
    if updated:
        _refresh_date_dependent_data(request.user, timezone_changed=True)
    return JsonResponse({"updated": bool(updated)})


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


def _local_time_to_utc(activity, time_of_day):
    """Combine the activity's (UTC) date with a local time of day and convert it to UTC.

    Uses the activity's timezone when set and valid, otherwise treats the time as UTC.
    """
    naive_dt = datetime.combine(activity.start_time.date(), time_of_day)
    if activity.timezone:
        try:
            return pytz.timezone(activity.timezone).localize(naive_dt).astimezone(pytz.UTC)
        except Exception as e:
            logger.error(f"Error converting timestamp to timezone: {e}")
    return pytz.UTC.localize(naive_dt)


@require_http_methods(["POST", "PATCH", "DELETE"])
@login_required
def lift_ride_api(request, lift_ride_id=None):
    """API endpoint to get, delete, or modify a lift ride by ID."""
    if request.method in ("PATCH", "DELETE") and not lift_ride_id:
        return JsonResponse({"error": "Lift ride id is required."}, status=400)
    if lift_ride_id:
        lift_ride = LiftRide.objects.filter(id=lift_ride_id, lap__activity__user=request.user).first()
        if not lift_ride:
            return JsonResponse({"error": "Lift ride not found or does not belong to user."}, status=404)

    data = None
    if request.method in ("PATCH", "POST"):
        try:
            data = json.loads(request.body)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return JsonResponse({"error": "Request body must be a JSON object."}, status=400)

    if request.method == "DELETE":
        # Mark activity as manually modified
        activity = lift_ride.lap.activity
        activity.manually_modified = True
        activity.save(update_fields=["manually_modified"])
        lift_ride.delete()
        activity.set_num_lift_rides()
        return HttpResponse(status=204)

    elif request.method == "PATCH":
        logger.debug("Received PATCH data: %s", request.body)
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
                return JsonResponse({"error": "Lap not found or does not belong to this activity."}, status=404)
            target_lap_id = target_lap.id

        if aerialway:
            lift_ride.aerialway = aerialway
        if time_of_day is not None:
            lift_ride.timestamp = _local_time_to_utc(lift_ride.lap.activity, time_of_day)
        if target_lap_id:
            lift_ride.lap_id = target_lap_id
        if uphill is not None:
            lift_ride.uphill = uphill
        lift_ride.save()
        # Mark activity as manually modified
        activity = lift_ride.lap.activity
        activity.manually_modified = True
        activity.save(update_fields=["manually_modified"])
        return HttpResponse(status=204)

    elif request.method == "POST":
        logger.debug("Received lift ride data: %s", data)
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
            return JsonResponse({"error": "Lap not found or does not belong to user."}, status=404)

        activity = lap.activity
        utc_dt = _local_time_to_utc(activity, time_of_day)
        LiftRide.objects.create(aerialway=aerialway, timestamp=utc_dt, lap=lap, uphill=uphill)
        # Mark activity as manually modified
        activity.manually_modified = True
        activity.save(update_fields=["manually_modified"])
        activity.set_num_lift_rides()
        return HttpResponse(status=201)


@require_http_methods(["DELETE"])
@login_required
def piste_ride_api(request, piste_ride_id):
    """API endpoint to delete a piste ride by ID."""
    piste_ride = PisteRide.objects.filter(id=piste_ride_id, lap__activity__user=request.user).first()
    if not piste_ride:
        return JsonResponse({"error": "Piste ride not found or does not belong to user."}, status=404)

    if request.method == "DELETE":
        # Mark activity as manually modified
        activity = piste_ride.lap.activity
        activity.manually_modified = True
        activity.save(update_fields=["manually_modified"])
        piste_ride.delete()
        return HttpResponse(status=204)


class SeasonPassAPI(LoginRequiredMixin, View):
    """
    API endpoint to get, create, update, or delete a season pass.
    Requires an active Premium subscription.
    """

    def _check_premium(self, request):
        try:
            if not request.user.userprofile.is_premium_active():
                return JsonResponse({"error": "Season pass tracking requires a Premium membership."}, status=403)
        except Exception:
            return JsonResponse({"error": "Season pass tracking requires a Premium membership."}, status=403)
        return None

    def get(self, request, season_pass_id=None):
        raise NotImplementedError("GET method not implemented in SeasonPassAPI.")

    def _read_payload(self, request):
        """The JSON object in the request body as form data, or None if there is no such object."""
        try:
            data = json.loads(request.body)
        except (ValueError, RecursionError):
            return None
        if not isinstance(data, dict):
            return None
        # Form fields expect text: a number or a list sent as a date would otherwise raise
        return {key: value if value is None or isinstance(value, str) else str(value) for key, value in data.items()}

    def _save(self, request, season_pass, status):
        data = self._read_payload(request)
        if data is None:
            return JsonResponse({"errors": {"__all__": ["The request is not valid JSON."]}}, status=400)
        logger.debug("Received season pass data: %s", data)
        form = SeasonPassAPIForm(data, instance=season_pass)
        if not form.is_valid():
            return JsonResponse({"errors": form.errors}, status=400)
        form.save()
        return HttpResponse(status=status)

    def post(self, request):
        err = self._check_premium(request)
        if err:
            return err
        return self._save(request, SeasonPass(user=request.user), status=201)

    def patch(self, request, season_pass_id):
        err = self._check_premium(request)
        if err:
            return err
        season_pass = SeasonPass.objects.filter(id=season_pass_id, user=request.user).first()
        if not season_pass:
            return JsonResponse({"error": "Season pass not found or does not belong to user."}, status=404)
        return self._save(request, season_pass, status=204)

    def delete(self, request, season_pass_id):
        err = self._check_premium(request)
        if err:
            return err
        season_pass = SeasonPass.objects.filter(id=season_pass_id, user=request.user).first()
        if not season_pass:
            return JsonResponse({"error": "Season pass not found or does not belong to user."}, status=404)
        season_pass.delete()
        return HttpResponse(status=204)


# ---------------------------------------------------------------------------
# Premium / Paywall views
# ---------------------------------------------------------------------------


@login_required
def premium_info(request):
    """Public-facing premium info page."""
    from core.models import PremiumConfig

    profile = request.user.userprofile
    config = PremiumConfig.get_config()
    monthly = config.monthly_price_usd
    yearly = config.yearly_price_usd
    if monthly > 0:
        savings_pct = round((1 - yearly / (monthly * 12)) * 100)
    else:
        savings_pct = 0
    context = {
        "is_premium": profile.is_premium_active(),
        "premium_plan": profile.premium_plan,
        "premium_expires_at": profile.premium_expires_at,
        "premium_payment_source": profile.premium_payment_source,
        "monthly_price_usd": monthly,
        "yearly_price_usd": yearly,
        "yearly_savings_pct": max(savings_pct, 0),
    }
    return render(request, "premium/premium_info.html", context)


def _bmc_find_users(email):
    """Ids of active users with a verified address matching ``email`` (case-insensitive)."""
    from allauth.account.models import EmailAddress

    return sorted(
        set(
            EmailAddress.objects.filter(email__iexact=email, verified=True, user__is_active=True).values_list(
                "user_id", flat=True
            )
        )
    )


def _bmc_already_covered(profile, plan, now):
    """True when a grant would not extend access the profile already has."""
    from core.premium import PLAN_DURATIONS

    if not profile.is_premium_active():
        return False
    if profile.premium_expires_at is None:
        return True
    return profile.premium_expires_at >= now + timedelta(days=PLAN_DURATIONS[plan])


@csrf_exempt
def buymeacoffee_webhook(request):
    """Handle Buy Me a Coffee payment webhooks to grant premium."""
    from django.conf import settings as django_settings
    from django.contrib.auth.models import User
    from django.utils import timezone

    from core import buymeacoffee as bmc
    from core.models import PremiumConfig
    from core.premium import grant_premium

    if request.method != "POST":
        return HttpResponse(status=405, headers={"Allow": "POST"})

    secret = getattr(django_settings, "BUYMEACOFFEE_WEBHOOK_SECRET", "")
    if not secret:
        logger.error("BMC webhook rejected: signing secret not configured")
        return HttpResponse(status=403)
    raw = request.body
    if not bmc.verify_signature(raw, request.headers.get("X-Signature-SHA256", ""), secret):
        logger.warning("BMC webhook signature mismatch")
        return HttpResponse(status=403)

    try:
        event = bmc.parse_event(raw)
    except bmc.InvalidEvent as exc:
        logger.warning("BMC webhook body rejected: %s", exc)
        return HttpResponse(status=400)

    payment_id = bmc.payment_id_of(event.data)

    if not event.live_mode:
        logger.info("BMC test event ignored: type=%s event_id=%s", event.type, event.event_id)
        return HttpResponse("OK")

    if event.type != "donation.created":
        logger.info("BMC event ignored: type=%s event_id=%s payment_id=%s", event.type, event.event_id, payment_id)
        if event.type == "donation.refunded":
            email = event.data.get("supporter_email")
            matched = _bmc_find_users(email.strip()) if isinstance(email, str) and email.strip() else []
            logger.warning(
                "BMC refund received; review manually: payment_id=%s user_id=%s",
                payment_id,
                matched[0] if len(matched) == 1 else None,
            )
        return HttpResponse("OK")

    payment = bmc.parse_donation(event.data)
    reason = bmc.eligibility_reason(payment)
    if reason == "unsupported_currency":
        currency = payment.currency if isinstance(payment.currency, str) and len(payment.currency) <= 8 else None
        logger.warning("BMC payment not eligible: reason=%s currency=%r payment_id=%s", reason, currency, payment_id)
        return HttpResponse("OK")
    if reason:
        logger.warning("BMC payment not eligible: reason=%s payment_id=%s", reason, payment_id)
        return HttpResponse("OK")

    config = PremiumConfig.get_config()
    if payment.amount >= config.yearly_threshold_usd:
        plan = "yearly"
    elif payment.amount >= config.monthly_threshold_usd:
        plan = "monthly"
    else:
        logger.info("BMC payment not granted: reason=below_threshold payment_id=%s", payment_id)
        return HttpResponse("OK")

    user_ids = _bmc_find_users(payment.supporter_email)
    if not user_ids:
        logger.warning("BMC payment not granted: reason=unmatched payment_id=%s", payment_id)
        return HttpResponse("OK")
    if len(user_ids) > 1:
        logger.warning(
            "BMC payment not granted: reason=ambiguous_email payment_id=%s count=%d", payment_id, len(user_ids)
        )
        return HttpResponse("OK")

    user = User.objects.get(pk=user_ids[0])
    profile, _ = UserProfile.objects.get_or_create(user=user)
    if _bmc_already_covered(profile, plan, timezone.now()):
        logger.info(
            "BMC payment not granted: reason=already_covered plan=%s user_id=%s payment_id=%s",
            plan,
            user.pk,
            payment_id,
        )
        return HttpResponse("OK")

    grant_premium(user, source="buymeacoffee", plan=plan)
    logger.info("BMC payment granted: plan=%s user_id=%s payment_id=%s", plan, user.pk, payment_id)
    return HttpResponse("OK")


@staff_member_required
def membership_admin(request):
    """Admin view: membership stats, grant/revoke controls, and pricing config."""
    from decimal import Decimal, InvalidOperation
    from django.contrib.auth.models import User
    from django.utils import timezone
    from core.premium import grant_premium, revoke_premium
    from core.models import PremiumConfig

    now = timezone.now()
    soon = now + timedelta(days=30)
    ago = now - timedelta(days=30)

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "update_config":
            config = PremiumConfig.get_config()
            try:
                config.monthly_price_usd = Decimal(request.POST["monthly_price_usd"])
                config.yearly_price_usd = Decimal(request.POST["yearly_price_usd"])
                config.monthly_threshold_usd = Decimal(request.POST["monthly_threshold_usd"])
                config.yearly_threshold_usd = Decimal(request.POST["yearly_threshold_usd"])
                config.save()
                messages.success(request, "Pricing configuration updated.")
            except (KeyError, InvalidOperation) as e:
                messages.error(request, f"Invalid pricing values: {e}")
            return redirect("membership_admin")

        user_id = request.POST.get("user_id")
        try:
            target = User.objects.get(id=user_id)
        except User.DoesNotExist:
            messages.error(request, "User not found.")
            return redirect("membership_admin")

        if action == "grant":
            plan = request.POST.get("plan", "yearly")
            grant_premium(target, source="manual", plan=plan, granted_by=request.user)
            plan_label = "monthly (30 days)" if plan == "monthly" else "yearly (365 days)"
            messages.success(request, f"Premium granted to {target.email} — {plan_label}.")
        elif action == "revoke":
            revoke_premium(target)
            messages.success(request, f"Premium revoked for {target.email}.")
        else:
            messages.error(request, "Unknown action.")
        return redirect("membership_admin")

    all_users = User.objects.select_related("userprofile").order_by("email")

    total_users = all_users.count()
    active_premium = UserProfile.objects.filter(is_premium=True, premium_expires_at__gt=now).count()
    expiring_soon = (
        UserProfile.objects.filter(is_premium=True, premium_expires_at__range=(now, soon))
        .select_related("user")
        .order_by("premium_expires_at")
    )
    recently_expired = (
        UserProfile.objects.filter(is_premium=True, premium_expires_at__range=(ago, now))
        .select_related("user")
        .order_by("-premium_expires_at")
    )
    premium_users = (
        UserProfile.objects.filter(is_premium=True)
        .select_related("user", "premium_granted_by")
        .order_by("premium_expires_at")
    )

    context = {
        "total_users": total_users,
        "active_premium": active_premium,
        "expiring_soon": expiring_soon,
        "recently_expired": recently_expired,
        "premium_users": premium_users,
        "all_users": all_users,
        "premium_config": PremiumConfig.get_config(),
    }
    return render(request, "admin/membership.html", context)
