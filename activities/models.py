from django.contrib.gis.db import models
from django.contrib.auth.models import User
from djmoney.models.fields import MoneyField
from osm.models import Aerialway, Piste, SkiArea, PisteSegment
from django.core.validators import MinValueValidator, MaxValueValidator
from django.utils import timezone


class Trip(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    name = models.CharField(max_length=200)
    auto_name = models.CharField(max_length=200, blank=True)
    name_modified = models.BooleanField(default=False, help_text="True if user has manually changed the name")
    start_date = models.DateField()
    end_date = models.DateField()
    created_on = models.DateTimeField(auto_now_add=True)
    modified_on = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-start_date"]
        indexes = [
            models.Index(fields=["user", "-start_date"], name="trip_user_start_date_idx"),
        ]

    def __str__(self):
        return f"{self.name}"

    @property
    def duration_days(self):
        return (self.end_date - self.start_date).days + 1

    @property
    def num_activities(self):
        return self.activities.count()


class Activity(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    geom = models.LineStringField(null=True)
    summary_polyline = models.TextField(null=True)
    polyline = models.TextField(null=True)
    file_id = models.PositiveBigIntegerField(null=True)
    strava_id = models.PositiveBigIntegerField(null=True, unique=True)
    type = models.CharField(max_length=255, null=True)
    timestamp = models.DateTimeField()
    start_time = models.DateTimeField()
    timezone = models.CharField(
        max_length=100, null=True, blank=True, help_text="IANA timezone name (e.g., Europe/Zurich)"
    )
    total_elapsed_time = models.DurationField()
    total_timer_time = models.DurationField()
    total_distance = models.FloatField()
    start_position = models.PointField()
    sport_profile_name = models.CharField(max_length=255)
    avg_speed = models.FloatField(null=True)
    max_speed = models.FloatField(null=True)
    total_calories = models.FloatField(null=True)
    total_ascent = models.FloatField(null=True)
    total_descent = models.FloatField(null=True)
    first_lap_index = models.PositiveIntegerField(null=True)
    avg_heart_rate = models.PositiveIntegerField(null=True)
    max_heart_rate = models.PositiveIntegerField(null=True)
    num_laps = models.PositiveIntegerField(null=True)
    num_lift_rides = models.PositiveIntegerField(null=True)
    created_on = models.DateTimeField(auto_now_add=True)
    modified_on = models.DateTimeField(auto_now=True)
    processed_on = models.DateTimeField(null=True)
    processing_time = models.DurationField(null=True)
    version = models.PositiveIntegerField(default=1)
    device_name = models.CharField(max_length=255, null=True)
    manually_modified = models.BooleanField(
        default=False, help_text="True if user has manually added/edited lift rides"
    )
    strava_description_updated = models.BooleanField(
        default=False, help_text="True if Strava description has been updated with lift rides"
    )

    ski_area = models.ForeignKey(SkiArea, on_delete=models.PROTECT, null=True)
    trip = models.ForeignKey("Trip", on_delete=models.SET_NULL, null=True, blank=True, related_name="activities")

    cost = MoneyField(max_digits=10, decimal_places=2, default_currency="CHF", null=True)
    value = MoneyField(max_digits=10, decimal_places=2, default_currency="CHF", null=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "-timestamp"], name="activity_user_timestamp_idx"),
            models.Index(fields=["ski_area", "-timestamp"], name="activity_skiarea_timestamp_idx"),
            models.Index(fields=["user", "ski_area"], name="activity_user_skiarea_idx"),
        ]

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        # The values before any change, so badges can be refreshed for both
        for name in ("ski_area_id", "start_time", "timezone"):
            if name in field_names:
                setattr(instance, f"_loaded_{name}", getattr(instance, name))
        return instance

    def __str__(self):
        return f"{self.name}"

    def get_strava_url(self):
        return f"https://www.strava.com/activities/{self.strava_id}" if self.strava_id else None

    def get_num_lift_rides(self):
        return sum(lap.lift_rides.count() for lap in self.laps.all())

    def set_num_lift_rides(self):
        self.num_lift_rides = self.get_num_lift_rides()
        self.save()

    def has_valid_season_pass(self):
        """Check if this activity is covered by a valid season pass."""
        return self.get_valid_season_pass() is not None

    def get_valid_season_pass(self):
        """Get the valid season pass for this activity if one exists."""
        from cost.models import user_season_passes

        return next((p for p in user_season_passes(self.user) if p.covers(self)), None)


