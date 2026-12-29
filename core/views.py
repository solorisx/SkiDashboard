from datetime import date, timedelta
from itertools import groupby
import io
import json
import logging
from time import monotonic
from urllib.parse import urlparse
from django.conf import settings
from django.shortcuts import get_object_or_404, render, redirect
from django.core.cache import cache
from django.db import OperationalError, connection
from django.db.models import F, Q
from django.http import FileResponse, Http404, HttpResponse, HttpResponseNotAllowed
from osm import history, topology
from osm.area_map import covered_with_lines
from osm.models import LiftFilterConfig, SkiAreaNetworkMember
from osm.same_areas import cached_polygon_of, without_parts


from .core.skiarea_manager import init_networks
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_http_methods
from django.contrib.admin.views.decorators import staff_member_required
from activities import history_import
from activities.utils.seasons import _user_timezone, get_season_dates_containing, user_today
from activities.models import Activity
from activities.views import home_stats, season_stats

from activities import polar_link, source_removal, strava_link
from cost import calculator

from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.models import User
from django.urls import reverse
from django.utils.crypto import get_random_string
from django.utils import translation
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.generic import View
from django.views.decorators.csrf import csrf_exempt
from django.http import JsonResponse
from allauth.account import app_settings as account_settings
from allauth.account.models import EmailAddress
from allauth.account.views import ConfirmEmailVerificationCodeView, LogoutView
from allauth.socialaccount.models import SocialAccount

from . import data_download, profile_settings
from .account_deletion import delete_account, disconnect_strava, is_busy
from .cache_lock import add_if_free
from .confirm_first import question
from .export import CONTACT, MAX_UPLOAD_MB
from .forms import UserDeleteForm, UserProfileForm
from .languages import browser_language, language_of, live
from .map_tiles import get_map_tile_config
from .models import DataDownload, UserProfile
from .new_client import client_for_everyone
from .public_pages import by_name, country_name
from .ratelimit import hit, wait_text
from .templatetags.sl_format import num
from .tasks import clean_up_deleted_user
from .unsubscribe import read_token
from .usage_stats import usage_stats

logger = logging.getLogger(__name__)


@require_http_methods(["GET", "HEAD"])
def service_worker(request):
    """Serve the PWA service worker from the site root so its scope is "/".

    The body must not depend on the user: it is identical for everyone. Once the client is for all, it is the worker
    that removes this one: never a 404, which would leave it on the devices.
    """
    template = "pwa/sw-off.js" if client_for_everyone() else "pwa/sw.js"
    response = render(request, template, content_type="application/javascript")
    response["Cache-Control"] = "no-cache"
    return response


@require_http_methods(["GET", "HEAD"])
def web_manifest(request):
    """Serve the web app manifest with its proper media type (WhiteNoise would send octet-stream)."""
    response = render(request, "pwa/manifest.webmanifest", content_type="application/manifest+json")
    response["Cache-Control"] = "public, max-age=3600"
    return response


COVERED_AREAS_CACHE_KEY = "zz-covered-ski-areas"  # "zz-": culled last

# One spatial join over all stations, grouped by area. A subquery per area takes too long on the full data.
# MATERIALIZED, so that only station nodes are ever tested against the areas, not all OSM nodes.
# A lift belongs to an area if one of its stations is inside or on the edge, as in the app (osm.area_map);
# OSM imports leave Aerialway.geom empty.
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
    JOIN osm_skiarea area ON ST_Intersects(lift_station.geom, area.geom)
    GROUP BY area.id
