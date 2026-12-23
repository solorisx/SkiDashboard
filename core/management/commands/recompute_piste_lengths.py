"""Recompute stored piste and segment lengths as geodesic metres."""

import math
from statistics import median

from django.core.management.base import BaseCommand

from activities.models import Activity
from activities.utils import completeness_cache
from osm import topology
from osm.geodesy import line_length_m
from osm.models import Piste, PisteSegment

BATCH_SIZE = 1000


def piste_length(piste):
    """The rule of Piste.save: only line pistes have a length."""
    if piste.geom and not piste.is_area():
        return line_length_m(piste.geom)
    return None


def segment_length(segment):
    """The rule of PisteSegment.save: without a geometry the stored value stays."""
    return line_length_m(segment.geom) if segment.geom else segment.length


def differs(old, new):
    if old is None or new is None:
        return old is not new
    return not math.isclose(old, new, abs_tol=1e-6)


class Command(BaseCommand):
    help = "Recompute Piste.length and PisteSegment.length as geodesic (WGS84) metres. Safe to run again."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Report what would change without writing.")

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        try:
            self.recompute("Pistes", Piste.objects.select_related("way"), piste_length, dry_run)
            self.recompute("Segments", PisteSegment.objects.all(), segment_length, dry_run)
        finally:
            if not dry_run:
                topology.bump_map()  # the length decides whether a piste is counted

        if not dry_run:
            user_ids = Activity.objects.order_by().values_list("user_id", flat=True).distinct()
            for user_id in user_ids:
                completeness_cache.bump(user_id)
            self.stdout.write(f"Cleared cached figures for {len(user_ids)} users")

    def recompute(self, label, queryset, new_length, dry_run):
        # bulk_update, not save(): only the length changes, so modified_on and segments stay as they are
        checked = changed = 0
        ratios = []
        batch = []
        for obj in queryset.order_by("pk").iterator(chunk_size=BATCH_SIZE):
            checked += 1
            old, new = obj.length, new_length(obj)
            if old is not None and new:
                ratios.append(old / new)
            if differs(old, new):
                changed += 1
                obj.length = new
                batch.append(obj)
            if len(batch) >= BATCH_SIZE:
                self.write(queryset.model, batch, dry_run)
                batch = []
        self.write(queryset.model, batch, dry_run)

        ratio = f"{median(ratios):.3f}" if ratios else "n/a"
        verb = "to change" if dry_run else "changed"
        self.stdout.write(f"{label}: {checked} checked, {changed} {verb}, median old/new ratio {ratio}")

    def write(self, model, batch, dry_run):
        if batch and not dry_run:
            model.objects.bulk_update(batch, ["length"])
