"""Builds the "Download my data" ZIPs.

``entries`` yields its files one after the other, so that never more than one chunk of days is in memory.

Only the fields listed here are exported: add a field on purpose, never by serialising a whole model. The one exception
is the Strava profile, which is exported as stored, without what ``_without_secrets`` leaves out. Every query is
filtered by the owner, and the number of queries does not grow with the number of activities inside one chunk.
"""

import json
import re
import unicodedata
import zipfile
from contextlib import closing
from datetime import timezone as dt_timezone
from tempfile import TemporaryFile
from xml.sax.saxutils import escape

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.db.models import Prefetch

from activities.devices import shown_device
from activities.models import (
    Activity,
    ActivityBadge,
    ActivitySource,
    IgnoredSource,
    Lap,
    LiftRide,
    PisteRide,
    PolarConnection,
    RideCorrection,
    StoredTrack,
    Trip,
    UploadedFile,
)
from activities.sport_types import plain_type
from cost.models import SeasonPass, TicketPrice

from .models import UserProfile

FORMAT = 2
# One ZIP. Gunicorn stops a web worker after 30 s, also while it sends, so this limits the time it takes to send one
MAX_ZIP_BYTES = 10 * 1024 * 1024
# All parts of a prepared download together
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
# Uploaded files above this, as stored, aren't offered: README and page name the contact address. An uploaded file is
# never split, so with a higher value a larger one becomes a ZIP of its own
MAX_UPLOAD_MB = 10
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
CONTACT = "contact@slopelog.com"
CHUNK_SIZE = 100

README = """Your Slopelog data
==================

slopelog.json  Your account with all email addresses, settings, Strava profile, trips, season passes, ticket prices,
               ignored imports and a list of your uploaded files.
days/          One JSON file per ski day with laps and lift and piste rides, named after its id.
tracks/        One GPX 1.1 file per day with a GPS track, named after the same id, with the recording device where
               it is known. The tracks hold positions only.
uploads/       The original files you uploaded, compressed with gzip, named after their id in slopelog.json.
{polar_folder}
Not in this download:
- Uploaded files above {max_mb} MB (compressed). Write to {contact} for them.
- Some recording details, such as the time and height of each point of a track.
  Days from Strava: Slopelog doesn't store the time and height of each point. Strava's own account export has them.
  Days from a file: both are in the file you uploaded, in uploads/.
{polar_days}- Your password and the keys of {connections}.

The download has several parts, and your {own_parts} have parts of their own.
Each file is in one of them: unpack all parts into the same folder.
Times are UTC (ISO 8601). Durations are in seconds, distances and altitudes in metres. Speeds are as recorded.
"""
# The format is that of ``pack`` in activities/ingest/polar.py
README_POLAR_FOLDER = """polar/         The track of each day from Polar with the time and height of each point: one JSON file per day,
               compressed with gzip, named after the same id. The data comes from Polar.
               Format: {"version": 1, "points": [[time, lat, lon, height], ...]}
               time is in milliseconds since 1970-01-01 00:00 UTC, lat and lon in degrees (WGS84), height in metres.
               Where Polar sends no height, it is copied from another point, usually the one before.
"""
README_POLAR_DAYS = "  Days from Polar: both are in polar/.\n"

# A key of the Strava profile that contains one of these is left out, whatever the case
SECRET_WORDS = ("token", "secret", "password", "authorization")

# Everything XML 1.0 does not allow, even escaped
XML_INVALID = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


class ExportTooLarge(Exception):
    """The download goes beyond a size limit."""


def _time(value):
    return value.astimezone(dt_timezone.utc).isoformat(timespec="seconds") if value else None


def _day(value):
    return value.isoformat() if value else None


def _money(value):
    return None if value is None else {"amount": str(value.amount), "currency": str(value.currency)}


def _named(obj):
    return None if obj is None else {"id": obj.pk, "name": obj.name}


def _summary(obj):
    """The figures activities and laps share."""
    elapsed = obj.total_elapsed_time
    return {
        "total_elapsed_time": None if elapsed is None else elapsed.total_seconds(),
        "total_distance": obj.total_distance,
        "total_ascent": obj.total_ascent,
        "total_descent": obj.total_descent,
        "avg_speed": obj.avg_speed,
        "max_speed": obj.max_speed,
    }


