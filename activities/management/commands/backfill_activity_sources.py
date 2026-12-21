from django.core.management.base import BaseCommand

from activities.models import Activity, ActivitySource
from activities.sources import backfill_strava_sources, count_missing_strava_sources


class Command(BaseCommand):
    help = "Create a canonical strava ActivitySource for every activity with a strava_id and no strava source."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Only count; create nothing.")

    def handle(self, *args, **options):
        if options["dry_run"]:
            count = count_missing_strava_sources(Activity)
        else:
            count = backfill_strava_sources(Activity, ActivitySource)
        self.stdout.write(str(count))
