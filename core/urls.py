"""
URL configuration for SkiingDashboard project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from allauth.account.decorators import secure_admin_login
from allauth.account.views import PasswordResetView, email, password_set
from allauth.decorators import rate_limit
from allauth.socialaccount.views import signup as social_signup
from django.conf import settings
from django.contrib import admin
from django.urls import include, path, re_path
from . import views
from .client_shell import client_manifest, client_share, client_shell, client_worker
from .confirm_first import changes, confirm_first, has_no_password, only_sends_the_confirmation
from .languages import KNOWN
from .moved import closed_connections, moved, old_app, old_app_off
from .password_reset import ConfirmedFirstResetPasswordForm
from .status import status
from activities.views.api import lift_ride_api, piste_ride_api
from activities.views.polar import polar_callback
from cost.views import SeasonPassAPI, season_pass_calculator

handler400 = "core.error_pages.bad_request"
handler404 = "core.error_pages.page_not_found"

# The admin has no form of its own: staff sign in where everybody does
admin.site.login = secure_admin_login(admin.site.login)

# The pages for everybody. They exist in every language: English here, the others below /de/ and /fr/ with the same names
# (core/public_pages.py). An address that search engines know has to stay
public_pages = [
    path("", moved(views.landing), name="landing"),
    path("coverage/", views.coverage, name="coverage"),
    path("coverage/passes/", views.coverage_passes, name="coverage_passes"),
    path("season-pass-calculator/", season_pass_calculator, name="season_pass_calculator"),
    path("privacy/", views.privacy_policy, name="privacy_policy"),
    path("terms/", views.terms_of_service, name="terms_of_service"),
]

urlpatterns = [
    *public_pages,
    *(
        path(f"{language}/", include((public_pages, language), namespace=language))
        for language in KNOWN
        if language != "en"
    ),
    path("activities/", include("activities.urls")),
    path("trips/", include("activities.trips_urls")),
    path("init_networks/", views.initialize_ski_area_networks, name="init_networks"),
    path("admin/", admin.site.urls),
    path("home/", moved(views.home), name="home"),
    path("sw.js", views.service_worker, name="service_worker"),
    path("manifest.webmanifest", views.web_manifest, name="web_manifest"),
    path("app/sw.js", client_worker, name="client_worker"),  # before the client's own paths
    path("app/manifest.webmanifest", client_manifest, name="client_manifest"),  # likewise
    path("app/share", client_share, name="client_share"),  # likewise
    re_path(r"^app/", client_shell, name="client_shell"),
    path("old-app/", old_app, name="old_app"),
    path("old-app/off", old_app_off, name="old_app_off"),
    # Custom Strava OAuth URLs must come BEFORE allauth.urls
    path("accounts/strava/login/", include("core.strava_urls")),
    path("accounts/polar/callback/", polar_callback, name="polar_callback"),  # before allauth's
    path("accounts/logout/", views.SignOutView.as_view(), name="account_logout"),  # before allauth's
    # Before allauth's: these ask the user to confirm first
    path(
        "accounts/password/set/",
        confirm_first("account_set_password", asked=has_no_password)(password_set),
        name="account_set_password",
    ),
    path(
        "accounts/email/",
        confirm_first("account_email", asked=changes, allow_without=only_sends_the_confirmation)(email),
        name="account_email",
    ),
    path(  # before allauth's
        "accounts/password/reset/",
        PasswordResetView.as_view(form_class=ConfirmedFirstResetPasswordForm),
        name="account_reset_password",
    ),
    path(  # before allauth's
        "accounts/confirm-email/", views.ConfirmCodeView.as_view(), name="account_email_verification_sent"
    ),
    path(  # before allauth's: the form after Strava counts as a sign-up, like the one for an email address
        "accounts/3rdparty/signup/", rate_limit(action="signup")(social_signup), name="socialaccount_signup"
    ),
    path("accounts/3rdparty/", closed_connections, name="socialaccount_connections"),  # before allauth's
    path("accounts/", include("allauth.urls")),
    path(  # a deletion gives nobody access: with nothing to ask for, no question
        "accounts/delete/",
        confirm_first("account_delete", allow_without=lambda request: True)(views.UserDeleteView.as_view()),
        name="account_delete",
    ),
    path("accounts/profile/", moved(views.profile_management), name="profile_management"),
    path(
        "accounts/export/",
        confirm_first("data_export", asked=changes)(views.data_export),
        name="data_export",
    ),
    path("accounts/export/delete/", views.data_export_delete, name="data_export_delete"),
    path("accounts/export/parts/<int:number>/", views.data_export_part, name="data_export_part"),
    path("accounts/export/files/<int:first>-<int:last>/", views.data_export_files, name="data_export_files"),
    path("accounts/export/polar/<int:first>-<int:last>/", views.data_export_polar, name="data_export_polar"),
    path("accounts/strava/connection/", moved(views.strava_connection_view), name="strava-connection"),
    path("accounts/strava/unlink/", views.strava_unlink_view, name="strava-unlink"),
    path("cost/", include("cost.urls")),
    path("osm/", include("osm.urls")),
    path("email/unsubscribe/<str:token>/", views.summary_email_unsubscribe, name="summary_email_unsubscribe"),
    path("premium/", views.premium_info, name="premium_info"),
    path("webhooks/buymeacoffee/", views.buymeacoffee_webhook, name="buymeacoffee_webhook"),
    path("manage/membership/", views.membership_admin, name="membership_admin"),
    path("manage/usage/", views.usage_admin, name="usage_admin"),
    path("manage/status.json", status, name="status"),
    path("api/season-stats/", views.season_stats_api, name="season_stats_api"),
    path("api/toggle-dark-mode/", views.toggle_dark_mode, name="toggle_dark_mode"),
    path("api/profile-timezone/", views.detect_timezone, name="detect_timezone"),
    path("api/lift-ride/", lift_ride_api, name="lift_ride_api"),
    path("api/lift-ride/<int:lift_ride_id>/", lift_ride_api, name="lift_ride_api"),
    path("api/piste-ride/<int:piste_ride_id>/", piste_ride_api, name="piste_ride_api"),
    path("api/season-pass/", SeasonPassAPI.as_view(), name="season_pass_api"),
    path("api/season-pass/<int:season_pass_id>/", SeasonPassAPI.as_view(), name="season_pass_api"),
    re_path(r"^api/v1(?:/|\Z)", include("api.v1")),  # without the slash too: no HTML redirect
]

if settings.ENABLE_SILK:
    urlpatterns += [path("silk/", include("silk.urls", namespace="silk"))]
