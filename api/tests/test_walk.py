"""The cross-user walk: run over the real API, and checked against endpoints that leak on purpose."""

import itertools
import tempfile
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth.models import User
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from ninja import Schema, Status
from ninja.pagination import PageNumberPagination, paginate

from activities.models import (
    Activity,
    IgnoredSource,
    ActivityBadge,
    Badge,
    Lap,
    LiftRide,
    PisteRide,
    PolarConnection,
    RideCorrection,
    Trip,
    UploadedFile,
)
from api.base import shared_data
from api.testing import Case, cross_user_problems
from api.v1 import api as v1
from core.models import UserProfile
from cost.models import PassOffer, TicketPrice
from osm.models import Aerialway, LiftFilterConfig, Piste, SkiArea, SkiAreaNetwork, SkiAreaNetworkMember

from .support import NOON, Num, build, make_activity, make_area, make_lap, trip_dates
from .test_areas import make_covered_area, make_lift, make_pass, make_piste, ride


class Row(Schema):
    id: int
    name: str


class Item(Schema):
    activity_id: int


class Body(Schema):
    items: list[Item]
    note: str = ""


class One(Schema):
    activity_id: int


class Free(Schema):
    extra: dict


def area_setup():
    return {"path.area_id": make_area().pk}


def on_area(owner, shared):
    make_activity(owner, ski_area_id=shared["path.area_id"])
    return {}


def plain_make(owner, shared):
    make_activity(owner)
    return {}


def owned(name):
    def make(owner, shared):
        return {name: make_activity(owner).pk}

    return make


def covered_area_setup():
    area = make_area()
    area.geom = MultiPolygon(Polygon.from_bbox((7.0, 46.0, 7.1, 46.1)), srid=4326)
    area.save()
    return {"path.area_id": area.pk}


def ridden_area_setup():
    area = make_covered_area()
    make_lift(area)
    make_piste(area)
    return {"path.area_id": area.pk}


def on_covered_area(owner, shared):
    """An activity with a lift and a piste ride in the area, and a pass for it."""
    area = SkiArea.objects.get(pk=shared["path.area_id"])
    ride(owner, area, [*Aerialway.objects.all(), *Piste.objects.all()])
    make_pass(owner, skiarea=area)
    return {}


def on_new_area(owner, shared):
    area = make_covered_area()
    ride(owner, area, [make_lift(area), make_piste(area)])
    make_pass(owner, skiarea=area)
    return {}


def on_new_favourite(owner, shared):
    """A lift ridden more often than any before, so that it shows among the ten most ridden."""
    area = make_covered_area()
    lift = make_lift(area)
    for _ in range(Aerialway.objects.count()):
        ride(owner, area, [lift])
    return {}


def search_setup():
    """A search lists every covered area by name, so A's data must go to one that exists beforehand."""
    ridden_area_setup()
    return {}


def on_searched_area(owner, shared):
    area = SkiArea.objects.get(name="Alp")
    return on_covered_area(owner, {"path.area_id": area.pk})


def areas_case(q="", season="", **kwargs):
    return Case(plain={"query.q": q, "query.season": season}, **kwargs)


def ridden_day(owner, area, lines):
    """A day with rides on the lines, a badge and a pass for the area."""
    activity = ride(owner, area, lines, processed_on=NOON)
    badge, _ = Badge.objects.get_or_create(natural_key="walk", name="Walk")
    ActivityBadge.objects.create(activity=activity, badge=badge)
    make_pass(owner, skiarea=area)
    return activity


DAY_IDS = ("query.area_id", "query.lift_id", "query.piste_id")


def days_case(param):
    """``/days`` with one of its id filters, on a line that both users rode; an empty list leaves the others out."""
    made = {}

    def setup():
        area = make_covered_area()
        made.update(area=area, lines=[make_lift(area), make_piste(area)])
        ids = dict(zip(DAY_IDS, (area.pk, *(line.pk for line in made["lines"]))))
        return {**dict.fromkeys(DAY_IDS, []), param: ids[param]}

    def make(owner, shared):
        ridden_day(owner, made["area"], made["lines"])
        return {}

    return Case(make=make, shared_setup=setup, shared=frozenset(DAY_IDS), plain={"query.season": ""})


def own_day(owner, shared):
    area = make_covered_area()
    return {"path.day_id": ridden_day(owner, area, [make_lift(area), make_piste(area)]).pk}


def all_staff():
    User.objects.update(is_staff=True)
    return {}


def own_checked_day(owner, shared):
    """A day with a run along its piste."""
    activity = own_day(owner, shared)["path.day_id"]
    piste = PisteRide.objects.get(lap__activity=activity).piste
    Lap.objects.filter(activity=activity).update(geom=piste.geom, total_descent=300)
    return {"path.day_id": activity}


def own_trip(owner, shared):
    trip = Trip.objects.create(user=owner, name="T", auto_name="T", **trip_dates())
    make_activity(owner, trip=trip)
    return {"path.trip_id": trip.pk}


