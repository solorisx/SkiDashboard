"""``baseline freeze`` and ``baseline check`` on synthetic ski days over the fictional regression resort."""

import io
import json
import stat
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import requests
from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.db import connection

from activities import strava_cache
from activities.activity_parser import ActivityParser
from activities.models import Activity, ActivitySource, LiftRide, PisteRide, UploadedFile
from activities.reprocess import reprocess_from_upload
from activities.sources import ensure_source
from activities.tests.regression.tracks import day
from activities.tests.test_ingest_uploads import User, make_activity
from activities.utils.seasons import local_date
from core.management.commands.baseline import agreement, stored_rides
from core.tests_compare_parse import STRAVA_ID, CompareParseTestCase, strava_payload, table_snapshot
from osm.models import Aerialway


class BaselineTestCase(CompareParseTestCase):
    def setUp(self):
        super().setUp()
        self.file = self.directory / "baseline.json"

    def freeze(self, *args, user=None, file=None):
        stdout = io.StringIO()
        call_command(
            "baseline",
            "freeze",
            str(file or self.file),
            "--user",
            str((user or self.user).pk),
            *args,
            stdout=stdout,
        )
        return stdout.getvalue()

    def check(self, *args, user=None):
        stdout = io.StringIO()
        call_command("baseline", "check", str(self.file), "--user", str((user or self.user).pk), *args, stdout=stdout)
        return stdout.getvalue()

    def entries(self):
        data = json.loads(self.file.read_text())
        self.assertEqual(data["format"], 1)
        return data["entries"]

    def day_of(self, activity):
        return local_date(Activity.objects.get(pk=activity.pk)).isoformat()

    def correct(self, activity):
        """Delete one stored lift ride, as a user's correction would."""
        LiftRide.objects.filter(lap__activity=activity).order_by("timestamp").first().delete()
        Activity.objects.filter(pk=activity.pk).update(manually_modified=True)


