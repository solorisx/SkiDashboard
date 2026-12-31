"""Pass networks kept in files: ``osm/networks/<slug>.toml``, one per network. The format is in ``docs/dev-guide.md``.

A network with a file is changed in the file only; the admin, the upload and "assign" refuse it (``file_for``). A file
counts from its ``first_day``: what is stored for earlier days keeps its areas and days. A data migration and every map
import load the files (``load``), and write only differences.
"""

import hashlib
import logging
import tomllib
from datetime import date, timedelta
from pathlib import Path
from typing import NamedTuple

from django.apps import apps as installed_apps
from django.db import connection, transaction

from .same_areas import polygon_of

logger = logging.getLogger("core")

DIRECTORY = Path(__file__).parent / "networks"
NO_LIMIT = 365  # max_days of an area without a limit
CONSTRAINT = "osm_network_member_periods"


class FileError(Exception):
    """What is wrong with a file, one line per fault."""


class Area(NamedTuple):
    osm: int
    name: str
    days: int
    first: date
    last: date | None


class NetworkFile(NamedTuple):
    path: Path
    name: str
    former_names: tuple
    first_day: date
    never_members: frozenset
    areas: tuple  # Area, of all lists, each within the time of its list

    @property
    def names(self):
        return {name.casefold() for name in (self.name, *self.former_names)}

    def periods(self):
        """{osm id: [(first day, last day, days)]} in order, periods that follow each other on the same terms as one."""
        found = {}
        for area in sorted(self.areas, key=lambda area: area.first):
            periods = found.setdefault(area.osm, [])
            if periods:
                first, last, days = periods[-1]
                if days == area.days and last is not None and last + timedelta(days=1) == area.first:
                    periods[-1] = (first, area.last, days)
                    continue
            periods.append((area.first, area.last, area.days))
        return found


def paths():
    return sorted(DIRECTORY.glob("*.toml"))


def digest():
    """Of all files; None without any. The migration that loads them carries it, so that no change goes unloaded."""
    found = hashlib.sha256()
    for path in paths():
        found.update(f"{path.name}\0".encode())
        found.update(hashlib.sha256(path.read_bytes()).digest())
    return found.hexdigest() if paths() else None


def _is_day(value):
    return type(value) is date


def _is_text(value):
    return isinstance(value, str) and bool(value.strip())


def _is_number(value):
    return type(value) is int and value > 0


class _Check:
    def __init__(self):
        self.faults = []

    def table(self, where, table, required, optional):
        """Check the keys and their values; return whether all the required ones can be used."""
        if not isinstance(table, dict):
            self.faults.append(f"{where}: not a table")
            return False
        known = required | optional
        for key, value in table.items():
            if key not in known:
                self.faults.append(f"{where}: unknown key {key!r}")
            elif not known[key](value):
                self.faults.append(f"{where}: wrong value for {key!r}")
        for key in required:
            if key not in table:
                self.faults.append(f"{where}: {key!r} is missing")
        return all(key in table and test(table[key]) for key, test in required.items())


def _areas(check, lists):
    """The ``Area``s of the lists, which are in order and each of which ends the one before."""
    found = []
    for number, listed in enumerate(lists):
        last_of_list = lists[number + 1]["from"] - timedelta(days=1) if number + 1 < len(lists) else None
        seen = set()
        for row in listed["areas"]:
            where = f"list from {listed['from']}, area {row.get('osm') if isinstance(row, dict) else row!r}"
            optional = {"days": lambda v: _is_number(v) and v <= NO_LIMIT, "from": _is_day, "to": _is_day}
            required = {"osm": _is_number, "area": _is_text, "entry": _is_text}
            if not check.table(where, row, required, optional):
                continue
            if row["osm"] in seen:
                check.faults.append(f"{where}: twice in the list")
            seen.add(row["osm"])
            first, last = row.get("from", listed["from"]), row.get("to", last_of_list)
            if not (_is_day(first) and (last is None or _is_day(last))):
                continue
            if first < listed["from"] or (last is not None and last < first):
                check.faults.append(f"{where}: dates out of order")
            elif last_of_list is not None and (first > last_of_list or last > last_of_list):
                check.faults.append(f"{where}: overlaps the next list")
            found.append(Area(row["osm"], row["area"], row.get("days", NO_LIMIT), first, last))
    return found