def with_trip(owner, shared):
    own_trip(owner, shared)
    return {}


def two_seasons(owner, shared):
    """A day in the season that holds today and one in the season before."""
    for start in (timezone.now(), timezone.now() - timedelta(days=365)):
        # A descent, so that a second run adds to the figures
        make_activity(owner, start_time=start, timestamp=start, total_descent=1000)
    return {}


_YEARS_BACK = itertools.count(10)


def a_new_season(owner, shared):
    """A day in a season neither user has a day in yet: the labels carry no id, so only a new one shows."""
    start = timezone.now() - timedelta(days=365 * next(_YEARS_BACK))
    make_activity(owner, start_time=start, timestamp=start)
    return {}


def passes_case(b=None):
    """A day, a pass and an own ticket price for each user in one area; ``b`` has a day and a pass before the walk."""
    made = {}

    def day_with_pass(owner):
        make_activity(owner, ski_area_id=made["area"].pk)
        make_pass(owner, skiarea=made["area"])

    def setup():
        made["area"] = make_area("Tickets")
        if b:
            day_with_pass(b)
        return {}

    def make(owner, shared):
        day_with_pass(owner)
        TicketPrice.objects.create(
            skiarea=made["area"], price=60, user=owner, valid_from=date(2020, 1, 1), valid_until=date(2030, 1, 1)
        )
        return {}

    return Case(make=make, shared_setup=setup)


def pass_case():
    """The page of the owner's pass: a day under it, one that counts for a second pass and an own ticket price."""
    made = {}

    def setup():
        made["area"] = make_area("Tickets")
        return {}

    def make(owner, shared):
        make_activity(owner, ski_area_id=made["area"].pk)
        TicketPrice.objects.create(
            skiarea=made["area"], price=60, user=owner, valid_from=date(2020, 1, 1), valid_until=date(2030, 1, 1)
        )
        first, _ = (make_pass(owner, skiarea=made["area"]) for _ in range(2))
        return {"path.pass_id": first.pk}

    return Case(make=make, shared_setup=setup, owned=frozenset({"path.pass_id"}))


def ticket_days_case(season=""):
    """A day that no pass covers, with an own price, and a day without an area."""
    made = {}

    def setup():
        made["area"] = make_area("Tickets")
        return {}

    def make(owner, shared):
        make_activity(owner, ski_area_id=made["area"].pk)
        make_activity(owner, start_time=NOON + timedelta(days=1), ski_area_id=None)
        TicketPrice.objects.create(
            skiarea=made["area"], price=60, user=owner, valid_from=date(2020, 1, 1), valid_until=date(2030, 1, 1)
        )
        return {}

    return Case(make=make, shared_setup=setup, plain={"query.season": season})


def comparison_case():
    """A day and a pass of each user in one area with an offer; the season's figures are the caller's only."""
    made = {}

    def setup():
        made["area"] = make_area("Tickets")
        PassOffer.objects.create(
            skiarea=made["area"], price=100, valid_from=date(2025, 11, 1), valid_until=date(2026, 4, 30)
        )
        return {}

    def make(owner, shared):
        make_activity(owner, ski_area_id=made["area"].pk)
        make_pass(owner, date(2025, 11, 1), date(2026, 4, 30), skiarea=made["area"])
        TicketPrice.objects.create(
            skiarea=made["area"], price=60, user=owner, valid_from=date(2020, 1, 1), valid_until=date(2030, 1, 1)
        )
        return {}

    return Case(make=make, shared_setup=setup, plain={"query.season": "2025-2026"})


def next_comparison_case():
    """An offer for next season in an area where each user has a day; their passes and prices stay their own."""
    made = {}

    def setup():
        made["area"] = make_area("Tickets")
        today = date.today()
        PassOffer.objects.create(
            skiarea=made["area"], price=100, valid_from=today + timedelta(days=200), valid_until=today + timedelta(560)
        )
        # The caller's own day, so that the caller has one to plan with; ``make`` is for the other user here
        make_activity(User.objects.get(username="b"), ski_area_id=made["area"].pk, start_time=timezone.now())
        return {"query.days[]": f"{made['area'].pk}:2"}

    def make(owner, shared):
        make_activity(owner, ski_area_id=made["area"].pk, start_time=timezone.now())
        make_pass(owner, today_in(200), today_in(560), skiarea=made["area"])
        TicketPrice.objects.create(
            skiarea=made["area"], price=60, user=owner, valid_from=date(2020, 1, 1), valid_until=date(2040, 1, 1)
        )
        return {}

    today_in = lambda days: date.today() + timedelta(days=days)  # noqa: E731
    return Case(make=make, shared_setup=setup, shared=frozenset({"query.days[]"}), plain={"query.basis": ""})


def price_case(**body):
    """A write of the caller's own price in an area where the other user has one."""
    made = {}

    def setup():
        made["area"] = make_area("Tickets")
        return {"path.area_id": made["area"].pk}

    def make(owner, shared):
        TicketPrice.objects.create(
            skiarea=made["area"], price=50, user=owner, valid_from=date(2020, 1, 1), valid_until=date(2030, 1, 1)
        )
        return {}

    plain = {"path.season": "2025-2026", **{f"body.{name}": value for name, value in body.items()}}
    return Case(make=make, shared_setup=setup, shared=frozenset({"path.area_id"}), plain=plain)


