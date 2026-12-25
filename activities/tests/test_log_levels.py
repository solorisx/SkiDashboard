"""An ERROR line means that the owner should look: which failures are one, and which are not."""

import logging
from contextlib import contextmanager
from unittest import mock

import requests
from allauth.socialaccount.models import SocialAccount, SocialToken
from celery.exceptions import Retry
from django.contrib.auth.models import User
from django.contrib.gis.geos import Point, Polygon
from django.core.cache import cache
from django.db import DatabaseError
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone
from kombu.exceptions import OperationalError
from stravalib.exc import AccessUnauthorized, Fault, ObjectNotFound

from activities import strava_interface, sync_status
from activities.activity_parser import ActivityParser
from activities.ingest import bulk
from activities.tasks import drain_strava_sync_task, parse_strava_activities_task, sync_strava_activity_task
from activities.tests.helpers import make_activity
from activities.utils import completeness, image_generator
from core import signals
from core.models import UserProfile
from core.core import skiarea_manager
from osm import osm_interface

PRIVATE = "quoted-text-of-the-error"
NOTHING_SKIPPED = {"not_ski": 0, "deleted": 0, "already_imported": 0}


def fault(status, cls=Fault):
    return cls(f"{status} {PRIVATE}", response=mock.Mock(status_code=status))


UNAVAILABLE = (
    fault(500),
    fault(503),
    fault(404, ObjectNotFound),
    requests.ConnectionError(PRIVATE),
    requests.ReadTimeout(PRIVATE),
    requests.exceptions.ChunkedEncodingError(PRIVATE),
)


@contextmanager
def every_record():
    """All records given to any logger."""
    records = []
    with mock.patch.object(logging.Logger, "isEnabledFor", return_value=True):
        with mock.patch.object(logging.Logger, "handle", autospec=True, side_effect=lambda _, r: records.append(r)):
            yield records


class LevelsTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("skier", "skier@example.com", "x")

    def levels(self, records, text):
        """The levels of the lines that hold ``text``."""
        return [record.levelname for record in records if text in record.getMessage()]


class SupersededImportTests(LevelsTestCase):
    def test_a_stopped_import_queue_is_one_info_line(self):
        sync_status.listed_in_full(self.user.id, 2000)

        with every_record() as records:
            drain_strava_sync_task(self.user.id, [42], track=1000)

        self.assertEqual(self.levels(records, "newer full import"), ["INFO"])
        self.assertEqual([r.levelname for r in records if r.levelno >= logging.WARNING], [])