def parse(path):
    """The ``NetworkFile`` of a file; ``FileError`` if anything in it is wrong."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise FileError(f"{path.name}: {error}") from error
    check = _Check()
    required = {
        "name": _is_text,
        "first_day": _is_day,
        "list": lambda v: isinstance(v, list) and bool(v),
    }
    optional = {
        "former_names": lambda v: isinstance(v, list) and all(map(_is_text, v)),
        "never_members": lambda v: isinstance(v, list) and all(map(_is_number, v)),
    }
    check.table("file", data, required, optional)
    lists = data.get("list") if isinstance(data.get("list"), list) else []
    usable = []
    for listed in lists:
        if check.table(
            "list",
            listed,
            {
                "from": _is_day,
                "source": lambda v: _is_text(v) and v.startswith("https://"),
                "read": _is_day,
                "areas": lambda v: isinstance(v, list) and bool(v),
            },
            {"note": _is_text, "open": lambda v: isinstance(v, list)},
        ):
            usable.append(listed)
        for entry in listed.get("open", []) if isinstance(listed, dict) else []:
            check.table("open entry", entry, {"entry": _is_text, "why": _is_text}, {})
    starts = [listed["from"] for listed in usable]
    if starts and _is_day(data.get("first_day")) and starts[0] != data["first_day"]:
        check.faults.append("the first list must start on first_day")
    areas = []
    if starts != sorted(set(starts)):
        check.faults.append("the lists must be in the order of their dates, each with its own")
    elif len(usable) == len(lists):
        areas = _areas(check, usable)
    never = data.get("never_members", [])
    if not check.faults and (both := sorted({area.osm for area in areas} & set(never))):
        check.faults.append(f"listed and in never_members: {both}")
    if check.faults:
        raise FileError("\n".join(f"{path.name}: {fault}" for fault in check.faults))
    return NetworkFile(
        path,
        data["name"],
        tuple(data.get("former_names", [])),
        data["first_day"],
        frozenset(never),
        tuple(areas),
    )


def parse_all():
    """Every file, and a name may only be claimed by one of them."""
    files = [parse(path) for path in paths()]
    claimed = {}
    for file in files:
        for name in file.names:
            if other := claimed.get(name):
                raise FileError(f"{file.path.name}: {other} has the name {name!r} too")
            claimed[name] = file.path.name
    return files


def file_for(network_name):
    """The file of the network of this name, as ``osm/networks/<name>``, or None."""
    wanted = (network_name or "").casefold()
    for path in paths():
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            names = [data.get("name"), *data.get("former_names", [])]
        except (tomllib.TOMLDecodeError, UnicodeDecodeError, TypeError):
            continue
        if any(isinstance(name, str) and name.casefold() == wanted for name in names):
            return f"osm/networks/{path.name}"
    return None


def refusal(network_name):
    """Why a network can't be changed by hand, or None if it can."""
    file = file_for(network_name)
    return f"{network_name} is kept in {file}: change its name and areas there." if file else None


class Change(NamedTuple):
    action: str  # "add", "end" (another last day) or "delete"
    area_id: int
    row: object  # the stored row; None for "add"
    first: date | None
    last: date | None
    days: int


class Plan(NamedTuple):
    file: NetworkFile
    network: object  # None if it is to be created
    changes: list
    unknown: list  # Area: no ski area of that id here
    without_outline: list  # (Area, OSM id of the outline that is the same place): left as stored
    relations: list  # Area: without an outline and without one in its place, loaded like the others


