"""``fetch_strava_tracks`` and the raw JSON cache, against a fake Strava client."""

import io
import json
import logging
import socket
import stat
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.utils import timezone
from stravalib import Client
from stravalib import exc as strava_exc

from activities import strava_cache, strava_interface, strava_quota

User = get_user_model()

COMMAND = "core.management.commands.fetch_strava_tracks"
STREAM_KEYS = "time,latlng,distance,altitude,velocity_smooth,heartrate,cadence,watts,temp,moving,grade_smooth"


class FakeStrava:
    """Answers ``protocol.get`` with synthetic JSON and records every call. Anything but GET fails."""

    def __init__(self, activities=((1, "AlpineSki"), (2, "Run"), (3, "AlpineSki")), laps=2):
        self.activities = [{"id": pk, "type": kind} for pk, kind in activities]
        self.laps = [{"id": n, "lap_index": n} for n in range(1, laps + 1)]
        self.calls = []
        self.fail = {}

    def client(self, access_token=None):
        client = Client(access_token)
        client.protocol.get = self.get
        for method in ("post", "put", "delete"):
            setattr(client.protocol, method, MagicMock(side_effect=AssertionError(method)))
        return client

    def get(self, url, check_for_errors=True, **params):
        self.calls.append((url.format(**params), {k: v for k, v in params.items() if f"{{{k}}}" not in url}))
        url = url.format(**params)
        if url in self.fail:
            raise self.fail[url]
        if url == "/athlete/activities":
            return self.activities if params["page"] == 1 else []
        if url.endswith("/streams"):
            return {"time": {"data": [0, 2]}}
        if url.endswith("/laps"):
            start = (params["page"] - 1) * params["per_page"]
            return self.laps[start : start + params["per_page"]]
        return {"id": params["id"], "type": "AlpineSki"}

    def urls(self):
        return [url for url, _ in self.calls]


def too_many_requests():
    return strava_exc.Fault("429 zebra", response=MagicMock(status_code=429))


