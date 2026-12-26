from django.contrib import admin
from django.contrib import messages
from core.admin_delete import CountedDeletion
from .models import Activity, ActivityBadge, Badge
from .models import StravaSyncSettings, UploadedFile

MAX_STRAVA_DESCRIPTION_BATCH = 50
STRAVA_DESCRIPTION_STAGGER_SECONDS = 30


def update_strava_descriptions(modeladmin, request, queryset):
    """Admin action: queue one paced Strava description update per selected activity."""
    from .tasks import update_strava_description_task

    activity_ids = list(queryset.exclude(strava_id__isnull=True).values_list("id", flat=True))
    if not activity_ids:
        messages.info(request, "None of the selected activities has a Strava ID. Nothing was queued.")
        return
    if len(activity_ids) > MAX_STRAVA_DESCRIPTION_BATCH:
        messages.warning(
            request,
            f"Select at most {MAX_STRAVA_DESCRIPTION_BATCH} activities with a Strava ID "
            f"({len(activity_ids)} selected). Nothing was queued.",
        )
        return
    for index, activity_id in enumerate(activity_ids):
        update_strava_description_task.apply_async(
            args=(activity_id,), countdown=index * STRAVA_DESCRIPTION_STAGGER_SECONDS
        )
    minutes = max(1, round(len(activity_ids) * STRAVA_DESCRIPTION_STAGGER_SECONDS / 60))
    messages.success(
        request, f"Queued Strava description update for {len(activity_ids)} activities (about {minutes} minutes)."
    )


update_strava_descriptions.short_description = "Update Strava descriptions for selected activities"


class SkiAreaWithActivitiesFilter(admin.SimpleListFilter):
    """Filter ski areas to only show those that have activities."""

    title = "ski area"
    parameter_name = "ski_area"

    def lookups(self, request, model_admin):
        """Return only ski areas that have at least one activity."""
        from osm.models import SkiArea

        # Get ski areas that are referenced by at least one activity
        ski_areas = SkiArea.objects.filter(activity__isnull=False).distinct().order_by("name")
        return [(ski_area.id, ski_area.name) for ski_area in ski_areas]

    def queryset(self, request, queryset):
        """Filter the queryset based on the selected ski area."""
        if self.value():
            return queryset.filter(ski_area__id=self.value())
        return queryset


@admin.register(Activity)
class ActivityAdmin(CountedDeletion, admin.ModelAdmin):
    counted = (("Uploaded files", UploadedFile, "source__activity"),)
    list_display = ["id", "name", "user", "start_time", "ski_area", "num_lift_rides", "strava_id"]
    list_filter = [SkiAreaWithActivitiesFilter, "start_time", "user"]
    search_fields = ["name", "user__username", "strava_id"]
    actions = [update_strava_descriptions]
    readonly_fields = ["strava_id", "created_on", "modified_on", "processed_on"]


admin.site.register(ActivityBadge)


@admin.register(Badge)
class BadgeAdmin(admin.ModelAdmin):
    list_display = ["name", "natural_key", "rarity", "created_on"]
    list_filter = ["rarity", "created_on"]
    search_fields = ["name", "natural_key", "description"]
    readonly_fields = ["natural_key", "name", "description", "icon", "rarity", "created_on", "modified_on"]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StravaSyncSettings)
class StravaSyncSettingsAdmin(admin.ModelAdmin):
    list_display = (
        "enable_scheduled_sync",
        "schedule_every_minutes",
        "enable_webhook_sync",
        "last_success_at",
        "consecutive_failures",
        "updated_at",
    )
    readonly_fields = ("last_run_at", "last_success_at", "last_users_queued", "consecutive_failures", "last_error")
    fieldsets = (
        (
            "Scheduling",
            {
                "fields": ("enable_scheduled_sync", "schedule_every_minutes"),
            },
        ),
        (
            "Last scheduled dispatch",
            {
                "description": (
                    "Whether the scheduled sweep queued each user's sync. It does not show whether those syncs "
                    "succeeded: per-user errors (expired Strava tokens, API or import failures) are in the worker logs."
                ),
                "fields": ("last_run_at", "last_success_at", "last_users_queued", "consecutive_failures", "last_error"),
            },
        ),
        (
            "Webhook",
            {
                "fields": ("enable_webhook_sync", "webhook_verify_token", "webhook_signing_secret"),
            },
        ),
    )

    def has_add_permission(self, request):
        # Enforce single-row settings (optional)
        return not StravaSyncSettings.objects.exists()