class FreezeTests(BaselineTestCase):
    def test_single_days_and_ranges(self):
        days = [self.import_day(days=offset) for offset in (0, 1, 2, 5)]

        output = self.freeze("--days", self.day_of(days[0]))
        self.assertIn("added 1, refreshed 0, kept 0, no source 0", output)
        output = self.freeze("--days", f"{self.day_of(days[1])}..{self.day_of(days[2])}", self.day_of(days[3]))
        self.assertIn("added 3, refreshed 0, kept 0", output)

        sha = days[0].sources.get().external_id
        entry = self.entries()[f"file:{sha}"]
        self.assertEqual(
            {key: entry[key] for key in ("lifts", "pistes", "chain")},
            stored_rides(days[0].pk),
        )
        self.assertGreater(len(entry["lifts"]), 0)
        self.assertGreater(len(entry["pistes"]), 0)
        self.assertEqual(entry["parsed_on"], Activity.objects.get(pk=days[0].pk).processed_on.isoformat())
        self.assertIn("In the file: 4 day(s), no lifts 0, no pistes 0", output)

    def test_second_run_changes_nothing(self):
        activity = self.import_day()
        self.freeze("--days", self.day_of(activity))
        before = self.file.read_bytes()

        for args in ((), ("--replace",)):
            output = self.freeze("--days", self.day_of(activity), *args)
            self.assertIn("added 0, refreshed 0, kept 1", output)
            self.assertEqual(self.file.read_bytes(), before)

    def test_entries_match_after_a_reprocess_and_under_a_new_id(self):
        activity = self.import_day()
        self.freeze("--days", self.day_of(activity))
        key = list(self.entries())
        reprocess_from_upload(activity.pk, force=True)
        self.assertIn("unchanged 1", self.check())

        upload = UploadedFile.objects.get(source__activity=activity)
        copy = Activity.objects.get(pk=activity.pk)
        copy.pk = None
        ActivitySource.objects.filter(activity=activity).update(activity=Activity.objects.bulk_create([copy])[0])
        Activity.objects.get(pk=activity.pk).laps.all().delete()
        Activity.objects.filter(pk=activity.pk).delete()
        upload.refresh_from_db()
        self.assertNotEqual(upload.source.activity_id, activity.pk)

        self.assertIn("unchanged 1, changed 0", self.check())
        self.assertIn("added 0, refreshed 0, kept 1", self.freeze("--days", self.day_of(upload.source.activity)))
        self.assertEqual(list(self.entries()), key)

    def test_a_day_that_gains_a_strava_source_keeps_its_entry(self):
        activity = self.import_day()
        self.freeze("--days", self.day_of(activity))
        self.as_strava_day(activity)

        self.assertIn("added 0, refreshed 0, kept 1", self.freeze("--days", self.day_of(activity)))
        self.assertEqual(len(self.entries()), 1)

    def test_only_a_corrected_day_is_refreshed(self):
        corrected = self.import_day()
        reprocessed = self.import_day(days=1)
        self.freeze("--days", f"{self.day_of(corrected)}..{self.day_of(reprocessed)}")
        before = self.entries()
        self.correct(corrected)
        PisteRide.objects.filter(lap__activity=reprocessed).first().delete()

        output = self.freeze()

        self.assertIn("added 0, refreshed 1, kept 0", output)
        after = self.entries()
        changed = [key for key in before if before[key] != after[key]]
        self.assertEqual(changed, [f"file:{corrected.sources.get().external_id}"])
        self.assertEqual(len(after[changed[0]]["lifts"]), len(before[changed[0]]["lifts"]) - 1)

        output = self.freeze("--days", self.day_of(reprocessed))
        self.assertIn("refreshed 0, kept 2", output)
        output = self.freeze("--days", self.day_of(reprocessed), "--replace")
        self.assertIn("refreshed 1, kept 1", output)

    def test_lift_without_a_way_and_days_without_a_source(self):
        activity = self.import_day()
        aerialway = LiftRide.objects.filter(lap__activity=activity).first().aerialway
        Aerialway.objects.filter(pk=aerialway.pk).update(way=None, name="Zebra lift")
        make_activity(self.user, start=activity.start_time)

        output = self.freeze("--days", self.day_of(activity))

        self.assertIn("added 1, refreshed 0, kept 0, no source 1", output)
        self.assertIn("name:Zebra lift", next(iter(self.entries().values()))["lifts"])
        self.assertNotIn("Zebra", output)

    def test_other_users_days_are_left_out(self):
        activity = self.import_day()
        other = User.objects.create_user("other", "other@example.com")

        self.assertIn("added 0", self.freeze("--days", self.day_of(activity), user=other))
        self.assertEqual(self.entries(), {})

    def test_bad_days_are_refused(self):
        for value in ("zebra", "2030-02-01..2030-01-01", "2030-01-01.."):
            with self.subTest(value), self.assertRaises(CommandError):
                self.freeze("--days", value)
        self.assertFalse(self.file.exists())

    def test_file_inside_the_project_is_refused(self):
        link = self.directory / "link"
        link.symlink_to(settings.BASE_DIR)
        for file in (Path(settings.BASE_DIR) / "zebra.json", link / "zebra.json"):
            with self.subTest(file=file), self.assertRaises(CommandError):
                self.freeze(file=file)
        self.assertFalse((Path(settings.BASE_DIR) / "zebra.json").exists())

    def test_file_is_private_and_survives_a_failed_write(self):
        activity = self.import_day()
        self.freeze("--days", self.day_of(activity))
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        before = self.file.read_bytes()
        self.correct(activity)

        with patch.object(strava_cache.json, "dump", side_effect=OSError("disk full")), self.assertRaises(CommandError):
            self.freeze()

        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(list(self.directory.glob("*.tmp")), [])

    def test_a_file_that_is_no_baseline_is_refused_and_kept(self):
        self.file.write_text('{"format": 2, "entries": {}}')
        for run in (self.freeze, self.check):
            with self.assertRaises(CommandError):
                run()
        self.assertEqual(self.file.read_text(), '{"format": 2, "entries": {}}')