"""


def _covered_areas():
    """The ski areas of the public list and their lift counts, kept per map version, as ``without_lines``.

    Named areas with at least one lift of the count. One with only pistes, or only lifts of the types left out by
    default, stays in the app, but is not in the list.
    """
    version = topology.map_version()  # before the reads: a map that changes meanwhile has another one
    entry = cache.get(COVERED_AREAS_CACHE_KEY)
    if entry and entry[0] == version:
        return entry[1]
    with connection.cursor() as cursor:
        cursor.execute(LIFTS_PER_AREA_SQL, [list(LiftFilterConfig.get_excluded_lift_types()), history.cutoff()])
        lift_counts = dict(cursor.fetchall())
    areas = [
        {**area, "lift_count": lift_counts[area["id"]]}
        for area in covered_with_lines().order_by("name").values("id", "name", "country")
        if area["id"] in lift_counts
    ]
    cache.set(COVERED_AREAS_CACHE_KEY, (version, areas), None)
    return areas


def thousands(number):
    """English has its comma on the front page; the other languages group as everywhere else."""
    return f"{number:,}" if (translation.get_language() or "en").startswith("en") else num(number)


def landing(request):
    if request.user.is_authenticated:
        return redirect("home")
    # The number of the list, from its cache: the two always agree, and the lifts are counted once per map version
    count = len(_covered_areas())
    # Below ten there is no number worth naming
    context = {
        "area_count": f"{thousands(count // 10 * 10)}+" if count >= 10 else "",
        # With one pass there is nothing to compare
        "compare_passes": calculator.offered() >= 2,
    }
    return render(request, "landing.html", context)


@require_http_methods(["GET", "HEAD"])
def coverage(request):
    """Public list of the covered ski areas, grouped by country."""
    return render(request, "base/coverage.html", {"countries": _by_country(_covered_areas())})


def _by_country(ski_areas):
    """``[(country, areas)]`` of dicts with a ``country`` code; both by name.

    Each with its "14 lifts" as ``lifts``, made once per number: a tag for each of thousands of rows is slow.
    """
    counts = {area["lift_count"] for area in ski_areas if area["lift_count"]}
    labels = {count: ngettext("%(count)s lift", "%(count)s lifts", count) % {"count": count} for count in counts}
    ski_areas = [{**area, "lifts": labels.get(area["lift_count"])} for area in ski_areas]

    names = {code: country_name(code) for code in {area["country"] for area in ski_areas}}

    def name_of(area):
        return names[area["country"]]

    # Areas without a country go last, under "Other"
    ordered = sorted(ski_areas, key=lambda area: (not name_of(area), by_name(name_of(area)), by_name(area["name"])))
    return [(name or _("Other"), list(areas)) for name, areas in groupby(ordered, key=name_of)]


def _passes(season_start, season_end, today):
    """The passes for several areas with their areas of that season, both by name. One query with a warm cache.

    An area that has ended is left out, but a pass that has ended as a whole keeps the areas of its last day.
    """
    covered = {area["id"]: area for area in _covered_areas()}
    # The periods of ``SkiAreaNetwork.list_members_array``, for all networks at once. A period that ends before it
    # starts holds no day
    members = list(
        SkiAreaNetworkMember.objects.filter(
            Q(valid_from__isnull=True) | Q(valid_from__lte=season_end),
            Q(valid_to__isnull=True) | Q(valid_to__gte=season_start),
        )
        .exclude(valid_to__lt=F("valid_from"))
        .order_by("ski_area_network__name", F("valid_from").asc(nulls_first=True), "member__name", "member_id")
        .values_list("ski_area_network__name", "member_id", "member__name", "member__country", "max_days", "valid_to")
    )
    ends = {}
    for pass_name, *_rest, last in members:
        ends[pass_name] = max(ends.get(pass_name, date.min), last or date.max)
    members = [row for row in members if (row[-1] or date.max) >= min(today, ends[row[0]])]
    outlines = cached_polygon_of(member_id for _, member_id, *_ in members)
    passes = {}
    own = set()  # rows of a member of their own: their limit counts, as days are put on the outline
    for pass_name, area_id, name, country, max_days, _last in members:
        # A member whose outline is in the public list is shown as that
        area = covered.get(outlines.get(area_id)) or {
            "id": area_id,
            "name": name,
            "country": country,
            "lift_count": covered.get(area_id, {}).get("lift_count"),
        }
        if area["id"] == area_id:
            own.add((pass_name, area_id))
        elif (pass_name, area["id"]) in own:
            continue
        if area["name"]:
            # Of several periods in a season, the later one replaces the earlier
            passes.setdefault(pass_name, {})[area["id"]] = {
                **area,
                # None at all, or a year of them, is no limit
                "days": max_days if 0 < max_days < 365 else None,
            }
    for areas, shown in zip(passes.values(), without_parts(passes.values())):
        for area_id in areas.keys() - shown:
            del areas[area_id]
    return [
        {"name": name, "area_count": len(areas), "countries": _by_country(areas.values())}
        for name, areas in sorted(passes.items(), key=lambda item: by_name(item[0]))
    ]


@require_http_methods(["GET", "HEAD"])
def coverage_passes(request):
    """Public list of the season passes for several areas, with their areas in the season that holds today."""
    today = user_today()
    start, end = get_season_dates_containing(today)
    context = {"passes": _passes(start.date(), end.date(), today), "season": f"{start.year}/{end.year % 100:02d}"}
    return render(request, "base/coverage_passes.html", context)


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


def _delete_unused_sign_up(user_id):
    """Delete an account that was signed up and never used; any other stays."""
    unused = User.objects.filter(pk=user_id, last_login=None, is_staff=False, is_superuser=False, activity=None)
    if not unused.exclude(emailaddress__verified=True).exclude(userprofile__is_premium=True).exists():
        return
    try:
        delete_account(user_id)  # without a call to Strava: they connect again when they sign up
    except OperationalError as exc:
        if not is_busy(exc):
            raise
        logger.warning("Account of user %s not deleted: %s", user_id, type(exc).__name__)
        return
    try:
        clean_up_deleted_user.delay(user_id)
    except Exception as exc:
        logger.warning("Clean-up of user %s not queued: %s", user_id, type(exc).__name__)


class ConfirmCodeView(ConfirmEmailVerificationCodeView):
    """allauth's page for the code, saying how long there is, and with a way back to signing up."""

    def post(self, request, *args, **kwargs):
        if request.POST.get("action") != "restart" or request.user.is_authenticated:
            return super().post(request, *args, **kwargs)
        # The account of this browser's own sign-up or sign-in; there is none where only the mail said so
        if self._process.user:
            _delete_unused_sign_up(self._process.user.pk)
        request.session.flush()
        return redirect(self.passthrough_next_url(reverse("account_signup")))

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["minutes"] = account_settings.EMAIL_VERIFICATION_BY_CODE_TIMEOUT // 60
        return context


