from datetime import datetime, timedelta
from typing import Optional

from allauth.account.models import EmailAddress
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from activities.models import Activity, ActivitySource, IgnoredSource, UploadedFile


def unconfirmed_users():
    """Ids of users who never signed in and have an address with none confirmed: nothing is imported for them."""
    unused = EmailAddress.objects.filter(user__last_login=None)
    return unused.exclude(user__emailaddress__verified=True).values("user_id")


def _missing_strava_sources(activity_model):
    """Activities with a strava_id, no strava source and no canonical source of any provider."""
    return (
        activity_model.objects.filter(strava_id__isnull=False)
        .exclude(sources__provider="strava")
        .exclude(sources__canonical=True)
    )


def backfill_strava_sources(activity_model, source_model, batch_size=1000):
    """Create a canonical ``strava`` source for every activity that has a ``strava_id`` but no strava source and
    no canonical source of any provider.

    Takes the models as arguments so migrations can pass historical models. Idempotent: the filter excludes
    activities that already have a strava source. Batches re-query the filter instead of using OFFSET.
    Returns the number of sources created.
    """
    created = 0
    while True:
        batch = list(_missing_strava_sources(activity_model).order_by("id")[:batch_size])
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
    return _missing_strava_sources(activity_model).count()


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


def find_strava_import(user, strava_id) -> Optional[Activity]:
    """The user's activity that already holds Strava activity ``strava_id``, as its canonical data or attached to it.

    ``user`` may be a user or a user id.
    """
    activity = Activity.objects.filter(user=user, strava_id=strava_id).first()
    if activity is not None:
        return activity
    source = (
        ActivitySource.objects.filter(
            user=user,
            activity__user=user,
            provider=ActivitySource.Provider.STRAVA,
            external_id=str(strava_id),
        )
        .select_related("activity")
        .first()
    )
    return source.activity if source is not None else None


def find_strava_imports(user, strava_ids) -> dict[str, bool]:
    """``find_strava_import`` for many ids in two queries.

    Maps each id the user already holds, as a string, to that activity's ``manually_modified``.
    """
    external_ids = [str(strava_id) for strava_id in strava_ids]
    found = {
        external_id: modified
        for external_id, modified in ActivitySource.objects.filter(
            user=user,
            activity__user=user,
            provider=ActivitySource.Provider.STRAVA,
            external_id__in=external_ids,
        ).values_list("external_id", "activity__manually_modified")
    }
    # An activity's own strava_id wins over an attached source
    for strava_id, modified in Activity.objects.filter(user=user, strava_id__in=strava_ids).values_list(
        "strava_id", "manually_modified"
    ):
        found[str(strava_id)] = modified
    return found


@transaction.atomic
def delete_strava_import(user, strava_id) -> int:
    """Remove Strava activity ``strava_id`` from the user's data and return the number of rows deleted.

    An activity imported from Strava is deleted. An activity the Strava data is only attached to stays and loses
    just that source; the id is kept for a later ``ignore_day``, on one of its uploaded files or, when none
    is free, on an id note: a failed ``UploadedFile`` without data or ``processed_on``. Takes the user's import lock,
    so it cannot run beside an import of the same id.
    """
    lock_user_imports(user.id)
    _lock_strava_activities(user, strava_id)
    sources = ActivitySource.objects.filter(
        user=user, provider=ActivitySource.Provider.STRAVA, external_id=str(strava_id), canonical=False
    )
    source = sources.first()
    if source is not None:
        upload = UploadedFile.objects.filter(source__activity=source.activity_id, strava_id__isnull=True)
        upload = upload.order_by("pk").values_list("pk", flat=True).first()
        if upload is not None:
            UploadedFile.objects.filter(pk=upload).update(strava_id=strava_id)
        else:
            sha256 = _file_checksums(activity_id=source.activity_id).first()
            if sha256 is not None:
                _write_id_note(user.id, sha256, strava_id)
    attached, _ = sources.delete()
    days = Activity.objects.filter(user=user, strava_id=strava_id)
    # A day that goes takes the notes of its files with it
    delete_failed_uploads(user=user, sha256__in=_file_checksums(activity__in=days), compressed_bytes=0)
    deleted, _ = days.delete()
    return attached + deleted


def _lock_strava_activities(user, strava_id) -> None:
    """Lock the activities that hold ``strava_id`` before their rides, as a ride edit does, so the two cannot
    deadlock.
    """
    attached = ActivitySource.objects.filter(
        user=user, provider=ActivitySource.Provider.STRAVA, external_id=str(strava_id)
    ).values("activity_id")
    rows = Activity.objects.select_for_update().filter(Q(strava_id=strava_id) | Q(pk__in=attached), user=user)
    list(rows.order_by("pk").values_list("pk", flat=True))


def _file_checksums(**filters):
    """The checksums of the ``file`` sources that match, oldest first."""
    files = ActivitySource.objects.filter(provider=ActivitySource.Provider.FILE, **filters)
    return files.order_by("pk").values_list("external_id", flat=True)


