from django.contrib.gis.db import models
from django.contrib.auth.models import User
from django.db import transaction
import logging

logger = logging.getLogger(__name__)


PAYMENT_SOURCE_CHOICES = [
    ("buymeacoffee", "BuyMeACoffee"),
    ("manual", "Manual"),
]

PREMIUM_PLAN_CHOICES = [
    ("monthly", "Monthly"),
    ("yearly", "Yearly"),
]


class PremiumConfig(models.Model):
    """Singleton model — staff configure premium pricing and BMC thresholds here."""

    monthly_price_usd = models.DecimalField(max_digits=6, decimal_places=2, default=5.00)
    yearly_price_usd = models.DecimalField(max_digits=6, decimal_places=2, default=50.00)
    # Minimum BuyMeACoffee donation to trigger each plan
    monthly_threshold_usd = models.DecimalField(max_digits=6, decimal_places=2, default=5.00)
    yearly_threshold_usd = models.DecimalField(max_digits=6, decimal_places=2, default=50.00)

    @classmethod
    def get_config(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    class Meta:
        verbose_name = "Premium Configuration"


class UserProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    beta_tester = models.BooleanField(default=False)
    language = models.CharField(max_length=10, default="en")
    timezone = models.CharField(max_length=50, default="UTC")
    metric_units = models.BooleanField(default=True)
    dark_mode = models.BooleanField(default=False)
    last_strava_sync = models.DateTimeField(null=True)
    max_strava_sync = models.IntegerField(default=360)

    # Lift type preferences - list of aerialway types to exclude
    excluded_lift_types = models.JSONField(
        default=list, blank=True, help_text="Aerialway types to exclude from statistics"
    )

    # Custom season boundaries
    season_start_month = models.IntegerField(default=7, help_text="Month when ski season starts (1-12)")
    season_start_day = models.IntegerField(default=1, help_text="Day when ski season starts (1-31)")

    # User preferences and opt-ins
    opt_in_newsletter = models.BooleanField(
        default=False, help_text="Receive occassional newsletters and updates about the app (no more than 4 per year)"
    )
    opt_in_summary_email = models.BooleanField(default=False, help_text="Receive summary of new activities by email")
    opt_in_strava_write = models.BooleanField(
        default=False, help_text="Allow app to update Strava activity descriptions with the ridden lifts"
    )
    # On only once Strava has granted it (activities.strava_link.note_granted)
    strava_read_private = models.BooleanField(
        default=False, db_default=False, help_text="Import activities that only the user can see on Strava"
    )

    # Profile completion tracking
    profile_confirmed = models.BooleanField(
        default=False, help_text="User has confirmed their initial profile settings"
    )

    # Premium membership
    is_premium = models.BooleanField(default=False, db_index=True)
    premium_plan = models.CharField(max_length=20, choices=PREMIUM_PLAN_CHOICES, null=True, blank=True)
    premium_expires_at = models.DateTimeField(null=True, blank=True)
    premium_granted_at = models.DateTimeField(null=True, blank=True)
    premium_payment_source = models.CharField(max_length=50, choices=PAYMENT_SOURCE_CHOICES, null=True, blank=True)
    premium_granted_by = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name="premium_grants"
    )
    premium_expiry_30d_notified = models.BooleanField(default=False)
    premium_expiry_7d_notified = models.BooleanField(default=False)

    created_on = models.DateTimeField(auto_now_add=True)
    modified_on = models.DateTimeField(auto_now=True)

    def is_premium_active(self):
        from django.utils import timezone

        return self.is_premium and (self.premium_expires_at is None or self.premium_expires_at > timezone.now())

    def __str__(self):
        return f"Profile for {self.user.username}"

    def save(self, *args, **kwargs):
        # check whether settings that completeness results depend on have changed
        orig = UserProfile.objects.get(pk=self.pk) if self.pk else None
        super().save(*args, **kwargs)
        if orig is None:
            return

        from activities.utils import completeness_cache

        lift_types_changed = orig.excluded_lift_types != self.excluded_lift_types
        season_start_changed = (orig.season_start_month, orig.season_start_day) != (
            self.season_start_month,
            self.season_start_day,
        )
        if lift_types_changed or season_start_changed:
            completeness_cache.bump(self.user_id)

        if lift_types_changed:
            logger.info(
                f"User {self.user_id} changed excluded_lift_types from {orig.excluded_lift_types} to {self.excluded_lift_types}"
            )
            from activities.tasks import recalculate_completeness_task, reassign_badges_task

            # After the commit, so that a worker reads the new setting; robust, so an unreachable broker doesn't fail
            user_id = self.user_id
            transaction.on_commit(lambda: recalculate_completeness_task.delay(user_id), robust=True)
            transaction.on_commit(lambda: reassign_badges_task.delay(user_id), robust=True)


class DataDownload(models.Model):
    """A user's prepared data download, at most one per user (ADR-0017). Rules: core/data_download.py."""

    class Status(models.TextChoices):
        WAITING = "waiting", "Waiting"
        READY = "ready", "Ready"
        FAILED = "failed", "Failed"
        TOO_LARGE = "too_large", "Too large"

    # The database deletes the row with the user too (migration), also for a release that doesn't know this table
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="data_download")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.WAITING)
    requested_on = models.DateTimeField()
    expires_on = models.DateTimeField(null=True, blank=True)  # empty until ready

    def __str__(self):
        return f"Data download {self.pk} ({self.status})"


class DataDownloadPart(models.Model):
    """One ZIP of a prepared download."""

    # Only the database deletes the parts: Django would load their data on the admin's page for deleting a user.
    # No index of its own: the unique constraint starts with it
    download = models.ForeignKey(DataDownload, on_delete=models.DO_NOTHING, related_name="parts", db_index=False)
    number = models.PositiveIntegerField()  # from 1
    data = models.BinaryField()  # defer("data") in lists
    size_bytes = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["download", "number"], name="datadownloadpart_unique_number"),
        ]

    def __str__(self):
        return f"Part {self.number} of data download {self.download_id}"
