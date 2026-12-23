"""Ski and snowboard days are imported, from Strava and from files; other sports are not."""

from dataclasses import replace
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from stravalib.model import SummaryActivity

from activities.activity_parser import process_track, sync_strava_activity
from activities.ingest.files import parse_activity_file
from activities.models import Activity
from activities.sources import ignore_strava_ids
from activities.sport_types import is_imported_type, plain_type, type_from_file
from activities.tasks import (
    parse_strava_activities_task,
    remove_non_ski_activity_task,
    sync_strava_activity_task,
)
from core.models import UserProfile

from . import fit_builder
from .test_process_track import START, make_track
from .test_strava_attach import CACHES, StravaApiMixin, make_activity, strava_payload
from .test_strava_webhook import WebhookBase, event

User = get_user_model()
SNOWBOARDING = 14  # FIT sport enum


def strava_type(name):
    """The type as stravalib returns it: an object that equals the string and cannot be hashed."""
    return SummaryActivity.model_validate({"id": 1, "type": name}).type


def payload(name):
    activity = strava_payload()
    activity.type = strava_type(name)
    return activity


class SportTypeTests(SimpleTestCase):
    def test_stravalib_types_and_strings(self):
        for name, imported in (("AlpineSki", True), ("Snowboard", True), ("Run", False), ("NordicSki", False)):
            with self.subTest(name=name):
                self.assertEqual(is_imported_type(name), imported)
                self.assertEqual(is_imported_type(strava_type(name)), imported)
        self.assertFalse(is_imported_type(None))

    def test_plain_type(self):
        for value, plain in (
            (None, None),
            ("Snowboard", "Snowboard"),
            ("root='Snowboard'", "Snowboard"),
            (strava_type("AlpineSki"), "AlpineSki"),
            ("", ""),
            ("Ski Touring", "Ski Touring"),
            ("root='Snowboard' x", "root='Snowboard' x"),
            ("root=''", "root=''"),
        ):
            with self.subTest(value=value):
                result = plain_type(value)
                self.assertEqual(result, plain)
                self.assertIs(type(result), type(plain))

    def test_type_from_file(self):
        for sport in ("Snowboard", "snowboarding", "SNOW_BOARDING"):
            self.assertEqual(type_from_file(sport), "Snowboard", sport)
        for sport in (None, "", "alpine_skiing", "running", "14"):
            self.assertEqual(type_from_file(sport), "AlpineSki", sport)

    def test_fit_and_gpx_files_name_the_sport(self):
        later = START + timedelta(seconds=5)
        fit = fit_builder.wrap(
            fit_builder.file_id()
            + fit_builder.record(timestamp=START, lat=46.0, lon=8.0, altitude=1200)
            + fit_builder.record(timestamp=later, lat=46.001, lon=8.0, altitude=1190)
            + fit_builder.session(SNOWBOARDING)
        )
        gpx = (
            '<?xml version="1.0"?><gpx version="1.1" creator="t" xmlns="http://www.topografix.com/GPX/1/1">'
            "<trk><type>Snowboard</type><trkseg>"
            f'<trkpt lat="46.0" lon="8.0"><ele>1200</ele><time>{START.isoformat()}</time></trkpt>'
            f'<trkpt lat="46.001" lon="8.0"><ele>1190</ele><time>{later.isoformat()}</time></trkpt>'
            "</trkseg></trk></gpx>"
        ).encode()

        for data in (fit, gpx):
            self.assertEqual(type_from_file(parse_activity_file(data).sport_type), "Snowboard")


