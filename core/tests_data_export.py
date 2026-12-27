"""Tests for "Download my data". All data here is synthetic, and no exported content is printed."""

import json
import zipfile
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from xml.etree import ElementTree

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities.models import (
    Activity,
    ActivityBadge,
    ActivitySource,
    Badge,
    IgnoredSource,
    PisteRide,
    PolarConnection,
    RideCorrection,
    StoredTrack,
    Trip,
    UploadedFile,
)
from activities.tests.helpers import make_activity, make_lift_ride
from core.export import MAX_UPLOAD_MB, SECRET_WORDS, build_parts, entries, upload_name
from core.models import UserProfile
from cost.models import SeasonPass, TicketPrice
from osm.models import Aerialway, Node, Piste, SkiArea, SkiAreaNetwork, Way

URL = reverse("data_export")
GPX = "{http://www.topografix.com/GPX/1/1}"
WHEN = datetime(2026, 1, 10, 9, 30, 15, 999, tzinfo=timezone.utc)
UPLOAD_BYTES = b"synthetic-upload-bytes"
PLANTED = "synthetic-planted-value"  # stands under every key that is to be left out

NOT_LINKED = {"connected": False, "athlete_id": None, "date_joined": None, "last_login": None, "profile": {}}
S = {"total_elapsed_time", "total_distance", "total_ascent", "total_descent", "avg_speed", "max_speed"}
A = {"id", "name"}
V = {"valid_from", "valid_until", "price"}


def make_profile(label):
    """What Strava answers at sign-in, with keys planted at several depths that are to be left out."""
    return {
        "id": 9000,
        "firstname": label,
        "city": f"{label} city",
        "Access_Token": PLANTED,
        "clubs": [
            {"name": f"{label} club", "clientSecret": PLANTED, "more": [[{"PASSWORD_hash": PLANTED, "kept": 1}]]}
        ],
        "login": {"Authorization": {"kind": PLANTED}, "scope": "read"},
    }


def make_user(username):
    user = User.objects.create_user(username, f"{username}@example.com", "pw-synthetic-123")
    UserProfile.objects.update_or_create(user=user, defaults={"profile_confirmed": True})
    return user


def make_world():
    """Shared OSM rows: a ski area, a network, a lift and a piste."""
    nodes = [Node.objects.create(osm_id=i, geom=f"SRID=4326;POINT(7.{i} 46.{i})") for i in (1, 2)]
    lift_way = Way.objects.create(osm_id=501)
    piste_way = Way.objects.create(osm_id=601)
    piste_way.nodes.set(nodes, through_defaults={"sequence": 0})
    return {
        "area": SkiArea.objects.create(osm_id=1, name="Test Area"),
        "network": SkiAreaNetwork.objects.create(name="Test Network"),
        "lift": Aerialway.objects.create(way=lift_way, aerialway="chair_lift", name="Test Lift"),
        "piste": Piste.objects.create(way=piste_way, name="Test Piste"),
        "badge": Badge.objects.create(natural_key="test_badge", name="Test badge", description="d"),
    }


def make_full_activity(user, world, number, when=WHEN, name="Ski day", trip=None):
    activity = make_activity(user, when, number)
    activity.name = name
    activity.geom = LineString((7.1, 46.5), (7.2, 46.6), srid=4326)
    activity.ski_area = world["area"]
    activity.trip = trip
    activity.polyline = "synthetic-polyline"
    activity.cost = 12
    activity.save()
    lap = make_lift_ride(activity, world["lift"], when).lap
    PisteRide.objects.create(lap=lap, piste=world["piste"], timestamp=when)
    ActivityBadge.objects.create(activity=activity, badge=world["badge"], achieved_on=when)
    ActivitySource.objects.create(activity=activity, user=user, provider="strava", external_id=str(number))
    RideCorrection.objects.create(
        activity=activity, kind="lift_delete", ride_id=number, before={"lap_index": number}, activity_version=1
    )
    for kind in ("piste_add", "piste_edit"):
        RideCorrection.objects.create(
            activity=activity, kind=kind, ride_id=number, after={"lap_index": number}, activity_version=1
        )
    return activity