class CheckTests(BaselineTestCase):
    def freeze_days(self, *activities):
        self.freeze("--days", *(self.day_of(activity) for activity in activities))

    def test_unchanged_days(self):
        first = self.import_day()
        second = self.import_day("tbar_laps", days=1)
        self.freeze_days(first, second)

        output = self.check()

        self.assertIn("2 day(s): unchanged 2, changed 0, not checked 0", output)
        lifts = sum(len(entry["lifts"]) for entry in self.entries().values())
        self.assertIn(f"lifts: precision 100.0% ({lifts}/{lifts}), recall 100.0% ({lifts}/{lifts})", output)
        self.assertRegex(output, r"pistes: precision 100\.0% \(\d+/\d+\), recall 100\.0%")
        self.assertIn("Parsed from another source than their key's: 0 day(s)", output)
        self.assertNotIn("Further entries", output)
        self.assertNotIn("Changed activity ids", output)

    def test_a_corrected_day_is_checked_and_reported(self):
        activity = self.import_day()
        parsed = stored_rides(activity.pk)
        self.correct(activity)
        self.freeze_days(activity)
        found, expected = len(parsed["lifts"]), len(parsed["lifts"]) - 1

        output = self.check()

        self.assertIn("unchanged 0, changed 1, not checked 0", output)
        self.assertIn(
            f"lifts: precision {1000 * expected // found / 10:.1f}% ({expected}/{found}), recall 100.0%", output
        )
        self.assertRegex(output, r"pistes: precision 100\.0% \(\d+/\d+\), recall 100\.0%")
        self.assertIn(f"Changed activity ids: {activity.pk}", output)
        aggregate = self.check("--aggregate")
        self.assertIn("changed 1", aggregate)
        self.assertNotIn("ids", aggregate)
        self.assertTrue(Activity.objects.get(pk=activity.pk).manually_modified)

    def test_chain_days_are_counted_apart(self):
        plain = self.import_day()
        chain = self.import_day("tbar_laps", days=1)
        ride = LiftRide.objects.filter(lap__activity=chain).order_by("timestamp").first()
        LiftRide.objects.create(
            lap=ride.lap, aerialway=ride.aerialway, timestamp=ride.timestamp - timedelta(seconds=1), uphill=True
        )
        self.assertFalse(stored_rides(plain.pk)["chain"])
        self.assertTrue(stored_rides(chain.pk)["chain"])
        self.freeze_days(plain, chain)
        lifts = len(stored_rides(chain.pk)["lifts"])

        output = self.check()

        chains = output.split("Chain days (1):")[1]
        self.assertIn(
            f"lifts: precision 100.0% ({lifts - 1}/{lifts - 1}), recall {1000 * (lifts - 1) // lifts / 10:.1f}%", chains
        )
        self.assertIn("Checked days (2):", output)

    def test_days_that_cannot_be_checked_are_not_unchanged(self):
        gone = self.import_day()
        no_track = self.import_day(days=1)
        broken = self.import_day(days=2)
        self.freeze_days(gone, no_track, broken)
        Activity.objects.get(pk=gone.pk).laps.all().delete()
        Activity.objects.filter(pk=gone.pk).delete()
        UploadedFile.objects.filter(source__activity=no_track).update(data=b"")
        UploadedFile.objects.filter(source__activity=broken).update(data=b"not gzip")

        output = self.check()

        self.assertIn(
            "3 day(s): unchanged 0, changed 0, not checked 3 (activity gone: 1, no track: 1, error: 1)", output
        )
        self.assertIn("lifts: precision n/a (0/0), recall n/a (0/0)", output)

    def test_a_small_difference_never_reads_as_100_percent(self):
        entry, new = {"lifts": [1] * 3000}, {"lifts": [1] * 2999}
        self.assertEqual(agreement([(entry, new)], "lifts"), "precision 100.0% (2999/2999), recall 99.9% (2999/3000)")
        new = {"lifts": [1] * 2999 + [2]}
        self.assertEqual(agreement([(entry, new)], "lifts"), "precision 99.9% (2999/3000), recall 99.9% (2999/3000)")

    def test_two_entries_of_one_activity_are_both_refreshed_and_counted_once(self):
        activity = self.import_day()
        self.freeze_days(activity)
        data = json.loads(self.file.read_text())
        (file_key, entry), *_ = data["entries"].items()
        ensure_source(activity, "strava", str(STRAVA_ID))
        data["entries"][f"strava:{STRAVA_ID}"] = entry
        self.file.write_text(json.dumps(data))
        self.correct(activity)

        self.assertIn("added 0, refreshed 2, kept 0", self.freeze())
        entries = self.entries()
        self.assertEqual(entries[file_key]["lifts"], entries[f"strava:{STRAVA_ID}"]["lifts"])
        self.assertNotEqual(entries[file_key]["lifts"], entry["lifts"])
        output = self.check()
        self.assertIn("1 day(s): unchanged 0, changed 1, not checked 0", output)
        self.assertIn("Further entries of a day already counted: 1", output)
        self.assertIn("Checked days (1):", output)

        PisteRide.objects.filter(lap__activity=activity).first().delete()
        self.assertIn("added 0, refreshed 2", self.freeze("--days", self.day_of(activity)))

    def test_a_strava_day_parsed_from_its_file_is_counted(self):
        activity = self.import_day()
        self.as_strava_day(activity)
        self.freeze_days(activity)
        self.assertEqual(list(self.entries()), [f"strava:{STRAVA_ID}"])

        self.assertIn("Parsed from another source than their key's: 1 day(s)", self.check())

    def test_the_strava_id_fallback_is_limited_to_the_user(self):
        activity = make_activity(self.user, strava_id=77)
        self.assertFalse(activity.sources.exists())
        entry = {"lifts": [], "pistes": [], "chain": False}
        self.file.write_text(json.dumps({"format": 1, "entries": {"strava:77": entry}}))
        other = User.objects.create_user("other", "other@example.com")

        self.assertIn("not checked 1 (activity gone: 0, no track: 1", self.check())
        self.assertIn("not checked 1 (activity gone: 1, no track: 0", self.check(user=other))

    def test_another_user_finds_nothing(self):
        activity = self.import_day()
        self.freeze_days(activity)
        other = User.objects.create_user("other", "other@example.com")

        self.assertIn("not checked 1 (activity gone: 1", self.check(user=other))

    def test_a_cached_strava_day(self):
        directory = self.directory / "strava"
        directory.mkdir()
        strava_cache.write_payload(strava_cache.cache_path(directory, STRAVA_ID), strava_payload())
        activity = make_activity(self.user, start=day("gondola_and_chair").start_time, strava_id=STRAVA_ID)
        ensure_source(activity, "strava", str(STRAVA_ID), canonical=True)
        detail, streams, _ = strava_cache.load_payload(strava_cache.cache_path(directory, STRAVA_ID))
        parser = "activities.activity_parser"
        with (
            patch(f"{parser}.load_activity", return_value=detail),
            patch(f"{parser}.load_activity_streams", return_value=streams),
            patch.object(ActivityParser, "update_strava_description"),
        ):
            ActivityParser().sync_strava_activity(self.user, STRAVA_ID, update=True)
        self.correct(activity)
        self.freeze_days(activity)
        self.assertEqual(list(self.entries()), [f"strava:{STRAVA_ID}"])

        output = self.check("--strava-cache", str(directory))

        self.assertIn("changed 1, not checked 0", output)
        self.assertIn("recall 100.0%", output)
        self.assertIn("not checked 1 (activity gone: 0, no track: 1", self.check())

    def test_no_side_effects_and_no_personal_data(self):
        activity = self.import_day()
        Activity.objects.filter(pk=activity.pk).update(name="Zebra private day")
        self.correct(activity)
        frozen = self.freeze("--days", self.day_of(activity))
        cache.set("kept", "value")
        before = table_snapshot()
        callbacks = len(connection.run_on_commit)

        with patch.object(requests.adapters.HTTPAdapter, "send", side_effect=AssertionError("network used")) as send:
            output = self.check()

        send.assert_not_called()
        self.assertEqual(table_snapshot(), before)
        self.assertEqual(len(connection.run_on_commit), callbacks)
        self.assertEqual(mail.outbox, [])
        self.assertIn("changed 1", output)
        for text in (frozen, output):
            self.assertNotIn("zebra", text.lower())
            self.assertNotIn(self.day_of(activity), text)
            for way in stored_rides(activity.pk)["pistes"]:
                self.assertNotIn(str(way), text.replace(f"ids: {activity.pk}", ""))

    def test_missing_file_and_directory_are_refused(self):
        with self.assertRaises(CommandError):
            self.check()
        self.freeze()
        with self.assertRaises(CommandError):
            self.check("--strava-cache", str(self.directory / "absent"))