def ride_case(*owned, shared=(), at=NOON, **plain):
    """A day of the owner with one run, on which there is a lift ride and a ride on a shared piste."""

    def setup():
        area = make_covered_area("Rides")
        values = {"body.lift_id": make_lift(area).pk, "path.piste_id": make_piste(area).pk}
        # Not ridden yet, to add or to swap to
        values["body.piste_ids[]"] = make_piste(area).pk
        values["path.lift_id"] = values["body.lifts[]"] = values["body.lift_id"]
        values["body.pistes[].piste_ids[]"] = values["body.piste_ids[]"]
        return {name: values[name] for name in shared}

    def make(user, shared_values):
        area = make_covered_area("Rides")
        piste = shared_values.get("path.piste_id") or make_piste(area).pk
        activity = make_activity(user, ski_area=area, timezone="UTC", processed_on=NOON, timestamp=at, start_time=at)
        lap = make_lap(activity)
        Lap.objects.filter(pk=lap.pk).update(timestamp=at, start_time=at)
        lift_ride = LiftRide.objects.create(lap=lap, aerialway=make_lift(area), timestamp=at)
        PisteRide.objects.create(lap=lap, piste_id=piste, timestamp=at)
        ids = {"path.day_id": activity.pk, "path.run_id": lap.pk, "body.run_id": lap.pk, "path.ride_id": lift_ride.pk}
        return {name: ids[name] for name in owned}

    return Case(make=make, shared_setup=setup, owned=frozenset(owned), shared=frozenset(shared), plain=plain)


def lap_case(method):
    """As ``ride_case``; to change or remove it, the owner's day also has a lap added by hand.

    Each of them on a date of its own: a lap needs a minute in which the user has no other recording.
    """
    start = NOON - timedelta(days=400 * ("POST", "PUT", "DELETE").index(method) + 400)
    added_at = start + timedelta(minutes=20)  # after the run, within the recording
    writes = method != "DELETE"
    fields = {"body.time": f"{added_at:%H:%M}", "body.revision": "1-0"} if writes else {"query.revision": "1-0"}
    shared = ("body.lifts[]", "body.pistes[].piste_ids[]") if writes else ()
    case = ride_case("path.day_id", shared=shared, at=start, **fields)

    def setup():
        # A walk that is done again with the same users finds the recordings of the last one
        Activity.objects.filter(start_time=start).delete()
        return case.shared_setup()

    if method == "POST":
        return Case(make=case.make, shared_setup=setup, owned=case.owned, shared=case.shared, plain=case.plain)

    def make(user, shared_values):
        ids = case.make(user, shared_values)
        lap = Lap.objects.get(activity=ids["path.day_id"])
        lift = LiftRide.objects.get(lap=lap)
        piste = PisteRide.objects.get(lap=lap).piste
        added = (
            (LiftRide.objects.create(lap=lap, aerialway=lift.aerialway, timestamp=added_at), "lift_add"),
            (PisteRide.objects.create(lap=lap, piste=piste, timestamp=added_at), "piste_add"),
        )
        for ride_added, kind in added:
            after = {"timestamp": added_at.isoformat()}
            RideCorrection.objects.create(
                activity_id=lap.activity_id, kind=kind, ride_id=ride_added.pk, after=after, activity_version=1
            )
        return ids

    plain = {**case.plain, "path.at": int(added_at.timestamp())}
    return Case(make=make, shared_setup=setup, owned=case.owned, shared=case.shared, plain=plain)


def pass_write_case(method):
    """A write of the caller's own pass, in an area where both have a day. ``method``: POST, PUT or DELETE."""
    made = {}
    body = {"price.amount": "500", "price.currency": "CHF", "valid_from": "2025-11-01", "valid_until": "2026-04-30"}

    def setup():
        made["area"] = make_area("Tickets")
        return {} if method == "DELETE" else {"body.area_id": made["area"].pk, "body.network_id": None}

    def make(owner, shared):
        make_activity(owner, ski_area_id=made["area"].pk)
        season_pass = make_pass(owner, skiarea=made["area"])
        return {} if method == "POST" else {"path.pass_id": season_pass.pk}

    return Case(
        make=make,
        shared_setup=setup,
        owned=frozenset() if method == "POST" else frozenset({"path.pass_id"}),
        shared=frozenset() if method == "DELETE" else frozenset({"body.area_id", "body.network_id"}),
        plain={} if method == "DELETE" else {f"body.{name}": value for name, value in body.items()},
    )


def networks_setup():
    """A network with one area: the list is the same whoever asks, whatever passes they have."""
    network, _ = SkiAreaNetwork.objects.get_or_create(name="Fictive Card")
    SkiAreaNetworkMember.objects.create(ski_area_network=network, member=make_area("Tickets"))
    return {}