class TwoNetworks(Exception):
    pass


def _changes(rows, periods, area_id, first_day):
    """What turns the stored ``rows`` of one area into ``periods`` from ``first_day`` on."""
    eve = first_day - timedelta(days=1)
    wanted = list(periods)
    changes = []

    def take(row, first):
        """The wanted period from ``first`` on the terms of ``row``, taken off the list."""
        for period in wanted:
            if period[0] == first and period[2] == row.max_days and row.valid_during != "summer":
                wanted.remove(period)
                return period
        return None

    def change(row, action, last):
        changes.append(Change(action, area_id, row, row.valid_from, last, row.max_days))

    for row in rows:
        if row.valid_from and row.valid_to and row.valid_to < row.valid_from:
            continue  # holds no day
        if row.valid_from is None or row.valid_from < first_day:
            if row.valid_to is not None and row.valid_to < first_day:
                continue
            period = take(row, first_day)  # continues unchanged
            last = period[1] if period else eve
            if row.valid_to != last:
                change(row, "end", last)
        elif period := take(row, row.valid_from):
            if row.valid_to != period[1]:
                change(row, "end", period[1])
        else:
            change(row, "delete", row.valid_to)
    changes += [Change("add", area_id, None, first, last, days) for first, last, days in wanted]
    return changes


def plan(file, apps=installed_apps):
    """What loading ``file`` would write."""
    Network = apps.get_model("osm", "SkiAreaNetwork")
    Member = apps.get_model("osm", "SkiAreaNetworkMember")
    SkiArea = apps.get_model("osm", "SkiArea")

    found = [network for network in Network.objects.order_by("pk") if network.name.casefold() in file.names]
    if len(found) > 1:
        raise TwoNetworks(f"{file.path.name}: two networks of its names: {', '.join(n.name for n in found)}")
    network = found[0] if found else None

    listed = {area.osm: area for area in file.areas}
    known = dict(SkiArea.objects.filter(osm_id__in=[*listed, *file.never_members]).values_list("osm_id", "pk"))
    outlined = set(SkiArea.objects.filter(pk__in=known.values(), geom__isnull=False).values_list("pk", flat=True))
    unknown = [area for osm, area in sorted(listed.items()) if osm not in known]
    flat = {known[osm]: area for osm, area in sorted(listed.items()) if osm in known and known[osm] not in outlined}
    # The days go to the outline that is the same place, so that one is to be listed
    outline_of = polygon_of(flat, small=True)
    osm_ids = dict(SkiArea.objects.filter(pk__in=outline_of.values()).values_list("pk", "osm_id"))
    without_outline = [(area, osm_ids[outline_of[pk]]) for pk, area in flat.items() if pk in outline_of]
    relations = [area for pk, area in flat.items() if pk not in outline_of]
    periods = {known[osm]: found for osm, found in file.periods().items() if osm in known}
    never = {known[osm] for osm in file.never_members if osm in known}

    rows = {}
    if network:
        for row in Member.objects.filter(ski_area_network_id=network.pk).order_by("valid_from", "pk"):
            rows.setdefault(row.member_id, []).append(row)
    changes = []
    for area_id in sorted(set(rows) | set(periods)):
        if area_id in never:
            changes += [
                Change("delete", area_id, row, row.valid_from, row.valid_to, row.max_days)
                for row in rows.get(area_id, [])
            ]
        elif area_id not in outline_of:
            changes += _changes(rows.get(area_id, []), periods.get(area_id, []), area_id, file.first_day)
    return Plan(file, network, changes, unknown, without_outline, relations)