class QueuedImportTests(LevelsTestCase):
    def setUp(self):
        super().setUp()
        sync_status.listed(self.user.id, 2, NOTHING_SKIPPED)

    def run_queued(self, error, call="load_activity", **kwargs):
        other = {"return_value": mock.Mock(type="AlpineSki")}
        patches = {"load_activity": other, "load_activity_streams": {}}
        patches[call] = {"side_effect": error}
        with mock.patch("activities.tasks.load_activity", **patches["load_activity"]):
            with mock.patch("activities.tasks.load_activity_streams", **patches["load_activity_streams"]):
                with every_record() as records:
                    result = sync_strava_activity_task.apply(args=(self.user.id, 42), kwargs=kwargs)
        return result, [r for r in records if r.levelno >= logging.WARNING]

    def test_a_programming_error_is_one_error_in_all_loggers(self):
        result, records = self.run_queued(RuntimeError("boom"), track=True)

        self.assertEqual(result.state, "FAILURE")
        self.assertEqual([r.name for r in records if r.levelno >= logging.ERROR], ["celery.app.trace"])
        self.assertEqual(sync_status.get(self.user.id)["failed"], 1)

    def test_no_answer_from_strava_is_one_warning(self):
        for call in ("load_activity", "load_activity_streams"):
            for error in UNAVAILABLE:
                with self.subTest(call=call, error=repr(error)):
                    sync_status.listed(self.user.id, 2, NOTHING_SKIPPED)
                    result, records = self.run_queued(error, call, track=True)

                    self.assertEqual(result.state, "SUCCESS")
                    (record,) = records
                    self.assertEqual(record.levelname, "WARNING")
                    status = getattr(getattr(error, "response", None), "status_code", None)
                    self.assertEqual(
                        record.getMessage(),
                        f"Strava import of activity 42 of user {self.user.id} given up: "
                        f"{type(error).__name__}, status {status}",
                    )
                    self.assertIsNone(record.exc_info)
                    state = sync_status.get(self.user.id)
                    self.assertEqual((state["ok"], state["failed"]), (0, 1))

    def test_untracked_counts_nothing(self):
        result, records = self.run_queued(fault(503))

        self.assertEqual((result.state, [r.levelname for r in records]), ("SUCCESS", ["WARNING"]))
        self.assertEqual(sync_status.get(self.user.id)["failed"], 0)

    def test_a_refused_sign_in_still_fails(self):
        for error in (fault(401, AccessUnauthorized), fault(403), Fault(PRIVATE)):
            with self.subTest(error=repr(error)):
                result, records = self.run_queued(error)

                self.assertEqual(result.state, "FAILURE")
                self.assertEqual([r.name for r in records if r.levelno >= logging.ERROR], ["celery.app.trace"])

    def test_a_direct_call_raises(self):
        for error in UNAVAILABLE:
            with self.subTest(error=repr(error)):
                with mock.patch("activities.tasks.load_activity", side_effect=error):
                    with every_record() as records, self.assertRaises(type(error)):
                        sync_strava_activity_task(self.user.id, 42)
                self.assertEqual(self.levels(records, "Failed to sync Strava activity"), ["WARNING"])
                self.assertNotIn("ERROR", [r.levelname for r in records])

    def test_database_error_in_the_task(self):
        with mock.patch("activities.tasks.load_activity", side_effect=DatabaseError(PRIVATE)):
            with every_record() as records, self.assertRaises(DatabaseError):
                sync_strava_activity_task(self.user.id, 42)
        self.assertEqual(self.levels(records, "Failed to sync Strava activity"), ["WARNING"])


def refusal(status, cls=Fault, *resources):
    error = fault(status, cls)
    error.response.json.return_value = {"errors": [{"resource": resource} for resource in resources]}
    return error