def on_network(owner, shared):
    make_pass(owner, skiarea_network=SkiAreaNetwork.objects.get(name="Fictive Card"))
    return {}


def link_strava(owner):
    """A linked Strava account that has synced once. The account is no model of ``OWNERS``, so a day goes with it."""
    SocialAccount.objects.get_or_create(user=owner, provider="strava", defaults={"uid": f"walk-{owner.pk}"})
    UserProfile.objects.update_or_create(user=owner, defaults={"last_strava_sync": NOON})


def with_strava(owner, shared):
    make_activity(owner)
    link_strava(owner)
    return {}


def deleted_day(owner, shared):
    own_deleted_day(owner, shared)
    return {}


def own_deleted_day(owner, shared):
    number = str(IgnoredSource.objects.count())  # also a distinct external id
    ignored = IgnoredSource.objects.create(user=owner, provider="strava", external_id=number)
    return {"path.deleted_id": ignored.pk}


def none_linked():
    """Some tests walk the same users twice: the link of the last time is dropped, so that A's answer changes."""
    SocialAccount.objects.all().delete()
    return {}


def all_linked():
    """For a write: the caller needs a link too, and a write gets no rows of its own from ``make``."""
    for user in User.objects.all():
        link_strava(user)
    return {}


def all_disconnectable():
    """A disconnect needs a link and a confirmed address."""
    for user in User.objects.all():
        link_strava(user)
        EmailAddress.objects.get_or_create(user=user, email=f"walk-{user.pk}@example.test", defaults={"verified": True})
    return {}


def connect_polar(owner, shared):
    PolarConnection.objects.create(user=owner, access_token="a", refresh_token="r", expires_at=NOON)
    return {}


def no_polar():
    """As ``none_linked``."""
    PolarConnection.objects.all().delete()
    return {}


def all_on_polar():
    """As ``all_linked``: without a connection a look is refused."""
    no_polar()
    for user in User.objects.all():
        connect_polar(user, None)
    return {}


ASSET = "walk.js"


def own_upload(owner, shared):
    name = str(UploadedFile.objects.count())  # also a distinct sha256
    upload = UploadedFile.objects.create(
        user=owner, sha256=name, original_name=f"{name}.gpx", data=b"", size_bytes=1, compressed_bytes=1
    )
    return {"path.upload_id": upload.pk}


def with_upload(owner, shared):
    own_upload(owner, shared)
    return {}


def with_bulk_upload(owner, shared):
    UploadedFile.objects.filter(pk=own_upload(owner, shared)["path.upload_id"]).update(bulk=True)
    return {}


def on_badge(owner, shared):
    activity = make_activity(owner)
    key = f"AREA:{activity.pk}:LIFTS:100"
    badge = Badge.objects.create(natural_key=key, name=key, rarity="gold")
    ActivityBadge.objects.create(activity=activity, badge=badge)
    return {}