class ActivitySource(models.Model):
    """Where an activity's data came from (Strava, an uploaded file, ...)."""

    class Provider(models.TextChoices):
        STRAVA = "strava", "Strava"
        FILE = "file", "File"
        POLAR = "polar", "Polar"

    activity = models.ForeignKey(Activity, on_delete=models.CASCADE, related_name="sources")
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    provider = models.CharField(max_length=16, choices=Provider.choices)
    external_id = models.CharField(max_length=64)
    canonical = models.BooleanField(default=False)
    imported_on = models.DateTimeField(default=timezone.now)
    last_synced_on = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "provider", "external_id"], name="activitysource_unique_external"),
            models.UniqueConstraint(
                fields=["activity"], condition=models.Q(canonical=True), name="activitysource_one_canonical"
            ),
        ]

    def __str__(self):
        return f"{self.provider}:{self.external_id}"


class IgnoredSource(models.Model):
    """An import the user deleted. No importer brings it back until the user restores it (ADR-0009)."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="ignored_sources")
    provider = models.CharField(max_length=16, choices=ActivitySource.Provider.choices)
    external_id = models.CharField(max_length=64)
    ignored_on = models.DateTimeField(default=timezone.now)
    # Of the deleted day; empty where they aren't known
    start = models.DateTimeField(null=True, blank=True)
    end = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-ignored_on", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["user", "provider", "external_id"], name="ignoredsource_unique_external"),
        ]

    def __str__(self):
        return f"{self.provider} import ignored on {self.ignored_on:%Y-%m-%d}"


class PolarConnection(models.Model):
    """A user's connection to Polar (ADR-0019). Rules: activities/polar_link.py.

    Save changed fields only: a whole ``save()`` of an older copy would bring back a used refresh token.
    """

    # The database deletes the row with the user too (migration), also for a release that doesn't know this table
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="polar_connection")
    access_token = models.TextField()
    refresh_token = models.TextField()
    expires_at = models.DateTimeField()
    connected_on = models.DateTimeField(default=timezone.now)
    last_looked_on = models.DateTimeField(null=True, blank=True)
    history_from = models.DateField(null=True, blank=True)  # how far back the history is imported
    reconnect = models.BooleanField(default=False)  # Polar takes the refresh token no more
    tries = models.JSONField(default=dict, blank=True)  # recent sessions without a track

    def __str__(self):
        return f"Polar connection of user {self.user_id}"


class StoredTrack(models.Model):
    """The track of a source that has no file, kept so that the day can be processed again (ADR-0019)."""

    # Only the database deletes it, with its source: Django would load ``data`` on the admin's pages for deleting
    source = models.OneToOneField(ActivitySource, on_delete=models.DO_NOTHING, related_name="stored_track")
    data = models.BinaryField()  # defer("data") in lists
    avg_heart_rate = models.PositiveIntegerField(null=True, blank=True)
    max_heart_rate = models.PositiveIntegerField(null=True, blank=True)
    device_name = models.CharField(max_length=255, null=True, blank=True)
    sport_type = models.CharField(max_length=255, null=True, blank=True)

    def __str__(self):
        return f"Track of source {self.source_id}"


class UploadedFile(models.Model):
    """A file a user uploaded, stored gzipped so it can be reprocessed (ADR-0001 §2)."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        DONE = "done", "Done"
        ATTACHED = "attached", "Attached"
        FAILED = "failed", "Failed"

    user = models.ForeignKey(User, on_delete=models.CASCADE)
    sha256 = models.CharField(max_length=64)
    original_name = models.CharField(max_length=255)
    data = models.BinaryField()  # gzip; defer("data") in lists
    size_bytes = models.PositiveIntegerField()
    compressed_bytes = models.PositiveIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    error = models.CharField(max_length=200, blank=True)
    source = models.OneToOneField(
        ActivitySource, on_delete=models.CASCADE, null=True, blank=True, related_name="uploaded_file"
    )
    created_on = models.DateTimeField(auto_now_add=True)
    processed_on = models.DateTimeField(null=True, blank=True)
    # Bulk import (ADR-0013). Database defaults let the previous release insert rows during a rollout
    bulk = models.BooleanField(default=False, db_default=False)
    strava_id = models.BigIntegerField(null=True, blank=True)
    title = models.CharField(max_length=100, blank=True, default="", db_default="")
    sport_type = models.CharField(max_length=32, blank=True, default="", db_default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "sha256"], condition=~models.Q(status="failed"), name="uploadedfile_unique_user_sha"
            ),
        ]
        indexes = [models.Index(fields=["user", "-created_on"], name="uploadedfile_user_created_idx")]

    def __str__(self):
        return f"{self.original_name} ({self.status})"