def _ride(ride, infrastructure):
    way = infrastructure.way
    return {"name": infrastructure.name, "osm_id": way.osm_id if way else None, "timestamp": _time(ride.timestamp)}


def _lap(lap):
    return {
        "lap_index": lap.lap_index,
        "start_time": _time(lap.start_time),
        "end_time": _time(lap.end_time),
        **_summary(lap),
        "min_altitude": lap.min_altitude,
        "max_altitude": lap.max_altitude,
        "avg_heart_rate": lap.avg_heart_rate,
        "max_heart_rate": lap.max_heart_rate,
        "total_calories": lap.total_calories,
        "lift_rides": [{**_ride(ride, ride.aerialway), "uphill": ride.uphill} for ride in lap.liftride_set.all()],
        "piste_rides": [_ride(ride, ride.piste) for ride in lap.pisteride_set.all()],
    }


def _activity(activity):
    timer = activity.total_timer_time
    return {
        "id": activity.pk,
        "name": activity.name,
        "type": plain_type(activity.type),
        "start_time": _time(activity.start_time),
        "timezone": activity.timezone,
        **_summary(activity),
        "total_timer_time": None if timer is None else timer.total_seconds(),
        "avg_heart_rate": activity.avg_heart_rate,
        "max_heart_rate": activity.max_heart_rate,
        "total_calories": activity.total_calories,
        "device_name": activity.device_name,
        "sport_profile_name": activity.sport_profile_name,
        "manually_modified": activity.manually_modified,
        "ski_area": _named(activity.ski_area),
        "trip_id": activity.trip_id,
        "cost": _money(activity.cost),
        "value": _money(activity.value),
        "sources": [
            {
                "provider": s.provider,
                "external_id": s.external_id,
                "canonical": s.canonical,
                "imported_on": _time(s.imported_on),
                "last_synced_on": _time(s.last_synced_on),
            }
            for s in activity.sources.all()
        ],
        "badges": [
            {"natural_key": b.badge.natural_key, "name": b.badge.name, "achieved_on": _time(b.achieved_on)}
            for b in activity.badges.all()
        ],
        "laps": [_lap(lap) for lap in activity.laps.all()],
        "corrections": [
            {"kind": c.kind, "created_at": _time(c.created_at), "before": c.before, "after": c.after}
            for c in activity.corrections.all()
        ],
    }


def _activities(user):
    lift_rides = (
        LiftRide.objects.select_related("aerialway__way")
        .defer("aerialway__geom", "aerialway__way__tags")
        .order_by("timestamp", "pk")
    )
    piste_rides = (
        PisteRide.objects.select_related("piste__way")
        .defer("piste__geom", "piste__way__tags")
        .order_by("timestamp", "pk")
    )
    laps = (
        Lap.objects.defer("geom")
        .order_by("lap_index", "start_time", "pk")
        .prefetch_related(Prefetch("liftride_set", lift_rides), Prefetch("pisteride_set", piste_rides))
    )
    return (
        Activity.objects.filter(user=user)
        .select_related("ski_area")
        .defer("polyline", "summary_polyline", "ski_area__geom", "ski_area__tags")
        .prefetch_related(
            Prefetch("laps", laps),
            Prefetch("sources", ActivitySource.objects.filter(user=user).order_by("pk")),
            Prefetch("badges", ActivityBadge.objects.select_related("badge").order_by("pk")),
            Prefetch("corrections", RideCorrection.objects.order_by("created_at", "pk")),
        )
        .order_by("start_time", "pk")
    )


def _gpx(activity):
    name = escape(XML_INVALID.sub("", activity.name))
    device = escape(XML_INVALID.sub("", shown_device(activity.device_name) or ""))
    # GPX 1.1 wants it after the name
    source = f"<src>{device}</src>" if device else ""
    # GeoDjango stores (x, y) = (longitude, latitude)
    points = "".join(f'<trkpt lat="{point[1]:.7f}" lon="{point[0]:.7f}"/>' for point in activity.geom.coords)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1" creator="Slopelog">'
        f"<trk><name>{name}</name>{source}<trkseg>{points}</trkseg></trk></gpx>\n"
    )


