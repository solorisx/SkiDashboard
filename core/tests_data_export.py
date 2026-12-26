"""Tests for "Download my data". All data here is synthetic, and no exported content is printed."""

import io
import json
import threading
import zipfile
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from xml.etree import ElementTree

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString
from django.core.cache import cache
from django.db import connection
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities.models import (
    Activity,
    ActivityBadge,
    ActivitySource,
    Badge,
    IgnoredSource,
    PisteRide,
    RideCorrection,
    Trip,
    UploadedFile,
)
from activities.tests.helpers import make_activity, make_lift_ride
from core.tests_account_deletion import confirmed
from core.export import MAX_ZIP_BYTES, SECRET_WORDS, ExportTooLarge, build_export, entries
from core.models import UserProfile
from cost.models import SeasonPass, TicketPrice
from osm.models import Aerialway, Node, Piste, SkiArea, SkiAreaNetwork, Way

URL = reverse("data_export")
GPX = "{http://www.topografix.com/GPX/1/1}"
WHEN = datetime(2026, 1, 10, 9, 30, 15, 999, tzinfo=timezone.utc)
LOCK = "zz-lock:data_export"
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
    buffer = io.BytesIO()
    build_export(user, buffer, deadline=float("inf"))
    return zipfile.ZipFile(buffer)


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
            (activity["sources"][0], {"provider", "external_id", "imported_on", "last_synced_on"}),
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
            (data["ignored_sources"][0], {"provider", "external_id", "ignored_on"}),
            (
                data["uploads"][0],
                {"original_name", "size_bytes", "status", "created_on", "processed_on", "activity_id"}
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
        for text in (readme, page):
            self.assertIn("Strava profile", text)
            self.assertIn("ome recording details, such as the time and height of each point of a track", text)
        self.assertNotIn("heart rate", readme)  # the days have it
        self.assertRegex(readme, r"Not in this download: - The original files you uploaded\.")
        self.assertIn("Not in it: your original uploads and", page)
        self.assertIn("(without original uploads and some recording details), correct it", privacy)
        self.assertIn("Slopelog doesn't store the time and height of each point. Strava's own account export", readme)
        self.assertIn("Days from a file: both are in the file you uploaded.", readme)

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

    def test_deadline(self):
        with patch("core.export.monotonic", return_value=100.0), self.assertRaises(ExportTooLarge):
            build_export(self.user, io.BytesIO(), deadline=99.0)

    def test_size_cap(self):
        self.assertEqual(MAX_ZIP_BYTES, 10 * 1024 * 1024)
        with patch("core.export.MAX_ZIP_BYTES", 100), self.assertRaises(ExportTooLarge):
            build_export(self.user, io.BytesIO(), deadline=float("inf"))


class ExportViewTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user("owner")
        self.client.force_login(self.user)
        confirmed(self.client)

    def post(self):
        """POST, reading a download to the end so that its file is closed."""
        response = self.client.post(URL)
        if response.streaming:
            response.body = b"".join(response.streaming_content)
        return response

    def test_anonymous_is_redirected(self):
        self.client.logout()
        for response in (self.client.get(URL), self.client.post(URL)):
            self.assertEqual(response.status_code, 302)
            self.assertIn(reverse("account_login"), response["Location"])

    def test_get_shows_a_form_and_does_not_count(self):
        for _ in range(5):
            response = self.client.get(URL)
        self.assertContains(response, "csrfmiddlewaretoken")
        self.assertEqual(self.post().status_code, 200)

    def test_download(self):
        response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertEqual(response["Cache-Control"], "no-store")
        today = datetime.now(timezone.utc).date()
        self.assertEqual(response["Content-Disposition"], f'attachment; filename="slopelog-export-{today}.zip"')
        archive = zipfile.ZipFile(io.BytesIO(response.body))
        self.assertIsNone(archive.testzip())
        self.assertIsNone(cache.get(LOCK))

    def test_fourth_export_of_the_day_is_refused(self):
        for _ in range(3):
            self.assertEqual(self.post().status_code, 200)
        with patch("core.views.build_export") as build:
            response = self.post()
        self.assertContains(response, "You can export again in", status_code=429)
        build.assert_not_called()
        self.assertIsNone(cache.get(LOCK))

    def test_staff_are_exempt(self):
        User.objects.filter(pk=self.user.pk).update(is_staff=True)
        for _ in range(4):
            self.assertEqual(self.post().status_code, 200)

    def test_over_the_limit_leaves_the_lock_alone(self):
        with self.settings(USER_ACTION_RATE_LIMITS={"data_export": [(1, 86400)]}):
            self.assertEqual(self.post().status_code, 200)
            with patch("core.views.cache", wraps=cache) as spy:
                response = self.post()
        self.assertContains(response, "You can export again in", status_code=429)
        spy.add.assert_not_called()
        spy.delete.assert_not_called()

    def test_over_the_limit_while_another_runs(self):
        with self.settings(USER_ACTION_RATE_LIMITS={"data_export": [(1, 86400)]}):
            self.assertEqual(self.post().status_code, 200)
            cache.add(LOCK, "theirs", 60)
            response = self.post()
        self.assertContains(response, "You can export again in", status_code=429)
        self.assertEqual(cache.get(LOCK), "theirs")

    def test_locked_does_not_use_up_the_allowance(self):
        cache.add(LOCK, "theirs", 60)
        with self.settings(USER_ACTION_RATE_LIMITS={"data_export": [(1, 86400)]}):
            with patch("core.views.build_export") as build:
                response = self.post()
            self.assertContains(response, "try again in a minute", status_code=429)
            build.assert_not_called()
            self.assertEqual(cache.get(LOCK), "theirs")
            cache.delete(LOCK)
            self.assertEqual(self.post().status_code, 200)

    def test_lock_is_released_when_building_is_cut_off(self):
        with patch("core.views.build_export", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.client.post(URL)
        self.assertIsNone(cache.get(LOCK))

    def assert_refunded_and_unlocked(self):
        self.assertIsNone(cache.get(LOCK))
        with self.settings(USER_ACTION_RATE_LIMITS={"data_export": [(1, 86400)]}):
            self.assertEqual(self.post().status_code, 200)

    def test_deadline_is_503_and_refunds(self):
        with self.settings(USER_ACTION_RATE_LIMITS={"data_export": [(1, 86400)]}):
            with patch("core.export.monotonic", return_value=float("inf")):
                response = self.post()
        self.assertContains(response, "too large", status_code=503)
        self.assert_refunded_and_unlocked()

    def test_error_is_500_logs_the_type_only_and_refunds(self):
        with self.settings(USER_ACTION_RATE_LIMITS={"data_export": [(1, 86400)]}):
            with patch("core.views.build_export", side_effect=RuntimeError("private detail")):
                with self.assertLogs("core.views", "ERROR") as logs:
                    response = self.post()
        self.assertEqual(response.status_code, 500)
        output = "".join(logs.output)
        self.assertIn("RuntimeError", output)
        self.assertNotIn("private detail", output)
        self.assertIsNone(logs.records[0].exc_info)
        self.assert_refunded_and_unlocked()

    def test_linked_from_profile_and_deletion_pages(self):
        for name in ("profile_management", "account_delete"):
            with self.subTest(page=name):
                self.assertContains(self.client.get(reverse(name)), f'href="{URL}"')


class ExportTogetherTests(TransactionTestCase):
    """Two requests at once, each on a database connection of its own."""

    def setUp(self):
        cache.clear()

    def together(self, first, second):
        """POST as ``first``, and as ``second`` while that export is being built. Returns both responses."""
        clients = [Client(), Client()]
        clients[0].force_login(first)
        clients[1].force_login(second)
        for client in clients:
            confirmed(client)
        building, done = threading.Event(), threading.Event()
        responses = [None, None]

        def build(user, archive, deadline):
            building.set()
            done.wait(10)

        def post(number):
            try:
                response = clients[number].post(URL)
                if response.streaming:
                    b"".join(response.streaming_content)
                responses[number] = response
            finally:
                connection.close()

        threads = [threading.Thread(target=post, args=(number,)) for number in (0, 1)]
        with patch("core.views.build_export", side_effect=build):
            threads[0].start()
            self.assertTrue(building.wait(10))
            threads[1].start()
            threads[1].join(5)
            done.set()
            for thread in threads:
                thread.join(10)
        return responses

    @override_settings(USER_ACTION_RATE_LIMITS={"data_export": [(1, 86400)]})
    def test_second_request_over_the_own_limit(self):
        user = make_user("owner")
        first, second = self.together(user, user)
        self.assertEqual(first.status_code, 200)
        self.assertContains(second, "You can export again in", status_code=429)
        self.assertIsNone(cache.get(LOCK))

    @override_settings(USER_ACTION_RATE_LIMITS={"data_export": [(1, 86400)]})
    def test_another_person_waits_and_keeps_the_allowance(self):
        other = make_user("other")
        first, second = self.together(make_user("owner"), other)
        self.assertEqual(first.status_code, 200)
        self.assertContains(second, "Another export is running", status_code=429)
        self.client.force_login(other)
        confirmed(self.client)
        with patch("core.views.build_export"):
            response = self.client.post(URL)
        self.assertEqual(response.status_code, 200)
        b"".join(response.streaming_content)