class ListingLevelsTests(LevelsTestCase):
    RUNS = {"manual": {}, "full": {"all": True}, "scheduled": {"scheduled": True}}

    def setUp(self):
        super().setUp()
        UserProfile.objects.get_or_create(user=self.user)

    def link(self):
        account = SocialAccount.objects.create(user=self.user, provider="strava", uid="123")
        SocialToken.objects.create(account=account, token="t", token_secret="r")

    def run_listing(self, error, **kwargs):
        cache.clear()
        with mock.patch("activities.tasks.load_activities", side_effect=error):
            with every_record() as records:
                result = parse_strava_activities_task.apply(args=(self.user.id,), kwargs=kwargs)
        return result, [r for r in records if r.levelno >= logging.WARNING]

    def assert_status(self, reason):
        entry = sync_status.get(self.user.id)
        self.assertEqual((entry["state"], entry["reason"]), ("failed", reason))
        self.assertIsNone(UserProfile.objects.get(user=self.user).last_strava_sync)

    def assert_warning(self, error, reason):
        for run, kwargs in self.RUNS.items():
            with self.subTest(run=run, error=repr(error)):
                result, records = self.run_listing(error, **kwargs)

                self.assertEqual(result.state, "SUCCESS")
                (record,) = records
                self.assertEqual(record.levelname, "WARNING")
                status = getattr(getattr(error, "response", None), "status_code", None)
                self.assertEqual(
                    record.getMessage(),
                    f"Strava listing for user {self.user.id} given up: {type(error).__name__}, status {status}",
                )
                self.assertIsNone(record.exc_info)
                self.assert_status(reason)

    def assert_error(self, error, reason):
        for run, kwargs in self.RUNS.items():
            with self.subTest(run=run, error=repr(error)):
                result, records = self.run_listing(error, **kwargs)

                self.assertEqual(result.state, "FAILURE")
                self.assertEqual([r.name for r in records if r.levelno >= logging.ERROR], ["celery.app.trace"])
                self.assert_status(reason)

    def test_a_dead_link_is_one_warning(self):
        self.assert_warning(ValueError(PRIVATE), "not_connected")
        self.link()
        self.assert_warning(refusal(401, AccessUnauthorized), "reconnect")
        self.assert_warning(refusal(401, AccessUnauthorized, "Athlete"), "reconnect")
        self.assert_warning(refusal(400, Fault, "RefreshToken"), "reconnect")

    def test_strava_being_away_is_one_warning(self):
        self.link()
        for error in UNAVAILABLE:
            if not isinstance(error, ObjectNotFound):
                self.assert_warning(error, "strava_error")

    def test_a_refused_app_secret_is_an_error(self):
        self.link()
        for named in (["Application"], ["Application", "RefreshToken"], ["RefreshToken", "Application"]):
            self.assert_error(refusal(401, AccessUnauthorized, *named), "reconnect")
            self.assert_error(refusal(400, Fault, *named), "reconnect")

    def test_everything_else_is_an_error(self):
        self.link()
        self.assert_error(refusal(400), "reconnect")
        self.assert_error(refusal(403), "strava_error")
        self.assert_error(refusal(404, ObjectNotFound), "strava_error")
        self.assert_error(ValueError("bad data"), "not_connected")
        self.assert_error(RuntimeError("boom"), "strava_error")

    def test_a_queue_that_is_down_is_an_error(self):
        self.link()
        activity = mock.Mock(id=1, type="AlpineSki")
        with mock.patch("activities.tasks.load_activities", return_value=[activity]):
            with mock.patch("activities.tasks.drain_strava_sync_task.delay", side_effect=OperationalError("down")):
                with every_record() as records:
                    result = parse_strava_activities_task.apply(args=(self.user.id,))

        self.assertEqual(result.state, "FAILURE")
        self.assertEqual([r.name for r in records if r.levelno >= logging.ERROR], ["celery.app.trace"])

    def test_a_429_still_defers(self):
        with mock.patch.object(parse_strava_activities_task, "retry", side_effect=Retry()) as retry:
            result, records = self.run_listing(refusal(429))

        self.assertEqual(result.state, "RETRY")
        retry.assert_called_once()
        self.assertNotIn("ERROR", [r.levelname for r in records])

    def test_a_direct_call_raises(self):
        for error in (ValueError(PRIVATE), refusal(401, AccessUnauthorized), fault(503)):
            with self.subTest(error=repr(error)):
                with mock.patch("activities.tasks.load_activities", side_effect=error):
                    with self.assertRaises(type(error)):
                        parse_strava_activities_task(self.user.id)


