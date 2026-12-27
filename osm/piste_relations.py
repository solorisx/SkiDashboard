"""Pistes that the map draws as a relation: its ways without a name and number get those of the relation.

The import reads the relations from the file once more and writes the labels to the pistes. Nothing about a relation
is stored: the ways then have one label, so ``piste_groups`` makes them one piste.

A *special run* (a round or a long descent that is made of other pistes) gives no label: it has no number of its own,
and most of its length is on ways of two or more others.
"""

import logging
from typing import NamedTuple

import osmium
from celery.exceptions import SoftTimeLimitExceeded
from django.db import transaction
from django.utils import timezone

from .models import Piste
from .osm_parser import _piste_defaults, _piste_out_of_use, chunks

logger = logging.getLogger(__name__)

# Members read and rows written per query
BLOCK = 1000

ROUTES = {"piste", "ski"}
OTHER_USES = {"skitour", "hike", "nordic", "freeride", "backcountry"}

# A special run: at least this share of its length is on ways of others, of which two or more have each at least
# this share and these metres
SPECIAL_SHARE = 0.8
PART_SHARE = 0.05
PART_METRES = 50


class Label(NamedTuple):
    name: str | None
    ref: str | None


class Relation(NamedTuple):
    label: Label
    grade: str | None
    ways: tuple  # OSM ids, each once


class Member(NamedTuple):
    own: Label  # as the way's tags give it
    length: float


def _counts(tags):
    """Whether the relation with these tags draws a downhill piste."""
    if not (tags.get("type") == "route" or tags.get("route") in ROUTES):
        return False
    if tags.get("type") == "multipolygon" or tags.get("site") == "piste":
        return False
    if "route" in tags and tags["route"] not in ROUTES:
        return False
    uses = {use.strip().lower() for use in tags.get("piste:type", "").split(";")}
    if "downhill" not in uses or uses & OTHER_USES:
        return False
    if tags.get("piste:difficulty") == "freeride" or tags.get("piste:grooming") == "backcountry":
        return False
    return not _piste_out_of_use(tags)


def _label(tags):
    defaults = _piste_defaults(tags)
    return Label(defaults["name"], defaults["ref"])


class RelationLabelHandler(osmium.SimpleHandler):
    """The relations of the file that can give their ways a label."""

    def __init__(self):
        super().__init__()
        self.relations = {}  # by OSM id

    def relation(self, r):
        tags = dict(r.tags)
        if not _counts(tags):
            return
        # A relation's highway says nothing about which road its ways share
        tags.pop("highway", None)
        label = _label(tags)
        if label == (None, None):
            return
        ways = tuple(dict.fromkeys(member.ref for member in r.members if member.type == "w"))
        grade = tags.get("piste:difficulty", "").strip()[0:255] or None
        self.relations[r.id] = Relation(label, grade, ways)


def _key(text):
    """As ``area_map.key_sql``: without case and spaces."""
    return (text or "").replace(" ", "").lower() or None


def _same_piste(a, b):
    """Whether two labels name one piste: the same name, else number, or one number with a name on one side only."""
    a_name, a_ref, b_name, b_ref = map(_key, (*a, *b))
    return (a_name or a_ref) == (b_name or b_ref) or (
        a_ref is not None and a_ref == b_ref and (not a_name) != (not b_name)
    )


def _has_number(label):
    if label.ref is None:
        return False
    return label.ref != label.name or any(char.isdigit() for char in label.ref)


def _pistes_of(labels):
    """{label: which piste it names}; a number alone is the named piste of that number if there is just one."""
    keys = {label: (_key(label.name), _key(label.ref)) for label in labels}
    named = {}  # number -> the names that have it
    for name, ref in keys.values():
        if name and ref:
            named.setdefault(ref, set()).add(name)
    result = {}
    for label, (name, ref) in keys.items():
        names = named.get(ref, ())
        result[label] = name or (next(iter(names)) if len(names) == 1 else ref)
    return result