# Every operation of the real API needs a case here
CASES = {
    ("GET", "/api/v1/me"): Case(),
    ("GET", "/api/v1/badges"): Case(make=on_badge),
    ("GET", "/api/v1/areas/{area_id}/map"): Case(
        make=on_area, shared_setup=covered_area_setup, shared=frozenset({"path.area_id"})
    ),
    ("GET", "/api/v1/map-config"): Case(make=plain_make),
    ("GET", "/api/v1/passes"): passes_case(),
    ("GET", "/api/v1/networks"): Case(make=on_network, shared_setup=networks_setup),
    ("POST", "/api/v1/passes"): pass_write_case("POST"),
    ("PUT", "/api/v1/passes/{pass_id}"): pass_write_case("PUT"),
    ("DELETE", "/api/v1/days/{day_id}"): Case(make=owned("path.day_id"), owned=frozenset({"path.day_id"})),
    ("DELETE", "/api/v1/passes/{pass_id}"): pass_write_case("DELETE"),
    ("GET", "/api/v1/passes/{pass_id}"): pass_case(),
    ("GET", "/api/v1/ticket-days"): ticket_days_case(),
    ("GET", "/api/v1/pass-comparison"): comparison_case(),
    ("GET", "/api/v1/pass-comparison/next"): next_comparison_case(),
    ("GET", "/api/v1/areas"): areas_case(make=on_new_area),
    ("GET", "/api/v1/areas/totals"): Case(make=on_new_area, plain={"query.season": ""}),
    ("GET", "/api/v1/areas/most-ridden"): Case(make=on_new_favourite, plain={"query.season": ""}),
    ("GET", "/api/v1/areas/next"): Case(make=on_new_area, plain={"query.date": "2026-01-10", "query.season": ""}),
    ("GET", "/api/v1/areas/{area_id}/ridden"): Case(
        make=on_covered_area,
        shared_setup=ridden_area_setup,
        shared=frozenset({"path.area_id"}),
        plain={"query.season": ""},
    ),
    ("GET", "/api/v1/season"): Case(make=two_seasons),
    ("GET", "/api/v1/recap"): Case(make=on_new_area, plain={"query.season": "2025-2026"}),
    ("GET", "/api/v1/recap/cost"): Case(make=on_new_area, plain={"query.season": "2025-2026"}),
    ("GET", "/api/v1/seasons"): Case(make=a_new_season),
    ("GET", "/api/v1/days"): days_case("query.area_id"),
    ("GET", "/api/v1/trips"): Case(make=with_trip),
    ("GET", "/api/v1/trips/{trip_id}"): Case(make=own_trip, owned=frozenset({"path.trip_id"})),
    ("PATCH", "/api/v1/trips/{trip_id}"): Case(
        make=own_trip, owned=frozenset({"path.trip_id"}), plain={"body.name": "Walk"}
    ),
    ("GET", "/api/v1/days/{day_id}"): Case(make=own_day, owned=frozenset({"path.day_id"})),
    ("GET", "/api/v1/days/{day_id}/map"): Case(make=own_day, owned=frozenset({"path.day_id"})),
    ("GET", "/api/v1/days/{day_id}/piste-check"): Case(
        make=own_checked_day, shared_setup=all_staff, owned=frozenset({"path.day_id"})
    ),
    ("GET", "/api/v1/days/{day_id}/rides"): ride_case("path.day_id"),
    ("GET", "/api/v1/days/{day_id}/runs/{run_id}/lifts"): ride_case("path.day_id", "path.run_id"),
    ("POST", "/api/v1/days/{day_id}/rides/lifts"): ride_case(
        "path.day_id",
        "body.run_id",
        shared=("body.lift_id",),
        **{"body.time": "12:01", "body.uphill": True, "body.revision": "1-0"},
    ),
    ("PATCH", "/api/v1/days/{day_id}/rides/lifts/{ride_id}"): ride_case(
        "path.day_id",
        "path.ride_id",
        shared=("body.lift_id",),
        **{"body.time": "12:01", "body.uphill": False, "body.revision": "1-0"},
    ),
    ("DELETE", "/api/v1/days/{day_id}/rides/lifts/{ride_id}"): ride_case(
        "path.day_id", "path.ride_id", **{"query.revision": "1-0"}
    ),
    ("DELETE", "/api/v1/days/{day_id}/runs/{run_id}/pistes/{piste_id}"): ride_case(
        "path.day_id", "path.run_id", shared=("path.piste_id",), **{"query.revision": "1-0"}
    ),
    ("GET", "/api/v1/days/{day_id}/runs/{run_id}/pistes"): ride_case("path.day_id", "path.run_id"),
    ("POST", "/api/v1/days/{day_id}/rides/pistes"): ride_case(
        "path.day_id", "body.run_id", shared=("body.piste_ids[]",), **{"body.revision": "1-0"}
    ),
    ("PUT", "/api/v1/days/{day_id}/runs/{run_id}/pistes/{piste_id}"): ride_case(
        "path.day_id", "path.run_id", shared=("path.piste_id", "body.piste_ids[]"), **{"body.revision": "1-0"}
    ),
    ("GET", "/api/v1/days/{day_id}/lifts/{lift_id}/pistes"): ride_case("path.day_id", shared=("path.lift_id",)),
    ("POST", "/api/v1/days/{day_id}/laps"): lap_case("POST"),
    ("PUT", "/api/v1/days/{day_id}/laps/{at}"): lap_case("PUT"),
    ("DELETE", "/api/v1/days/{day_id}/laps/{at}"): lap_case("DELETE"),
    ("PUT", "/api/v1/ticket-prices/{area_id}/{season}"): price_case(amount="60", currency="CHF"),
    ("DELETE", "/api/v1/ticket-prices/{area_id}/{season}"): price_case(),
    ("GET", "/api/v1/imports"): Case(make=with_upload),
    ("POST", "/api/v1/imports/files"): Case(
        make=with_upload,
        plain={
            "body.file": ("day.gpx", b"<gpx/>"),
            "body.bulk": True,
            "body.strava_activity": "5",
            "body.title": "Morning",
            "body.sport_type": "Snowboard",
        },
    ),
    ("POST", "/api/v1/imports/known"): Case(make=with_bulk_upload, plain={"body.strava_activities[]": "5"}),
    ("POST", "/api/v1/imports/cancel"): Case(make=with_bulk_upload),
    ("DELETE", "/api/v1/imports/{upload_id}"): Case(make=own_upload, owned=frozenset({"path.upload_id"})),
    ("GET", "/api/v1/deleted-days"): Case(make=deleted_day),
    ("POST", "/api/v1/deleted-days/{deleted_id}/restore"): Case(
        make=own_deleted_day, owned=frozenset({"path.deleted_id"})
    ),
    ("GET", "/api/v1/settings"): Case(),
    ("PATCH", "/api/v1/settings"): Case(
        make=plain_make,
        plain={
            "body.language": "en",
            "body.time_zone": "Europe/Zurich",
            "body.season_start.month": 9,
            "body.season_start.day": 1,
            "body.excluded_lift_types[]": "t-bar",
            "body.summary_email": True,
            "body.newsletter": True,
            "body.theme": "dark",
        },
    ),
    ("POST", "/api/v1/settings/detected-time-zone"): Case(make=plain_make, plain={"body.time_zone": "Europe/Zurich"}),
    ("GET", "/api/v1/strava"): Case(make=with_strava, shared_setup=none_linked),
    ("PATCH", "/api/v1/strava"): Case(
        make=with_strava, shared_setup=all_linked, plain={"body.may_write": False, "body.may_read_private": False}
    ),
    ("DELETE", "/api/v1/strava"): Case(make=with_strava, shared_setup=all_disconnectable, plain={"query.days": True}),
    ("POST", "/api/v1/strava/sync"): Case(make=with_strava, shared_setup=all_linked),
    ("GET", "/api/v1/polar"): Case(make=connect_polar, shared_setup=no_polar),
    ("DELETE", "/api/v1/polar"): Case(make=connect_polar, shared_setup=no_polar, plain={"query.days": True}),
    ("POST", "/api/v1/polar/connect"): Case(make=plain_make),
    ("POST", "/api/v1/polar/look"): Case(make=plain_make, shared_setup=all_on_polar, plain={"body.reason": "opened"}),
    ("POST", "/api/v1/feedback"): Case(make=plain_make, plain={"body.text": "Walk", "body.page": "/"}),
    ("POST", "/api/v1/client-errors"): Case(
        make=plain_make,
        plain={"body.name": "TypeError", "body.route": "/", "body.asset": ASSET, "body.line": 1, "body.column": 1},
    ),
}
# Pinned: operations that are the same for every user, and reads that show no rows of an owned model
SHARED_OPERATIONS = frozenset(
    {("GET", "/api/v1/areas/{area_id}/map"), ("GET", "/api/v1/map-config"), ("GET", "/api/v1/networks")}
)
NO_USER_DATA = frozenset({("GET", "/api/v1/me"), ("GET", "/api/v1/settings")})