@override_settings(CACHES=CACHES)
class StravaImportTests(StravaApiMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")
        UserProfile.objects.get_or_create(user=self.user)
        self.patch_strava()

    def listed(self):
        activities = [
            SummaryActivity.model_validate({"id": strava_id, "type": name})
            for strava_id, name in ((1, "AlpineSki"), (2, "Snowboard"), (3, "Run"))
        ]
        with (
            mock.patch("activities.tasks.load_activities", return_value=activities),
            mock.patch("activities.tasks.drain_strava_sync_task.delay") as drain,
            mock.patch("activities.sync_status.listed") as status,
        ):
            parse_strava_activities_task(self.user.id)
        return drain.call_args.args[1], status.call_args.args[2]

    def test_a_listing_imports_ski_and_snowboard(self):
        queued, skipped = self.listed()

        self.assertEqual(queued, [1, 2])
        self.assertEqual(skipped["not_ski"], 1)

    def test_a_snowboard_activity_is_imported(self):
        self.load.return_value = payload("Snowboard")

        sync_strava_activity_task(self.user.id, 2)

        self.assertEqual(Activity.objects.get().strava_id, 2)

    def test_the_parser_accepts_a_snowboard_activity_it_loads_itself(self):
        self.load.return_value = payload("Snowboard")

        self.assertIsNotNone(sync_strava_activity(self.user, 2))

    def test_an_import_and_an_update_store_the_plain_type(self):
        for first, second in (("AlpineSki", "Snowboard"), ("Snowboard", "AlpineSki")):
            with self.subTest(first=first):
                Activity.objects.all().delete()
                self.load.return_value = payload(first)
                sync_strava_activity(self.user, 2)
                self.assertEqual(Activity.objects.get().type, first)

                self.load.return_value = payload(second)
                sync_strava_activity(self.user, 2, update=True)
                self.assertEqual(Activity.objects.get().type, second)

    def test_a_deleted_snowboard_day_is_not_imported_again(self):
        self.load.return_value = payload("Snowboard")
        sync_strava_activity_task(self.user.id, 2)
        activity = Activity.objects.get()
        ignore_strava_ids(activity)
        activity.delete()
        self.load.reset_mock()

        queued, skipped = self.listed()
        sync_strava_activity_task(self.user.id, 2)

        self.assertEqual((queued, skipped["deleted"]), ([1], 1))
        self.load.assert_not_called()
        self.assertEqual(Activity.objects.count(), 0)

    def test_removal_keeps_a_snowboard_activity_and_deletes_a_run(self):
        make_activity(self.user, strava_id=2)

        self.load.return_value = payload("Snowboard")
        remove_non_ski_activity_task(self.user.id, 2)
        self.assertEqual(Activity.objects.count(), 1)

        self.load.return_value = payload("Run")
        remove_non_ski_activity_task(self.user.id, 2)
        self.assertEqual(Activity.objects.count(), 0)


class SnowboardWebhookTests(WebhookBase):
    def type_change(self, new_type):
        self.post(event(aspect_type="update", updates={"type": new_type}))

    def test_create_and_a_change_to_snowboard_queue_an_import(self):
        self.post(event())
        self.type_change("Snowboard")

        self.assertEqual(self.sync.apply_async.call_count, 2)

    def test_a_change_between_ski_and_snowboard_keeps_the_activity(self):
        self.make_activity(self.owner, 999)

        for new_type in ("Snowboard", "AlpineSki"):
            self.type_change(new_type)

        self.assert_no_side_effects()

    def test_a_change_to_run_queues_the_removal_check(self):
        self.make_activity(self.owner, 999)

        self.type_change("Run")

        self.remove.apply_async.assert_called_once()


class FileImportTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a", "a@example.com")

    def test_a_snowboard_file_creates_a_snowboard_activity_and_reprocessing_keeps_it(self):
        track = make_track(sport_type="snowboarding")
        activity = process_track(self.user, track)
        self.assertEqual(activity.type, "Snowboard")

        process_track(self.user, replace(track, sport_type=None), activity=activity)

        activity.refresh_from_db()
        self.assertEqual((activity.type, activity.version), ("Snowboard", 2))

    def test_a_file_without_a_sport_is_alpine_ski(self):
        track = make_track(external_id="other")
        later = [replace(p, time=p.time + timedelta(days=1)) for p in track.points]

        self.assertEqual(process_track(self.user, replace(track, points=later)).type, "AlpineSki")

    def test_reprocessing_a_row_with_the_old_text_stores_the_plain_type(self):
        track = make_track()
        activity = process_track(self.user, track)
        Activity.objects.filter(pk=activity.pk).update(type="root='Snowboard'")
        activity.refresh_from_db()

        process_track(self.user, track, activity=activity)

        activity.refresh_from_db()
        self.assertEqual(activity.type, "Snowboard")

    def test_an_unnamed_snowboard_file_is_a_snowboard_day(self):
        activity = process_track(self.user, make_track(sport_type="snowboarding"))

        self.assertEqual(activity.name, "Snowboard day 2026-01-10")