def _write_id_note(user_id: int, sha256: str, strava_id) -> None:
    """Keep ``strava_id`` with the file ``sha256``, unless a row has both already."""
    if UploadedFile.objects.filter(user_id=user_id, sha256=sha256, strava_id=strava_id).exists():
        return
    UploadedFile.objects.create(
        user_id=user_id,
        sha256=sha256,
        data=b"",
        size_bytes=0,
        compressed_bytes=0,
        status=UploadedFile.Status.FAILED,
        bulk=True,
        strava_id=strava_id,
    )


def move_file_ids(upload: UploadedFile, source: ActivitySource) -> None:
    """Before ``upload`` and its ``file`` source are removed: keep the Strava ids of the row and of its notes with
    another file of the activity, if one stays. Call under the user's import lock.
    """
    sha256 = _file_checksums(activity_id=source.activity_id).exclude(pk=source.pk).first()
    if sha256 is None:
        return
    notes = {"user_id": upload.user_id, "sha256": source.external_id, "compressed_bytes": 0}
    ids = set(UploadedFile.objects.filter(**notes).values_list("strava_id", flat=True)) | {upload.strava_id}
    for strava_id in ids - {None}:
        _write_id_note(upload.user_id, sha256, strava_id)
    delete_failed_uploads(**notes)


def delete_failed_uploads(**filters) -> None:
    """Delete the failed ``UploadedFile`` rows that match. Call inside ``transaction.atomic()``.

    A locked row is left and never waited for: an account deletion holds it and may be waiting for a lock of ours.
    """
    rows = UploadedFile.objects.select_for_update(skip_locked=True).filter(status=UploadedFile.Status.FAILED, **filters)
    UploadedFile.objects.filter(pk__in=list(rows.values_list("pk", flat=True))).delete()


def ignore_day(activity: Activity) -> None:
    """Record every Strava and Polar id ``activity`` holds, canonical or attached, with the day's start and end, so
    nothing imports it again by itself (ADR-0009, ADR-0019). Without such an id: one row for its oldest file.

    Also records the ids its uploaded files came with or were kept with, unless another activity holds them, and then
    deletes the notes of those files (failed rows with ``compressed_bytes`` 0, which no real file has).
    Call it before deleting the activity, in the same transaction and under ``lock_user_imports``.
    """
    ids = set(activity.sources.filter(provider=ActivitySource.Provider.STRAVA).values_list("external_id", flat=True))
    if activity.strava_id is not None:
        ids.add(str(activity.strava_id))
    checksums = _file_checksums(activity=activity)
    file_ids = {
        str(strava_id)
        for strava_id in UploadedFile.objects.filter(
            user_id=activity.user_id, sha256__in=checksums, strava_id__isnull=False
        ).values_list("strava_id", flat=True)
    } - ids
    # What is left is not held by this activity, so a hit is another one's: never both imported and ignored
    ids |= file_ids - set(find_strava_imports(activity.user_id, file_ids))
    polar = activity.sources.filter(provider=ActivitySource.Provider.POLAR).values_list("external_id", flat=True)
    keys = [(ActivitySource.Provider.STRAVA, i) for i in ids] + [(ActivitySource.Provider.POLAR, i) for i in polar]
    keys = keys or [(ActivitySource.Provider.FILE, sha256) for sha256 in checksums[:1]]
    IgnoredSource.objects.bulk_create(
        [
            IgnoredSource(
                user_id=activity.user_id,
                provider=provider,
                external_id=external_id,
                start=activity.start_time,
                end=activity.start_time + activity.total_elapsed_time,
            )
            for provider, external_id in keys
        ],
        update_conflicts=True,
        unique_fields=["user", "provider", "external_id"],
        update_fields=["ignored_on", "start", "end"],
    )
    delete_failed_uploads(user_id=activity.user_id, sha256__in=checksums, compressed_bytes=0)


def is_ignored(user, provider: str, external_id) -> bool:
    """Whether the user deleted this import. ``user`` may be a user or a user id."""
    return IgnoredSource.objects.filter(user=user, provider=provider, external_id=str(external_id)).exists()


def ignored_external_ids(user, provider: str) -> set[str]:
    """All ids of ``provider`` the user deleted, for checking a whole listing at once."""
    return set(IgnoredSource.objects.filter(user=user, provider=provider).values_list("external_id", flat=True))


def is_deleted_day(user, start: datetime, end: datetime, since: Optional[datetime] = None) -> bool:
    """Whether one day the user deleted, from any provider, covers at least half of ``[start, end]``.

    Not half of the shorter span: a short deleted recording doesn't keep the whole day away. Days without times never
    match. ``since``: only days deleted after it. Takes no lock; look for an existing activity first, as a day can be here
    again.
    """
    rows = IgnoredSource.objects.filter(user=user, start__lt=end, end__gt=start)
    if since:
        rows = rows.filter(ignored_on__gt=since)
    rows = rows.values_list("start", "end")
    needed = (end - start) * MIN_OVERLAP_RATIO
    return end > start and any(min(end, until) - max(start, since) >= needed for since, until in rows)