class SignOutView(LogoutView):
    def post(self, *args, **kwargs):
        signed_in = self.request.user.is_authenticated
        response = super().post(*args, **kwargs)
        return clear_device(response) if signed_in and not self.request.user.is_authenticated else response


class UserDeleteView(LoginRequiredMixin, View):
    """
    Deletes the currently signed-in user and all associated data. ``core.urls`` asks the user to confirm first.
    """

    def page(self, request, form, status=200, **context):
        context = {"form": form, "days": Activity.objects.filter(user=request.user).count(), **context}
        return render(request, "account/user_deletion.html", context, status=status)

    def get(self, request, *args, **kwargs):
        return self.page(request, UserDeleteForm())

    def post(self, request, *args, **kwargs):
        started = monotonic()
        form = UserDeleteForm(request.POST)
        # Form will be valid if checkbox is checked.
        if not form.is_valid():
            return self.page(request, form)
        user_id = request.user.id
        try:
            link = delete_account(user_id)
        except OperationalError as exc:
            if not is_busy(exc):
                raise
            logger.warning("Account of user %s not deleted: %s", user_id, type(exc).__name__)
            return self.page(request, form, status=503, busy=True)
        logout(request)
        # The messages wait for the sign-in page, which is in the browser's language, not the account's
        with translation.override(browser_language(request, live())):
            self.finish(request, user_id, link, started)
        return clear_device(redirect(reverse("home")))

    def finish(self, request, user_id, link, started):
        # None: another request has deleted the account, and does the rest
        if link is not None:
            if not disconnect_strava(user_id, link, started):
                messages.warning(
                    request,
                    _("We could not disconnect Slopelog at Strava. Remove it in your Strava settings under My Apps."),
                )
            try:
                clean_up_deleted_user.delay(user_id)
            except Exception as exc:
                logger.warning("Clean-up of user %s not queued: %s", user_id, type(exc).__name__)
        messages.success(request, _("Account successfully deleted"))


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
    if sa:
        profile = UserProfile.objects.filter(user=request.user).first()
        context["strava_days"] = source_removal.day_count(request.user.pk, "strava")
        context["first_import_days"] = strava_link.first_import_days(profile)
    return render(request, "account/strava.html", context)