def _profile(user):
    profile = UserProfile.objects.filter(user=user).first() or UserProfile(user=user)
    return {
        "language": profile.language,
        "timezone": profile.timezone,
        "metric_units": profile.metric_units,
        "dark_mode": profile.dark_mode,
        "excluded_lift_types": profile.excluded_lift_types,
        "season_start_month": profile.season_start_month,
        "season_start_day": profile.season_start_day,
        "opt_in_newsletter": profile.opt_in_newsletter,
        "opt_in_summary_email": profile.opt_in_summary_email,
        "opt_in_strava_write": profile.opt_in_strava_write,
        "strava_read_private": profile.strava_read_private,
        "is_premium": profile.is_premium,
        "premium_plan": profile.premium_plan,
        "premium_expires_at": _time(profile.premium_expires_at),
        "premium_granted_at": _time(profile.premium_granted_at),
        "premium_payment_source": profile.premium_payment_source,
        "last_strava_sync": _time(profile.last_strava_sync),
        "beta_tester": profile.beta_tester,
    }


def _validity(obj):
    return {"valid_from": _day(obj.valid_from), "valid_until": _day(obj.valid_until), "price": _money(obj.price)}


def _without_secrets(value):
    """``value``, any JSON, without the keys that contain one of SECRET_WORDS, at every depth."""
    if isinstance(value, dict):
        return {
            key: _without_secrets(inner)
            for key, inner in value.items()
            if not any(word in key.lower() for word in SECRET_WORDS)
        }
    if isinstance(value, list):
        return [_without_secrets(inner) for inner in value]
    return value


def _account(user):
    return {
        "username": user.username,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "email": user.email,
        "email_addresses": [
            {"address": address.email, "confirmed": address.verified, "primary": address.primary}
            for address in EmailAddress.objects.filter(user=user).order_by("pk")
        ],
        "date_joined": _time(user.date_joined),
        "last_login": _time(user.last_login),
    }


def _strava(user):
    account = SocialAccount.objects.filter(user=user, provider="strava").first()
    return {
        "connected": account is not None,
        "athlete_id": account.uid if account else None,
        "date_joined": _time(account.date_joined) if account else None,
        "last_login": _time(account.last_login) if account else None,
        "profile": _without_secrets(account.extra_data) if account else {},
    }


def _polar(user):
    """The dates of the connection, if there is one."""
    dates = PolarConnection.objects.filter(user=user).values("connected_on", "last_looked_on", "history_from").first()
    if dates is None:
        return {}
    return {
        "polar": {
            "connected_on": _time(dates["connected_on"]),
            "last_looked_on": _time(dates["last_looked_on"]),
            "history_from": _day(dates["history_from"]),
        }
    }


def _general(user):
    """Everything but the days."""
    passes = (
        SeasonPass.objects.filter(user=user)
        .select_related("skiarea", "skiarea_network")
        .defer("skiarea__geom", "skiarea__tags")
        .order_by("valid_from", "pk")
    )
    prices = (
        TicketPrice.objects.filter(user=user)
        .select_related("skiarea")
        .defer("skiarea__geom", "skiarea__tags")
        .order_by("valid_from", "pk")
    )
    # Not the id notes (no data, never processed): they are no uploads
    uploads = (
        UploadedFile.objects.filter(user=user)
        .exclude(compressed_bytes=0, processed_on=None)
        .select_related("source")
        .defer("data")
        .order_by("created_on", "pk")
    )
    return {
        "format": FORMAT,
        "account": _account(user),
        "profile": _profile(user),
        "strava": _strava(user),
        **_polar(user),
        "trips": [
            {"id": t.pk, "name": t.name, "start_date": _day(t.start_date), "end_date": _day(t.end_date)}
            for t in Trip.objects.filter(user=user).order_by("start_date", "pk")
        ],
        "season_passes": [
            {"ski_area": _named(p.skiarea), "network": _named(p.skiarea_network), **_validity(p)} for p in passes
        ],
        "ticket_prices": [{"ski_area": _named(p.skiarea), "name": p.name, **_validity(p)} for p in prices],
        "ignored_sources": [
            {
                "provider": i.provider,
                "external_id": i.external_id,
                "ignored_on": _time(i.ignored_on),
                "start": _time(i.start),
                "end": _time(i.end),
            }
            for i in IgnoredSource.objects.filter(user=user).order_by("ignored_on", "pk")
        ],
        "uploads": [
            {
                "id": u.pk,
                "original_name": u.original_name,
                "size_bytes": u.size_bytes,
                "status": u.status,
                "error": u.error,
                "created_on": _time(u.created_on),
                "processed_on": _time(u.processed_on),
                "activity_id": u.source.activity_id if u.source else None,
                "bulk": u.bulk,
                "strava_id": u.strava_id,
                "title": u.title,
                "sport_type": u.sport_type,
            }
            for u in uploads
        ],
    }


