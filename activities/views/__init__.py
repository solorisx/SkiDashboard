"""
Activities views module - refactored into smaller, focused modules.

This module now serves as the main entry point that imports views from
specialized modules to maintain backward compatibility.
"""

# Import views from specialized modules
from .activity import (
    activity_detail,
    activity_detail_strava,
    activity_list,
    activity_map,
    segment_map,
    ActivityAPI,
    generate_share_image,
)

from .api import (
    activity_completeness_api,
    activity_completeness_batch_api,
    activity_piste_completeness_api,
    activity_piste_completeness_batch_api,
    home_stats as home_stats_data,
    season_stats,
    update_strava_description_api,
)

from .statistics import (
    lift_ride_list,
    lift_ride_list_season,
)

from .sync import (
    reprocess_activity,
    reset_all,
    restore_deleted_activity,
    sync_reprocess_all,
    sync_strava,
    sync_strava_admin,
    sync_strava_all,
    sync_status,
)

from .upload import activity_upload

from .upload_bulk import upload_cancel, upload_file, upload_known, upload_remove, upload_status

from .webhook import (
    strava_webhook,
    strava_webhook_retired,
    subscribe_strava_webhook,
)

from .admin_profiling import (
    activity_profiling_dashboard,
    activity_profiling_detail,
)

from .admin_corrections import corrections_csv

from .insights import (
    activity_insights,
    generate_season_share_image_view,
)

from .lift_insights import (
    lift_insights,
    ski_area_completeness_detail,
    ski_area_completeness_all,
    reload_ski_area_completeness,
)

from .piste_insights import (
    piste_insights,
    ski_area_piste_completeness_detail,
    ski_area_piste_completeness_all,
    reload_ski_area_piste_completeness,
)

from .trips import (
    trip_list,
    trip_detail,
    rename_trip,
    recluster_trips,
)

# For backward compatibility, we also need to ensure the home_stats view
# returns a proper HttpResponse for template rendering
from django.shortcuts import render


def home_stats(request):
    """Wrapper for home_stats to return proper template response."""
    context = home_stats_data(request)
    return render(request, "home.html", context)


# Export all views for URL configuration
__all__ = [
    # Activity views
    "activity_detail",
    "activity_detail_strava",
    "activity_list",
    "activity_map",
    "segment_map",
    "ActivityAPI",
    "generate_share_image",
    # API views
    "activity_completeness_api",
    "activity_completeness_batch_api",
    "activity_piste_completeness_api",
    "activity_piste_completeness_batch_api",
    "home_stats",
    "season_stats",
    "update_strava_description_api",
    # Statistics views
    "lift_ride_list",
    "lift_ride_list_season",
    # Sync views
    "reprocess_activity",
    "reset_all",
    "restore_deleted_activity",
    "sync_reprocess_all",
    "sync_strava",
    "sync_strava_admin",
    "sync_strava_all",
    "sync_status",
    # Upload views
    "activity_upload",
    "upload_known",
    "upload_file",
    "upload_status",
    "upload_cancel",
    "upload_remove",
    # Webhook views
    "strava_webhook",
    "strava_webhook_retired",
    "subscribe_strava_webhook",
    # Admin profiling views
    "activity_profiling_dashboard",
    "activity_profiling_detail",
    "corrections_csv",
    # Insights views
    "activity_insights",
    "generate_season_share_image_view",
    "lift_insights",
    "ski_area_completeness_detail",
    "ski_area_completeness_all",
    "reload_ski_area_completeness",
    # Piste insights views
    "piste_insights",
    "ski_area_piste_completeness_detail",
    "ski_area_piste_completeness_all",
    "reload_ski_area_piste_completeness",
    # Trip views
    "trip_list",
    "trip_detail",
    "rename_trip",
    "recluster_trips",
]
