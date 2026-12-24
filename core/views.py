from datetime import datetime, timedelta
from itertools import groupby
import json
import logging
import tempfile
from time import monotonic
from urllib.parse import urlparse
import pytz
from django.conf import settings
from django.shortcuts import render, redirect
from django.core.cache import cache
from django.db import OperationalError, connection
from django_countries import countries
from django.http import FileResponse, HttpResponse, HttpResponseNotAllowed
from osm import history
from osm.area_map import covered
from osm.models import LiftFilterConfig


from .core.skiarea_manager import init_networks
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_http_methods
from django.contrib.admin.views.decorators import staff_member_required
from activities import history_import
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
from allauth.account.views import LogoutView
from allauth.socialaccount.models import SocialAccount, SocialToken

from .account_deletion import delete_account, disconnect_strava, is_busy
from .export import EXPORT_SECONDS, ExportTooLarge, build_export
from .forms import UserDeleteForm, UserProfileForm, timezone_names
from .map_tiles import get_map_tile_config
from .models import UserProfile
from .ratelimit import hit, refund, wait_text
from .tasks import clean_up_deleted_user
from .unsubscribe import read_token
from .usage_stats import usage_stats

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
        WHERE NOT (lift.aerialway = ANY(%s)) AND (lift.verified_on < %s::timestamptz) IS NOT TRUE
    )
    SELECT area.id, COUNT(DISTINCT lift_station.lift_id)
    FROM lift_station
    JOIN osm_skiarea area ON ST_Within(lift_station.geom, area.geom)
    GROUP BY area.id
"""


def _covered_areas():
    """Named ski areas with a boundary and their lift counts, cached for an hour (two queries)."""
    areas = cache.get(COVERED_AREAS_CACHE_KEY)
    if areas is None:
        with connection.cursor() as cursor:
            cursor.execute(LIFTS_PER_AREA_SQL, [list(LiftFilterConfig.get_excluded_lift_types()), history.cutoff()])
            lift_counts = dict(cursor.fetchall())
        areas = [
            {**area, "lift_count": lift_counts.get(area["id"], 0)}
            for area in covered().order_by("name").values("id", "name", "country")
        ]
        cache.set(COVERED_AREAS_CACHE_KEY, areas, 3600)
    return areas


def landing(request):
    if request.user.is_authenticated:
        return redirect("home")
    # Only the number is shown, so the lifts are not counted here
    count = cache.get_or_set(COVERED_AREA_COUNT_CACHE_KEY, lambda: covered().count(), 3600)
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


def clear_device(response):
    """Tell the browser to delete what the site has stored on the device: only for an answer that ended the session."""
    response["Clear-Site-Data"] = '"storage"'
    return response


class SignOutView(LogoutView):
    def post(self, *args, **kwargs):
        signed_in = self.request.user.is_authenticated
        response = super().post(*args, **kwargs)
        return clear_device(response) if signed_in and not self.request.user.is_authenticated else response


class UserDeleteView(LoginRequiredMixin, View):
    """
    Deletes the currently signed-in user and all associated data.
    """

    def get(self, request, *args, **kwargs):
        form = UserDeleteForm()
        return render(request, "account/user_deletion.html", {"form": form})

    def post(self, request, *args, **kwargs):
        started = monotonic()
        form = UserDeleteForm(request.POST)
        # Form will be valid if checkbox is checked.
        if not form.is_valid():
            return render(request, "account/user_deletion.html", {"form": form})
        user_id = request.user.id
        try:
            link = delete_account(user_id)
        except OperationalError as exc:
            if not is_busy(exc):
                raise
            logger.warning("Account of user %s not deleted: %s", user_id, type(exc).__name__)
            return render(request, "account/user_deletion.html", {"form": form, "busy": True}, status=503)
        logout(request)
        # None: another request has deleted the account, and does the rest
        if link is not None:
            if not disconnect_strava(user_id, link, started):
                messages.warning(
                    request,
                    "We could not disconnect Slopelog at Strava. Remove it in your Strava settings under My Apps.",
                )
            try:
                clean_up_deleted_user.delay(user_id)
            except Exception as exc:
                logger.warning("Clean-up of user %s not queued: %s", user_id, type(exc).__name__)
        messages.success(request, "Account successfully deleted")
        return clear_device(redirect(reverse("home")))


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

    logger.debug("Deleting Strava SocialAccount and SocialToken for user %s", request.user.id)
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
    from core.signup_forms import turnstile_enabled  # importing allauth.account.forms at startup can be circular

    # Only the host is shown: the tile URL can contain a key
    tile_url = get_map_tile_config()["url"]
    # {s} stands for Leaflet's subdomain: drop it, and any label or hyphen it leaves behind
    labels = (label.replace("{s}", "").strip("-") for label in (urlparse(tile_url).hostname or "").split("."))
    tile_host = ".".join(filter(None, labels))
    context = {
        "tile_host": tile_host,
        "tiles_are_osm": tile_host == "openstreetmap.org" or tile_host.endswith(".openstreetmap.org"),
        "turnstile_on": turnstile_enabled(),
        "bulk_import": settings.BULK_IMPORT_ENABLED,
        "error_reports": bool(settings.ERROR_REPORT_EMAIL),
        "retention_days": settings.UNVERIFIED_USER_RETENTION_DAYS,
    }
    return render(request, "base/privacy.html", context)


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
        logger.debug("Received profile update POST fields: %s", sorted(request.POST))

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
            logger.warning("UserProfileForm is not valid: %s", sorted(form.errors))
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
            "history_import": history_import.enabled(),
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


# ---------------------------------------------------------------------------
# Premium / Paywall views
# ---------------------------------------------------------------------------


@login_required
def premium_info(request):
    """Public-facing premium info page."""
    from django.conf import settings as django_settings

    from core.models import PremiumConfig

    if not django_settings.PREMIUM_ENABLED:
        return redirect("home")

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

    if not django_settings.PREMIUM_ENABLED:
        return HttpResponse(status=404)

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


@staff_member_required
def usage_admin(request):
    """Staff page: weekly usage figures."""
    from django.utils import timezone

    return render(request, "admin/usage.html", usage_stats(timezone.now()))
