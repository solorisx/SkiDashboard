"""``compare_parse`` on synthetic ski days over the fictional regression resort."""

import csv
import io
import json
import logging
import re
import socket
import stat
import tempfile
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import requests
from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.db import DatabaseError, connection, transaction

from activities import strava_cache, strava_interface
from activities.activity_parser import ActivityParser, ProfileManager, process_track
from activities.ingest import polar
from activities.ingest.track import track_to_streams
from activities.ingest.uploads import import_upload
from activities.models import Activity, ActivitySource, LiftRide, StoredTrack, UploadedFile
from activities.sources import ensure_source
from activities.tasks import reprocess_uploaded_activity_task
from activities.tests.regression.resort import build_resort
from activities.tests.regression.tracks import DAYS, _samples, day
from activities.tests.test_ingest_uploads import UploadTestCase, User, make_activity
from core.management.commands.compare_parse import capture
from core.models import UserProfile
from cost.models import TicketPrice
from osm.models import SkiArea

FIGURES = (
    "laps",
    "lift_rides",
    "piste_rides",
    "segments",
    "distance",
    "descent",
    "ascent",
    "avg_speed",
    "ski_area",
)
HEADER = (
    ["id", "track", "status", "reason"]
    + [f"{side}_{figure}" for figure in FIGURES for side in ("ref", "new", "delta")]
    + ["ref_lifts", "new_lifts", "lifts_added", "lifts_removed"]
)
EMAIL = "zebra.skier@example.com"


def gpx(track, shift=timedelta()):
    points = "".join(
        f'<trkpt lat="{p.lat:.7f}" lon="{p.lon:.7f}"><ele>{p.altitude}</ele>'
        f"<time>{(p.time + shift).isoformat()}</time></trkpt>"
        for p in track.points
    )
    return (
        '<gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1" creator="test">'
        f"<trk><name>Zebra day</name><trkseg>{points}</trkseg></trk></gpx>"
    ).encode()


def table_snapshot():
    """Every row of the activity, OSM and cache tables."""
    with connection.cursor() as cursor:
        tables = [
            name
            for name in connection.introspection.table_names(cursor)
            if name.startswith(("activities_", "osm_")) or name == "django_cache_table"
        ]
        rows = {}
        for name in tables:
            cursor.execute(f'SELECT t::text FROM "{name}" t ORDER BY 1')
            rows[name] = cursor.fetchall()
    return rows