@login_required
@require_http_methods(["POST"])
def strava_unlink_view(request):
    try:
        revoked = strava_link.disconnect(request.user)
    except strava_link.NoWayIn:
        messages.error(request, "Confirm your email address first: you may have no other way to sign in.")
    except strava_link.Busy:
        messages.error(request, "That didn't work just now. Please try again in a minute.")
    else:
        strava_link.forget_marks(request)
        if revoked is None:
            messages.info(request, "Your account is not linked to Strava.")
        else:
            if not revoked:
                messages.warning(request, "Strava didn't answer: remove Slopelog at Strava under My Apps.")
            messages.success(request, "Strava has been unlinked.")
        if not request.POST.get("days"):
            source_removal.done_removing(request.user.pk, "strava")  # a removal that still waits is off
        else:
            try:
                source_removal.queue(request.user.pk, "strava")
            except Exception as exc:
                logger.error("Failed to queue a removal of days for user %s: %s", request.user.pk, type(exc).__name__)
                messages.error(
                    request,
                    "Your ski days from Strava were not deleted: they are still here. To try again, link Strava and "
                    "unlink it once more.",
                )
    return redirect("strava-connection")


PART_LOCK_KEY = "zz-lock:data_part:%s"  # by user. "zz-": culled last, see core/ratelimit.py
PART_LOCK_SECONDS = 60  # outlives a worker that gunicorn kills, so the lock cannot stick
PART_LIMITS = [(60, 3600)]


def _export_page(request, error=None, status=200):
    """The page in its present state: nothing, waiting, ready, failed or too large."""
    download = DataDownload.objects.filter(user=request.user).first()
    state = data_download.current_status(download)
    context = {
        "error": error,
        "state": state,
        "download": download,
        "contact": CONTACT,
        "upload_limit": MAX_UPLOAD_MB,
        "zone": _user_timezone(request.user),
    }
    if state == DataDownload.Status.WAITING:
        context["may_be_lost"] = data_download.may_be_lost(download)
    elif state == DataDownload.Status.READY:
        context["parts"] = download.parts.order_by("number").values("number", "size_bytes")
        context["upload_parts"] = data_download.upload_parts(request.user)
        context["track_parts"] = data_download.track_parts(request.user)
        context["not_offered"] = data_download.uploads_not_offered(request.user)
    return render(request, "account/data_export.html", context, status=status)


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def data_export(request):
    """The page of the data download. A POST has it prepared; ``core.urls`` asks the user to confirm before that."""
    if request.method != "POST":
        return _export_page(request)
    allowance = data_download.request_download(request.user)
    if not allowance.allowed:
        error = _("You can prepare your data again in %(wait)s.") % {"wait": wait_text(allowance)}
        return _export_page(request, error, 429)
    return redirect("data_export")


@login_required
@require_http_methods(["POST"])
def data_export_delete(request):
    data_download.delete_ready(request.user)
    return redirect("data_export")


class PartResponse(FileResponse):
    """A file that is sent as an attachment, and what to do once it is sent or the connection breaks."""

    def __init__(self, file, filename, on_close):
        super().__init__(file, as_attachment=True, filename=filename, content_type="application/zip")
        self.on_close = on_close
        self["Cache-Control"] = "no-store"
        self["X-Content-Type-Options"] = "nosniff"

    def close(self):
        # First: the end of the request, which closing signals, closes the database connection
        try:
            self.on_close()
        finally:
            super().close()


def _send_part(request, name, find):
    """Send a part of the download if the user may have it now.

    ``find`` gets the download and returns a function that builds the file, or None if there is no such part.
    """
    if not data_download.confirmed_lately(request):
        answer = question(request, reverse("data_export"))
        if answer:
            return answer
    download = data_download.ready_download(request.user)
    build = download and find(download)
    if not build:
        raise Http404
    # One at a time per person, so that nobody holds both web workers
    key, token = PART_LOCK_KEY % request.user.pk, get_random_string(16)
    if not add_if_free(key, token, PART_LOCK_SECONDS):
        return _export_page(request, _("Another part is still being sent. Please try again in a minute."), 429)

    def release():
        if cache.get(key) == token:
            cache.delete(key)

    response = None
    try:
        allowance = hit("data_part", request.user, PART_LIMITS)
        if not allowance.allowed:
            error = _("You can download more parts in %(wait)s.") % {"wait": wait_text(allowance)}
            return _export_page(request, error, 429)
        response = PartResponse(build(), f"slopelog-{download.requested_on:%Y-%m-%d}-{name}.zip", release)
        return response
    finally:
        if response is None:
            release()


@login_required
@require_http_methods(["GET"])
def data_export_part(request, number):
    """One ZIP of the user's prepared download."""

    def find(download):
        part = download.parts.filter(number=number)
        if part.exists():
            return lambda: io.BytesIO(get_object_or_404(part).data)  # it may have been deleted by then

    return _send_part(request, f"part-{number}", find)