@override_settings(BULK_IMPORT_ENABLED=True, POLAR_CLIENT_ID="invented", POLAR_CLIENT_SECRET="invented")
class RealApiWalk(TestCase):
    def setUp(self):
        # A lift type to choose in the settings; the walk's few lifts offer none
        offered = patch.object(LiftFilterConfig, "get_popular_lift_types", return_value=[("t-bar", "T-Bar")])
        offered.start()
        self.addCleanup(offered.stop)
        # Nothing is queued, so nothing ever calls Strava
        queue = patch("activities.strava_link.sync_user_activities_task.delay")
        queue.start()
        self.addCleanup(queue.stop)
        # Nor Polar
        look = patch("activities.tasks.look_at_polar_task.apply_async")
        look.start()
        self.addCleanup(look.stop)
        # Nor a removal of days
        removal = patch("activities.tasks.remove_source_task.delay")
        removal.start()
        self.addCleanup(removal.stop)
        # A disconnect revokes nothing: there is no token, and no way out
        revoke = patch("activities.strava_link.disconnect_strava", return_value=True)
        revoke.start()
        self.addCleanup(revoke.stop)
        # A write of a day is sent with one revision for both users: also for a day with rows in the log
        revision = patch("activities.ride_edits.revision", return_value="1-0")
        revision.start()
        self.addCleanup(revision.stop)
        # A client build with the one asset that the error report names
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        assets = Path(folder.name) / "static" / "app" / "assets"
        assets.mkdir(parents=True)
        (assets / ASSET).touch()
        base = override_settings(BASE_DIR=Path(folder.name))
        base.enable()
        self.addCleanup(base.disable)

    def test_no_cross_user_problems(self):
        a = User.objects.create_user("a", first_name="Ann")
        b = User.objects.create_user("b")
        problems = cross_user_problems(v1, CASES, a, b, SHARED_OPERATIONS, NO_USER_DATA)
        self.assertEqual(problems, [])

    def test_passes_when_both_users_have_one(self):
        a = User.objects.create_user("a", first_name="Ann")
        b = User.objects.create_user("b")
        cases = {**CASES, ("GET", "/api/v1/passes"): passes_case(b)}
        self.assertEqual(cross_user_problems(v1, cases, a, b, SHARED_OPERATIONS, NO_USER_DATA), [])

    def test_ticket_days_of_a_season(self):
        a = User.objects.create_user("a", first_name="Ann")
        b = User.objects.create_user("b")
        cases = {**CASES, ("GET", "/api/v1/ticket-days"): ticket_days_case("2025-2026")}
        self.assertEqual(cross_user_problems(v1, cases, a, b, SHARED_OPERATIONS, NO_USER_DATA), [])

    def test_days_of_a_lift_and_of_a_piste(self):
        a = User.objects.create_user("a", first_name="Ann")
        b = User.objects.create_user("b")
        for param in DAY_IDS[1:]:
            cases = {**CASES, ("GET", "/api/v1/days"): days_case(param)}
            with self.subTest(param):
                self.assertEqual(cross_user_problems(v1, cases, a, b, SHARED_OPERATIONS, NO_USER_DATA), [])

    def test_a_piste_of_which_each_user_skied_one_half(self):
        a = User.objects.create_user("a", first_name="Ann")
        b = User.objects.create_user("b")
        made = {}

        def setup():
            area = make_covered_area()
            ways = [make_piste(area), make_piste(area)]
            Piste.objects.filter(pk__in=[way.pk for way in ways]).update(name="Run", length=500)
            ride(b, area, ways[1:])
            make_pass(b, skiarea=area)
            made.update(area=area, first=ways[0])
            return {"path.area_id": area.pk}

        def make(owner, shared):
            ride(owner, made["area"], [made["first"]])
            make_pass(owner, skiarea=made["area"])
            return {}

        key = ("GET", "/api/v1/areas/{area_id}/ridden")
        case = Case(make=make, shared_setup=setup, shared=frozenset({"path.area_id"}), plain={"query.season": ""})
        self.assertEqual(cross_user_problems(v1, {**CASES, key: case}, a, b, SHARED_OPERATIONS, NO_USER_DATA), [])

    def test_areas_with_a_search_and_with_a_season(self):
        a = User.objects.create_user("a", first_name="Ann")
        b = User.objects.create_user("b")
        variants = (
            areas_case(q="alp", make=on_searched_area, shared_setup=search_setup),
            areas_case(season="2025-2026", make=on_new_area),
        )
        for case in variants:
            cases = {**CASES, ("GET", "/api/v1/areas"): case}
            with self.subTest(case.plain):
                self.assertEqual(cross_user_problems(v1, cases, a, b, SHARED_OPERATIONS, NO_USER_DATA), [])

    def test_next_areas_off_a_pass_and_with_a_season(self):
        a = User.objects.create_user("a", first_name="Ann")
        b = User.objects.create_user("b")
        # A day before the passes start: the visited areas and the next pass
        for day, season in (("2020-01-01", ""), ("2026-01-10", "2025-2026")):
            case = Case(make=on_new_area, plain={"query.date": day, "query.season": season})
            cases = {**CASES, ("GET", "/api/v1/areas/next"): case}
            with self.subTest(day):
                self.assertEqual(cross_user_problems(v1, cases, a, b, SHARED_OPERATIONS, NO_USER_DATA), [])

    def test_most_ridden_with_a_season(self):
        a = User.objects.create_user("a", first_name="Ann")
        b = User.objects.create_user("b")
        case = Case(make=on_new_favourite, plain={"query.season": "2025-2026"})
        cases = {**CASES, ("GET", "/api/v1/areas/most-ridden"): case}
        self.assertEqual(cross_user_problems(v1, cases, a, b, SHARED_OPERATIONS, NO_USER_DATA), [])

    def test_area_totals_with_a_season(self):
        a = User.objects.create_user("a", first_name="Ann")
        b = User.objects.create_user("b")
        cases = {**CASES, ("GET", "/api/v1/areas/totals"): Case(make=on_new_area, plain={"query.season": "2025-2026"})}
        self.assertEqual(cross_user_problems(v1, cases, a, b, SHARED_OPERATIONS, NO_USER_DATA), [])


