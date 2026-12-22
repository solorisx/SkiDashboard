from django.core.management.base import BaseCommand
from osm.osm_segments import update_piste_segments
from osm.models import PisteSegment
from activities.models import Activity, ActivityPisteSegment
from activities.activity_parser import activities_without_lap_geometry, calc_ridden_segments
import logging

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Updates all piste segments, takes about 2 hours"

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Reset all piste segments")

    def handle(self, *args, **options):
        activities = []
        if options["reset"]:
            logger.info(f"Deleting all piste segments ({PisteSegment.objects.count()})")
            # Links that can't be recomputed stay, and so do their segments
            links = ActivityPisteSegment.objects.exclude(activity__in=activities_without_lap_geometry())
            # Evaluate before the segments are deleted, so the affected activities can be reprocessed afterwards
            activity_ids = links.values_list("activity", flat=True).distinct()
            activities = list(Activity.objects.filter(id__in=activity_ids))
            logger.info(f"Affected activities: {len(activities)}")
            links.delete()
            kept_ids = list(ActivityPisteSegment.objects.values_list("piste_segment_id", flat=True).distinct())
            PisteSegment.objects.exclude(id__in=kept_ids).delete()
            # Detached, so that their pistes are cut into segments again; matching ones are reused
            PisteSegment.piste.through.objects.filter(pistesegment_id__in=kept_ids).delete()

        logger.debug("Updating all piste segments")
        update_piste_segments()

        # Only segment assignments were invalidated, so rebuild those rather than re-importing from Strava,
        # which would overwrite manually modified activities
        for activity in activities:
            calc_ridden_segments(activity)
            logger.info(f"Recalculated piste segments for activity {activity.strava_id} after segment reset")

        logger.info(f"Updated all piste segments ({PisteSegment.objects.count()})")
