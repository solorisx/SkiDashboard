"""Only the user's own reprocess replaces manual corrections, and a rename survives any reprocess."""

import json
from datetime import datetime, timedelta, timezone as dt_timezone
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from activities.activity_parser import ActivityParser, sync_strava_activity
from activities.batch import parse_strava_activity
from activities.ingest.track import track_to_streams
from activities.models import Activity, LiftRide, PisteRide
from activities.tasks import _list_and_queue_strava_activities, sync_strava_activity_task
from activities.tests.regression.tracks import day
from activities.tests.test_activity_detail_page import make_activity, make_lap
from activities.tests.test_strava_split import StravaSplitTestCase, strava_summary
from core.models import UserProfile
from osm.models import Piste, Way

NOON = datetime(2025, 1, 15, 12, 0, tzinfo=dt_timezone.utc)


class ReprocessProtectionTests(StravaSplitTestCase):
    def sync(self, update=False, **kwargs):
        track = day("device_laps")
        with (
            mock.patch("activities.activity_parser.load_activity", return_value=strava_summary(track)) as load,
            mock.patch(
                "activities.activity_parser.load_activity_streams", return_value=track_to_streams(track)
            ) as load_streams,
        ):
            activity = sync_strava_activity(self.user, "1", update=update, **kwargs)
        self.loaders = (load, load_streams)
        activity.refresh_from_db()
        return activity

    def snapshot(self, activity):
        return (
            activity.name,
            activity.version,
            (activity.manually_modified, activity.strava_description_updated),
            list(activity.laps.order_by("id").values_list("id", flat=True)),
            list(LiftRide.objects.filter(lap__activity=activity).order_by("id").values_list("id", flat=True)),
        )

    def manual_activity(self):
        activity = self.sync()
        LiftRide.objects.filter(lap__activity=activity).first().delete()
        Activity.objects.filter(pk=activity.pk).update(
            manually_modified=True, strava_description_updated=True, name="Mine"
        )
        activity.refresh_from_db()
        return activity

    def test_update_without_force_leaves_a_corrected_activity_alone(self):
        activity = self.manual_activity()
        before = self.snapshot(activity)

        result = self.sync(update=True)

        self.assertEqual(result.pk, activity.pk)
        self.assertEqual(self.snapshot(result), before)
        self.assertEqual((result.manually_modified, result.strava_description_updated), (True, True))
        for loader in self.loaders:
            loader.assert_not_called()

    def test_forced_update_replaces_laps_and_rides_but_keeps_the_name(self):
        activity = self.manual_activity()
        _, _, _, lap_ids, ride_ids = self.snapshot(activity)

        result = self.sync(update=True, force=True)

        _, version, flags, new_lap_ids, new_ride_ids = self.snapshot(result)
        self.assertEqual(flags, (False, False))
        self.assertEqual(version, activity.version + 1)
        self.assertTrue(new_lap_ids)
        self.assertFalse(set(new_lap_ids) & set(lap_ids))
        self.assertEqual(len(new_ride_ids), len(ride_ids) + 1)  # the deleted ride is back
        self.assertEqual(result.name, "Mine")

    def test_failed_forced_update_keeps_the_corrections(self):
        activity = self.manual_activity()
        before = self.snapshot(activity)

        with (
            mock.patch.object(ActivityParser, "_finalize_activity_processing", side_effect=RuntimeError("boom")),
            self.assertRaises(RuntimeError),
            self.assertLogs("core", "ERROR"),
        ):
            self.sync(update=True, force=True)

        activity.refresh_from_db()
        self.assertEqual(self.snapshot(activity), before)

    def test_page_after_a_forced_update_and_a_new_edit(self):
        UserProfile.objects.update_or_create(
            user=self.user, defaults={"profile_confirmed": True, "opt_in_strava_write": True}
        )
        self.client.force_login(self.user)
        activity = self.manual_activity()
        with mock.patch.object(ActivityParser, "update_strava_description"):
            self.sync(update=True, force=True)

        def page():
            return self.client.get(reverse("activity_detail", args=[activity.pk])).content.decode()

        html = page()
        self.assertIn('data-confirm="Are you sure you want to reprocess this activity?"', html)
        self.assertNotIn('id="updateStravaBtn"', html)

        ride = LiftRide.objects.filter(lap__activity=activity).first()
        self.assertEqual(self.client.delete(reverse("lift_ride_api", args=[ride.pk])).status_code, 204)
        html = page()
        self.assertIn("Your manual lift and piste edits will be replaced.", html)
        self.assertIn('id="updateStravaBtn"', html)

    def test_new_import_takes_the_strava_name_and_a_reprocess_keeps_a_rename(self):
        activity = self.sync()
        self.assertEqual(activity.name, "Synthetic day")
        Activity.objects.filter(pk=activity.pk).update(name="Powder")

        self.assertEqual(self.sync(update=True).name, "Powder")
        self.loaders[0].assert_called_once()


class TaskAndListingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("skier", "skier@example.com")
        UserProfile.objects.create(user=self.user, profile_confirmed=True)
        for name, loaded in (("load_activity", SimpleNamespace(type="AlpineSki")), ("load_activity_streams", {})):
            patcher = mock.patch(f"activities.tasks.{name}", return_value=loaded)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_task_passes_force_to_the_parser(self):
        with mock.patch("activities.tasks.sync_strava_activity") as sync:
            sync_strava_activity_task(self.user.id, 1, True)
            sync_strava_activity_task(self.user.id, 1, True, force=True)
        self.assertEqual([call.kwargs["force"] for call in sync.call_args_list], [False, True])

    def test_force_survives_a_usage_deferral(self):
        with (
            mock.patch("activities.tasks.sync_strava_activity") as sync,
            mock.patch("activities.strava_quota.is_rate_limited", return_value=True),
            mock.patch.object(sync_strava_activity_task, "retry") as retry,
        ):
            sync.side_effect = ValueError("429")
            sync_strava_activity_task.apply(args=(self.user.id, 1, True), kwargs={"force": True})
        self.assertTrue(retry.call_args.kwargs["kwargs"]["force"])

    def test_every_update_listing_skips_corrected_activities(self):
        activity = make_activity(self.user, 42)
        Activity.objects.filter(pk=activity.pk).update(manually_modified=True)
        listed = [SimpleNamespace(id=42, type="AlpineSki"), SimpleNamespace(id=43, type="AlpineSki")]
        for everything in (False, True):
            with (
                mock.patch("activities.tasks.load_activities", return_value=listed),
                mock.patch("activities.tasks.drain_strava_sync_task") as drain,
            ):
                _list_and_queue_strava_activities(self.user.id, everything, True)
            self.assertEqual(drain.delay.call_args.args[1], [43], f"all={everything}")

    def test_foreground_parse_passes_force(self):
        with mock.patch("activities.batch.sync_strava_activity_task") as task:
            parse_strava_activity(self.user, 1, update=True, background=False, force=True)
        task.assert_called_once_with(self.user.id, 1, True, force=True)


class ViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("alice", "alice@example.com", "pw")
        UserProfile.objects.create(user=cls.user, profile_confirmed=True, opt_in_strava_write=True)
        cls.activity = make_activity(cls.user, 9001)
        cls.lap = make_lap(cls.activity, 1, NOON)
        cls.line = LineString((7.1, 46.5), (7.2, 46.6), srid=4326)

    def setUp(self):
        cache.clear()
        self.client.force_login(self.user)

    def set_manual(self, value):
        Activity.objects.filter(pk=self.activity.pk).update(manually_modified=value)

    def html(self):
        response = self.client.get(reverse("activity_detail", args=[self.activity.id]))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def ride(self, name, length, minute):
        piste = Piste.objects.create(way=Way.objects.create(osm_id=minute), name=name, geom=self.line)
        Piste.objects.filter(pk=piste.pk).update(length=length)  # save() would recompute it
        PisteRide.objects.create(lap=self.lap, piste=piste, timestamp=NOON + timedelta(minutes=minute))

    def test_own_reprocess_forces(self):
        self.set_manual(True)
        with mock.patch("activities.batch.sync_strava_activity_task.delay") as delay:
            self.client.post(reverse("reprocess_activity", args=[self.activity.id]))
        delay.assert_called_once_with(self.user.id, 9001, True, force=True)

    def test_rename_only_changes_the_name(self):
        url = reverse("activity_api", args=[self.activity.id])
        for flag in (False, True):
            self.set_manual(flag)
            with mock.patch.object(Activity, "save", autospec=True, side_effect=Activity.save) as save:
                response = self.client.patch(url, json.dumps({"name": f"New {flag}"}), content_type="application/json")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(save.call_args.kwargs, {"update_fields": ["name"]})
            activity = Activity.objects.get(pk=self.activity.pk)
            self.assertEqual((activity.name, activity.manually_modified), (f"New {flag}", flag))

    def test_confirm_text_and_update_strava_button_follow_manual_edits(self):
        warning = "Your manual lift and piste edits will be replaced."
        plain = self.html()
        self.assertIn('data-confirm="Are you sure you want to reprocess this activity?"', plain)
        self.assertNotIn('id="updateStravaBtn"', plain)

        self.set_manual(True)
        manual = self.html()
        self.assertIn(f'data-confirm="{warning} Reprocess anyway?"', manual)
        self.assertIn('id="updateStravaBtn"', manual)

    def test_short_piste_rides_are_collapsed_with_their_count(self):
        self.ride("Long run", 900, 1)
        self.ride("Short one", 500, 2)
        self.ride("Short two", 40, 3)

        html = self.html()

        collapsed = html[html.index("<details") : html.index("</details>")]
        self.assertNotIn("<details open", html)
        self.assertIn("Show <span data-short-count>2</span> rides under 500 m", collapsed)
        self.assertIn("Short one", collapsed)
        self.assertIn("Short two", collapsed)
        self.assertNotIn("Long run", collapsed)
        self.assertIn("Long run", html)

    def test_only_short_rides_is_not_reported_as_none(self):
        self.ride("Short one", 40, 1)
        html = self.html()
        self.assertIn("Show <span data-short-count>1</span> ride under 500 m", html)
        self.assertNotIn("No piste rides recorded", html)

    def test_no_toggle_without_short_rides(self):
        self.ride("Long run", 900, 1)
        self.assertNotIn("<details", self.html())