def _is_special(relation_id, relations, ways, holders, total):
    relation = relations[relation_id]
    if _has_number(relation.label):
        return False
    others = {}  # way -> the labels of others it has
    for way in relation.ways:
        if way not in ways:
            continue
        labels = [ways[way].own, *(relations[other].label for other in holders[way] if other != relation_id)]
        labels = {label for label in labels if label != (None, None) and not _same_piste(label, relation.label)}
        if labels:
            others[way] = labels
    if sum(ways[way].length for way in others) < SPECIAL_SHARE * total:
        return False
    piste_of = _pistes_of({label for labels in others.values() for label in labels})
    lengths = {}  # by piste
    for way, labels in others.items():
        for piste in {piste_of[label] for label in labels}:
            lengths[piste] = lengths.get(piste, 0) + ways[way].length
    needed = max(PART_SHARE * total, PART_METRES)
    return sum(length >= needed for length in lengths.values()) >= 2


def decide(relations, ways):
    """({way: relation id it takes its label from}, ids of the special runs).

    ``relations`` maps an OSM id to a ``Relation``, ``ways`` to a ``Member`` for each member that is a piste of the
    file. Of several relations the shortest one wins, then the lower id.
    """
    holders = {}  # way -> relation ids
    for relation_id, relation in relations.items():
        for way in relation.ways:
            if way in ways:
                holders.setdefault(way, []).append(relation_id)
    totals = {key: sum(ways[way].length for way in relation.ways if way in ways) for key, relation in relations.items()}
    special = {key for key in relations if _is_special(key, relations, ways, holders, totals[key])}
    chosen = {}
    for way, ids in holders.items():
        usable = [key for key in ids if key not in special]
        if usable and ways[way].own == (None, None):
            chosen[way] = min(usable, key=lambda key: (totals[key], key))
    return chosen, special


def _write_labels(relations, piste_ids):
    """Give the pistes of the file their labels; return (ways labelled, special runs, rows written)."""
    wanted = {way for relation in relations.values() for way in relation.ways} & set(piste_ids)
    ways, stored = {}, {}
    with transaction.atomic():
        for block in chunks(sorted(wanted), BLOCK):
            for osm_id, tags, length, *row in Piste.objects.filter(way__osm_id__in=block).values_list(
                "way__osm_id", "way__tags", "length", "pk", "name", "ref", "piste_difficulty"
            ):
                ways[osm_id] = Member(_label(tags), length or 0)
                stored[osm_id] = row
        chosen, special = decide(relations, ways)
        now = timezone.now()
        changed = []
        for way, relation_id in chosen.items():
            relation = relations[relation_id]
            pk, name, ref, difficulty = stored[way]
            # The stored grade is the way's tag, or what an earlier import kept
            values = (*relation.label, difficulty or relation.grade)
            if values != (name, ref, difficulty):
                name, ref, difficulty = values
                changed.append(Piste(pk=pk, name=name, ref=ref, piste_difficulty=difficulty, modified_on=now))
        Piste.objects.bulk_update(changed, ["name", "ref", "piste_difficulty", "modified_on"], batch_size=BLOCK)
    return len(chosen), len(special), len(changed)


def label_ways(file_path, piste_ids):
    """Read the relations of the file and label the pistes among ``piste_ids``, the OSM ids of those in the file.

    An error is only logged, so that the import goes on. The labels stay, but a piste on a street, whose label the import
    has just emptied, has none until the next import that succeeds.
    """
    try:
        handler = RelationLabelHandler()
        handler.apply_file(file_path)
        labelled, special, written = _write_labels(handler.relations, piste_ids)
    except SoftTimeLimitExceeded:
        raise
    except Exception:
        logger.warning("Could not label the ways of piste relations", exc_info=True)
        return
    logger.info(
        f"Piste relations: {len(handler.relations)} with a name or number, {special} of them special runs; "
        f"{labelled} ways take a label, {written} pistes written"
    )