class ImportPathTests(LevelsTestCase):
    def test_parser_import_that_fails(self):
        for error in (RuntimeError("boom"), DatabaseError("boom")):
            with self.subTest(error=type(error).__name__):
                with mock.patch("activities.activity_parser.load_activity", side_effect=error):
                    with every_record() as records, self.assertRaises(type(error)):
                        ActivityParser().sync_strava_activity(self.user, 42)
                self.assertEqual(self.levels(records, "Error parsing Strava activity 42"), ["WARNING"])

    def test_activity_not_found(self):
        with mock.patch("activities.activity_parser.load_activity", return_value=None):
            with every_record() as records, self.assertRaises(ValueError):
                ActivityParser().sync_strava_activity(self.user, 42)
        self.assertEqual(self.levels(records, "Strava activity 42 not found"), ["WARNING", "WARNING"])

    def test_profiling(self):
        parser = ActivityParser()
        parser.activity = make_activity(self.user, timezone.now(), 1)
        parser.profiler.start_operation("x")
        parser.profiler.end_operation("x")
        with mock.patch("django.core.mail.send_mail", side_effect=RuntimeError("boom")):
            with every_record() as records:
                parser.profiler.notify_admin()
        self.assertEqual(self.levels(records, "Failed to send email notification"), ["WARNING"])
        target = "activities.models.ActivityParserProfile.objects.update_or_create"
        with mock.patch(target, side_effect=RuntimeError("boom")), every_record() as records:
            parser.profiler.persist_stats()
        self.assertEqual(self.levels(records, "Failed to persist profiling stats"), ["WARNING"])

    def test_no_path(self):
        with every_record() as records:
            self.assertEqual(ActivityParser().dijkstra([], [], {}), [])
        self.assertEqual(self.levels(records, "No path found"), ["DEBUG"])

    def test_no_polyline(self):
        activity = make_activity(self.user, timezone.now(), 1)
        activity.polyline = activity.summary_polyline = ""
        with every_record() as records:
            ActivityParser().calc_line_geom(activity)
        (record,) = [r for r in records if "No polyline found" in r.getMessage()]
        self.assertEqual((record.levelname, record.exc_info, record.stack_info), ("INFO", None, None))

    def test_no_ski_area_at_the_start(self):
        parser = ActivityParser()
        with mock.patch.object(parser, "get_closest_aerialway", return_value=mock.Mock(way=None)):
            with mock.patch.object(parser, "get_ski_area", return_value=None), every_record() as records:
                parser._find_ski_area(Point(7, 46, srid=4326), "1")
        self.assertEqual(self.levels(records, "searching relations"), ["INFO"])

    def test_lap_without_geometry(self):
        activity = make_activity(self.user, timezone.now(), 1)
        lap = mock.Mock(id=1, lap_index=3, geom=None)
        activity_instance = mock.Mock(id=activity.id, laps=activity.laps)
        with mock.patch.object(activity.laps.__class__, "all") as laps:
            laps.return_value.order_by.return_value = [lap]
            with mock.patch("activities.activity_parser._is_downhill", return_value=True):
                with every_record() as records:
                    ActivityParser()._process_piste_rides(activity_instance)
        self.assertEqual(self.levels(records, "has no geometry"), ["INFO"])

    def test_token_refresh(self):
        token = mock.Mock(token_secret="s")
        app = mock.Mock(client_id="1", secret="s")
        with mock.patch.object(strava_interface, "_client") as client:
            client.return_value.refresh_access_token.side_effect = RuntimeError(PRIVATE)
            with every_record() as records, self.assertRaises(RuntimeError):
                strava_interface.refresh_strava_token(self.user, token, app)
        (record,) = [r for r in records if "Failed to refresh Strava token" in r.getMessage()]
        self.assertEqual(
            (record.levelname, record.getMessage()),
            ("WARNING", f"Failed to refresh Strava token for user {self.user.id}: RuntimeError"),
        )

    def test_country_lookup(self):
        way = mock.Mock()
        way.get_nodes.return_value = [mock.Mock(tags={}, lat=0, lon=0)]
        with mock.patch.object(osm_interface, "get_osm_data", return_value=mock.Mock(ways=[way])):
            with mock.patch.object(osm_interface.requests, "get", return_value=mock.Mock(ok=False, status_code=503)):
                with every_record() as records:
                    osm_interface.get_country_code("1", "Way")
        self.assertEqual(self.levels(records, "Nominatim API request failed"), ["WARNING"])
        with mock.patch.object(osm_interface, "get_osm_data", side_effect=RuntimeError(PRIVATE)):
            with every_record() as records:
                osm_interface.get_country_code("1", "Way")
        self.assertEqual(self.levels(records, "OSM ID 1: RuntimeError"), ["WARNING"])
        self.assertEqual(self.levels(records, PRIVATE), [])