class CompareParseTestCase(UploadTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        build_resort()
        self.user = User.objects.create_user("zebra_user", EMAIL)
        UserProfile.objects.create(user=self.user, profile_confirmed=True, opt_in_summary_email=True)
        for target, attribute in (
            (ActivityParser, "send_activity_summary_email"),
            (ProfileManager, "notify_admin"),
        ):
            patcher = patch.object(target, attribute)
            patcher.start()
            self.addCleanup(patcher.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def import_day(self, name="gondola_and_chair", days=0, user=None):
        upload = self.store(gpx(day(name), timedelta(days=days)), user=user or self.user).upload
        with self.captureOnCommitCallbacks(execute=False):
            import_upload(upload.pk)
        upload.refresh_from_db()
        self.assertEqual(upload.status, "done")
        return upload.source.activity

    def as_strava_day(self, activity, strava_id=5):
        """Make the stored file an attachment of a Strava day."""
        activity.sources.update(canonical=False)
        ensure_source(activity, "strava", str(strava_id), canonical=True)
        Activity.objects.filter(pk=activity.pk).update(strava_id=strava_id)

    def run_compare(self, name="out", **options):
        stdout = io.StringIO()
        call_command("compare_parse", str(self.directory / name), stdout=stdout, **options)
        self.stdout = stdout.getvalue()
        with open(self.directory / f"{name}.csv", newline="") as handle:
            reader = csv.DictReader(handle)
            self.assertEqual(reader.fieldnames, HEADER)
            rows = {int(row["id"]): row for row in reader}
        summary = json.loads((self.directory / f"{name}.json").read_text())
        return rows, summary

    def assert_zero_deltas(self, row):
        for figure in FIGURES:
            self.assertEqual(float(row[f"delta_{figure}"]), 0, figure)
        self.assertEqual((row["lifts_added"], row["lifts_removed"]), ("[]", "[]"))


class FigureTests(CompareParseTestCase):
    def test_unchanged_days_have_no_deltas(self):
        first = self.import_day()
        second = self.import_day("tbar_laps", days=1)

        rows, summary = self.run_compare()

        self.assertEqual(sorted(rows), [first.pk, second.pk])
        for row in rows.values():
            self.assertEqual((row["status"], row["reason"], row["track"]), ("ok", "", "upload"))
            self.assert_zero_deltas(row)
        self.assertGreater(int(rows[first.pk]["new_lift_rides"]), 0)
        self.assertGreater(int(rows[first.pk]["new_piste_rides"]), 0)
        self.assertGreater(int(rows[first.pk]["new_segments"]), 0)
        self.assertEqual(summary["status"], {"ok": 2})
        self.assertEqual(summary["track"], {"upload": 2})
        self.assertEqual(summary["figures"]["descent"]["changed"], 0)
        self.assertEqual(summary["figures"]["descent"]["top"], [])
        self.assertEqual(summary["emails_blocked"], 0)
        self.assertGreater(summary["osm"]["aerialways"], 0)
        self.assertGreater(summary["osm"]["pistes"], 0)

    def test_differences_are_reported(self):
        activity = self.import_day()
        ride = LiftRide.objects.filter(lap__activity=activity).select_related("aerialway").first()
        lift = ride.aerialway.name
        ride.delete()
        Activity.objects.filter(pk=activity.pk).update(total_descent=activity.total_descent + 100)

        rows, summary = self.run_compare()

        row = rows[activity.pk]
        self.assertEqual(int(row["delta_lift_rides"]), 1)
        self.assertEqual(float(row["delta_descent"]), -100)
        self.assertEqual(json.loads(row["lifts_added"]), [lift])
        self.assertEqual(json.loads(row["lifts_removed"]), [])
        descent = summary["figures"]["descent"]
        self.assertEqual((descent["compared"], descent["changed"], descent["min"], descent["p50"]), (1, 1, -100, -100))
        self.assertEqual(descent["top"], [{"id": activity.pk, "delta": -100}])
        self.assertEqual(summary["by_track"]["upload"]["figures"]["lift_rides"]["changed"], 1)
        self.assertEqual(summary["lifts"], {"activities_with_added": 1, "activities_with_removed": 0})

    def test_unnamed_lift_is_labelled_by_way(self):
        activity = self.import_day()
        ride = LiftRide.objects.filter(lap__activity=activity).first()
        ride.aerialway.name = None
        ride.aerialway.save()
        label = f"way:{ride.aerialway.way.osm_id}"

        rows, _ = self.run_compare()

        self.assertIn(label, json.loads(rows[activity.pk]["new_lifts"]))


class StatusTests(CompareParseTestCase):
    def test_strava_day_without_a_file_is_skipped(self):
        activity = make_activity(self.user, strava_id=7)

        rows, summary = self.run_compare()

        self.assertEqual(
            (rows[activity.pk]["status"], rows[activity.pk]["reason"], rows[activity.pk]["track"]),
            ("skipped", "strava_no_local_track", ""),
        )
        self.assertEqual(summary["reason"], {"strava_no_local_track": 1})

    def test_strava_day_with_an_attached_file(self):
        activity = self.import_day()
        self.as_strava_day(activity)

        rows, summary = self.run_compare()

        self.assertEqual((rows[activity.pk]["status"], rows[activity.pk]["track"]), ("ok", "attached_file"))
        self.assertEqual(summary["track"], {"attached_file": 1})

    def test_a_day_from_polar(self):
        track = replace(day("tbar_laps"), provider="polar", external_id="invented", device={"creator": "Polar"})
        with self.captureOnCommitCallbacks(execute=False):
            activity = process_track(self.user, track)
        StoredTrack.objects.create(source=activity.sources.get(), data=polar.pack(track), device_name="Polar")

        rows, _ = self.run_compare()

        self.assertEqual((rows[activity.pk]["status"], rows[activity.pk]["track"]), ("ok", "polar"))
        self.assert_zero_deltas(rows[activity.pk])

    def test_manually_modified_and_sourceless_days_are_skipped(self):
        modified = self.import_day()
        Activity.objects.filter(pk=modified.pk).update(manually_modified=True)
        sourceless = make_activity(self.user)

        rows, _ = self.run_compare()

        self.assertEqual(rows[modified.pk]["reason"], "manually_modified")
        self.assertEqual(rows[sourceless.pk]["reason"], "no_source")

    def test_broken_stored_file_is_an_error_row(self):
        broken = self.import_day()
        UploadedFile.objects.filter(source__activity=broken).update(data=b"not gzip")
        fine = self.import_day(days=1)

        rows, summary = self.run_compare()

        self.assertEqual(rows[broken.pk]["status"], "error")
        self.assertEqual(rows[fine.pk]["status"], "ok")
        self.assertEqual(sum(summary["error_types"].values()), 1)


class SafetyTests(CompareParseTestCase):
    def assert_no_side_effects(self, **options):
        cache.set("kept", "value")
        before = table_snapshot()
        callbacks = len(connection.run_on_commit)
        result = self.run_compare(**options)
        self.assertEqual(table_snapshot(), before)
        self.assertEqual(len(connection.run_on_commit), callbacks)
        self.assertEqual(mail.outbox, [])
        return result

    def test_nothing_is_changed(self):
        self.import_day()
        self.as_strava_day(self.import_day("tbar_laps", days=1))
        rows, _ = self.assert_no_side_effects()
        self.assertEqual([row["status"] for row in rows.values()], ["ok", "ok"])

    def test_nothing_is_changed_when_an_activity_raises(self):
        first = self.import_day()
        second = self.import_day(days=1)
        original = ActivityParser._process_piste_rides

        def fail_once(parser, activity, streams=None):
            original(parser, activity, streams)
            if activity.pk == first.pk:
                with transaction.atomic():
                    transaction.on_commit(lambda: None)
                raise DatabaseError("46.512345 zebra")

        with patch.object(ActivityParser, "_process_piste_rides", fail_once):
            rows, summary = self.assert_no_side_effects()

        self.assertEqual((rows[first.pk]["status"], rows[first.pk]["reason"]), ("error", "DatabaseError"))
        self.assertEqual(rows[second.pk]["status"], "ok")
        self.assertEqual(summary["error_types"], {"DatabaseError": 1})
        self.assertNotIn("zebra", (self.directory / "out.csv").read_text())

    def test_runs_without_a_network(self):
        activity = self.import_day()
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network used")):
            rows, _ = self.run_compare()
        self.assertEqual(rows[activity.pk]["status"], "ok")

    def test_pricing_an_area_without_a_country_stays_offline(self):
        activity = self.import_day()
        SkiArea.objects.update(country=None)
        self.assertFalse(TicketPrice.objects.exists())

        # Spies below the command's own guard: the country lookup swallows errors, so a row can be ok anyway
        with (
            patch.object(requests.adapters.HTTPAdapter, "send", side_effect=AssertionError("network used")) as send,
            patch.object(socket.socket, "connect", side_effect=AssertionError("network used")) as connect,
        ):
            rows, _ = self.run_compare()

        send.assert_not_called()
        connect.assert_not_called()
        self.assertEqual(rows[activity.pk]["status"], "ok")

    def test_tasks_strava_and_http_are_blocked(self):
        self.import_day()
        calls = {
            "task": lambda *args, **kwargs: reprocess_uploaded_activity_task.delay(1),
            "strava": lambda *args, **kwargs: strava_interface._client(),
            "http": lambda *args, **kwargs: requests.get("http://example.invalid", timeout=1),
        }
        for name, call in calls.items():
            with (
                self.subTest(name),
                patch.object(ActivityParser, "assign_cost", call),
                patch.object(requests.adapters.HTTPAdapter, "send", side_effect=AssertionError("network used")),
            ):
                rows, summary = self.run_compare()
                self.assertEqual(summary["error_types"], {"SideEffectBlocked": 1})

    def test_email_is_counted(self):
        self.import_day()

        def send(parser, activity):
            mail.send_mail("subject", "body", "from@example.com", ["to@example.com"])

        with patch.object(ActivityParser, "assign_cost", send):
            _, summary = self.run_compare()

        self.assertEqual(summary["emails_blocked"], 1)

    def test_no_personal_data_in_output_or_logs(self):
        activity = self.import_day()
        Activity.objects.filter(pk=activity.pk).update(name="Zebra private day")
        records = []
        handler = logging.Handler()
        handler.emit = records.append
        loggers = [logging.getLogger(name) for name in ("", "core", "activities", "osm", "cost", "django")]
        levels = [logger.level for logger in loggers]
        for logger in loggers:
            logger.addHandler(handler)
            logger.setLevel(logging.DEBUG)
        try:
            self.run_compare(user=self.user.pk, since=activity.timestamp.date())
        finally:
            for logger, level in zip(loggers, levels):
                logger.removeHandler(handler)
                logger.setLevel(level)

        self.assertEqual(records, [])
        self.assertEqual(logging.root.manager.disable, logging.NOTSET)
        output = self.stdout + "".join(p.read_text() for p in self.directory.iterdir())
        self.assertNotIn("zebra", output.lower())
        self.assertNotIn("@", output)
        self.assertNotIn(activity.timestamp.date().isoformat(), output)
        self.assertIsNone(re.search(r"\b46\.\d{3}", output))

    def test_output_files_are_private(self):
        self.run_compare()
        for suffix in ("csv", "json"):
            mode = stat.S_IMODE((self.directory / f"out.{suffix}").stat().st_mode)
            self.assertEqual(mode, 0o600)

    def test_output_inside_the_project_is_refused(self):
        link = self.directory / "link"
        link.symlink_to(settings.BASE_DIR)
        for output in (Path(settings.BASE_DIR) / "out", link / "out"):
            with self.subTest(output=output), self.assertRaises(CommandError):
                call_command("compare_parse", str(output), stdout=io.StringIO())
        self.assertFalse((Path(settings.BASE_DIR) / "out.csv").exists())


class FilterTests(CompareParseTestCase):
    def setUp(self):
        super().setUp()
        other = User.objects.create_user("other", "other@example.com")
        self.upload_day = self.import_day()
        self.strava_day = make_activity(other, start=self.upload_day.start_time + timedelta(days=30), strava_id=9)

    def ids(self, **options):
        rows, summary = self.run_compare(**options)
        return set(rows), summary["filters"]

    def test_filters(self):
        both = {self.upload_day.pk, self.strava_day.pk}
        self.assertEqual(self.ids()[0], both)
        self.assertEqual(self.ids(user=self.user.pk)[0], {self.upload_day.pk})
        since = self.upload_day.timestamp.date() + timedelta(days=1)
        self.assertEqual(self.ids(since=since)[0], {self.strava_day.pk})
        self.assertEqual(self.ids(source="upload")[0], {self.upload_day.pk})
        self.assertEqual(self.ids(source="strava")[0], {self.strava_day.pk})
        self.assertEqual(self.ids(limit=1)[0], {min(both)})

    def test_filters_are_recorded_without_ids_or_dates(self):
        _, filters = self.ids(user=self.user.pk, since=self.upload_day.timestamp.date(), source="upload", limit=3)
        self.assertEqual(
            filters,
            {
                "user": True,
                "since": True,
                "source": "upload",
                "limit": 3,
                "baseline": False,
                "strava_cache": False,
            },
        )

    def test_filters_from_the_command_line(self):
        output = str(self.directory / "args")
        call_command(
            "compare_parse", output, "--since", "2000-01-01", "--user", str(self.user.pk), stdout=io.StringIO()
        )
        with open(f"{output}.csv", newline="") as handle:
            self.assertEqual([int(row["id"]) for row in csv.DictReader(handle)], [self.upload_day.pk])


class BaselineTests(CompareParseTestCase):
    def test_reference_is_the_baseline(self):
        activity = self.import_day()
        LiftRide.objects.filter(lap__activity=activity).first().delete()
        first, _ = self.run_compare("a")
        Activity.objects.filter(pk=activity.pk).update(total_descent=1)
        added = self.import_day("tbar_laps", days=1)

        rows, summary = self.run_compare("b", baseline=str(self.directory / "a.csv"))

        row = rows[activity.pk]
        self.assertEqual(row["ref_descent"], first[activity.pk]["new_descent"])
        self.assertEqual(row["ref_lifts"], first[activity.pk]["new_lifts"])
        self.assert_zero_deltas(row)
        unknown = rows[added.pk]
        self.assertEqual(unknown["status"], "ok")
        self.assertNotEqual(unknown["new_laps"], "")
        for column in ("ref_laps", "delta_laps", "ref_ski_area", "ref_lifts", "lifts_added", "lifts_removed"):
            self.assertEqual(unknown[column], "", column)
        self.assertEqual(summary["figures"]["laps"]["compared"], 1)
        self.assertTrue(summary["filters"]["baseline"])

    def test_not_a_compare_parse_file(self):
        path = self.directory / "other.csv"
        path.write_text("id,name\n1,x\n")
        with self.assertRaises(CommandError):
            call_command("compare_parse", str(self.directory / "out"), baseline=str(path), stdout=io.StringIO())


class LoadStoredTrackTests(CompareParseTestCase):
    def test_attached_file_needs_canonical_only_off(self):
        from activities.reprocess import load_stored_track

        activity = self.import_day()
        self.as_strava_day(activity)
        self.assertEqual(load_stored_track(activity), (None, "no_stored_file"))
        track, reason = load_stored_track(activity, canonical_only=False)
        self.assertEqual((len(track) > 0, reason), (True, ""))
        self.assertEqual(ActivitySource.objects.get(provider="file").canonical, False)


STRAVA_ID = 5


def strava_payload(kind="AlpineSki", name="gondola_and_chair"):
    """The raw JSON of a synthetic Strava day with one device lap per run."""
    track = day(name)
    streams = track_to_streams(track)
    laps = []
    for index, leg in enumerate((i for i, leg in enumerate(DAYS[name]) if leg[0] == "move" and i % 4 == 3), 1):
        start = len(list(_samples(DAYS[name][:leg])))
        end = len(list(_samples(DAYS[name][: leg + 1]))) - 1
        seconds = int(streams["time"].data[end] - streams["time"].data[start])
        laps.append(
            {
                "lap_index": index,
                "start_index": start,
                "end_index": end,
                "elapsed_time": seconds,
                "moving_time": seconds,
                "distance": streams["distance"].data[end] - streams["distance"].data[start],
                "total_elevation_gain": 0,
                "average_speed": 10,
                "max_speed": 12,
            }
        )
    seconds = int(track.duration.total_seconds())
    local_start = track.start_time.astimezone(ZoneInfo("Europe/Zurich")).replace(tzinfo=None)
    detail = {
        "id": STRAVA_ID,
        "type": kind,
        "name": "Zebra day",
        "start_date": track.start_time.isoformat(),
        "start_date_local": f"{local_start.isoformat()}Z",
        "timezone": "(GMT+01:00) Europe/Zurich",
        "map": {"summary_polyline": ""},
        "elapsed_time": seconds,
        "moving_time": seconds,
        "distance": streams["distance"].data[-1],
        "total_elevation_gain": 0,
        "average_speed": 5,
        "max_speed": 12,
    }
    return {"detail": detail, "streams": {key: {"data": s.data} for key, s in streams.items()}, "laps": laps}


class StravaCacheTests(CompareParseTestCase):
    def setUp(self):
        super().setUp()
        self.cache = self.directory / "strava"
        self.cache.mkdir()
        self.activity = make_activity(self.user, start=day("gondola_and_chair").start_time, strava_id=STRAVA_ID)
        ensure_source(self.activity, "strava", str(STRAVA_ID), canonical=True)

    def write(self, **kwargs):
        strava_cache.write_payload(strava_cache.cache_path(self.cache, STRAVA_ID), strava_payload(**kwargs))

    def row(self, **options):
        options.setdefault("strava_cache", str(self.cache))
        rows, summary = self.run_compare(**options)
        return rows[self.activity.pk], summary

    def test_cached_day_is_split_into_runs_and_changes_nothing(self):
        self.write()
        cache.set("kept", "value")
        before = table_snapshot()
        callbacks = len(connection.run_on_commit)

        with patch.object(socket.socket, "connect", side_effect=AssertionError("network used")):
            row, summary = self.row()

        self.assertEqual((row["status"], row["reason"], row["track"]), ("ok", "", "strava_cache"))
        self.assertEqual((row["ref_laps"], row["new_laps"]), ("0", "2"))
        self.assertGreater(int(row["new_lift_rides"]), 0)
        self.assertEqual(summary["track"], {"strava_cache": 1})
        self.assertTrue(summary["filters"]["strava_cache"])
        self.assertEqual(summary["emails_blocked"], 0)
        self.assertEqual(table_snapshot(), before)
        self.assertEqual(len(connection.run_on_commit), callbacks)
        self.assertEqual(mail.outbox, [])

    def test_same_figures_as_the_strava_sync(self):
        self.write()
        detail, streams, _ = strava_cache.load_payload(strava_cache.cache_path(self.cache, STRAVA_ID))
        row, _ = self.row()

        parser = "activities.activity_parser"
        with (
            patch(f"{parser}.load_activity", return_value=detail),
            patch(f"{parser}.load_activity_streams", return_value=streams),
            patch.object(ActivityParser, "update_strava_description"),
        ):
            ActivityParser().sync_strava_activity(self.user, STRAVA_ID, update=True)

        expected = capture(self.activity.pk)
        for figure in FIGURES:
            value = "" if expected[figure] is None else str(expected[figure])
            self.assertEqual(row[f"new_{figure}"], value, figure)
        self.assertEqual(json.loads(row["new_lifts"]), expected["lifts"])

    def test_stale_positions_are_replaced_as_in_the_strava_sync(self):
        payload = strava_payload()
        streams = {name: stream["data"] for name, stream in payload["streams"].items()}
        # A gap after the first sample, then two more at the old place, 500 m from where the recording goes on
        lat, lon = streams["latlng"][3]
        streams["latlng"][:3] = [[lat - 0.0045, lon]] * 3
        streams["time"][1:] = [seconds + 900 for seconds in streams["time"][1:]]
        streams["altitude"][0] -= 100
        streams["distance"][3:] = [metres + 500 for metres in streams["distance"][3:]]
        strava_cache.write_payload(strava_cache.cache_path(self.cache, STRAVA_ID), payload)
        detail, loaded, _ = strava_cache.load_payload(strava_cache.cache_path(self.cache, STRAVA_ID))
        parser = "activities.activity_parser"

        with patch.object(
            ActivityParser,
            "_process_strava_activity",
            autospec=True,
            side_effect=ActivityParser._process_strava_activity,
        ) as parsed:
            self.row()
            with (
                patch(f"{parser}.load_activity", return_value=detail),
                patch(f"{parser}.load_activity_streams", return_value=loaded),
                patch.object(ActivityParser, "update_strava_description"),
            ):
                ActivityParser().sync_strava_activity(self.user, STRAVA_ID, update=True)

        compared, imported = (call.args[2] for call in parsed.call_args_list)
        for name in ("latlng", "distance"):
            self.assertEqual(compared[name].data, imported[name].data, name)
            self.assertNotEqual(compared[name].data, streams[name], name)

    def test_cache_wins_over_an_attached_file(self):
        self.activity.delete()
        self.activity = self.import_day()
        self.as_strava_day(self.activity, STRAVA_ID)
        self.write()

        row, _ = self.row()

        self.assertEqual((row["status"], row["track"]), ("ok", "strava_cache"))

    def test_without_a_file_nothing_is_different(self):
        row, _ = self.row()
        self.assertEqual((row["status"], row["reason"], row["track"]), ("skipped", "strava_no_local_track", ""))

    def test_without_the_option_the_file_is_ignored(self):
        self.write()
        row, _ = self.row(strava_cache=None)
        self.assertEqual(row["reason"], "strava_no_local_track")

    def test_corrupt_file_is_an_error_row(self):
        strava_cache.cache_path(self.cache, STRAVA_ID).write_text("{zebra 46.512345")

        row, summary = self.row()

        self.assertEqual((row["status"], row["reason"], row["track"]), ("error", "JSONDecodeError", "strava_cache"))
        self.assertNotIn("zebra", json.dumps(summary))

    def test_file_of_another_activity_is_an_error_row(self):
        payload = strava_payload()
        payload["detail"]["id"] = 987654
        strava_cache.write_payload(strava_cache.cache_path(self.cache, STRAVA_ID), payload)

        row, summary = self.row()

        self.assertEqual((row["status"], row["reason"]), ("error", "strava_cache_mismatch"))
        self.assertEqual(row["new_laps"], "")
        self.assertNotIn("987654", self.stdout + json.dumps(summary) + "".join(row.values()))

    def test_other_sports_are_skipped(self):
        self.write(kind="Run")
        row, _ = self.row()
        self.assertEqual((row["status"], row["reason"]), ("skipped", "not_ski_or_snowboard"))

    def test_a_snowboard_day_is_compared(self):
        self.write(kind="Snowboard")
        row, _ = self.row()
        self.assertEqual((row["status"], row["reason"], row["track"]), ("ok", "", "strava_cache"))

    def test_manually_modified_stays_skipped(self):
        self.write()
        Activity.objects.filter(pk=self.activity.pk).update(manually_modified=True)
        row, _ = self.row()
        self.assertEqual(row["reason"], "manually_modified")

    def test_missing_directory_is_refused(self):
        with self.assertRaises(CommandError):
            self.run_compare(strava_cache=str(self.directory / "absent"))