class Lap(models.Model):
    activity = models.ForeignKey(Activity, on_delete=models.CASCADE, related_name="laps")
    geom = models.LineStringField(null=True)
    lap_index = models.PositiveIntegerField(null=True)
    start_index_stream = models.PositiveIntegerField(null=True)
    end_index_stream = models.PositiveIntegerField(null=True)
    timestamp = models.DateTimeField()
    start_time = models.DateTimeField()
    end_time = models.DateTimeField(null=True)
    start_position = models.PointField()
    end_position = models.PointField()
    total_elapsed_time = models.DurationField()
    total_timer_time = models.DurationField()
    total_distance = models.FloatField()
    avg_speed = models.FloatField(null=True)
    max_speed = models.FloatField(null=True)
    min_altitude = models.FloatField(null=True)
    max_altitude = models.FloatField(null=True)
    total_calories = models.FloatField(null=True)
    total_ascent = models.FloatField(null=True)
    total_descent = models.FloatField(null=True)
    avg_heart_rate = models.PositiveIntegerField(null=True)
    max_heart_rate = models.PositiveIntegerField(null=True)
    lift_rides = models.ManyToManyField(Aerialway, through="LiftRide")

    class Meta:
        unique_together = ("activity", "lap_index")


class Record(models.Model):
    lap = models.ForeignKey(Lap, on_delete=models.CASCADE)
    timestamp = models.DateTimeField()
    position = models.PointField()
    # position_lat = models.DecimalField(max_digits=10, decimal_places=6)
    # position_long = models.DecimalField(max_digits=10, decimal_places=6)
    distance = models.FloatField(null=True)
    enhanced_speed = models.FloatField(null=True)
    enhanced_altitude = models.FloatField(null=True)
    heart_rate = models.PositiveIntegerField(null=True)


class LiftRide(models.Model):
    lap = models.ForeignKey(Lap, on_delete=models.CASCADE)
    aerialway = models.ForeignKey(Aerialway, on_delete=models.PROTECT)
    uphill = models.BooleanField(null=True)
    timestamp = models.DateTimeField()


class PisteRide(models.Model):
    lap = models.ForeignKey(Lap, on_delete=models.CASCADE)
    piste = models.ForeignKey(Piste, on_delete=models.PROTECT)
    timestamp = models.DateTimeField()