def make_everything(user, world, number, label):
    """One row of each exported kind, with ``label`` in every free-text field."""
    trip = Trip.objects.create(
        user=user, name=f"{label} trip", start_date=date(2026, 1, 10), end_date=date(2026, 1, 11)
    )
    activity = make_full_activity(user, world, number, name=f"{label} day", trip=trip)
    dates = {"valid_from": date(2025, 11, 1), "valid_until": date(2026, 4, 30)}
    SeasonPass.objects.create(user=user, skiarea=world["area"], price=500, **dates)
    SeasonPass.objects.create(user=user, skiarea_network=world["network"], price=700, **dates)
    TicketPrice.objects.create(user=user, skiarea=world["area"], name=f"{label} ticket", price=60, **dates)
    IgnoredSource.objects.create(user=user, provider="file", external_id=f"{label}-ignored")
    UploadedFile.objects.create(
        user=user,
        sha256=f"{number:064d}",
        original_name=f"{label}.gpx",
        bulk=True,
        strava_id=7000 + number,
        title=f"{label} title",
        sport_type="Snowboard",
        data=UPLOAD_BYTES,
        size_bytes=len(UPLOAD_BYTES),
        compressed_bytes=1,
        source=ActivitySource.objects.create(activity=activity, user=user, provider="file", external_id=f"{label}-f"),
    )
    User.objects.filter(pk=user.pk).update(first_name=f"{label} first", last_name=f"{label} last")
    user.refresh_from_db()
    EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
    EmailAddress.objects.create(user=user, email=f"{label}-second@example.com", verified=False, primary=False)
    account = SocialAccount.objects.create(
        user=user, provider="strava", uid=str(9000 + number), extra_data=make_profile(label)
    )
    app = SocialApp.objects.get_or_create(provider="strava", name="strava", client_id="1", secret="s")[0]
    SocialToken.objects.create(app=app, account=account, token=f"{label}-token", token_secret=f"{label}-refresh")
    return activity


def export_zip(user):
    files = []
    build_parts(user, files)
    (file,) = files
    return zipfile.ZipFile(file)