class FetchTestCase(TestCase):
    def setUp(self):
        cache.clear()
        strava_quota._local.pending = None
        self.user = User.objects.create_user("zebra_user", "zebra.skier@example.com")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name) / "strava"
        self.strava = FakeStrava()
        for patcher in (
            patch.object(strava_interface, "_client", self.strava.client),
            patch.object(socket.socket, "connect", side_effect=AssertionError("network used")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        sleeper = patch(f"{COMMAND}.time.sleep")
        self.sleep = sleeper.start()
        self.addCleanup(sleeper.stop)

    def add_token(self):
        app = SocialApp.objects.create(provider="strava", name="strava", client_id="1", secret="s")
        account = SocialAccount.objects.create(user=self.user, provider="strava", uid="1")
        SocialToken.objects.create(
            account=account, app=app, token="t", token_secret="r", expires_at=timezone.now() + timedelta(days=1)
        )

    def fetch(self, directory=None, **options):
        stdout, stderr = io.StringIO(), io.StringIO()
        call_command(
            "fetch_strava_tracks",
            str(directory or self.directory),
            user=self.user.pk,
            stdout=stdout,
            stderr=stderr,
            **options,
        )
        return stdout.getvalue() + stderr.getvalue()

    def files(self):
        return sorted(p.name for p in self.directory.iterdir())


class FetchTests(FetchTestCase):
    def setUp(self):
        super().setUp()
        self.add_token()

    def test_writes_private_files_for_ski_days(self):
        output = self.fetch()

        self.assertEqual(self.files(), ["1.json", "3.json"])
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
        for path in self.directory.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        payload = json.loads((self.directory / "1.json").read_text())
        self.assertEqual(sorted(payload), ["detail", "format", "laps", "streams"])
        self.assertEqual(payload["format"], 1)
        self.assertIn("fetched 2", output)
        self.assertNotIn("zebra", output)

    def test_writes_a_file_for_a_snowboard_day(self):
        self.strava.activities = [{"id": 4, "type": "Snowboard"}]

        self.fetch()

        self.assertEqual(self.files(), ["4.json"])

    def test_an_existing_directory_keeps_its_permissions(self):
        self.directory.mkdir()
        self.directory.chmod(0o755)

        self.fetch()

        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE((self.directory / "1.json").stat().st_mode), 0o600)

    def test_requests_are_the_ones_the_sync_makes(self):
        self.strava.activities = [{"id": 1, "type": "AlpineSki"}]

        self.fetch()

        self.assertEqual(
            self.strava.calls[1:],
            [
                ("/activities/1", {"include_all_efforts": False}),
                ("/activities/1/streams", {"keys": STREAM_KEYS, "key_by_type": True}),
                ("/activities/1/laps", {"page": 1, "per_page": 200}),
            ],
        )
        self.strava.calls.clear()
        strava_interface.load_activity_streams(self.user, 1)
        self.assertEqual(self.strava.calls, [("/activities/1/streams", {"keys": STREAM_KEYS, "key_by_type": True})])

    def test_laps_are_paged_until_a_short_page(self):
        self.strava.laps = [{"id": n} for n in range(201)]
        self.strava.activities = [{"id": 1, "type": "AlpineSki"}]

        self.fetch()

        pages = [params["page"] for url, params in self.strava.calls if url.endswith("/laps")]
        self.assertEqual(pages, [1, 2])
        self.assertEqual(len(json.loads((self.directory / "1.json").read_text())["laps"]), 201)

    def test_after_is_passed_to_the_listing(self):
        call_command(
            "fetch_strava_tracks",
            str(self.directory),
            "--user",
            str(self.user.pk),
            "--after",
            "2026-01-01",
            stdout=io.StringIO(),
        )
        self.assertEqual(self.strava.calls[0][1]["after"], 1767225600)

    def test_existing_files_are_not_fetched_again(self):
        self.fetch()
        self.strava.calls.clear()

        output = self.fetch()

        self.assertEqual(self.strava.urls(), ["/athlete/activities"])
        self.assertIn("already there 2", output)

    def test_interrupted_write_leaves_no_file(self):
        for target in ("json.dump", "os.replace"):
            with self.subTest(target), patch(f"activities.strava_cache.{target}", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    self.fetch()
                self.assertEqual(self.files(), [])

    def test_defer_stops_without_a_request(self):
        with patch(f"{COMMAND}.worker_defer_seconds", return_value=60):
            output = self.fetch()

        self.assertEqual(self.strava.calls, [])
        self.sleep.assert_not_called()
        self.assertIn("rate limit", output)

    def test_defer_stops_before_the_next_activity(self):
        with patch(f"{COMMAND}.worker_defer_seconds", side_effect=[None, None, 60]):
            self.fetch()

        self.assertEqual(self.files(), ["1.json"])
        self.assertNotIn("/activities/3", self.strava.urls())

    def test_wait_sleeps_and_goes_on(self):
        with patch(f"{COMMAND}.worker_defer_seconds", side_effect=[60, None, None, None]):
            self.fetch(wait=True)

        self.sleep.assert_called_once_with(60)
        self.assertEqual(self.files(), ["1.json", "3.json"])

    def test_429_marks_the_quota_exhausted_and_stops(self):
        for url in ("/athlete/activities", "/activities/1"):
            with self.subTest(url):
                self.strava.fail = {url: too_many_requests()}
                self.strava.calls.clear()
                cache.clear()
                with patch(f"{COMMAND}.mark_exhausted") as mark_exhausted:
                    output = self.fetch(wait=True)

                mark_exhausted.assert_called_once_with()
                self.assertEqual(self.strava.urls()[-1], url)
                self.assertNotIn("zebra", output)
                self.assertEqual(self.files(), [])

    def test_a_failing_activity_is_counted_and_the_rest_fetched(self):
        self.strava.fail = {"/activities/1": strava_exc.Fault("404 zebra")}

        output = self.fetch()

        self.assertEqual(self.files(), ["3.json"])
        self.assertIn("failed 1", output)
        self.assertNotIn("zebra", output)

    def test_nothing_is_logged(self):
        with patch.object(logging.Logger, "callHandlers") as handled:
            self.fetch()
        handled.assert_not_called()
        self.assertEqual(logging.root.manager.disable, logging.NOTSET)

    def test_directory_inside_the_project_is_refused(self):
        target = Path(settings.BASE_DIR) / "strava-cache-test"
        with self.assertRaises(CommandError):
            self.fetch(target)
        self.assertFalse(target.exists())
        self.assertEqual(self.strava.calls, [])


class NoTokenTests(FetchTestCase):
    def test_no_token_writes_nothing(self):
        with self.assertRaises(CommandError) as raised:
            self.fetch()

        self.assertNotIn("zebra", str(raised.exception))
        self.assertFalse(self.directory.exists())
        self.assertEqual(self.strava.calls, [])

    def test_unknown_user(self):
        self.user.pk = 10**6
        with self.assertRaises(CommandError):
            self.fetch()


class CacheTests(TestCase):
    def test_round_trip_gives_stravalib_models(self):
        with tempfile.TemporaryDirectory() as directory:
            path = strava_cache.cache_path(directory, 7)
            self.assertEqual(path, Path(directory) / "7.json")
            strava_cache.write_payload(
                path,
                {"detail": {"type": "AlpineSki"}, "streams": {"time": {"data": [0]}}, "laps": [{"lap_index": 1}]},
            )
            detail, streams, laps = strava_cache.load_payload(path)

        self.assertTrue(detail.type == "AlpineSki")
        self.assertEqual(streams["time"].data, [0])
        self.assertEqual(laps[0].lap_index, 1)

    def test_unknown_format_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "7.json"
            path.write_text('{"format": 2}')
            with self.assertRaises(ValueError):
                strava_cache.load_payload(path)
