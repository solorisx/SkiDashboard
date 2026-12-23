from django.core.management.base import BaseCommand

from activities.tasks import recompute_activity_segments_task
from osm.models import Piste
from osm.osm_segments import mark_outdated_pistes, update_piste_segments


class Command(BaseCommand):
    help = "Update pistes whose geometry no longer matches their OSM way, and the activities that use them"

    def add_arguments(self, parser):
        parser.add_argument("--osm-id", type=int, help="Limit to the piste with this OSM way id")

    def handle(self, *args, **options):
        osm_id = options["osm_id"]
        pistes = Piste.objects.all()
        if osm_id is not None:
            pistes = pistes.filter(way__osm_id=osm_id)
            if not pistes.exists():
                self.stdout.write(f"No piste with OSM way id {osm_id}")
                return

        marked = mark_outdated_pistes(pistes)
        self.stdout.write(f"{marked} piste(s) marked as outdated")

        affected_ids = update_piste_segments(osm_id, build_missing=osm_id is not None)
        if affected_ids:
            recompute_activity_segments_task.delay(sorted(affected_ids))
        self.stdout.write(f"{len(affected_ids)} activity(ies) queued for recompute")