def overlapping_ignored(user, start: datetime, end: datetime) -> list[int]:
    """The ids of the user's ignore rows that are the same day as ``[start, end]``, by the rule for activities."""
    rows = IgnoredSource.objects.filter(user=user, start__lt=end, end__gt=start).values_list("pk", "start", "end")
    return [pk for pk, since, until in rows if _shared(start, end, since, until)]


@transaction.atomic
def ignore_again_unless_imported(user_id: int, strava_id, ignored_on, span=None) -> None:
    """Put a restored Strava id back among the deleted ones, with its old date and its start and end (``span``, if
    known), unless the user holds it by now.

    Takes the user's import lock, so no import of the id can run beside it. Call with no lock held.
    """
    lock_user_imports(user_id)
    start, end = span or (None, None)
    if find_strava_import(user_id, strava_id) is None:
        IgnoredSource.objects.bulk_create(
            [
                IgnoredSource(
                    user_id=user_id,
                    provider=ActivitySource.Provider.STRAVA,
                    external_id=str(strava_id),
                    ignored_on=ignored_on,
                    start=start,
                    end=end,
                )
            ],
            ignore_conflicts=True,
        )


class ImportsRunning(Exception):
    """The user's import lock is taken."""


@transaction.atomic
def restore_ignored(user, pk: int) -> Optional[IgnoredSource]:
    """Remove the user's ignore row ``pk`` and return it; ``None`` when the user has no such row.

    Other rows of the same day lose their times, else they would still keep it away. They still block their own id.
    Never waits: raises ``ImportsRunning`` while the user's import lock is taken.
    """
    if not try_lock_user_imports(user.id):
        raise ImportsRunning
    ignored = IgnoredSource.objects.filter(user=user, pk=pk).first()
    if ignored is not None:
        IgnoredSource.objects.filter(pk=ignored.pk).delete()
        if ignored.start and ignored.end:
            same_day = overlapping_ignored(user, ignored.start, ignored.end)
            IgnoredSource.objects.filter(pk__in=same_day).update(start=None, end=None)
        from .polar_history import restored  # imports this module

        restored(user, ignored)
    return ignored


# First key of the two-key advisory lock; the second is the user id.
USER_IMPORT_LOCK_NAMESPACE = 0x53494D50  # "SIMP"
MIN_OVERLAP_RATIO = 0.5
# Activity.timestamp can differ from start_time, and a long recording may start well before the new span
OVERLAP_PREFILTER_MARGIN = timedelta(days=2)


def lock_user_imports(user_id: int) -> None:
    """Serialize imports of one user until the current transaction ends. Call inside ``transaction.atomic()``."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [USER_IMPORT_LOCK_NAMESPACE, user_id])


def try_lock_user_imports(user_id: int) -> bool:
    """``lock_user_imports`` without waiting: False when another transaction holds the lock."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", [USER_IMPORT_LOCK_NAMESPACE, user_id])
        return cursor.fetchone()[0]


def _shared(start: datetime, end: datetime, other_start: datetime, other_end: datetime) -> timedelta:
    """How much two spans share; zero if that is less than half of the shorter one, or one has no length."""
    shorter = min(end - start, other_end - other_start)
    shared = min(end, other_end) - max(start, other_start)
    return shared if shorter > timedelta(0) and shared >= shorter * MIN_OVERLAP_RATIO else timedelta(0)


def find_overlapping_activity(user, start: datetime, end: datetime, provider: str) -> Optional[Activity]:
    """The user's activity that a ``[start, end]`` import of ``provider`` duplicates (ADR-0001 §3).

    A match needs an intersection of at least half the shorter span; zero-length spans never match. The largest
    intersection wins, then the lowest id. A ``file`` or ``polar`` import also matches an activity that already has such
    a source, so one activity can hold several files or Polar sessions of a day. For ``strava``, activities with a
    ``strava_id`` are skipped, so one activity can hold several non-canonical Strava sources. Any other provider skips
    activities that already have a source of it.
    """
    candidates = Activity.objects.filter(user=user, timestamp__gte=start - OVERLAP_PREFILTER_MARGIN, timestamp__lte=end)
    if provider == ActivitySource.Provider.STRAVA:
        candidates = candidates.filter(strava_id__isnull=True)
    elif provider not in (ActivitySource.Provider.FILE, ActivitySource.Provider.POLAR):
        candidates = candidates.exclude(sources__provider=provider)

    best_id, best_overlap = None, timedelta(0)
    for pk, other_start, elapsed in candidates.order_by("pk").values_list("pk", "start_time", "total_elapsed_time"):
        overlap = _shared(start, end, other_start, other_start + elapsed)
        if overlap > best_overlap:
            best_id, best_overlap = pk, overlap
    return Activity.objects.get(pk=best_id) if best_id is not None else None