def _write(planned, apps):
    """Write a plan; the id of the network and whether anything was written."""
    Network = apps.get_model("osm", "SkiAreaNetwork")
    Member = apps.get_model("osm", "SkiAreaNetworkMember")
    file, network = planned.file, planned.network
    written = bool(planned.changes)
    if network is None:
        network = Network.objects.create(name=file.name)
        written = True
    elif network.name != file.name:
        logger.info("Network %s renamed from %s to %s", network.pk, network.name, file.name)
        network.name = file.name
        network.save(update_fields=["name", "modified_on"])
        written = True
    for change in planned.changes:
        row = change.row
        if change.action == "add":
            Member.objects.create(
                ski_area_network_id=network.pk,
                member_id=change.area_id,
                valid_from=change.first,
                valid_to=change.last,
                max_days=change.days,
            )
            continue
        logger.info(
            "Network %s: row %s of area %s (%s to %s) %s",
            network.pk,
            row.pk,
            change.area_id,
            row.valid_from,
            row.valid_to,
            "deleted" if change.action == "delete" else f"now ends {change.last}",
        )
        if change.action == "delete":
            row.delete()
        else:
            row.valid_to = change.last
            row.save(update_fields=["valid_to", "modified_on"])
    return network.pk, written


def _recompute(user_ids):
    """Queue them; the first failure ends it, as each could wait for a silent broker and so hold up a deployment."""
    from cost.tasks import recompute_activity_costs

    for done, user_id in enumerate(user_ids):
        try:
            recompute_activity_costs.delay(user_id)
        except Exception:
            # Nothing computes them on a schedule; a season pass that is saved does, for its user
            logger.exception("Stored costs not recalculated for %s of %s users", len(user_ids) - done, len(user_ids))
            return


def _recompute_on_commit(holders):
    user_ids = sorted(set(holders))
    # Robust: without a queue the rows are still in place. A lambda, as Django logs the failure by the function's
    # ``__qualname__``, which a ``partial`` has not
    transaction.on_commit(lambda: _recompute(user_ids), robust=True)


def load_file(file, apps=installed_apps, users=None):
    """Bring the network of ``file`` in line with it, in a savepoint. The plan and the id of the network.

    The stored costs of those with a pass of a changed network are recalculated after the commit. No badge run: a
    badge that is held stays. With a set of ``users``, those with a pass of the network are added to it, changed or not,
    and the caller queues them.
    """
    SeasonPass = apps.get_model("cost", "SeasonPass")
    with transaction.atomic():
        planned = plan(file, apps)
        network_id, written = _write(planned, apps)
        if written:
            # The constraint is deferred: broken, it would fail at the commit, past this savepoint
            with connection.cursor() as cursor:
                cursor.execute(f"SET CONSTRAINTS {CONSTRAINT} IMMEDIATE")
                cursor.execute(f"SET CONSTRAINTS {CONSTRAINT} DEFERRED")
        if written or users is not None:
            holders = SeasonPass.objects.filter(skiarea_network_id=network_id).values_list("user_id", flat=True)
            if users is None:
                _recompute_on_commit(holders)
            else:
                users.update(holders)
    for area in planned.unknown:
        logger.warning("%s: no ski area %s (%s) here, left out", file.path.name, area.osm, area.name)
    for area, outline in planned.without_outline:
        logger.warning(
            "%s: ski area %s (%s) left out, its place has the outline %s", file.path.name, area.osm, area.name, outline
        )
    return planned, network_id


def load(apps=installed_apps, recalculate=False):
    """Load every file. One that fails is logged and leaves its network as it was: a deployment doesn't stop for it.

    ``recalculate``: queue everyone with a pass of a file's network, once, also if nothing changed.

    Returns how many files were loaded and how many failed.
    """
    try:
        files = parse_all()
    except Exception:
        logger.exception("The network files were not loaded")
        return {"loaded": 0, "failed": len(paths())}
    users = set() if recalculate else None
    failed = 0
    for file in files:
        try:
            load_file(file, apps, users)
        except Exception:
            failed += 1
            logger.exception("%s was not loaded", file.path.name)
    if users:
        _recompute_on_commit(users)
    return {"loaded": len(files) - failed, "failed": failed}
