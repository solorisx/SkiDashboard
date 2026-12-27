"""Delete everybody's data of Polar if the agreement ends (ADR-0020). Steps: docs/dev-guide.md, "Polar"."""

from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError

from activities import polar_history, polar_sync, source_removal
from activities.models import ActivitySource, IgnoredSource, PolarConnection
from activities.source_removal import POLAR


class Command(BaseCommand):
    help = "Count what there is of Polar; with --apply delete it for all users."

    def add_arguments(self, parser):
        parser.add_argument("provider", choices=[POLAR])
        parser.add_argument("--apply", action="store_true", help="Delete it. Safe to run again.")

    def handle(self, *args, **options):
        counts = {
            "Connections": PolarConnection.objects.count(),
            "Days": source_removal.days_of(POLAR).count(),
            "Attached copies": ActivitySource.objects.filter(provider=POLAR, canonical=False).count(),
            "Deleted days noted": IgnoredSource.objects.filter(provider=POLAR).count(),
        }
        for label, number in counts.items():
            self.stdout.write(f"{label}: {number}")
        if not options["apply"]:
            self.stdout.write("Nothing was changed. --apply deletes all of it.")
            return
        left = self.apply()
        if left:
            raise CommandError(f"Not removed for {left} user(s), mostly because an import was running. Run it again.")
        self.stdout.write("All of it was deleted.")

    def apply(self):
        """Returns for how many users it failed."""
        cache.delete_many([polar_sync.PAUSE_KEY, polar_history.CHAIN_KEY, polar_history.LAST_KEY])
        connected = set(PolarConnection.objects.values_list("user_id", flat=True))
        # First of all, so that no look writes any more: it checks its connection under the import lock
        for user_id in sorted(connected):
            self.attempt(source_removal.forget_polar, user_id)

        users = set(ActivitySource.objects.filter(provider=POLAR).values_list("user_id", flat=True))
        users |= set(IgnoredSource.objects.filter(provider=POLAR).values_list("user_id", flat=True))
        # Also the connected without a day: a look may still be writing the first one
        left, removed = sorted(users | connected), {}
        for _ in range(2):
            busy = []
            for user_id in left:
                done, result = self.attempt(source_removal.remove, user_id, POLAR, everything=True)
                if not done:
                    busy.append(user_id)
                elif result:
                    removed[user_id] = result
            left = busy

        # The files last, also those that an earlier run has left
        for user_id in source_removal.waiting_files().values_list("user_id", flat=True).distinct():
            removed.setdefault(user_id, source_removal.Removed(user_id))
        for result in removed.values():
            self.attempt(source_removal.bring_back, result)
        return len(left)

    def attempt(self, step, *args, **kwargs):
        """Run ``step``. Returns whether it succeeded, and its result: one user's failure doesn't stop the others."""
        try:
            return True, step(*args, **kwargs)
        except Exception as exc:
            self.stderr.write(f"A step failed: {type(exc).__name__}")
            return False, None
