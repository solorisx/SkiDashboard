"""The user's own day-ticket prices, one per ski area and season. General prices are never written here."""

from datetime import timedelta

from django.contrib.auth.models import User
from django.db import transaction

from cost.models import TicketPrice

DAY = timedelta(days=1)


def _own(user, area_id):
    """The user's rows for the area, after locking the user row: it makes the user's writes wait for each other."""
    # no_key: doesn't block inserts that reference the user
    User.objects.select_for_update(no_key=True).get(pk=user.pk)
    return TicketPrice.objects.filter(user=user, skiarea_id=area_id)


def _clear(own, first, last):
    """Take first..last out of the user's rows; the days of a row outside keep their price."""
    for row in own.filter(valid_from__lte=last, valid_until__gte=first).order_by("pk"):
        before, after = row.valid_from < first, row.valid_until > last
        if not before and not after:
            row.delete()
            continue
        until = row.valid_until
        if before:
            row.valid_until = first - DAY
        else:
            row.valid_from = last + DAY
        row.save()
        if before and after:
            row.pk, row.valid_from, row.valid_until = None, last + DAY, until
            row.save(force_insert=True)


@transaction.atomic
def set_price(user, area_id, first, last, price):
    """Make ``price`` the user's own price of the area from ``first`` to ``last``; writes nothing if it is already."""
    own = _own(user, area_id)
    rows = list(own.filter(valid_from__lte=last, valid_until__gte=first))
    if len(rows) == 1 and (rows[0].valid_from, rows[0].valid_until, rows[0].price) == (first, last, price):
        return
    _clear(own, first, last)
    TicketPrice.objects.create(user=user, skiarea_id=area_id, valid_from=first, valid_until=last, price=price)


@transaction.atomic
def clear_price(user, area_id, first, last):
    """Remove the user's own prices of the area from ``first`` to ``last``."""
    _clear(_own(user, area_id), first, last)
