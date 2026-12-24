"""Create the synthetic demo account for browser tests and screenshots."""

import os
from dataclasses import replace
from datetime import date, datetime

from allauth.account.models import EmailAddress
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from activities.activity_parser import process_track
from activities.trips import recluster_user_trips
from core.management.commands.compare_parse import _isolated
from core.models import UserProfile
from cost.models import SeasonPass
from cost.tasks import recompute_activity_costs
from osm.models import Piste, SkiArea

EMAIL = "demo@slopelog.invalid"  # reserved domain: mail to it goes nowhere
THEME_EMAIL = "theme@slopelog.invalid"  # no days: for the browser test that changes account settings

# piste: number, grade. As in OSM, some have no number, others neither
SIGNS = {
    "Alpha Upper": ("12", "intermediate"),
    "Alpha Valley": ("3", "easy"),
    "Bravo Red": ("21", "intermediate"),
    "Bravo Blue": ("22", "easy"),
    "Charlie Side": ("", "advanced"),
    "Delta Nursery": ("", "novice"),
    "Foxtrot Run": ("1", "advanced"),
}


def _far(points):
    """Only the part of the "two_areas" day at Fictive Far."""
    from activities.tests.regression.resort import lonlat

    return [p for p in points if p.lon > lonlat(5500, 0)[0]]


def _nowhere(points):
    """The same day 111 km further north, outside every area."""
    return [replace(p, lat=p.lat + 1) for p in points]


# date, regression day, change to its points
DAYS = (
    (date(2025, 1, 18), "same_lift_twice", None),
    (date(2025, 2, 8), "tbar_laps", None),
    (date(2026, 1, 10), "gondola_and_chair", None),  # one new lift
    (date(2026, 1, 11), "same_lift_twice", None),  # nothing new
    (date(2026, 2, 14), "lift_without_stations", None),
    (date(2026, 3, 7), "two_areas", None),
    (date(2026, 3, 8), "two_areas", _far),  # completes Fictive Far
    (date(2026, 3, 14), "start_at_top", _nowhere),
)


class Command(BaseCommand):
    help = "Create the synthetic demo accounts and print their user ids. A second run changes nothing."

    def handle(self, *args, **options):
        if settings.ON_CLOUD:
            raise CommandError("Not on a cloud deployment: the fictional resort would be visible to everyone")
        password = os.environ.get("DEMO_PASSWORD")
        user = get_user_model().objects.filter(email=EMAIL).first()
        if user is None:
            if SkiArea.objects.exists():
                raise CommandError("Needs a database without ski areas")
            try:
                with _isolated(), transaction.atomic():
                    user = self.build()
            except Exception as exc:
                # The type only, as in compare_parse; _isolated() would otherwise leave no trace
                raise CommandError(f"Seeding failed: {type(exc).__name__}") from exc
        theme = get_user_model().objects.filter(email=THEME_EMAIL).first() or self.build_theme_account()
        for account in (user, theme):
            if password and not account.check_password(password):
                account.set_password(password)
                account.save(update_fields=["password"])
        self.stdout.write(f"{user.pk},{theme.pk}")

    def build_theme_account(self):
        """A second account, so that a test changing its settings changes nothing the other tests see."""
        with transaction.atomic():
            user = get_user_model().objects.create_user("theme", THEME_EMAIL)
            UserProfile.objects.create(user=user, profile_confirmed=True)
            EmailAddress.objects.create(user=user, email=THEME_EMAIL, verified=True, primary=True)
        return user

    def build(self):
        from activities.tests.regression.resort import build_resort
        from activities.tests.regression.tracks import START, day

        build_resort()
        for name, (ref, difficulty) in SIGNS.items():
            Piste.objects.filter(name=name).update(ref=ref, piste_difficulty=difficulty)
        user = get_user_model().objects.create_user("demo", EMAIL, first_name="Demo", last_name="Skier")
        UserProfile.objects.create(user=user, timezone="Europe/Zurich", profile_confirmed=True)
        EmailAddress.objects.create(user=user, email=EMAIL, verified=True, primary=True)
        for on, scenario, change in DAYS:
            track = day(scenario)
            shift = datetime.combine(on, START.timetz()) - START
            points = [replace(p, time=p.time + shift) for p in (change(track.points) if change else track.points)]
            process_track(
                user, replace(track, external_id=f"demo-{on}", points=points), notify=False, notify_admin=False
            )
        recluster_user_trips(user.pk)
        SeasonPass.objects.create(
            user=user,
            skiarea=SkiArea.objects.get(name="Fictive Peak"),
            valid_from=date(2025, 11, 1),
            valid_until=date(2026, 4, 30),
            price=600,
        )
        # The task that saving the pass queues is blocked here
        recompute_activity_costs(user.pk)
        return user
