"""New ski days from Polar. Ids, sports, tracks and answers are invented; nothing leaves the test."""

import gzip
import json
import threading
import tracemalloc
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

import httpx
from arcticlink.models import TrainingSessionListResponse
from django.core.cache import cache
from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone as django_timezone

from activities import polar_sync, reprocess, reprocess_campaign, tasks
from activities.activity_parser import sync_strava_activity
from activities.delete_day import delete_day
from activities.ingest import files, polar
from activities.ingest.track import Track, TrackPoint, track_to_streams
from activities.models import (
    Activity,
    ActivityPisteSegment,
    ActivitySource,
    IgnoredSource,
    Lap,
    LiftRide,
    PisteRide,
    PolarConnection,
    StoredTrack,
)
from activities.sport_types import IMPORTED_TYPES
from activities.sources import USER_IMPORT_LOCK_NAMESPACE, ensure_source, restore_ignored
from core.models import UserProfile

from .regression.resort import build_resort
from .regression.tracks import day as invented_day
from .test_ingest_uploads import imports_locked, make_activity
from .test_polar_link import PolarMixin
from .test_strava_attach import strava_payload
from .test_strava_token import WAIT_SECONDS, Call

SKI, BOARD, TELEMARK, BACKCOUNTRY, RUN = "7", "22", "112", "113", "903"  # only the last is invented
HOUR = timedelta(hours=1)
DEVICE = "Invented Watch"


def make_track(start, minutes=60, lat=46.0):
    """Up and down, a point every 30 s."""
    points = [
        TrackPoint(start + timedelta(seconds=30 * i), round(lat + i * 0.0001, 7), 8.0, 1200.0 + abs(i % 40 - 20) * 20)
        for i in range(minutes * 2 + 1)
    ]
    return Track(provider="polar", external_id="unused", points=points)


def local(time, offset):
    return (time + timedelta(minutes=offset or 0)).replace(tzinfo=None).isoformat(timespec="milliseconds")


def make_exercise(track, sport=SKI, offset=None, **changes):
    """An exercise as arcticlink's fixture has it, with the route."""
    start = track.start_time
    points = [
        {
            "longitude": p.lon,
            "latitude": p.lat,
            "altitude": p.altitude,
            "elapsedMillis": round((p.time - start) / timedelta(milliseconds=1)),
        }
        for p in track.points
    ]
    exercise = {
        "startTime": local(start, offset),
        "stopTime": local(track.end_time, offset),
        "sport": {"id": sport},
        "routes": {"route": {"startTime": local(start, offset), "wayPoints": points}},
    }
    return {**exercise, **changes}


def make_session(number, *exercises, offset=0, **changes):
    session = {
        "identifier": {"id": f"session-{number}"},
        "startTime": min(e["startTime"] for e in exercises),
        "stopTime": max(e["stopTime"] for e in exercises),
        "sport": exercises[0]["sport"],
        "product": {"modelName": DEVICE},
        "hrAvg": 111,
        "hrMax": 166,
        "note": "foreign-text",
        "exercises": list(exercises),
    }
    if offset is not None:
        session["timezoneOffsetMinutes"] = offset
    return {**session, **changes}


def simple_session(number, start, minutes=60, **changes):
    return make_session(number, make_exercise(make_track(start, minutes)), **changes)


def parsed(*sessions):
    return TrainingSessionListResponse.model_validate({"trainingSessions": list(sessions)}).training_sessions