def _json(data):
    return json.dumps(data, ensure_ascii=False, indent=1)


def _readme(user):
    """It names Polar only for a user with a day from there, or connected to it."""
    polar_days = StoredTrack.objects.filter(source__user=user).exists()
    connected = PolarConnection.objects.filter(user=user).exists()
    return README.format(
        max_mb=MAX_UPLOAD_MB,
        contact=CONTACT,
        polar_folder=README_POLAR_FOLDER if polar_days else "",
        own_parts="uploaded files and your tracks from Polar" if polar_days else "uploaded files",
        polar_days=README_POLAR_DAYS if polar_days else "",
        connections="the Strava and Polar connections" if connected else "the Strava connection",
    )


def entries(user):
    """Yield the files of the user's download as (name, text). A day's files follow each other."""
    yield "README.txt", _readme(user)
    yield "slopelog.json", _json(_general(user))
    for activity in _activities(user).iterator(chunk_size=CHUNK_SIZE):
        yield f"days/{activity.pk}.json", _json(_activity(activity))
        if activity.geom:
            yield f"tracks/{activity.pk}.gpx", _gpx(activity)


def upload_name(upload_id, original_name):
    """The name of an uploaded file in the download: safe on every system, with the ending of what was uploaded."""
    name = unicodedata.normalize("NFC", original_name)
    stem, ending = re.fullmatch(r"(.*?)(\.gpx|\.fit)?(?:\.gz)?", name, re.IGNORECASE | re.DOTALL).groups()
    # At most 50 characters: some systems allow 255 bytes for a name
    stem = re.sub(r"[^\w ()+-]", "_", stem)[:50].strip()
    return f"uploads/{upload_id}-{stem}{(ending or '.gpx').lower()}.gz"


def _most_bytes(name, data):
    """The most that ``data`` can take up in a ZIP, with both of its headers.

    Text that doesn't compress grows a little: the same bound as zlib's ``compressBound``.
    """
    return len(data) + (len(data) >> 12) + (len(data) >> 14) + (len(data) >> 25) + 13 + 30 + 46 + 2 * len(name)


def build_parts(user, files):
    """Write the user's download as ZIPs of at most MAX_ZIP_BYTES each. README and slopelog.json come first.

    Appends one unnamed temporary file per part to ``files``, which the caller closes, also after an error. Raises
    ExportTooLarge if the parts outgrow MAX_DOWNLOAD_BYTES, or a single file MAX_ZIP_BYTES.
    """
    remaining = entries(user)
    entry = next(remaining, None)
    finished = 0
    while entry is not None:
        part = TemporaryFile()
        files.append(part)
        index = 22  # the central directory, written at the end
        with closing(zipfile.ZipFile(part, "w", compression=zipfile.ZIP_DEFLATED)) as archive:
            while entry is not None:
                name, data = entry[0], entry[1].encode()
                if index > 22 and part.tell() + index + _most_bytes(name, data) > MAX_ZIP_BYTES:
                    break
                archive.writestr(name, data)
                index += 46 + len(name)
                if finished + part.tell() + index > MAX_DOWNLOAD_BYTES:
                    raise ExportTooLarge
                entry = next(remaining, None)
        if part.tell() > MAX_ZIP_BYTES:
            raise ExportTooLarge
        finished += part.tell()