class OtherLineTests(LevelsTestCase):
    def test_a_bulk_upload_that_is_given_up_is_an_error(self):
        pending = mock.MagicMock()
        pending.filter.return_value.values_list.return_value.first.return_value = (7, self.user.id)
        cache.set(bulk.ATTEMPT_KEY, {"pk": 7, "tries": bulk.MAX_TRIES})
        with mock.patch.object(bulk, "_pending", return_value=pending), every_record() as records:
            bulk._import_next(0)
        self.assertEqual(self.levels(records, "giving up"), ["ERROR"])

    def test_a_failed_lookup_is_an_error_without_its_text(self):
        area = mock.Mock(id=5, geom=Polygon.from_bbox((7, 46, 7.1, 46.1)))
        area.geom.srid = 4326
        boom = RuntimeError(PRIVATE)
        cases = (
            (
                "constructed geometry",
                mock.patch.object(completeness.LiftFilterConfig, "get_excluded_lift_types", side_effect=boom),
                lambda: completeness._find_lifts_by_constructed_geometry(area, area.geom),
            ),
            (
                "Error finding lifts",
                mock.patch.object(completeness.Aerialway.objects, "exclude", side_effect=boom),
                lambda: completeness.get_available_lifts_in_ski_area(area),
            ),
            (
                "Error finding pistes",
                mock.patch.object(completeness.Piste.objects, "none", side_effect=boom),
                lambda: completeness.get_available_pistes_in_ski_area(area),
            ),
        )
        for text, failing, look in cases:
            with self.subTest(text):
                # The second ``none`` is the answer of the handler
                if text == "Error finding pistes":
                    failing = mock.patch.object(completeness.Piste.objects, "none", side_effect=[boom, []])
                with failing, every_record() as records:
                    look()
                (record,) = [r for r in records if text in r.getMessage()]
                self.assertEqual(record.levelname, "ERROR")
                self.assertTrue(record.getMessage().endswith("5: RuntimeError"), record.getMessage())

    def test_admin_note(self):
        with mock.patch.object(signals, "send_mail", side_effect=RuntimeError(PRIVATE)), every_record() as records:
            signals.notify_admin_new_user(None, self.user)
        (record,) = [r for r in records if "admin notification" in r.getMessage()]
        self.assertEqual((record.levelname, record.exc_info), ("WARNING", None))
        self.assertNotIn(PRIVATE, record.getMessage())

    def test_networks_without_staff(self):
        request = RequestFactory().get("/")
        request.user = self.user
        with every_record() as records:
            skiarea_manager.init_networks(request)
        self.assertEqual(self.levels(records, "Unauthorized attempt"), ["WARNING"])

    def test_map_picture(self):
        with mock.patch.object(image_generator.plt, "subplots", side_effect=RuntimeError(PRIVATE)):
            activity = mock.Mock(id=3, geom=image_generator.LineString((7, 46), (7.1, 46.1)))
            with every_record() as records:
                image_generator.generate_activity_map(activity)
        self.assertEqual(self.levels(records, "activity 3: RuntimeError"), ["WARNING"])

    def test_a_share_picture_that_fails_is_one_error_of_the_view(self):
        activity = make_activity(self.user, timezone.now(), 1)
        self.client.force_login(self.user)
        with mock.patch.object(image_generator, "create_shareable_image", side_effect=RuntimeError(PRIVATE)):
            with every_record() as records:
                response = self.client.get(reverse("generate_share_image", args=(activity.id,)))
        self.assertEqual(response.status_code, 500)
        errors = [r for r in records if r.levelno >= logging.ERROR]
        self.assertEqual(
            sorted((r.name, r.getMessage().split(":")[0]) for r in errors if r.name != "django.request"),
            [("activities.views.activity", f"Error generating share image for activity {activity.id}")],
        )
