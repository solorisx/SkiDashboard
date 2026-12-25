"""Ski areas that were skied lately and lack this season's general day-ticket price.

For the admin page "Prices to check". It reads which areas were skied, never by whom or by how many.
"""

from datetime import date, timedelta
from typing import NamedTuple

from django.utils import timezone

from activities.models import Activity
from activities.utils.seasons import get_season_dates_containing
from osm.models import SkiArea
from .models import TicketPrice


class Missing(NamedTuple):
    area: SkiArea
    older: TicketPrice | None  # a general price for other dates; None if there never was one
    valid_from: date  # what a new price can cover: this season, without the days another price holds
    valid_until: date


class Check(NamedTuple):
    day: date  # 1 February of this season: an area needs a general price that holds it
    missing: list  # ``Missing`` by area name


def prices_to_check(today=None):
    today = today or timezone.localdate()
    start, end = get_season_dates_containing(today)
    previous_start = get_season_dates_containing(start.date() - timedelta(days=1))[0]
    day = date(start.year + 1, 2, 1)

    since, until = timezone.make_aware(previous_start), timezone.make_aware(end)
    skied = Activity.objects.filter(start_time__gte=since, start_time__lte=until, ski_area__isnull=False)
    general = TicketPrice.objects.filter(user=None, skiarea_id__in=skied.values("ski_area_id"))
    priced = general.filter(valid_from__lte=day, valid_until__gte=day).values("skiarea_id")
    areas = (
        SkiArea.objects.filter(pk__in=skied.values("ski_area_id")).exclude(pk__in=priced).only("name").order_by("name")
    )

    rows = {}
    for ticket in general.exclude(skiarea_id__in=priced).order_by("valid_until", "pk"):
        rows.setdefault(ticket.skiarea_id, []).append(ticket)

    missing = []
    for area in areas:
        found = rows.get(area.pk, [])
        before = [ticket for ticket in found if ticket.valid_until < day]
        after = [ticket.valid_from for ticket in found if ticket.valid_from > day]
        older = (before or found or [None])[-1]
        first = max([start.date(), *(ticket.valid_until + timedelta(days=1) for ticket in before)])
        last = min([end.date(), *(first_day - timedelta(days=1) for first_day in after)])
        missing.append(Missing(area, older, first, last))
    return Check(day, missing)