@login_required
@require_http_methods(["GET"])
def data_export_files(request, first, last):
    """A ZIP of the user's uploaded files with these ids, straight from where they are stored."""

    def find(_download):
        uploads = data_download.uploads_between(request.user, first, last)
        if uploads.exists():
            return lambda: data_download.zip_uploads(uploads)

    return _send_part(request, f"files-{first}-{last}", find)


@login_required
@require_http_methods(["GET"])
def data_export_polar(request, first, last):
    """A ZIP of the user's stored tracks from Polar whose sources have these ids, straight from where they are."""

    def find(_download):
        tracks = data_download.tracks_between(request.user, first, last)
        if tracks.exists():
            return lambda: data_download.zip_tracks(tracks)

    return _send_part(request, f"polar-{first}-{last}", find)


def _legal_template(request, name):
    """A legal text is one whole template per language, not in the catalogues."""
    language = getattr(request, "public_language", "en")
    return f"base/{name}.html" if language == "en" else f"base/{name}_{language}.html"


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
        "polar": polar_link.configured(),
        "bulk_import": settings.BULK_IMPORT_ENABLED,
        "error_reports": bool(settings.ERROR_REPORT_EMAIL),
        "upload_limit": MAX_UPLOAD_MB,
        "retention_days": settings.UNVERIFIED_USER_RETENTION_DAYS,
    }
    return render(request, _legal_template(request, "privacy"), context)


def terms_of_service(request):
    return render(request, _legal_template(request, "terms"))


@csrf_exempt  # RFC 8058 one-click POSTs carry no token. The POST may only ever switch this one opt-in off.
def summary_email_unsubscribe(request, token):
    """Turn off activity summary emails from the signed link in the email. No login; GET changes nothing."""
    user_id = read_token(token)
    profiles = UserProfile.objects.filter(user_id=user_id)
    profile = profiles.select_related("user").first()
    if request.method not in ("GET", "HEAD", "POST"):
        return HttpResponseNotAllowed(["GET", "HEAD", "POST"])
    elif user_id is None or profile is None:
        return render(request, "404.html", status=404)
    elif request.method == "POST":
        profiles.update(opt_in_summary_email=False)
        page = "emails/unsubscribe_done.html"
    else:
        page = "emails/unsubscribe.html"
    # The mail's receiver, whoever is signed in here. ProfileConfirmationMiddleware says it in the headers
    request.page_language = language_of(profile.user)
    with translation.override(request.page_language):
        return render(request, page)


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

            profile_settings.refresh(request.user, form.changed_data)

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


@require_http_methods(["POST"])
@login_required
def detect_timezone(request):
    """Store the browser's time zone for a user who is still on UTC and hasn't saved their settings."""
    try:
        zone = json.loads(request.body)["timezone"]
    except (ValueError, KeyError, TypeError, RecursionError):
        zone = None
    if not profile_settings.is_detectable(zone):
        return JsonResponse({"error": "invalid timezone"}, status=400)
    updated = profile_settings.store_detected_time_zone(request.user, zone)
    return JsonResponse({"updated": updated})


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
    # Somebody paid and gets nothing: an ERROR, so it is mailed, with a report_key for one mail per payment
    report = {"report_key": f"{reason}:{payment_id}"}
    if reason == "unsupported_currency":
        currency = payment.currency if isinstance(payment.currency, str) and len(payment.currency) <= 8 else None
        logger.error(
            "BMC payment not eligible: reason=%s currency=%r payment_id=%s", reason, currency, payment_id, extra=report
        )
        return HttpResponse("OK")
    if reason == "missing_email" and (
        # Another currency can't be compared with the threshold
        bmc.normalized_currency(payment.currency) != bmc.SUPPORTED_CURRENCY
        or payment.amount >= PremiumConfig.get_config().monthly_threshold_usd
    ):
        logger.error("BMC payment not eligible: reason=%s payment_id=%s", reason, payment_id, extra=report)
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
        logger.error(
            "BMC payment not granted: reason=unmatched payment_id=%s",
            payment_id,
            extra={"report_key": f"unmatched:{payment_id}"},
        )
        return HttpResponse("OK")
    if len(user_ids) > 1:
        logger.error(
            "BMC payment not granted: reason=ambiguous_email payment_id=%s count=%d",
            payment_id,
            len(user_ids),
            extra={"report_key": f"ambiguous_email:{payment_id}"},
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
