"""The pass networks that are kept in files (``osm.network_files``): check them, load them, and say what loading does.

``report`` loads inside a transaction, compares and rolls back. It holds locks meanwhile: not for the production
database. It prints counts only; with ``--names`` also who and what, for the terminal of whoever runs it.
"""

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from activities import area_badges
from activities.models import Activity, ActivityBadge
from api.base import Scope
from activities.utils.seasons import local_date
from cost.costing import compute_activity_cost
from cost.models import SeasonPass, user_season_passes
from cost.verdict import assign, pass_days, pass_verdict, ticket_prices
from osm import network_files
from osm.models import SkiArea, SkiAreaNetwork
from osm.same_areas import polygon_of


class Command(BaseCommand):
    help = "Check, load or report on the pass networks kept in files (osm/networks/*.toml)."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["check", "load", "report"])
        parser.add_argument("--user", type=int, help="report: only this user id")
        parser.add_argument("--names", action="store_true", help="report: with e-mail addresses and names")

    def handle(self, *args, action, user, names, **options):
        try:
            files = network_files.parse_all()
        except network_files.FileError as error:
            raise CommandError(str(error)) from error
        if not files:
            self.stdout.write("No network files.")
        elif action == "check":
            for file in files:
                self.check_file(file)
        elif action == "load":
            network_files.load()
        else:
            with transaction.atomic():
                try:
                    self.report(files, user, names)
                finally:
                    # Also drops what was to run after the commit
                    transaction.set_rollback(True)

    def check_file(self, file):
        self.stdout.write(f"{file.path.name}: {file.name}")
        try:
            planned = network_files.plan(file)
        except network_files.TwoNetworks as error:
            self.stdout.write(f"  {error}")
            return
        for area in planned.unknown:
            self.stdout.write(f"  unknown: {area.osm} {area.name}")
        twins = polygon_of({area_id for _, area_id in planned.without_outline})
        twin_names = dict(SkiArea.objects.filter(pk__in=twins.values()).values_list("pk", "osm_id"))
        for area, area_id in planned.without_outline:
            twin = twin_names.get(twins.get(area_id))
            self.stdout.write(f"  no outline: {area.osm} {area.name}" + (f", with one: {twin}" if twin else ""))
            # The stored rows of such an area stay as they are, whatever the file says
            for first, last, days in file.periods()[area.osm]:
                limit = "no limit" if days == network_files.NO_LIMIT else f"{days} days"
                self.stdout.write(f"    ignored: {first} to {last or 'open'}, {limit}")
        listed = {area.osm: area.name for area in file.areas}
        for osm, name in SkiArea.objects.filter(osm_id__in=listed).order_by("osm_id").values_list("osm_id", "name"):
            if name != listed[osm]:
                self.stdout.write(f"  name differs: {osm} is {name!r} here, {listed[osm]!r} in the file")
        if planned.network is None:
            self.stdout.write("  the network is to be created")
        areas = dict(SkiArea.objects.filter(pk__in=[c.area_id for c in planned.changes]).values_list("pk", "name"))
        for change in planned.changes:
            last = change.last or "open"
            self.stdout.write(f"  {change.action}: {areas[change.area_id]}, {change.first or 'open'} to {last}")
        self.stdout.write(f"  {len(planned.changes)} rows differ")

    def report(self, files, user_id, names):
        split = min(file.first_day for file in files)
        network_ids = set()
        for file in files:
            try:
                planned = network_files.plan(file)
            except network_files.TwoNetworks as error:
                self.stdout.write(str(error))
                continue
            if planned.network:
                network_ids.add(planned.network.pk)
            self.stdout.write(
                f"{file.path.name}: {len(planned.changes)} rows differ, {len(planned.unknown)} areas unknown, "
                f"{len(planned.without_outline)} without outline"
            )
        if user_id is None:
            holders = set(
                SeasonPass.objects.filter(skiarea_network_id__in=network_ids).values_list("user_id", flat=True)
            )
            for network_id in network_ids:
                holders |= set(self.held_badges(network_id).values_list("activity__user_id", flat=True))
        else:
            holders = {user_id}
        users = list(User.objects.filter(pk__in=holders).order_by("pk"))
        before = {user.pk: self.state(user, network_ids, split) for user in users}
        for file in files:
            try:
                network_ids.add(network_files.load_file(file)[1])
            except network_files.TwoNetworks:
                pass  # said above
        self.stdout.write(f"Split at {split}: before -> after. Users: {len(users)}")
        for user in users:
            after = self.state(user, network_ids, split)
            self.write_user(user, before[user.pk], after, split, names)

    def held_badges(self, network_id):
        prefix = f"{area_badges.NETWORK_PREFIX}{network_id}:"
        return ActivityBadge.objects.filter(badge__natural_key__startswith=prefix)

    def state(self, user, network_ids, split):
        """What is compared of one user."""
        passes = user_season_passes(user)
        activities = list(
            Activity.objects.filter(user=user, ski_area__isnull=False)
            .select_related("ski_area", "user__userprofile")
            .defer("geom", "ski_area__geom", "ski_area__tags")
            .order_by("start_time", "pk")
        )
        visits = [(local_date(activity), activity.ski_area_id) for activity in activities]
        assignment = assign(passes, visits)
        price_of = ticket_prices(user, list({area_id for _, area_id in visits}))
        today = timezone.localdate()
        found = {}
        for season_pass in passes:
            counted = assignment.counted.get(season_pass.pk, {})
            verdict = pass_verdict(season_pass, pass_days(season_pass, assignment.counted, price_of), today)
            covered = (set(), set())  # area ids before ``split`` and from it on
            if season_pass.skiarea_network_id is not None:
                for member in season_pass.skiarea_network.members.all():
                    first = max(member.valid_from or season_pass.valid_from, season_pass.valid_from)
                    last = min(member.valid_to or season_pass.valid_until, season_pass.valid_until)
                    if first <= last:
                        if first < split:
                            covered[0].add(member.member_id)
                        if last >= split:
                            covered[1].add(member.member_id)
            found[season_pass.pk] = {
                "name": season_pass.name(),
                "days": _split(counted, split),
                "state": verdict.state,
                "saving": verdict.saving,
                "areas": covered,
            }
        costs = {}
        prices, unpriced = {}, set()
        for activity in activities:
            costs[activity.pk] = (
                local_date(activity),
                compute_activity_cost(activity, passes, prices, unpriced),
            )
        badges = {}
        for network_id in sorted(network_ids):
            held = self.held_badges(network_id).filter(activity__user=user).count()
            badges[network_id] = (held, self.reached(user, network_id))
        return {"passes": found, "uncovered": _split(assignment.uncovered, split), "costs": costs, "badges": badges}

    def reached(self, user, network_id):
        """Which badges of the network the areas of today would give: (every area visited, every area half ridden)."""
        network = area_badges._networks([network_id]).get(network_id)
        if network is None:
            return (False, False)
        _, periods = network
        found = area_badges._areas(list(periods))
        rides = area_badges._Rides(user, found)
        visits = area_badges._first_visits(Scope(user), set(periods))
        lines = {pk: area_badges._Area(pk, area, rides) for pk, area in found.items()}
        today = area_badges._members(periods, timezone.localdate()) & set(lines)
        needed = {pk: lines[pk].today() for pk in today}
        needed = {pk: families for pk, families in needed.items() if families["LIFTS"][1]}
        if len(needed) < area_badges.NETWORK_MINIMUM:
            return (False, False)
        return tuple(area_badges._network_day(kind, needed, visits) is not None for kind in ("VISITED", "HALF"))

    def write_user(self, user, before, after, split, names):
        self.stdout.write(f"user {user.pk}" + (f" {user.email}" if names else ""))
        for pk, old in before["passes"].items():
            new = after["passes"][pk]
            title = f"  pass {pk}" + (f" {old['name']}" if names else "")
            self.stdout.write(title)
            for index, part in enumerate(("before", "from")):
                self.stdout.write(
                    f"    {part}: days {old['days'][index]} -> {new['days'][index]}, "
                    f"areas {len(old['areas'][index])} -> {len(new['areas'][index])}"
                )
            saving = f", saving {old['saving']} -> {new['saving']}" if names else ""
            changed = "" if old["saving"] == new["saving"] else ", saving changes"
            self.stdout.write(f"    state {old['state']} -> {new['state']}{saving or changed}")
            if names:
                ids = old["areas"][0] ^ new["areas"][0] | old["areas"][1] ^ new["areas"][1]
                for name in SkiArea.objects.filter(pk__in=ids).order_by("name").values_list("name", flat=True):
                    self.stdout.write(f"    area changes: {name}")
        for index, part in enumerate(("before", "from")):
            self.stdout.write(
                f"  {part}: days without a pass {before['uncovered'][index]} -> {after['uncovered'][index]}"
            )
        changed = [day for pk, (day, cost) in after["costs"].items() if before["costs"][pk][1] != cost]
        earlier, later = _split(changed, split)
        self.stdout.write(f"  stored costs that change: before {earlier}, from {later}")
        for network_id, (held, reached) in after["badges"].items():
            old_held, old_reached = before["badges"].get(network_id, (0, (False, False)))
            title = f"  network {network_id}"
            if names:
                title += f" {SkiAreaNetwork.objects.get(pk=network_id).name}"
            self.stdout.write(
                f"{title}: badges held {old_held} -> {held}, "
                f"every area visited {_yes(old_reached[0])} -> {_yes(reached[0])}, "
                f"every area half ridden {_yes(old_reached[1])} -> {_yes(reached[1])}"
            )


def _split(days, split):
    """How many of ``days`` are before ``split`` and from it on."""
    earlier = sum(day < split for day in days)
    return earlier, len(days) - earlier


def _yes(value):
    return "yes" if value else "no"
