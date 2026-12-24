"""The user's season passes and whether they paid off. The calculation is ``cost.verdict``."""

from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from typing import Literal

from django.utils import timezone
from ninja import Schema

from activities.models import Activity
from activities.utils.seasons import _user_timezone, local_date
from cost.models import SeasonPass
from cost.verdict import pass_verdicts

from .base import ScopedRouter
from .schemas import MoneyOut

router = ScopedRouter()


class VerdictOut(Schema):
    state: Literal["paid_off", "unpriced", "not_paid_off", "open", "no_days", "not_started"]
    days: int
    days_on_other_pass: int
    cost_per_day: MoneyOut | None
    tickets: MoneyOut | None
    saving: MoneyOut | None
    paid_off_on: date | None
    paid_off_day: int | None
    at_latest: bool
    more_days: int | None
    unpriced_days: int
    break_even_ticket: MoneyOut | None


class SeasonPassOut(Schema):
    id: int
    name: str
    price: MoneyOut
    valid_from: date
    valid_until: date
    verdict: VerdictOut


def _visits(request, passes):
    """[(local date, area id)] of the user's activities in an area, over the time of the passes."""
    # A local date is at most one day off the UTC date; covers_day decides about the exact day
    padding = timedelta(days=1)
    first = max(min(p.valid_from for p in passes), date.min + padding) - padding
    last = min(max(p.valid_until for p in passes), date.max - padding) + padding
    activities = (
        request.scope.mine(Activity)
        .filter(
            ski_area__isnull=False,
            start_time__gte=datetime.combine(first, time.min, tzinfo=dt_timezone.utc),
            start_time__lte=datetime.combine(last, time.max, tzinfo=dt_timezone.utc),
        )
        .select_related("user__userprofile")
        .only("user", "ski_area", "start_time", "timezone", "user__userprofile__timezone")
    )
    return [(local_date(activity), activity.ski_area_id) for activity in activities]


@router.get("/passes", response=list[SeasonPassOut])
def season_passes(request):
    """All passes of the user, newest first, whatever the plan.

    A ski day counts for one pass and is compared with one full-day ticket. ``verdict.saving`` is tickets minus price
    (negative when short; at least that much if ``unpriced_days`` is not 0). Today is in the profile's time zone.
    """
    passes = list(
        request.scope.mine(SeasonPass)
        .select_related("skiarea", "skiarea_network")
        .prefetch_related("skiarea_network__members")
        .order_by("-valid_from", "-pk")
    )
    if not passes:
        return []
    today = timezone.localdate(timezone=_user_timezone(request.user))
    found = pass_verdicts(request.user, passes, _visits(request, passes), today)
    result = []
    for season_pass in passes:
        verdict, elsewhere = found[season_pass.pk]
        covered = season_pass.skiarea or season_pass.skiarea_network
        result.append(
            {
                "id": season_pass.pk,
                "name": (covered and covered.name) or "",
                "price": season_pass.price,
                "valid_from": season_pass.valid_from,
                "valid_until": season_pass.valid_until,
                "verdict": {**vars(verdict), "days_on_other_pass": elsewhere},
            }
        )
    return result