class ReadTests(SimpleTestCase):
    """``ingest/polar.py``: from Polar's answer to a track."""

    start = datetime(2026, 1, 10, 9, tzinfo=timezone.utc)

    def read(self, session):
        return polar.read(parsed(session), session["identifier"]["id"])

    def refused(self, session, message):
        with self.assertRaisesMessage(files.FileParseError, message):
            self.read(session)

    def with_points(self, points):
        exercise = make_exercise(make_track(self.start, 1))
        exercise["routes"]["route"]["wayPoints"] = points
        return make_session(1, exercise)

    def test_a_session(self):
        expected = make_track(self.start)
        track = self.read(make_session(1, make_exercise(expected)))
        self.assertEqual(track.points, expected.points)
        self.assertEqual((track.provider, track.external_id, track.name), ("polar", "session-1", None))
        self.assertEqual((track.avg_heart_rate, track.max_heart_rate), (111, 166))
        self.assertEqual((track.device, track.sport_type), ({"creator": f"Polar {DEVICE}"}, "AlpineSki"))

    def test_device_names(self):
        for product, name in ((None, "Polar"), ({"modelName": " "}, "Polar"), ({"modelName": "Polar X"}, "Polar X")):
            self.assertEqual(self.read(simple_session(1, self.start, product=product)).device, {"creator": name})

    def test_heart_rates_that_cannot_be(self):
        track = self.read(simple_session(1, self.start, hrAvg=0, hrMax=301))
        self.assertEqual((track.avg_heart_rate, track.max_heart_rate), (None, None))

    def test_two_ski_exercises_and_a_run(self):
        morning, run, afternoon = (make_track(self.start + n * HOUR, 30, lat=46 + n) for n in range(3))
        session = make_session(
            1, make_exercise(afternoon, BOARD), make_exercise(run, RUN), make_exercise(morning), sport={"id": "999"}
        )
        self.assertEqual([s.id for s in polar.listed(parsed(session))], ["session-1"])
        track = self.read(session)
        self.assertEqual(track.points, morning.points + afternoon.points)
        self.assertEqual(track.sport_type, "AlpineSki")
        self.assertIsNone(track.avg_heart_rate, "it is of the run too")

    def test_offsets(self):
        for own, of_session in ((60, None), (-420, None), (None, 60), (None, -420), (60, -420), (0, None), (0, 60)):
            with self.subTest(exercise=own, session=of_session):
                offset = own if own is not None else of_session
                exercise = make_exercise(make_track(self.start), offset=offset)
                if own is not None:
                    exercise["timezoneOffsetMinutes"] = own
                session = make_session(1, exercise, offset=of_session)
                self.assertEqual(self.read(session).start_time, self.start)
                if own is None or of_session is None:
                    (found,) = polar.listed(parsed(session))
                    self.assertEqual((found.start, found.end), (self.start, self.start + HOUR))

    def test_no_offset_is_unknown(self):
        exercise = make_exercise(make_track(self.start))
        session = make_session(1, exercise, offset=None)
        self.assertEqual(polar.listed(parsed(session)), [])
        self.assertEqual(polar.listed(parsed({**session, "stopTime": None, "durationMillis": 1000})), [])
        self.refused(session, files.MSG_TOO_FEW_POINTS)

    def test_the_offset_of_another_exercise(self):
        ski = make_exercise(make_track(self.start), offset=60)
        run = make_exercise(make_track(self.start + HOUR), RUN, offset=60, timezoneOffsetMinutes=60)
        session = make_session(1, ski, run, offset=None)
        (found,) = polar.listed(parsed(session))
        self.assertEqual((found.start, self.read(session).start_time), (self.start, self.start))

    def test_a_route_that_starts_later(self):
        exercise = make_exercise(make_track(self.start), offset=60)
        exercise["routes"]["route"]["startTime"] = local(self.start + HOUR / 2, 60)
        track = self.read(make_session(1, exercise, offset=60))
        self.assertEqual(track.start_time, self.start + HOUR / 2)

    def test_an_exercise_without_a_start_is_not_guessed(self):
        run = make_exercise(make_track(self.start), RUN)
        ski = make_exercise(make_track(self.start + 3 * HOUR))
        session = make_session(1, run, ski)
        ski["routes"]["route"]["startTime"] = None
        self.assertEqual(self.read(session).start_time, self.start + 3 * HOUR)
        ski["startTime"] = None
        self.refused(session, files.MSG_TOO_FEW_POINTS)

    def test_sports(self):
        for sport, expected in ((SKI, "AlpineSki"), (BOARD, "Snowboard")):
            session = make_session(1, make_exercise(make_track(self.start), sport))
            self.assertEqual(len(polar.listed(parsed(session))), 1)
            self.assertEqual(self.read(session).sport_type, expected)
        self.assertEqual(set(polar.SPORTS.values()), set(IMPORTED_TYPES))
        for sport in (TELEMARK, BACKCOUNTRY):
            session = make_session(1, make_exercise(make_track(self.start), sport))
            self.assertEqual(polar.listed(parsed(session)), [])

    def test_the_sport_of_the_exercise_counts(self):
        session = make_session(1, make_exercise(make_track(self.start), BOARD), sport={"id": SKI})
        self.assertEqual(self.read(session).sport_type, "Snowboard")

    def test_the_first_point_has_no_elapsed_time(self):
        good = {"longitude": 8.0, "latitude": 46.0, "altitude": 1500.0}
        points = [good, {**good, "elapsedMillis": 1000}, good, {**good, "elapsedMillis": 2000}]
        track = self.read(self.with_points(points))
        self.assertEqual([(p.time - self.start).total_seconds() for p in track.points], [0, 1, 2])

    def test_a_day_over_midnight_utc(self):
        start = datetime(2026, 1, 10, 22, tzinfo=timezone.utc)
        session = make_session(1, make_exercise(make_track(start, 240), offset=-420), offset=-420)
        (found,) = polar.listed(parsed(session))
        self.assertEqual((found.start, found.end), (start, start + 4 * HOUR))
        self.assertEqual(found.day.isoformat(), "2026-01-10")
        early = datetime(2026, 1, 9, 23, 30, tzinfo=timezone.utc)
        session = make_session(1, make_exercise(make_track(early, 60), offset=60), offset=60)
        (found,) = polar.listed(parsed(session))
        self.assertEqual((found.start, found.day.isoformat()), (early, "2026-01-10"))
        self.assertEqual(self.read(session).start_time, early)

    def test_what_is_listed(self):
        plain = simple_session(1, self.start)
        without = {key: value for key, value in plain.items() if key != "exercises"}
        self.assertEqual(len(polar.listed(parsed(without))), 1, "the session names the sport")
        for left_out in (
            {**without, "sport": {"id": RUN}},
            {**without, "sport": None},
            {**without, "identifier": None},
            {**without, "identifier": {"id": "x" * 65}},
            {**without, "identifier": {"id": "session\x00"}},
            {**without, "startTime": "0001-01-01T00:00:00"},
            {**without, "stopTime": "9999-12-31T23:00:00"},
            {**without, "startTime": "9999-12-31T22:00:00", "stopTime": "9999-12-31T23:00:00"},
            {**without, "timezoneOffsetMinutes": 10**12},
            {**plain, "exercises": [make_exercise(make_track(self.start), RUN)], "sport": {"id": SKI}},
        ):
            self.assertEqual(polar.listed(parsed(left_out)), [])
        (found,) = polar.listed(parsed({**without, "stopTime": None, "durationMillis": 60_000}))
        self.assertEqual(found.end - found.start, timedelta(minutes=1))
        later = simple_session(2, self.start + HOUR)
        self.assertEqual([s.id for s in polar.listed(parsed(plain, later, plain))], ["session-2", "session-1"])

    def test_broken_points_go(self):
        good = {"longitude": 8.0, "latitude": 46.0, "altitude": 1500.0, "elapsedMillis": 1000}
        track = self.read(
            self.with_points(
                [
                    {**good, "altitude": None, "elapsedMillis": 0},
                    {**good, "latitude": None},
                    {**good, "longitude": "NaN"},
                    {**good, "latitude": 91.0},
                    {**good, "latitude": 0.0, "longitude": 0.0, "elapsedMillis": 500},
                    {**good, "elapsedMillis": None},
                    good,
                    {**good, "latitude": 47.0},  # the same time again
                    {**good, "elapsedMillis": 500},
                    {**good, "altitude": "NaN", "elapsedMillis": 2000},
                ]
            )
        )
        self.assertEqual([(p.time - self.start).total_seconds() for p in track.points], [0, 1, 2])
        self.assertEqual({(p.lat, p.lon, p.altitude) for p in track.points}, {(46.0, 8.0, 1500.0)})

    def test_no_usable_route(self):
        good = {"longitude": 8.0, "latitude": 46.0, "altitude": 1500.0, "elapsedMillis": 0}
        exercise = make_exercise(make_track(self.start), routes=None)
        self.refused(make_session(1, exercise), files.MSG_TOO_FEW_POINTS)
        self.refused(self.with_points([]), files.MSG_TOO_FEW_POINTS)
        self.refused(self.with_points([good]), files.MSG_TOO_FEW_POINTS)
        flat = [{**good, "altitude": None, "elapsedMillis": n} for n in range(3)]
        self.refused(self.with_points(flat), files.MSG_NO_ELEVATION)
        self.refused(self.with_points([good, {**good, "elapsedMillis": 49 * 3_600_000}]), files.MSG_TOO_LONG)
        self.refused(self.with_points([{**good, "elapsedMillis": 10**18}]), files.MSG_BAD_TIME)
        with mock.patch.object(polar, "MAX_POINTS", 2):
            self.refused(self.with_points([good] * 3), files.MSG_TOO_MANY_POINTS)
        with self.assertRaises(files.FileParseError):
            polar.read(parsed(simple_session(1, self.start)), "session-2")

    def test_stored_and_read_again(self):
        exercise = make_exercise(make_track(self.start))
        exercise["routes"]["route"]["startTime"] = "2026-01-10T09:00:00.123456"
        exercise["routes"]["route"]["wayPoints"][3].update(latitude=46.123456789012345, altitude=None)
        track = self.read(make_session(1, exercise))
        stored = SimpleNamespace(
            data=polar.pack(track),
            source=SimpleNamespace(external_id="session-1"),
            sport_type=track.sport_type,
            device_name=track.device["creator"],
            avg_heart_rate=track.avg_heart_rate,
            max_heart_rate=track.max_heart_rate,
        )
        self.assertEqual(polar.unpack(stored), track)
        self.assertEqual((track.points[3].lat, track.points[3].altitude), (46.1234568, track.points[2].altitude))
        data = json.loads(files.gunzip_capped(stored.data))
        self.assertEqual((data["version"], data["points"][0]), (1, [1768035600123, 46.0, 8.0, 1600.0]))
        with mock.patch.object(polar, "DATA_VERSION", 2), self.assertRaises(ValueError):
            polar.unpack(stored)


