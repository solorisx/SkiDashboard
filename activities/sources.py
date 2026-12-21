from django.utils import timezone

from activities.models import Activity, ActivitySource


def backfill_strava_sources(activity_model, source_model, batch_size=1000):
    """Create a canonical ``strava`` source for every activity that has a ``strava_id`` but no strava source.

    Takes the models as arguments so migrations can pass historical models. Idempotent: the filter excludes
    activities that already have a strava source. Batches re-query the filter instead of using OFFSET.
    Returns the number of sources created.
    """
    created = 0
    while True:
        batch = list(
            activity_model.objects.filter(strava_id__isnull=False)
            .exclude(sources__provider="strava")
            .order_by("id")[:batch_size]
        )
        if not batch:
            return created
        source_model.objects.bulk_create(
            [
                source_model(
                    activity=activity,
                    user_id=activity.user_id,
                    provider="strava",
                    external_id=str(activity.strava_id),
                    canonical=True,
                    imported_on=activity.created_on,
                    last_synced_on=activity.processed_on,
                )
                for activity in batch
            ]
        )
        created += len(batch)


def count_missing_strava_sources(activity_model):
    return activity_model.objects.filter(strava_id__isnull=False).exclude(sources__provider="strava").count()


def ensure_source(activity: Activity, provider: str, external_id: str, canonical: bool = False) -> ActivitySource:
    """Get or create the source row for ``(activity, provider, external_id)``.

    Always refreshes ``user`` and ``last_synced_on``. ``canonical=True`` only takes effect when the activity has
    no canonical source yet; an existing canonical source is never demoted.
    """
    source = ActivitySource.objects.filter(activity=activity, provider=provider, external_id=external_id).first()
    if source is None:
        source = ActivitySource(activity=activity, provider=provider, external_id=external_id)
    source.user = activity.user
    source.last_synced_on = timezone.now()
    if canonical and not source.canonical:
        source.canonical = not ActivitySource.objects.filter(activity=activity, canonical=True).exists()
    source.save()
    return source