@override_settings(ROOT_URLCONF="api.tests.support")
class WalkCatches(TestCase):
    """Each correct endpoint passes; its leaking twin, registered only here, is reported."""

    def setUp(self):
        self.a, self.b = User.objects.create_user("a"), User.objects.create_user("b")

    def run_walk(self, endpoint, case, **kwargs):
        api = build(endpoint)
        key = (endpoint[0].upper(), "/api/v1" + endpoint[1])
        if endpoint[3].__dict__.get("_shared_reason"):
            kwargs["shared_operations"] = {key}
        return cross_user_problems(api, {key: case}, self.a, self.b, **kwargs)

    def ok(self, *args, **kwargs):
        self.assertEqual(self.run_walk(*args, **kwargs), [])

    def bad(self, text, *args, **kwargs):
        problems = self.run_walk(*args, **kwargs)
        self.assertTrue(any(text in p for p in problems), problems)

    def test_shared_id_with_own_data(self):
        def good(request, area_id: int):
            area = request.scope.get(SkiArea, pk=area_id)
            return Status(200, {"n": request.scope.mine(Activity).filter(ski_area=area).count()})

        def leak(request, area_id: int):
            return {"n": request.scope.get(SkiArea, pk=area_id).activity_set.count()}

        url = "/areas/{area_id}/ridden"
        case = Case(make=on_area, shared_setup=area_setup, shared=frozenset({"path.area_id"}))
        self.ok(("get", url, Num, good), case)
        self.bad("B's response changes with A's data", ("get", url, Num, leak), case)
        self.bad("not declared", ("get", url, Num, good), Case(make=on_area))

    def test_lists(self):
        @paginate(PageNumberPagination, page_size=50, max_page_size=100)
        def good(request):
            return request.scope.mine(Activity).order_by("pk")

        def leak(request):
            return Activity.objects.order_by("pk")

        def unrelated(request):
            return []

        def cached(request):
            if cache.get("k") is None:
                cache.set("k", [{"id": x.pk, "name": x.name} for x in request.scope.mine(Activity)])
            return cache.get("k")

        self.ok(("get", "/l", list[Row], good), Case(make=plain_make))
        self.bad("B's response changes", ("get", "/l", list[Row], leak), Case(make=plain_make))
        self.bad("creates no data", ("get", "/l", list[Row], leak), Case())
        self.bad("doesn't show A's data", ("get", "/l", list[Row], unrelated), Case(make=plain_make))
        self.bad("(cache)", ("get", "/l", list[Row], cached), Case(make=plain_make))

    def test_bodies(self):
        def good(request, body: Body):
            for item in body.items:
                request.scope.get(Activity, pk=item.activity_id)
            return {"n": 1}

        def leak(request, body: Body):
            return {"n": Activity.objects.filter(pk__in=[i.activity_id for i in body.items]).count()}

        def first_only(request, body: Body):
            request.scope.get(Activity, pk=body.items[0].activity_id)
            return {"n": 1}

        def root(request, body: list[One]):
            return {"n": 1}

        def root_ids(request, body: list[int]):
            return {"n": 1}

        def free(request, body: Free):
            return {"n": 1}

        def free_root(request, body: dict):
            return {"n": 1}

        name = "body.items[].activity_id"
        case = Case(make=owned(name), owned=frozenset({name}), plain={"body.note": "x"})
        self.ok(("post", "/p", Num, good), case)
        self.bad("foreign id gives 200", ("post", "/p", Num, leak), case)
        self.bad("foreign id gives 200", ("post", "/p", Num, first_only), case)
        self.bad("not declared", ("post", "/p", Num, good), Case(make=plain_make))
        self.bad("an id cannot be plain", ("post", "/p", Num, good), Case(plain={"body.note": "", name: 1}))
        self.bad("root array", ("post", "/p", Num, root), Case())
        self.bad("root array", ("post", "/p", Num, root_ids), Case())
        self.bad("free-form", ("post", "/p", Num, free), Case())
        self.bad("free-form", ("post", "/p", Num, free_root), Case())

    def test_nested_owner(self):
        def good(request, lap_id: int):
            return {"n": request.scope.get(Lap, pk=lap_id).lap_index}

        def leak(request, lap_id: int):
            return {"n": Lap.objects.get(pk=lap_id).lap_index}

        def make(owner, shared):
            return {"path.lap_id": make_lap(make_activity(owner)).pk}

        case = Case(make=make, owned=frozenset({"path.lap_id"}))
        self.ok(("get", "/laps/{lap_id}", Num, good), case)
        self.bad("foreign id gives 200", ("get", "/laps/{lap_id}", Num, leak), case)

    def test_writes(self):
        def good(request):
            request.scope.mine(Activity).update(name="new")
            return {"n": 1}

        def leak(request):
            Activity.objects.update(name="new")
            return {"n": 1}

        def delete(request, act_id: int):
            request.scope.get(Activity, pk=act_id).delete()
            return Status(204, None)

        self.ok(("post", "/rename", Num, good), Case(make=plain_make))
        self.bad("B changed A's rows", ("post", "/rename", Num, leak), Case(make=plain_make))
        case = Case(make=owned("path.act_id"), owned=frozenset({"path.act_id"}))
        self.ok(("delete", "/a/{act_id}", {204: None}, delete), case)

    def test_shared_operations(self):
        @shared_data("map")
        def good(request, area_id: int):
            return {"id": area_id, "name": request.scope.get(SkiArea, pk=area_id).name}

        @shared_data("map")
        def leak(request, area_id: int):
            return {"id": area_id, "name": str(request.scope.get(SkiArea, pk=area_id).activity_set.count())}

        @shared_data("map")
        def who(request, area_id: int):
            return {"id": request.user.pk, "name": ""}

        url = "/areas/{area_id}/map"
        case = Case(make=on_area, shared_setup=area_setup, shared=frozenset({"path.area_id"}))
        self.ok(("get", url, Row, good), case)
        self.bad("shared response differs", ("get", url, Row, leak), case)
        self.bad("shared response differs", ("get", url, Row, who), case)
        empty = Case(shared_setup=area_setup, shared=frozenset({"path.area_id"}))
        self.bad("creates no data", ("get", url, Row, leak), empty)

    def test_missing_case_and_pin(self):
        def e(request):
            return {"n": 1}

        api = build(("get", "/e", Num, e))
        self.assertEqual(cross_user_problems(api, {}, self.a, self.b), ["GET /api/v1/e: no case"])
        key = ("GET", "/api/v1/e")
        self.assertEqual(cross_user_problems(api, {key: Case()}, self.a, self.b, no_user_data={key}), [])
        self.assertIn("pinned", cross_user_problems(api, {key: Case()}, self.a, self.b, {key}, {key})[0])