def walk(value):
    """Every key and every single value of some JSON, at every depth."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from walk(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from walk(inner)
    else:
        yield value


class ExportContentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = make_world()
        cls.user = make_user("owner")
        cls.other = make_user("stranger")
        cls.activity = make_everything(cls.user, cls.world, 1, "mine")
        make_everything(cls.other, cls.world, 2, "theirs")
        TicketPrice.objects.create(
            user=None,
            skiarea=cls.world["area"],
            name="public ticket",
            price=80,
            valid_from=date(2024, 11, 1),
            valid_until=date(2025, 4, 30),
        )

    def data(self):
        return json.loads(export_zip(self.user).read("slopelog.json"))

    def day(self):
        return json.loads(export_zip(self.user).read(f"days/{self.activity.pk}.json"))

    def test_files(self):
        old = make_full_activity(self.user, self.world, 3, when=WHEN - timedelta(days=800))
        no_track = make_activity(self.user, WHEN, 4)
        archive = export_zip(self.user)
        self.assertEqual(
            sorted(archive.namelist()),
            sorted(
                ["README.txt", "slopelog.json", f"tracks/{self.activity.pk}.gpx", f"tracks/{old.pk}.gpx"]
                + [f"days/{day.pk}.json" for day in (self.activity, old, no_track)]
            ),
        )
        data = json.loads(archive.read("slopelog.json"))
        self.assertEqual(data["format"], 2)
        for day in (self.activity, old, no_track):
            self.assertEqual(json.loads(archive.read(f"days/{day.pk}.json"))["id"], day.pk)

    def test_one_day_at_a_time(self):
        make_full_activity(self.user, self.world, 3, when=WHEN + timedelta(days=1))
        with patch("core.export._activity", return_value={}) as built:
            files = entries(self.user)
            for expected, name in [
                (0, "README.txt"),
                (0, "slopelog.json"),
                (1, f"days/{self.activity.pk}.json"),
                (1, f"tracks/{self.activity.pk}.gpx"),
            ]:
                self.assertEqual(next(files)[0], name)
                self.assertEqual(built.call_count, expected)
            self.assertEqual(len(list(files)), 2)

    def test_type_is_plain(self):
        for stored, exported in (("root='Snowboard'", "Snowboard"), (None, None)):
            with self.subTest(stored=stored):
                Activity.objects.filter(pk=self.activity.pk).update(type=stored)
                self.assertEqual(self.day()["type"], exported)

    def test_keys_are_exact(self):
        data = self.data()
        activity = self.day()
        lap = activity["laps"][0]
        expected = [
            (
                data,
                {
                    "format",
                    "account",
                    "profile",
                    "strava",
                    "trips",
                    "season_passes",
                    "ticket_prices",
                    "ignored_sources",
                    "uploads",
                },
            ),
            (
                data["account"],
                {"username", "first_name", "last_name", "email", "email_addresses", "date_joined", "last_login"},
            ),
            (data["account"]["email_addresses"][0], {"address", "confirmed", "primary"}),
            (
                data["profile"],
                {
                    "language",
                    "timezone",
                    "metric_units",
                    "dark_mode",
                    "excluded_lift_types",
                    "season_start_month",
                    "season_start_day",
                    "opt_in_newsletter",
                    "opt_in_summary_email",
                    "opt_in_strava_write",
                    "strava_read_private",
                    "is_premium",
                    "premium_plan",
                    "premium_expires_at",
                    "premium_granted_at",
                    "premium_payment_source",
                    "last_strava_sync",
                    "beta_tester",
                },
            ),
            (data["strava"], {"connected", "athlete_id", "date_joined", "last_login", "profile"}),
            (data["strava"]["profile"], {"id", "firstname", "city", "clubs", "login"}),
            (
                activity,
                S
                | {
                    "id",
                    "name",
                    "type",
                    "start_time",
                    "timezone",
                    "total_timer_time",
                    "avg_heart_rate",
                    "max_heart_rate",
                    "total_calories",
                    "device_name",
                    "sport_profile_name",
                    "manually_modified",
                    "ski_area",
                    "trip_id",
                    "cost",
                    "value",
                    "sources",
                    "badges",
                    "laps",
                    "corrections",
                },
            ),
            (activity["ski_area"], A),
            (activity["corrections"][0], {"kind", "created_at", "before", "after"}),
            (activity["cost"], {"amount", "currency"}),
            (activity["sources"][0], {"provider", "external_id", "canonical", "imported_on", "last_synced_on"}),
            (activity["badges"][0], {"natural_key", "name", "achieved_on"}),
            (
                lap,
                S
                | {"lap_index", "start_time", "end_time", "min_altitude", "max_altitude"}
                | {"avg_heart_rate", "max_heart_rate", "total_calories"}
                | {"lift_rides", "piste_rides"},
            ),
            (lap["lift_rides"][0], {"name", "osm_id", "uphill", "timestamp"}),
            (lap["piste_rides"][0], {"name", "osm_id", "timestamp"}),
            (data["trips"][0], {"id", "name", "start_date", "end_date"}),
            (data["season_passes"][0], V | {"ski_area", "network"}),
            (data["ticket_prices"][0], V | {"ski_area", "name"}),
            (data["ignored_sources"][0], {"provider", "external_id", "ignored_on", "start", "end"}),
            (
                data["uploads"][0],
                {"id", "original_name", "size_bytes", "status", "created_on", "processed_on", "activity_id"}
                | {"bulk", "strava_id", "title", "sport_type", "error"},
            ),
        ]
        for number, (obj, keys) in enumerate(expected):
            with self.subTest(number=number):
                self.assertEqual(set(obj), keys)

    def test_values(self):
        data = self.data()
        activity = self.day()
        self.assertEqual(data["account"]["email"], "owner@example.com")
        self.assertEqual(
            (data["account"]["username"], data["account"]["first_name"], data["account"]["last_name"]),
            ("owner", "mine first", "mine last"),
        )
        self.assertEqual(
            data["account"]["email_addresses"],
            [
                {"address": "owner@example.com", "confirmed": True, "primary": True},
                {"address": "mine-second@example.com", "confirmed": False, "primary": False},
            ],
        )
        self.assertEqual((data["strava"]["connected"], data["strava"]["athlete_id"]), (True, "9001"))
        self.assertEqual(activity["start_time"], "2026-01-10T09:30:15+00:00")
        self.assertEqual(activity["total_elapsed_time"], 5 * 3600)
        self.assertEqual(activity["cost"], {"amount": "12.00", "currency": "CHF"})
        self.assertIsNone(activity["value"])
        self.assertEqual(activity["laps"][0]["lift_rides"][0]["osm_id"], 501)
        self.assertEqual(activity["laps"][0]["piste_rides"][0]["osm_id"], 601)
        self.assertEqual(data["uploads"][0]["activity_id"], self.activity.pk)
        upload = data["uploads"][0]
        self.assertEqual(
            (upload["bulk"], upload["strava_id"], upload["title"], upload["sport_type"]),
            (True, 7001, "mine title", "Snowboard"),
        )
        self.assertEqual(
            sorted((p["ski_area"] is None, p["network"] is None) for p in data["season_passes"]),
            [(False, True), (True, False)],
        )

    def test_values_of_the_account_and_the_recording(self):
        def on(day):
            return datetime(2026, 2, day, 8, tzinfo=timezone.utc)

        User.objects.filter(pk=self.user.pk).update(last_login=on(1))
        UserProfile.objects.filter(user=self.user).update(
            premium_granted_at=on(2),
            premium_payment_source="manual",
            premium_granted_by=self.other,
            last_strava_sync=on(3),
            beta_tester=True,
        )
        SocialAccount.objects.filter(user=self.user).update(date_joined=on(4), last_login=on(5))
        ActivitySource.objects.filter(user=self.user, provider="strava").update(imported_on=on(6), last_synced_on=on(7))
        UploadedFile.objects.filter(user=self.user).update(error="No track in it")
        Activity.objects.filter(pk=self.activity.pk).update(sport_profile_name="Skiing", manually_modified=True)
        self.activity.laps.update(avg_heart_rate=101, max_heart_rate=151, total_calories=51)

        self.user.refresh_from_db()
        data, day = self.data(), self.day()

        def text(number):
            return f"2026-02-0{number}T08:00:00+00:00"

        self.assertEqual(data["account"]["last_login"], text(1))
        profile = data["profile"]
        self.assertEqual((profile["premium_granted_at"], profile["premium_payment_source"]), (text(2), "manual"))
        self.assertEqual((profile["last_strava_sync"], profile["beta_tester"]), (text(3), True))
        self.assertEqual((data["strava"]["date_joined"], data["strava"]["last_login"]), (text(4), text(5)))
        self.assertEqual((day["sources"][0]["imported_on"], day["sources"][0]["last_synced_on"]), (text(6), text(7)))
        self.assertEqual(data["uploads"][0]["error"], "No track in it")
        self.assertEqual((day["sport_profile_name"], day["manually_modified"]), ("Skiing", True))
        lap = day["laps"][0]
        self.assertEqual((lap["avg_heart_rate"], lap["max_heart_rate"], lap["total_calories"]), (101, 151, 51))

    def test_the_canonical_source_is_marked(self):
        ActivitySource.objects.filter(user=self.user, provider="file").update(canonical=True)
        self.assertEqual(
            [(source["provider"], source["canonical"]) for source in self.day()["sources"]],
            [("strava", False), ("file", True)],
        )

    def test_uploads_have_the_id_their_file_is_named_after(self):
        upload = UploadedFile.objects.get(user=self.user)
        self.assertEqual(self.data()["uploads"][0]["id"], upload.pk)
        self.assertEqual(upload_name(upload.pk, upload.original_name), f"uploads/{upload.pk}-mine.gpx.gz")

    def test_names_of_uploads(self):
        for name, expected in (
            ("ride.FIT", "7-ride.fit.gz"),
            ("ride.fit.gz", "7-ride.fit.gz"),
            ("ride.gpx.GZ", "7-ride.gpx.gz"),
            ("ride.gpx.fit", "7-ride_gpx.fit.gz"),
            ("Zürich – Föhn (2).gpx", "7-Zürich _ Föhn (2).gpx.gz"),
            ("e\u0301.gpx", "7-\u00e9.gpx.gz"),
            ("../../a\\b:c\u202e\n.gpx", "7-______a_b_c__.gpx.gz"),
            ("upload", "7-upload.gpx.gz"),
            (".gpx", "7-.gpx.gz"),
            ("\U00020000" * 200 + ".fit", "7-" + "\U00020000" * 50 + ".fit.gz"),
        ):
            with self.subTest(expected):
                self.assertEqual(upload_name(7, name), f"uploads/{expected}")
                self.assertLess(len(upload_name(2**63 - 1, name).encode()), 255)

    def test_id_notes_are_not_uploads(self):
        note = {"user": self.user, "data": b"", "size_bytes": 0, "compressed_bytes": 0, "status": "failed"}
        UploadedFile.objects.create(sha256="a" * 64, strava_id=43, bulk=True, **note)
        UploadedFile.objects.create(
            sha256="b" * 64, original_name="busy.gpx", processed_on=datetime(2026, 1, 11, tzinfo=timezone.utc), **note
        )

        names = [upload["original_name"] for upload in self.data()["uploads"]]

        self.assertEqual(names, ["mine.gpx", "busy.gpx"])

    def test_the_strava_profile_is_as_stored_without_secrets(self):
        self.assertEqual(
            self.data()["strava"]["profile"],
            {
                "id": 9000,
                "firstname": "mine",
                "city": "mine city",
                "clubs": [{"name": "mine club", "more": [[{"kept": 1}]]}],
                "login": {"scope": "read"},
            },
        )

    def test_without_strava_name_or_further_addresses(self):
        self.user = User.objects.create_user("plain", "", "pw-synthetic-123")
        data = self.data()
        joined = data["account"].pop("date_joined")
        self.assertTrue(joined)
        self.assertIsNone(data["account"].pop("last_login"))
        self.assertEqual(
            data["account"],
            {"username": "plain", "first_name": "", "last_name": "", "email": "", "email_addresses": []},
        )
        self.assertEqual(data["strava"], NOT_LINKED)

    def test_another_provider_is_not_the_strava_profile(self):
        SocialAccount.objects.filter(user=self.user).update(provider="another")
        self.assertEqual(self.data()["strava"], NOT_LINKED)

    def test_only_own_rows(self):
        data = self.data()
        self.assertEqual(
            [(c["kind"], c["before"], c["after"]) for c in self.day()["corrections"]],
            [
                ("lift_delete", {"lap_index": 1}, None),
                ("piste_add", None, {"lap_index": 1}),
                ("piste_edit", None, {"lap_index": 1}),
            ],
        )
        for section in ("trips", "ticket_prices", "ignored_sources", "uploads"):
            with self.subTest(section=section):
                self.assertEqual(len(data[section]), 1)
        self.assertEqual(len(data["season_passes"]), 2)
        self.assertEqual(len(data["account"]["email_addresses"]), 2)

    def test_a_deleted_day_has_its_start_and_end_where_known(self):
        start = datetime(2026, 1, 10, 9, tzinfo=timezone.utc)
        IgnoredSource.objects.create(
            user=self.user, provider="strava", external_id="42", start=start, end=start + timedelta(hours=5)
        )
        self.assertEqual(
            [(row["start"], row["end"]) for row in self.data()["ignored_sources"]],
            [(None, None), ("2026-01-10T09:00:00+00:00", "2026-01-10T14:00:00+00:00")],
        )

    def test_two_people_with_everything(self):
        for user, own, foreign in (
            (self.user, "mine", ("theirs", "stranger")),
            (self.other, "theirs", ("mine", "owner")),
        ):
            archive = export_zip(user)
            days = list(user.activity_set.values_list("pk", flat=True))
            self.assertEqual(len(days), 1)
            self.assertEqual(
                set(archive.namelist()),
                {"README.txt", "slopelog.json", f"days/{days[0]}.json", f"tracks/{days[0]}.gpx"},
            )
            text = "".join(archive.read(name).decode() for name in archive.namelist() if name != "README.txt")
            self.assertTrue(own in text)
            for word in (*foreign, "public ticket"):
                with self.subTest(user=user.username, word=word):
                    self.assertFalse(word in text)

    def test_no_key_or_value_is_a_secret(self):
        archive = export_zip(self.user)
        found = []
        for name in archive.namelist():
            if name.endswith(".json"):
                found += walk(json.loads(archive.read(name)))
        self.assertIn("mine city", found)
        self.assertIn("lift_rides", found)
        secrets = (PLANTED, "mine-token", "mine-refresh", self.user.password)
        for number, value in enumerate(map(str, found)):
            with self.subTest(number=number):
                self.assertFalse(any(word in value.lower() for word in SECRET_WORDS))
                self.assertFalse(any(secret in value for secret in secrets))

    def test_the_words_of_the_filter(self):
        self.assertEqual(set(SECRET_WORDS), {"token", "secret", "password", "authorization"})

    def test_readme_page_and_privacy_page_agree(self):
        readme = " ".join(export_zip(self.user).read("README.txt").decode().split())
        self.client.force_login(self.user)
        page = self.client.get(URL).content.decode()
        privacy = self.client.get(reverse("privacy_policy")).content.decode()
        self.assertIn("height of each point of a track for days from Strava.", page)
        for text in (readme, page):
            self.assertIn("Strava profile", text)
            self.assertIn("ome recording details, such as the time and height of each point of a track", text)
        self.assertNotIn("heart rate", readme)  # the days have it
        self.assertIn("uploads/ The original files you uploaded", readme)
        self.assertIn("and your original uploads.", page)
        self.assertIn(
            f"</a>, with your original uploads (without some recording details, uploads above {MAX_UPLOAD_MB} MB on "
            "request), correct it",
            privacy,
        )
        self.assertIn(f"Not in this download: - Uploaded files above {MAX_UPLOAD_MB} MB (compressed).", readme)
        self.assertIn(f"Uploads above {MAX_UPLOAD_MB} MB (compressed) are not in it either", page)
        for text in (readme, page, privacy):
            self.assertIn("contact@slopelog.com", text)
        self.assertIn("for 24 hours", page)
        self.assertIn("kept for 24 hours", privacy)
        self.assertIn("Slopelog doesn't store the time and height of each point. Strava's own account export", readme)
        self.assertIn("Days from a file: both are in the file you uploaded, in uploads/.", readme)

    def test_the_readme_names_polar_only_for_who_uses_it(self):
        def readme():
            return " ".join(export_zip(self.user).read("README.txt").decode().split())

        def polar(user, number, canonical):
            day = make_activity(user, WHEN + timedelta(days=number), number)
            source = ActivitySource.objects.create(
                activity=day, user=user, provider="polar", external_id=f"p-{number}", canonical=canonical
            )
            if canonical:
                StoredTrack.objects.create(source=source, data=b"")

        def connect(user):
            PolarConnection.objects.create(user=user, access_token="a", refresh_token="r", expires_at=WHEN)

        polar(self.other, 11, canonical=True)
        connect(self.other)
        polar(self.user, 12, canonical=False)  # attached to another recording
        self.assertNotIn("Polar", readme())
        self.assertNotIn("polar/", readme())
        self.assertIn("in uploads/. - Your password and the keys of the Strava connection. The download", readme())
        self.assertIn("and your uploaded files have parts of their own.", readme())

        polar(self.user, 13, canonical=True)
        for text in (
            "polar/ The track of each day from Polar with the time and height of each point:",
            "named after the same id. The data comes from Polar.",
            "in uploads/. Days from Polar: both are in polar/. - Your password and the keys of the Strava connection.",
            "and your uploaded files and your tracks from Polar have parts of their own.",
        ):
            self.assertIn(text, readme())

        ActivitySource.objects.filter(user=self.user, provider="polar").delete()
        connect(self.user)
        self.assertIn("- Your password and the keys of the Strava and Polar connections.", readme())
        self.assertNotIn("Days from Polar", readme())

    def test_no_secrets_or_upload_bytes(self):
        archive = export_zip(self.user)
        content = b"".join(archive.read(name) for name in archive.namelist())
        for secret in (
            PLANTED.encode(),
            b"mine-token",
            b"mine-refresh",
            self.user.password.encode(),
            UPLOAD_BYTES,
            b"polyline",
        ):
            with self.subTest(length=len(secret)):
                self.assertFalse(secret in content)

    def test_gpx(self):
        root = ElementTree.fromstring(export_zip(self.user).read(f"tracks/{self.activity.pk}.gpx"))
        self.assertEqual(root.tag, f"{GPX}gpx")
        self.assertEqual(root.get("version"), "1.1")
        self.assertEqual(root.get("creator"), "Slopelog")
        point = root.find(f"{GPX}trk/{GPX}trkseg/{GPX}trkpt")
        self.assertEqual((float(point.get("lat")), float(point.get("lon"))), (46.5, 7.1))

    def gpx(self, device):
        Activity.objects.filter(pk=self.activity.pk).update(device_name=device)
        return export_zip(self.user).read(f"tracks/{self.activity.pk}.gpx").decode()

    def test_gpx_names_the_device_between_name_and_track(self):
        track = ElementTree.fromstring(self.gpx("garmin edge_530").encode()).find(f"{GPX}trk")
        self.assertEqual([child.tag for child in track], [f"{GPX}name", f"{GPX}src", f"{GPX}trkseg"])
        self.assertEqual(track.findtext(f"{GPX}src"), "Garmin edge 530")

    def test_gpx_without_a_device_is_as_it_was(self):
        for device in (None, "StravaGPX"):
            with self.subTest(device):
                self.assertEqual(
                    self.gpx(device),
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1" creator="Slopelog">'
                    f'<trk><name>{self.activity.name}</name><trkseg><trkpt lat="46.5000000" lon="7.1000000"/>'
                    '<trkpt lat="46.6000000" lon="7.2000000"/></trkseg></trk></gpx>\n',
                )

    def test_gpx_device_is_escaped(self):
        root = ElementTree.fromstring(self.gpx('A<b>&"x"\ufffe').encode())
        self.assertEqual(root.findtext(f"{GPX}trk/{GPX}src"), 'A<b>&"x"')

    def test_hostile_name(self):
        name = '../../<a href="x">&\x01]]>'
        Activity.objects.filter(pk=self.activity.pk).update(name=name)
        archive = export_zip(self.user)
        self.assertIn(f"tracks/{self.activity.pk}.gpx", archive.namelist())
        self.assertFalse([n for n in archive.namelist() if ".." in n])
        root = ElementTree.fromstring(archive.read(f"tracks/{self.activity.pk}.gpx"))
        self.assertEqual(root.findtext(f"{GPX}trk/{GPX}name"), name.replace("\x01", ""))

    def test_query_count_does_not_grow(self):
        def count():
            with CaptureQueriesContext(connection) as queries:
                export_zip(self.user)
            return len(queries)

        one = count()
        for number in range(10, 14):
            make_full_activity(self.user, self.world, number)
        self.assertEqual(count(), one)
        for number in range(3):
            EmailAddress.objects.create(user=self.user, email=f"more-{number}@example.com")
        self.assertEqual(count(), one)
