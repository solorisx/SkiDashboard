from django.urls import path
from django.views.decorators.http import require_POST
from . import views

urlpatterns = [
    path("admin/", views.sync_strava_admin, name="sync_strava_admin"),
    path("", views.activity_list, name="activity_list"),
    path("upload/", views.activity_upload, name="activity_upload"),
    path("<int:activity_id>/", views.activity_detail, name="activity_detail"),
    path("<int:activity_id>/map/", views.activity_map, name="activity_map_view"),
    path("<int:activity_id>/share-image/", views.generate_share_image, name="generate_share_image"),
    path("<int:activity_id>/reprocess/", views.reprocess_activity, name="reprocess_activity"),
    path("strava/webhook/subscribe/", require_POST(views.subscribe_strava_webhook), name="strava_webhook_subscribe"),
    path("strava/webhook/<str:token>/", views.strava_webhook, name="strava_webhook"),
    path("strava/webhook/", views.strava_webhook_retired, name="strava_webhook_retired"),
    path("strava/deleted/<int:pk>/restore/", views.restore_deleted_activity, name="restore_deleted_activity"),
    path("strava/<strava_id>/", views.activity_detail_strava, name="activity_detail_strava"),
    path("skiarea/<int:ski_area_id>/", views.ski_area_completeness_detail, name="skiarea_detail"),
    path("skiarea/<int:ski_area_id>/<str:season>", views.ski_area_completeness_detail, name="skiarea_detail_season"),
    path("sync_strava_all/", views.sync_strava_all, name="sync_strava_all"),
    path("sync_strava/", views.sync_strava, name="sync_strava"),
    path("sync/status/", views.sync_status, name="sync_status"),
    path("reprocess_all/", views.sync_reprocess_all, name="reprocess_all"),
    path("reset_all", views.reset_all, name="reset_all"),
    path("liftrides", views.lift_ride_list_season, name="lift_ride_list"),
    path("liftrides/all-seasons/", views.lift_ride_list_season, name="lift_ride_list_season_all"),
    path("liftrides/all/", views.lift_ride_list, name="lift_ride_list_all"),
    path("liftrides/<int:year>/", views.lift_ride_list, name="lift_ride_list_year"),
    path("liftrides/<str:season>", views.lift_ride_list_season, name="lift_ride_list_season"),
    path("map/<int:activity_id>/", views.segment_map, name="activity_map"),
    path("admin/profiling/", views.activity_profiling_dashboard, name="activity_profiling_dashboard"),
    path("admin/profiling/<int:activity_id>/", views.activity_profiling_detail, name="activity_profiling_detail"),
    path("insights/", views.activity_insights, name="activity_insights"),
    path("insights/<str:season>/", views.activity_insights, name="activity_insights_season"),
    path(
        "insights/<str:season>/share-image/", views.generate_season_share_image_view, name="generate_season_share_image"
    ),
    path("lift-insights/", views.lift_insights, name="lift_insights"),
    path("lift-insights/<str:season>/", views.lift_insights, name="lift_insights_season"),
    path("piste-insights/", views.piste_insights, name="piste_insights"),
    path("piste-insights/<str:season>/", views.piste_insights, name="piste_insights_season"),
    path(
        "ski-area-piste-completeness/<int:ski_area_id>/",
        views.ski_area_piste_completeness_detail,
        name="ski_area_piste_completeness_detail",
    ),
    path(
        "ski-area-piste-completeness/<int:ski_area_id>/<str:season>/",
        views.ski_area_piste_completeness_detail,
        name="ski_area_piste_completeness_detail_season",
    ),
    path(
        "ski-area-piste-completeness/all/",
        views.ski_area_piste_completeness_all,
        name="ski_area_piste_completeness_all",
    ),
    path(
        "ski-area-piste-completeness/all/<str:season>/",
        views.ski_area_piste_completeness_all,
        name="ski_area_piste_completeness_all_season",
    ),
    path(
        "ski-area-completeness/<int:ski_area_id>/",
        views.ski_area_completeness_detail,
        name="ski_area_completeness_detail",
    ),
    path(
        "ski-area-completeness/<int:ski_area_id>/<str:season>/",
        views.ski_area_completeness_detail,
        name="ski_area_completeness_detail_season",
    ),
    path("ski-area-completeness/all/", views.ski_area_completeness_all, name="ski_area_completeness_all"),
    path(
        "ski-area-completeness/all/<str:season>/",
        views.ski_area_completeness_all,
        name="ski_area_completeness_all_season",
    ),
    path(
        "api/activity-completeness/<int:activity_id>/",
        views.activity_completeness_api,
        name="activity_completeness_api",
    ),
    path(
        "api/activity-completeness-batch/",
        views.activity_completeness_batch_api,
        name="activity_completeness_batch_api",
    ),
    path(
        "api/activity-piste-completeness/<int:activity_id>/",
        views.activity_piste_completeness_api,
        name="activity_piste_completeness_api",
    ),
    path(
        "api/activity-piste-completeness-batch/",
        views.activity_piste_completeness_batch_api,
        name="activity_piste_completeness_batch_api",
    ),
    path(
        "api/reload-ski-area-completeness/<int:ski_area_id>/",
        views.reload_ski_area_completeness,
        name="reload_ski_area_completeness",
    ),
    path(
        "api/reload-ski-area-piste-completeness/<int:ski_area_id>/",
        views.reload_ski_area_piste_completeness,
        name="reload_ski_area_piste_completeness",
    ),
    path("api/activity/<int:activity_id>/", views.ActivityAPI.as_view(), name="activity_api"),
    path(
        "api/update-strava-description/<int:activity_id>/",
        views.update_strava_description_api,
        name="update_strava_description_api",
    ),
]