class RideCorrection(models.Model):
    """One manual ride edit, kept for parser analysis and never re-applied (ADR-0011)."""

    class Kind(models.TextChoices):
        LIFT_ADD = "lift_add", "Lift ride added"
        LIFT_DELETE = "lift_delete", "Lift ride deleted"
        LIFT_EDIT = "lift_edit", "Lift ride edited"
        PISTE_DELETE = "piste_delete", "Piste ride deleted"
        PISTE_ADD = "piste_add", "Piste ride added"
        PISTE_EDIT = "piste_edit", "Piste ride edited"

    activity = models.ForeignKey(Activity, on_delete=models.CASCADE, related_name="corrections")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    # Not a foreign key: a re-parse deletes the ride
    ride_id = models.PositiveBigIntegerField()
    before = models.JSONField(null=True)
    after = models.JSONField(null=True)
    activity_version = models.PositiveIntegerField()
    parsed_on = models.DateTimeField(null=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    def __str__(self):
        return f"{self.kind} on activity {self.activity_id}"


class Badge(models.Model):
    RARITY_CHOICES = [
        ("bronze", "Bronze"),
        ("silver", "Silver"),
        ("gold", "Gold"),
        ("platinum", "Platinum"),
        ("legendary", "Legendary"),
    ]

    RARITY_ORDER = {
        "bronze": 1,
        "silver": 2,
        "gold": 3,
        "platinum": 4,
        "legendary": 5,
    }

    natural_key = models.CharField(max_length=100, unique=True)
    name = models.CharField(max_length=100)
    description = models.TextField()
    icon = models.CharField(max_length=100, null=True, default="fa-solid fa-medal")
    rarity = models.CharField(max_length=20, choices=RARITY_CHOICES, default="bronze")
    sort_key = models.CharField(max_length=100, null=True, blank=True)
    created_on = models.DateTimeField(auto_now_add=True)
    modified_on = models.DateTimeField(auto_now=True)

    @property
    def rarity_order(self):
        """Get numeric order for rarity to enable proper sorting."""
        return self.RARITY_ORDER.get(self.rarity, 0)

    def __str__(self):
        return f"{self.name} ({self.natural_key})"

    @classmethod
    def get_by_natural_key(cls, natural_key):
        return cls.objects.get(natural_key=natural_key)


class ActivityBadge(models.Model):
    activity = models.ForeignKey(Activity, on_delete=models.CASCADE, related_name="badges")
    badge = models.ForeignKey(Badge, on_delete=models.CASCADE)
    achieved_on = models.DateTimeField(null=True)
    created_on = models.DateTimeField(auto_now_add=True)
    modified_on = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("activity", "badge")

    def __str__(self):
        return f"{self.activity} - {self.badge}"


class ActivityPisteSegment(models.Model):
    activity = models.ForeignKey(Activity, on_delete=models.CASCADE, related_name="piste_segments")
    piste_segment = models.ForeignKey(PisteSegment, on_delete=models.PROTECT)  # TODO: Cascade or protect?
    created_on = models.DateTimeField(auto_now_add=True)
    modified_on = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("activity", "piste_segment")

    def __str__(self):
        return f"{self.activity} - {self.piste_segment}"


class StravaSyncSettings(models.Model):
    """
    Single row with global toggles for sync methods + scheduling.
    """

    # Singleton-ish: keep one row; enforce in admin/migrations or via get_solo()
    enable_scheduled_sync = models.BooleanField(default=False)
    schedule_every_minutes = models.PositiveIntegerField(
        default=15,
        validators=[MinValueValidator(5), MaxValueValidator(1440)],
        help_text="Minutes between scheduled syncs (5–1440). Checked every 5 minutes, so it rounds up to a multiple of 5.",
    )

    enable_webhook_sync = models.BooleanField(default=False)

    # Webhook verification/secret material
    webhook_verify_token = models.CharField(
        max_length=64, blank=True, help_text="Used to verify Strava webhook challenge (GET)."
    )
    webhook_signing_secret = models.CharField(
        max_length=128, blank=True, help_text="Used to verify X-Strava-Signature HMAC (POST)."
    )

    updated_at = models.DateTimeField(auto_now=True)

    # Scheduled sync dispatch status (written by activities.tasks.run_scheduled_strava_sync). This tracks whether
    # the per-user sync tasks were queued, not whether each user's sync then succeeded.
    last_run_at = models.DateTimeField(null=True, blank=True, verbose_name="Last dispatch started")
    last_success_at = models.DateTimeField(
        null=True, blank=True, verbose_name="Last dispatch completed", help_text="All per-user syncs were queued."
    )
    last_users_queued = models.PositiveIntegerField(default=0, verbose_name="Users queued in last dispatch")
    consecutive_failures = models.PositiveIntegerField(
        default=0, verbose_name="Consecutive dispatch failures", help_text="Failures to queue the per-user syncs."
    )
    last_error = models.TextField(blank=True, verbose_name="Last dispatch error")

    def __str__(self):
        return "Strava Sync Settings"

    class Meta:
        verbose_name = "Strava Sync Settings"
        verbose_name_plural = "Strava Sync Settings"


class ActivityParserProfile(models.Model):
    activity = models.ForeignKey(Activity, on_delete=models.CASCADE, related_name="parser_profiles")
    version = models.PositiveIntegerField(default=1)
    operation = models.CharField(max_length=200)
    call_count = models.PositiveIntegerField()
    total_time = models.FloatField(help_text="Total time in seconds")
    avg_time = models.FloatField(help_text="Average time per call in seconds")
    max_time = models.FloatField(help_text="Maximum time for a single call in seconds")
    min_time = models.FloatField(help_text="Minimum time for a single call in seconds")
    created_on = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("activity", "operation", "version")

    def __str__(self):
        return f"{self.activity} - {self.operation}"
