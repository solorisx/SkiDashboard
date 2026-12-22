"""Cache a user's ski days from Strava, for ``compare_parse --strava-cache``.

This is the only step of a comparison that goes online. The files hold GPS tracks, so the command prints counts
only and logs nothing.
"""

import logging
import os
import time
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from activities.sport_types import is_imported_type
from activities.strava_cache import cache_path, is_inside_project, write_payload
from activities.strava_interface import fetch_raw_activity, get_access_token, load_activities
from activities.strava_quota import is_rate_limited, mark_exhausted, worker_defer_seconds


class Stop(Exception):
    """The Strava rate limit leaves no room."""


class Command(BaseCommand):
    help = "Save the raw Strava JSON of a user's ski days to a local directory. Only reads from Strava."

    def add_arguments(self, parser):
        parser.add_argument("directory", help="Where to write <strava_id>.json, outside the project")
        parser.add_argument("--user", type=int, required=True, help="User id")
        parser.add_argument("--after", type=date.fromisoformat, help="Only activities after this date (YYYY-MM-DD)")
        parser.add_argument("--wait", action="store_true", help="Sleep through the rate limit instead of stopping")

    def handle(self, *args, **options):
        directory = Path(options["directory"]).resolve()
        if is_inside_project(directory):
            raise CommandError("The files hold personal data: choose a directory outside the project")
        previous = logging.root.manager.disable
        logging.disable(logging.CRITICAL)  # the token code logs user names
        try:
            self.fetch(directory, options)
        finally:
            logging.disable(previous)

    def fetch(self, directory, options):
        user = get_user_model().objects.filter(pk=options["user"]).first()
        if user is None:
            raise CommandError("No such user")
        try:
            get_access_token(user)  # before anything is written
        except Exception as exc:
            # The type only: the message names the user
            raise CommandError(f"No usable Strava token for this user: {type(exc).__name__}")
        try:
            if not directory.is_dir():  # an existing directory keeps its permissions
                directory.mkdir(mode=0o700, parents=True)
                os.chmod(directory, 0o700)
        except OSError as exc:
            raise CommandError(f"Cannot use the directory: {type(exc).__name__}")

        counts, errors = Counter(), Counter()
        try:
            for strava_id in self.ski_days(user, options):
                path = cache_path(directory, strava_id)
                if path.exists():
                    counts["already there"] += 1
                    continue
                self.make_room(options["wait"])
                try:
                    write_payload(path, fetch_raw_activity(user, strava_id))
                except Exception as exc:
                    if is_rate_limited(exc):
                        raise
                    errors[type(exc).__name__] += 1
                else:
                    counts["fetched"] += 1
        except Stop:
            self.stdout.write("Stopped at the rate limit: run again later, or with --wait")
        except Exception as exc:
            if not is_rate_limited(exc):
                raise CommandError(f"Listing the activities failed: {type(exc).__name__}")
            mark_exhausted()
            self.stdout.write("Stopped: Strava refused with a rate limit. Run again later")

        self.stdout.write(
            f"fetched {counts['fetched']}, already there {counts['already there']}, failed {sum(errors.values())}"
        )
        if errors:
            self.stdout.write(f"Failures by type: {dict(errors)}")

    def ski_days(self, user, options):
        self.make_room(options["wait"])
        after = options["after"]
        if after is not None:
            after = datetime(after.year, after.month, after.day, tzinfo=timezone.utc)
        return [activity.id for activity in load_activities(user, after=after) if is_imported_type(activity.type)]

    def make_room(self, wait):
        while (seconds := worker_defer_seconds()) is not None:
            if not wait:
                raise Stop
            time.sleep(seconds)
