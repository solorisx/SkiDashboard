"""The user's own season passes, written for the new client. The old pages write through their form."""

from django.contrib.auth.models import User
from django.db import transaction

from cost.models import SeasonPass


def _lock(user):
    """Lock the user row: it makes the user's writes wait for each other."""
    # no_key: doesn't block inserts that reference the user
    User.objects.select_for_update(no_key=True).get(pk=user.pk)


def _own_row(user, pass_id):
    """The user's pass with its row locked, or None. The old pages lock no user: only this holds up their delete."""
    return SeasonPass.objects.select_for_update().filter(user=user, pk=pass_id).first()


@transaction.atomic
def add_pass(user, values):
    """(pass, created): a pass equal in target, dates and price is returned instead of being added twice."""
    _lock(user)
    same = SeasonPass.objects.filter(user=user, **values).order_by("pk").first()
    if same:
        return same, False
    new = SeasonPass(user=user, **values)
    new.clean()
    new.save()
    return new, True


@transaction.atomic
def change_pass(user, pass_id, values):
    """Whether the user has the pass. Saves nothing, and so recalculates nothing, if it already is as asked."""
    _lock(user)
    found = _own_row(user, pass_id)
    if found is None:
        return False
    if any(getattr(found, name) != value for name, value in values.items()):
        for name, value in values.items():
            setattr(found, name, value)
        found.clean()
        found.save()
    return True


@transaction.atomic
def delete_pass(user, pass_id):
    """Whether the user had the pass."""
    _lock(user)
    found = _own_row(user, pass_id)
    if found is None:
        return False
    found.delete()
    return True