class SyncTestCase(PolarMixin, TransactionTestCase):
    """Polar's list is ``self.sessions``; without ``features`` it has no route. ``fetch`` replaces the other answer."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.queued = self.start_patch("activities.tasks.look_at_polar_task.apply_async")
        self.steps = self.start_patch("activities.tasks.polar_history_step_task.apply_async")
        self.mail = self.start_patch("activities.tasks.send_activity_summary_email_task.delay")
        self.start_patch("activities.tasks.refresh_badges_task.delay")
        UserProfile.objects.create(user=self.user, profile_confirmed=True)
        self.connection = self.make_connection(expires_in=HOUR)
        self.start = django_timezone.now().replace(microsecond=0) - timedelta(days=2)
        self.sessions = []
        self.fetch = None
        self.answer = self.polar
        self.held = []
        self.addCleanup(lambda: self.assertEqual(self.held, [], "held during a request"))

    def start_patch(self, target, **kwargs):
        patcher = mock.patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def polar(self, request):
        # Noted, as a look catches whatever is raised here
        if connection.in_atomic_block:
            self.held.append("a transaction")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid() AND classid = %s",
                [USER_IMPORT_LOCK_NAMESPACE],
            )
            if cursor.fetchone()[0]:
                self.held.append("the import lock")
        query = request.url.params
        if "features" not in query:
            return self.answer_with(
                [
                    {**s, "exercises": [{k: v for k, v in e.items() if k != "routes"} for e in s["exercises"]]}
                    for s in self.sessions
                ]
            )
        if self.fetch is not None:
            answer = self.fetch(request) if callable(self.fetch) else self.fetch
            if answer is not None:
                return answer
        return self.answer_with([s for s in self.sessions if query["from"] <= s["startTime"] < query["to"]])

    @staticmethod
    def answer_with(sessions):
        return httpx.Response(200, json={"trainingSessions": sessions})

    def look(self, minutes=0, tried=()):
        """One run of the task; what it queued, as its keywords, or None."""
        self.queued.reset_mock()
        self.requests.clear()
        tasks.look_at_polar_task(self.user.pk, minutes, tried)
        if not self.queued.called:
            return None
        (args, kwargs), options = self.queued.call_args
        self.assertEqual(args, (self.user.pk,))
        return {**kwargs, **options}

    def look_until_done(self):
        """The number of runs."""
        tried = ()
        for number in range(1, 10):
            again = self.look(tried=tried)
            if again is None:
                return number
            tried = again["tried"]
        self.fail("no end")

    def asked(self):
        """The requests since the last look, by whether they ask for routes."""
        return ["features" in request.url.params for request in self.requests]

    def row(self):
        return PolarConnection.objects.get(user=self.user)

    def sources(self):
        return sorted(ActivitySource.objects.values_list("provider", "external_id", "canonical"))


class LookTests(SyncTestCase):
    def test_a_new_day_arrives_once(self):
        self.sessions = [simple_session(1, self.start)]
        self.assertIsNone(self.look())

        activity = Activity.objects.get()
        self.assertEqual((activity.start_time, activity.type), (self.start, "AlpineSki"))
        self.assertEqual((activity.avg_heart_rate, activity.max_heart_rate), (111, 166))
        self.assertEqual(activity.device_name, f"Polar {DEVICE}")
        self.assertEqual(self.sources(), [("polar", "session-1", True)])
        stored = StoredTrack.objects.get()
        self.assertEqual(
            (stored.source.activity, stored.avg_heart_rate, stored.max_heart_rate, stored.device_name),
            (activity, 111, 166, f"Polar {DEVICE}"),
        )
        self.assertIsNotNone(self.row().last_looked_on)
        self.assertEqual(self.asked(), [False, True])

        self.look()
        self.assertEqual(Activity.objects.count(), 1)
        self.assertEqual(self.asked(), [False])

    def test_the_requests(self):
        self.sessions = [simple_session(1, self.start)]
        self.look()
        today = django_timezone.now().date()
        listing, day = self.requests
        self.assertEqual(
            dict(listing.url.params),
            {
                "from": f"{today - timedelta(days=30)}T00:00:00",
                "to": f"{today + timedelta(days=2)}T00:00:00",
            },
        )
        date = self.start.date()
        self.assertEqual(
            dict(day.url.params),
            {"from": f"{date}T00:00:00", "to": f"{date + timedelta(days=1)}T00:00:00", "features": "routes"},
        )
        for request in self.requests:
            self.assertTrue(request.headers["User-Agent"].startswith("Slopelog "))
            self.assertEqual(request.headers["Authorization"], "Bearer access-0")
            timeout = request.extensions["timeout"]
            self.assertEqual((timeout["connect"], timeout["read"]), (3, 20))

    def test_two_looks_at_once(self):
        self.sessions = [simple_session(1, self.start)]
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def slow(request):
            entered.set()
            release.wait(WAIT_SECONDS)

        self.fetch = slow
        first = Call(lambda: polar_sync.look(self.user.pk))
        self.assertTrue(entered.wait(WAIT_SECONDS))
        polar_sync.look(self.user.pk)
        self.assertEqual(self.asked(), [False, True], "the second look asked too")
        self.fetch = None
        # Even if the lease got lost: what the first one fetched is here by then
        polar_sync.import_session(self.connection, "access-0", "session-1", self.start.date())
        release.set()
        self.assertIsNone(first.finish().error)
        self.assertEqual(self.sources(), [("polar", "session-1", True)])
        self.assertEqual(StoredTrack.objects.count(), 1)

    def test_other_sports_and_known_days_cost_one_request(self):
        run = make_session(1, make_exercise(make_track(self.start), RUN))
        self.sessions = [run]
        self.look()
        self.assertEqual(self.asked(), [False])

        IgnoredSource.objects.create(user=self.user, provider="polar", external_id="session-2")
        ensure_source(make_activity(self.user, self.start - timedelta(days=5)), "polar", "session-3")
        make_activity(self.user, self.start)
        self.sessions = [run, *(simple_session(n, self.start) for n in (2, 3, 4))]
        self.look()
        self.assertEqual(self.asked(), [False])
        self.assertIn(("polar", "session-4", False), self.sources())
        self.assertFalse(StoredTrack.objects.exists())
        self.assertEqual(self.row().tries, {})

    def test_a_session_without_an_offset_is_passed_over(self):
        unknown = make_session(1, make_exercise(make_track(self.start)), offset=None)
        self.sessions = [unknown, simple_session(2, self.start - timedelta(days=1))]
        with self.assertNoLogs("activities.polar_sync", "WARNING"):
            self.assertIsNone(self.look())
            self.assertEqual(self.asked(), [False, True])
            self.assertIsNone(self.look())
        self.assertEqual(self.asked(), [False])
        self.assertEqual((self.sources(), self.row().tries), ([("polar", "session-2", True)], {}))
        self.assertIsNotNone(self.row().last_looked_on)

    def test_a_day_without_heart_rate(self):
        self.sessions = [simple_session(1, self.start, hrAvg=None, hrMax=None)]
        self.look()
        activity, stored = Activity.objects.get(), StoredTrack.objects.get()
        for day in (activity, stored):
            self.assertEqual((day.avg_heart_rate, day.max_heart_rate), (None, None))

    def test_one_day_per_run_newest_first(self):
        days = [self.start - timedelta(days=n) for n in range(3)]
        self.sessions = [simple_session(n, start) for n, start in enumerate(days)]
        again = self.look()
        self.assertEqual(again, {"minutes": 0, "tried": ["session-0"], "countdown": 0})
        self.assertEqual(Activity.objects.get().start_time, days[0])
        self.assertIsNone(self.row().last_looked_on)
        self.look(minutes=180)
        self.assertEqual(self.requests, [], "the tick started a second row of looks")
        self.assertEqual(self.look_until_done(), 2)
        self.assertEqual(Activity.objects.count(), 3)
        self.assertIsNotNone(self.row().last_looked_on)

    def test_mail_for_a_fresh_day_only(self):
        self.sessions = [simple_session(1, self.start)]
        self.look()
        self.mail.assert_not_called()
        self.sessions = [simple_session(2, django_timezone.now() - 2 * HOUR)]
        self.look()
        self.mail.assert_called_once()

    def test_import_without_mail(self):
        fresh = django_timezone.now() - 2 * HOUR
        self.sessions = [simple_session(1, fresh)]
        polar_sync.import_session(self.connection, "access-0", "session-1", fresh.date(), quiet=True)
        self.assertEqual(self.sources(), [("polar", "session-1", True)])
        self.mail.assert_not_called()

    def test_a_refresh_comes_first(self):
        PolarConnection.objects.update(expires_at=django_timezone.now())
        self.sessions = [simple_session(1, self.start)]
        plain = self.answer

        def answer(request):
            if request.url.path == "/oauth/token":
                return httpx.Response(
                    200, json={"access_token": "access-1", "refresh_token": "refresh-1", "expires_in": 3600}
                )
            return plain(request)

        self.answer = answer
        self.look()
        self.assertEqual(self.requests[1].headers["Authorization"], "Bearer access-1")
        self.assertEqual(self.row().refresh_token, "refresh-1", "an old copy was saved")
        self.assertEqual(Activity.objects.count(), 1)


class SameDayTests(SyncTestCase):
    def test_strava_first(self):
        day = make_activity(self.user, self.start, 60, strava_id=42)
        ensure_source(day, "strava", "42", canonical=True)
        self.sessions = [simple_session(1, self.start + timedelta(minutes=5))]
        self.look()
        self.assertEqual(self.sources(), [("polar", "session-1", False), ("strava", "42", True)])
        self.assertEqual(self.asked(), [False])
        self.assertFalse(StoredTrack.objects.exists())

    def test_two_sessions_of_one_strava_day(self):
        """A break at noon: the second session is not a day of its own."""
        day = make_activity(self.user, self.start, 300, strava_id=42)
        ensure_source(day, "strava", "42", canonical=True)
        self.sessions = [simple_session(n, self.start + 3 * n * HOUR) for n in range(2)]
        self.look()
        self.assertEqual(Activity.objects.count(), 1)
        self.assertEqual(
            self.sources(), [("polar", "session-0", False), ("polar", "session-1", False), ("strava", "42", True)]
        )

    def test_polar_first(self):
        self.sessions = [simple_session(1, self.start)]
        self.look()
        prefetched = (strava_payload(start=self.start), None)
        sync_strava_activity(self.user, "42", prefetched=prefetched, write_back=False)
        self.assertEqual(self.sources(), [("polar", "session-1", True), ("strava", "42", False)])
        self.assertEqual(Activity.objects.count(), 1)

    def test_the_day_came_during_the_fetch(self):
        self.sessions = [simple_session(1, self.start)]
        self.fetch = lambda request: make_activity(self.user, self.start, 60) and None
        self.look()
        self.assertEqual(Activity.objects.count(), 1)
        self.assertEqual(self.sources(), [("polar", "session-1", False)])

    def test_a_deleted_day_stays_away_until_it_is_restored(self):
        self.sessions = [simple_session(1, self.start)]
        self.look()
        delete_day(self.user, Activity.objects.get().pk)
        self.assertFalse(StoredTrack.objects.exists())
        self.look()
        self.assertEqual((self.asked(), Activity.objects.count()), ([False], 0))
        restore_ignored(self.user, IgnoredSource.objects.get().pk)
        self.look()
        self.assertEqual(Activity.objects.count(), 1)

    def test_a_deleted_day_from_elsewhere(self):
        row = IgnoredSource.objects.create(
            user=self.user, provider="strava", external_id="42", start=self.start, end=self.start + HOUR
        )
        self.sessions = [simple_session(1, self.start)]
        self.look()
        self.assertEqual((self.asked(), Activity.objects.count(), self.row().tries), ([False], 0, {}))
        # A day that is here wins over the deleted one
        here = make_activity(self.user, self.start, 60)
        self.look()
        self.assertEqual(self.sources(), [("polar", "session-1", False)])
        here.delete()
        restore_ignored(self.user, row.pk)
        self.look()
        self.assertEqual(self.sources(), [("polar", "session-1", True)])

    def test_deleted_during_the_fetch(self):
        def delete(request):
            IgnoredSource.objects.create(user=self.user, provider="polar", external_id="session-1")

        self.sessions = [simple_session(1, self.start)]
        self.fetch = delete
        self.look()
        self.assertFalse(Activity.objects.exists())

    def test_only_the_track_shows_the_deleted_day(self):
        """The list has eight hours, the track one: it is fetched three times at most."""
        IgnoredSource.objects.create(
            user=self.user, provider="strava", external_id="42", start=self.start, end=self.start + HOUR
        )
        self.sessions = [simple_session(1, self.start, stopTime=local(self.start + 8 * HOUR, 0))]
        fetched = 0
        for _ in range(5):
            self.look()
            fetched += sum(self.asked())
        self.assertEqual((fetched, Activity.objects.count()), (3, 0))

    def test_disconnected_during_the_fetch(self):
        self.sessions = [simple_session(1, self.start)]
        self.fetch = lambda request: PolarConnection.objects.all().delete() and None
        self.assertIsNone(self.look())
        self.assertEqual((Activity.objects.count(), ActivitySource.objects.count()), (0, 0))
        self.assertFalse(PolarConnection.objects.exists())

    def test_another_account_connected_during_the_look(self):
        """Nothing of the earlier account is written: no day, no source, no try, no ``reconnect``."""
        here = make_activity(self.user, self.start - timedelta(days=5), 60)
        plain = self.answer

        def answer(request):
            if ("features" in request.url.params) == fetching:
                PolarConnection.objects.update(connected_on=django_timezone.now(), tries={}, last_looked_on=None)
                if refuse:
                    return httpx.Response(403)
            return plain(request)

        self.answer = answer
        for fetching, refuse in ((True, False), (True, True), (False, False), (False, True)):
            with self.subTest(fetching=fetching, refuse=refuse):
                self.sessions = [simple_session(1, self.start)]
                if not fetching:
                    self.sessions.append(simple_session(2, here.start_time))
                self.look()
                self.assertEqual((Activity.objects.count(), self.sources()), (1, []))
                row = self.row()
                self.assertEqual((row.tries, row.last_looked_on, row.reconnect), ({}, None, False))


class ErrorTests(SyncTestCase):
    def setUp(self):
        super().setUp()
        self.sessions = [simple_session(1, self.start)]

    def look_logged(self, level="WARNING", **kwargs):
        with self.assertLogs("activities.polar_sync", "WARNING") as logs:
            again = self.look(**kwargs)
        self.assertEqual([record.levelname for record in logs.records], [level])
        self.assert_nothing_secret(logs.output)
        self.assertNotIn("session-", logs.output[0])
        return again

    def test_no_usable_track_is_tried_three_times(self):
        cases = {
            "no route": self.answer_with([{**self.sessions[0], "exercises": []}]),
            "not there": self.answer_with([]),
        }
        for name, self.fetch in cases.items():
            with self.subTest(name):
                PolarConnection.objects.update(tries={}, last_looked_on=None)
                for number in (1, 2, 3):
                    self.assertIsNone(self.look_logged())
                    self.assertEqual(self.row().tries, {"session-1": number})
                    self.assertIsNotNone(self.row().last_looked_on)
                self.look()
                self.assertEqual(self.asked(), [False])
                self.assertFalse(Activity.objects.exists())

    def test_an_answer_nobody_can_read_is_no_try(self):
        """As with a 503: the page of a maintenance says nothing about the day."""
        for self.fetch in (
            httpx.Response(200, text="foreign-text"),
            httpx.Response(200, json={"trainingSessions": [{"foreign-text": 1}]}),
        ):
            for _ in range(4):
                self.assertIsNone(self.look_logged())
                self.assertEqual(self.row().tries, {})
                self.assertIsNotNone(self.row().last_looked_on)
        self.fetch = None
        self.look()
        self.assertEqual(Activity.objects.count(), 1)

    def test_too_large(self):
        body = json.dumps({"trainingSessions": self.sessions}).encode() + b" " * 100_000
        packed = gzip.compress(body)
        self.fetch = httpx.Response(200, content=packed, headers={"Content-Encoding": "gzip"})
        with mock.patch.object(polar_sync, "MAX_ANSWER_BYTES", len(body) - 1):
            self.assertLess(len(packed), len(body) / 2)
            self.look_logged()
        self.assertEqual((self.row().tries, Activity.objects.count()), ({"session-1": 1}, 0))
        with mock.patch.object(polar_sync, "MAX_ANSWER_BYTES", len(body)):
            self.look()
        self.assertEqual(Activity.objects.count(), 1)

    def test_other_encodings_are_not_unpacked(self):
        body = json.dumps({"trainingSessions": self.sessions}).encode()
        for encoding in ("gzip, gzip", "deflate", "br"):
            with self.subTest(encoding), self.assertRaises(files.FileParseError):
                polar_sync._capped([body], encoding)
        self.assertEqual(polar_sync._capped([body], " identity"), body)
        with self.assertRaises(files.FileParseError):
            polar_sync._capped([b"not packed"], "gzip")
        self.look()
        self.assertEqual({request.headers["Accept-Encoding"] for request in self.requests}, {"gzip"})

    def test_one_part_is_not_unpacked_beyond_the_limit(self):
        packed = gzip.compress(b" " * 50_000_000)
        with mock.patch.object(polar_sync, "MAX_ANSWER_BYTES", 1_000_000):
            tracemalloc.start()
            self.addCleanup(tracemalloc.stop)
            with self.assertRaisesMessage(files.FileParseError, files.MSG_TOO_LARGE):
                polar_sync._capped([packed], "gzip")
            self.assertLess(tracemalloc.get_traced_memory()[1], 5_000_000)

    def test_nothing_is_read_after_the_end_of_the_packed_data(self):
        packed = gzip.compress(b"{}")
        parts = iter([packed[:5], packed[5:] + b"more", b"more", b"more"])
        self.assertEqual(polar_sync._capped(parts, "gzip"), b"{}")
        self.assertEqual(list(parts), [b"more", b"more"])

    def test_too_many_objects(self):
        points = self.sessions[0]["exercises"][0]["routes"]["route"]["wayPoints"]
        points.extend([{}] * 1000)
        with mock.patch.object(polar_sync, "MAX_ANSWER_OBJECTS", 1000):
            self.look_logged()
        self.assertEqual((self.row().tries, Activity.objects.count()), ({"session-1": 1}, 0))
        self.look()
        self.assertEqual(Activity.objects.count(), 1)

    def test_a_long_day_fits(self):
        track = make_track(self.start)
        track.points = [
            TrackPoint(self.start + timedelta(seconds=n), 46.123456789012345, 8.123456789012345, 1234.567)
            for n in range(3 * 8 * 3600)
        ]
        self.sessions = [make_session(1, make_exercise(track))]
        polar_sync._capped([self.answer_with(self.sessions).content], "")

    def test_unusable_sessions_do_not_keep_the_others_away(self):
        far = {"startTime": "0001-01-01T00:00:00", "stopTime": "0001-01-01T01:00:00"}
        self.sessions += [
            {**simple_session(2, self.start), **far},
            {**simple_session(3, self.start), "identifier": {"id": "session\x00"}},
            {**simple_session(4, self.start - timedelta(days=3)), "stopTime": "9999-12-31T23:00:00"},
        ]
        self.assertIsNone(self.look())
        self.assertEqual(self.sources(), [("polar", "session-1", True)])
        self.assertIsNotNone(self.row().last_looked_on)

    def test_an_error_before_the_fetch_ends_the_look(self):
        for target in ("without_known_days", "ignored_external_ids"):
            with self.subTest(target):
                PolarConnection.objects.update(last_looked_on=None)
                with mock.patch.object(polar_sync, target, side_effect=OverflowError("foreign-text")):
                    self.assertIsNone(self.look_logged("ERROR"))
                self.assertIsNotNone(self.row().last_looked_on)
                self.assertEqual(self.asked(), [False])

    def test_a_worker_that_stops_during_the_import(self):
        fetched = 0
        with mock.patch.object(polar_sync, "process_track", side_effect=SystemExit):
            for number in range(1, 4):
                with self.assertRaises(SystemExit):
                    self.look()
                self.assertEqual(self.row().tries, {"session-1": number})
                fetched += sum(self.asked())
        self.assertIsNone(self.row().last_looked_on)
        self.look()
        self.assertEqual((fetched, self.asked()), (3, [False]))

    def test_no_permission_for_one_day_ends_the_row(self):
        self.sessions.append(simple_session(2, self.start - timedelta(days=1)))
        self.fetch = httpx.Response(403)
        self.assertIsNone(self.look_logged())
        self.assertEqual((self.row().reconnect, self.row().tries), (True, {}))
        self.assertIsNotNone(self.row().last_looked_on)

    def test_a_try_is_forgotten_with_the_day_or_its_session(self):
        PolarConnection.objects.update(tries={"session-1": 2, "gone": 3})
        self.look()
        self.assertEqual((Activity.objects.count(), self.row().tries), (1, {}))

    def test_an_error_of_ours_counts_too(self):
        with mock.patch.object(polar_sync, "process_track", side_effect=KeyError("foreign-text")):
            self.look_logged("ERROR")
        self.assertEqual(self.row().tries, {"session-1": 1})
        self.assertFalse(ActivitySource.objects.exists())

    def test_too_many_requests_stop_everybody(self):
        good, too_many = self.answer, httpx.Response(429, json={"errorMessage": "foreign-text"})
        self.sessions.append(simple_session(2, self.start - timedelta(days=1)))
        for step in ("list", "fetch"):
            with self.subTest(step):
                cache.clear()
                self.answer, self.fetch = (too_many, None) if step == "list" else (good, too_many)
                self.assertIsNone(self.look_logged())
                self.assertEqual((self.row().tries, self.row().reconnect), ({}, False))
                self.assertIsNotNone(self.row().last_looked_on)
                other = PolarConnection.objects.exclude(user=self.user).first() or self.make_connection(
                    type(self.user).objects.create_user("other"), HOUR
                )
                self.requests.clear()
                tasks.look_at_polar_task(other.user_id)
                polar_sync.queue_due()
                self.assertEqual(self.requests, [])
                self.queued.assert_not_called()

    def test_the_status_counts_whatever_the_body(self):
        with mock.patch.object(polar_sync, "MAX_ANSWER_BYTES", 10):
            self.answer = httpx.Response(429, content=b"x" * 100)
            self.look_logged()
        self.assertTrue(polar_sync.paused())

    def test_a_pause_lasts_fifteen_minutes(self):
        self.answer = httpx.Response(429)
        with mock.patch.object(polar_sync.cache, "set", wraps=cache.set) as stored:
            self.look_logged()
        self.assertIn(mock.call("zz-polar:pause", True, 900), stored.call_args_list)

    def test_polar_away(self):
        for error in (httpx.ReadTimeout("foreign-text"), httpx.ConnectError("foreign-text"), httpx.Response(503)):
            with self.subTest(error):
                PolarConnection.objects.update(last_looked_on=None)
                good, self.answer = self.answer, error
                self.assertIsNone(self.look_logged())
                self.assertEqual((len(self.requests), self.row().tries), (1, {}), "no second try in the same look")
                self.assertIsNotNone(self.row().last_looked_on)
                self.answer = good
        self.look()
        self.assertEqual(Activity.objects.count(), 1)

    def test_a_day_that_times_out_does_not_hold_up_the_others(self):
        self.sessions.append(simple_session(2, self.start - timedelta(days=1)))
        self.fetch = httpx.ReadTimeout("foreign-text")
        again = self.look_logged()
        self.fetch = None
        self.assertIsNone(self.look(tried=again["tried"]))
        self.assertEqual(self.sources(), [("polar", "session-2", True)])
        self.assertEqual(self.row().tries, {})
        self.assertIsNotNone(self.row().last_looked_on)

    def test_a_missing_permission_asks_to_connect_again(self):
        self.answer = httpx.Response(403, json={"errorMessage": "foreign-text"})
        self.look_logged()
        self.assertTrue(self.row().reconnect)
        self.look()
        self.assertEqual(self.requests, [])

    def test_no_token(self):
        PolarConnection.objects.update(expires_at=django_timezone.now())
        self.answer = httpx.ReadTimeout("foreign-text")
        with self.assertLogs("activities.polar_link", "WARNING"):
            self.look_logged()
        self.assertIsNotNone(self.row().last_looked_on)

    def test_import_running(self):
        with imports_locked(self.user.pk):
            again = self.look()
            self.assertEqual(self.requests, [])
            self.assertTrue(20 <= again.pop("countdown") <= 40)
            self.assertEqual(again, {"minutes": 0, "tried": []})
            cache.clear()
            self.assertIsNone(self.look(minutes=180), "the next tick comes back to it")
            self.assertIsNone(self.row().last_looked_on)

    def test_import_that_starts_during_the_fetch(self):
        self.sessions.append(simple_session(2, self.start - timedelta(days=1)))
        locked = imports_locked(self.user.pk)
        self.fetch = lambda request: locked.__enter__()
        try:
            again = self.look(tried=["session-0"])
        finally:
            locked.__exit__(None, None, None)
        self.assertEqual(again["tried"], ["session-0"], "session-1 comes again")
        self.assertEqual((Activity.objects.count(), self.row().tries), (0, {}))


class WhenTests(SyncTestCase):
    def ago(self, **delta):
        return django_timezone.now() - timedelta(**delta)

    def tick(self):
        """The five-minute tick; the users it queued for Polar, with their options."""
        self.queued.reset_mock()
        with (
            mock.patch.object(tasks, "run_scheduled_strava_sync"),
            mock.patch.object(tasks.reprocess_campaign, "kick"),
        ):
            tasks.scheduled_strava_sync()
        return [(call.args[0][0], call.kwargs["countdown"], call.args[1]) for call in self.queued.call_args_list]

    def test_tick(self):
        make = type(self.user).objects.create_user
        long_ago = self.make_connection(make("b"), HOUR, last_looked_on=self.ago(hours=4)).user_id
        self.make_connection(make("c"), HOUR, last_looked_on=self.ago(hours=2))
        self.make_connection(make("d"), HOUR, reconnect=True)
        options = {"minutes": 180, "tried": []}
        self.assertEqual(self.tick(), [(self.user.pk, 0, options), (long_ago, 10, options)])
        with mock.patch.object(polar_sync, "BATCH", 1):
            self.assertEqual(self.tick(), [(self.user.pk, 0, options)])

    def test_queued_twice_looks_once(self):
        self.look(minutes=180)
        self.assertEqual(len(self.requests), 1)
        self.look(minutes=180)
        self.assertEqual(self.requests, [])
        self.look()
        self.assertEqual(len(self.requests), 1)

    def test_a_look_that_finds_the_user_taken(self):
        """Only behind another look it is dropped. None: the history has just let go."""
        for value, queued in ((True, False), (polar_sync.HISTORY, True), (None, True)):
            with self.subTest(value), mock.patch.object(polar_sync, "add_if_free", return_value=False):
                cache.set(polar_sync.LEASE_KEY % self.user.pk, value, 300)
                self.assertEqual(self.look() is not None, queued)

    def test_not_set_up(self):
        self.sessions = [simple_session(1, self.start)]
        for off in (
            override_settings(POLAR_CLIENT_ID=""),
            override_settings(POLAR_CLIENT_SECRET=""),
        ):
            with self.subTest(off), off:
                self.assertEqual(self.tick(), [])
                self.assertIsNone(self.look())
                self.assertEqual(self.requests, [])

    def test_connect_again_or_disconnected(self):
        PolarConnection.objects.update(reconnect=True)
        self.assertIsNone(self.look())
        PolarConnection.objects.all().delete()
        self.assertIsNone(self.look())
        self.assertEqual(self.requests, [])


class ReprocessTests(SyncTestCase):
    def setUp(self):
        super().setUp()
        build_resort()
        invented = invented_day("gondola_and_chair")
        shift = self.start - invented.start_time
        points = [TrackPoint(p.time + shift, p.lat, p.lon, p.altitude) for p in invented.points]
        points[5] = TrackPoint(points[5].time, points[5].lat, points[5].lon)  # a height is missing
        track = Track(provider="polar", external_id="unused", points=points)
        self.sessions = [make_session(1, make_exercise(track, BOARD, offset=60), offset=60)]
        self.look()
        self.activity = Activity.objects.get()
        # Nothing of Polar is needed from here on
        PolarConnection.objects.all().delete()
        self.requests.clear()
        self.enterContext(override_settings(POLAR_CLIENT_ID="", POLAR_CLIENT_SECRET=""))

    def everything(self):
        """All that is stored of the day but keys and what each run counts or times."""

        def rows(model, *order, **filters):
            left_out = {"id", "lap_id", "version", "processed_on", "processing_time", "created_on", "modified_on"}
            found = model.objects.filter(**filters).order_by(*order).values()
            return [{key: value for key, value in row.items() if key not in left_out} for row in found]

        return (
            rows(Activity, "pk"),
            rows(Lap, "lap_index", activity=self.activity),
            rows(LiftRide, "timestamp", "aerialway_id", lap__activity=self.activity),
            rows(PisteRide, "timestamp", "piste_id", lap__activity=self.activity),
            rows(ActivityPisteSegment, "piste_segment_id", activity=self.activity),
            list(StoredTrack.objects.values()),
        )

    def assert_same_after(self, run):
        before, version = self.everything(), self.activity.version
        self.assertTrue(all(before), "the day has no laps, rides or segments")
        self.assertEqual(before[0][0]["type"], "Snowboard")
        run()
        self.activity.refresh_from_db()
        self.assertEqual(self.activity.version, version + 1, "not processed again")
        self.assertEqual(self.everything(), before)
        self.assertEqual(self.requests, [])

    def test_the_page(self):
        self.client.force_login(self.user)

        def run():
            with mock.patch("activities.views.sync.reprocess_uploaded_activity_task.delay") as delay:
                self.client.post(reverse("reprocess_activity", args=[self.activity.pk]))
            tasks.reprocess_uploaded_activity_task(*delay.call_args.args, **delay.call_args.kwargs)

        self.assert_same_after(run)

    def test_the_campaign(self):
        def run():
            with mock.patch("activities.tasks.reprocess_uploaded_activity_task.delay") as delay:
                self.assertEqual(reprocess_campaign._dispatch([self.activity]), 0)
            tasks.reprocess_uploaded_activity_task(*delay.call_args.args, **delay.call_args.kwargs)

        self.assert_same_after(run)

    def test_a_track_that_is_only_attached_is_not_taken(self):
        self.activity.sources.update(canonical=False)
        ensure_source(self.activity, "file", "sha", canonical=True)
        for canonical_only in (True, False):
            self.assertEqual(
                reprocess.load_stored_track(self.activity, canonical_only), (None, reprocess.NO_STORED_FILE)
            )

    def test_an_attached_file_is_not_taken(self):
        ensure_source(self.activity, "file", "sha")
        track, reason = reprocess.load_stored_track(self.activity, canonical_only=False)
        self.assertEqual((track.provider, reason), ("polar", ""))
        self.assertEqual(len(track_to_streams(track)["time"].data), len(track))
