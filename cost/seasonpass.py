from .models import user_season_passes
from osm.models import SkiArea
from datetime import date
from django.contrib.auth.models import User


def has_seasonpass(user: User, skiarea: SkiArea, date: date):
    """
    Check if the user has a valid season pass for the given ski area on the specified date.
    """
    if skiarea is None:
        return False
    return any(season_pass.covers_day(skiarea.pk, date) for season_pass in user_season_passes(user))
