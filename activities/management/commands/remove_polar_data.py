"""Take all of Polar's data out if the agreement ends (ADR-0019). Steps: docs/dev-guide.md, "Polar"."""

from django.core.management.base import BaseCommand, CommandError

from activities import polar_removal


class Command(BaseCommand):
    help = "Count what there is of Polar; with --apply delete it, with --rebuild bring back days with another copy."

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--apply", action="store_true", help="Delete all of Polar's data. Safe to run again.")
        group.add_argument("--rebuild", action="store_true", help="Import the removed days from a file or Strava.")

    def handle(self, *args, **options):
        if options["rebuild"]:
            return self.rebuild()
        self.show(polar_removal.counts())
        if not options["apply"]:
            self.stdout.write("Nothing was changed. --apply deletes all of it.")
            return
        left = polar_removal.remove()
        if left:
            raise CommandError(f"Not removed for {left} user(s), mostly because an import was running. Run it again.")
        self.stdout.write("All of it was deleted.")

    def rebuild(self):
        result = polar_removal.rebuild()
        self.show(
            {
                "Files left": result.files_left,
                "Files that could not be read, in this run": result.files_failed,
                "Strava days left": result.days_left,
                "  of users without Strava": result.days_without_strava,
            }
        )
        if result.stopped:
            self.stdout.write("Stopped at Strava's limit. Run it again later.")

    def show(self, numbers):
        for label, number in numbers.items():
            self.stdout.write(f"{label}: {number}")
