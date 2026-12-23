from datetime import datetime, timedelta, timezone
from io import StringIO

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from activities.models import Activity, ActivityParserProfile, ActivitySource, Lap, UploadedFile
from activities.tests.helpers import make_activity

BEFORE = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)
AFTER = datetime(2030, 1, 3, 12, 0, tzinfo=timezone.utc)


def run(*args):
    out = StringIO()
    call_command("measure_import_cost", *args, stdout=out)
    return out.getvalue()


def line(output, label):
    """The words after ``label`` on the only line that starts with it."""
    matches = [text for text in output.splitlines() if text == label or text.startswith(label + " ")]
    assert len(matches) == 1, f"{label!r}: {matches}"
    return matches[0][len(label) :].split()


def add_profile(activity, version, created_on, **timings):
    for operation, seconds in timings.items():
        profile = ActivityParserProfile.objects.create(
            activity=activity,
            version=version,
            operation=operation,
            call_count=1,
            total_time=seconds,
            avg_time=seconds,
            max_time=seconds,
            min_time=seconds,
        )
        ActivityParserProfile.objects.filter(pk=profile.pk).update(created_on=created_on)


class MeasureImportCostTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="zermelinda", email="zermelinda@example.com", first_name="Quintus", last_name="Vorderberg"
        )
        cls.strava_day = make_activity(cls.user, BEFORE, 987654321)
        cls.file_day = make_activity(cls.user, AFTER, None)
        track = LineString((7.1, 46.5), (7.2, 46.6), (7.3, 46.7), srid=4326)
        Activity.objects.filter(pk=cls.strava_day.pk).update(
            name="Secretpiste outing", geom=track, processing_time=timedelta(seconds=10)
        )
        Activity.objects.filter(pk=cls.file_day.pk).update(name="Hidden valley", processing_time=timedelta(seconds=20))
        Lap.objects.create(
            activity=cls.strava_day,
            geom=track,
            timestamp=BEFORE,
            start_time=BEFORE,
            start_position=cls.strava_day.start_position,
            end_position=cls.strava_day.start_position,
            total_elapsed_time=timedelta(minutes=5),
            total_timer_time=timedelta(minutes=5),
            total_distance=1000,
        )
        source = ActivitySource.objects.create(
            activity=cls.file_day, user=cls.user, provider=ActivitySource.Provider.FILE, external_id="abc123"
        )
        UploadedFile.objects.create(
            user=cls.user,
            sha256="f" * 64,
            original_name="zermelinda-morning.gpx",
            data=b"x",
            size_bytes=4096,
            compressed_bytes=1024,
            source=source,
        )
        # A Strava parse: the nested split and lift rides must not be added on top
        add_profile(
            cls.strava_day,
            1,
            BEFORE,
            finalize_activity_processing=2.0,
            process_strava_activity=5.0,
            split_activity=1.0,
            process_lift_rides=3.0,
        )
        # A file parse
        add_profile(
            cls.file_day, 1, AFTER, finalize_activity_processing=1.0, split_activity=2.0, process_lift_rides=4.0
        )

    def test_tables_and_counts(self):
        output = run()

        self.assertEqual(line(output, "Activity")[0], "2")
        self.assertIn("B", line(output, "Activity")[-1])
        self.assertEqual(line(output, "Lap")[0], "1")
        self.assertEqual(line(output, "ActivityParserProfile")[0], "7")
        self.assertEqual(line(output, "UploadedFile")[0], "1")
        for empty in ("LiftRide", "PisteRide", "ActivityPisteSegment", "Record"):
            self.assertEqual(line(output, empty), ["-", "-"], empty)
        for counted in ("Station", "Aerialway", "Piste"):
            self.assertEqual(line(output, counted), ["-"], counted)
        self.assertNotEqual(line(output, "database"), ["-"])

    def test_per_activity_and_per_upload(self):
        output = run()

        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT COALESCE(SUM(pg_column_size(geom)), 0) FROM activities_activity "
                "UNION ALL SELECT SUM(pg_column_size(geom)) FROM activities_lap"
            )
            stored = sum(row[0] for row in cursor.fetchall())
        # Two activities, one without any geometry: the median is half of the other's bytes
        self.assertEqual(line(output, "stored bytes")[:2], [f"{stored / 2:.0f}", "B"])
        self.assertEqual(line(output, "track points"), ["3", "3"])
        self.assertEqual(line(output, "piste segments"), ["0", "0"])
        self.assertEqual(line(output, "processing_time (s)"), ["15.00", "19.50"])
        self.assertEqual(line(output, "size_bytes"), ["4.0", "kB", "4.0", "kB"])
        self.assertEqual(line(output, "compressed_bytes"), ["1.0", "kB", "1.0", "kB"])

    def test_notes_are_not_counted_as_uploads(self):
        UploadedFile.objects.create(user=self.user, sha256="a" * 64, data=b"", size_bytes=0, compressed_bytes=0)

        self.assertEqual(line(run(), "size_bytes"), ["4.0", "kB", "4.0", "kB"])

    def test_nested_operations(self):
        output = run()

        self.assertEqual(line(output, "finalize_activity_processing"), ["2", "1.50", "1.95"])
        self.assertEqual(line(output, "process_strava_activity"), ["1", "5.00", "5.00"])
        self.assertEqual(line(output, "split_activity"), ["2", "1.50", "1.95"])
        # 2 + 5 for Strava and 1 + 2 + 4 for the file, never the sum of all operations
        self.assertEqual(line(output, "parser seconds per parse"), ["2", "7.00", "7.00"])

    def test_earlier_parses_of_an_activity_count_and_incomplete_ones_give_no_parser_seconds(self):
        add_profile(self.strava_day, 2, AFTER, finalize_activity_processing=1.0, process_strava_activity=2.0)
        add_profile(self.file_day, 2, AFTER, finalize_activity_processing=50.0)

        output = run()

        self.assertEqual(line(output, "process_strava_activity")[0], "2")
        self.assertEqual(line(output, "parser seconds per parse"), ["3", "7.00", "7.00"])

    def test_split(self):
        output = run("--split", "2030-01-02T00:00")

        head, after = output.split("PER OPERATION (s), from 2030-01-02 00:00 UTC")
        before = head.split("PER OPERATION (s), before 2030-01-02 00:00 UTC")[1]
        self.assertEqual(line(before, "process_strava_activity"), ["1", "5.00", "5.00"])
        self.assertEqual(line(before, "parser seconds per parse"), ["1", "7.00", "7.00"])
        self.assertNotIn("process_strava_activity", after)
        self.assertEqual(line(after, "finalize_activity_processing"), ["1", "1.00", "1.00"])
        self.assertEqual(line(after, "parser seconds per parse"), ["1", "7.00", "7.00"])

    def test_split_time_itself_is_in_the_later_table_and_offsets_are_converted(self):
        output = run("--split", "2030-01-01T13:00+01:00")

        before = output.split("before 2030-01-01 12:00 UTC")[1].split("PER OPERATION")[0]
        self.assertEqual(line(before, "parser seconds per parse"), ["-", "-", "-"])
        self.assertEqual(line(output.split("from 2030-01-01 12:00 UTC")[1], "parser seconds per parse")[0], "2")

    def test_invalid_split(self):
        with self.assertRaises(CommandError):
            run("--split", "yesterday")

    def test_no_names_or_ids_in_the_output(self):
        output = run("--split", "2030-01-02T00:00").lower()

        for secret in (
            "zermelinda",
            "example.com",
            "quintus",
            "vorderberg",
            "secretpiste",
            "hidden valley",
            "morning.gpx",
            "987654321",
            "abc123",
        ):
            self.assertNotIn(secret, output)

    def test_lines_fit_a_phone(self):
        add_profile(self.strava_day, 3, AFTER, calculate_activity_piste_completeness=123.0)

        output = run("--split", "2030-01-02T00:00")

        self.assertIn("calculate_activity_piste_completeness", output)
        self.assertLessEqual(max(len(text) for text in output.splitlines()), 60)

    def test_read_only(self):
        with CaptureQueriesContext(connection) as queries:
            run()

        statements = [query["sql"].lstrip().upper() for query in queries.captured_queries]
        self.assertIn("SET TRANSACTION READ ONLY", statements)
        for statement in statements:
            self.assertTrue(
                statement.startswith(("SELECT", "DECLARE", "SET TRANSACTION", "SAVEPOINT", "RELEASE")), statement
            )


class MeasureImportCostEmptyDatabaseTests(TestCase):
    def test_empty_database(self):
        output = run("--split", "2030-01-02T00:00")

        self.assertEqual(line(output, "Activity"), ["-", "-"])
        for label in ("stored bytes", "track points", "piste segments", "size_bytes", "compressed_bytes"):
            self.assertEqual(line(output, label), ["-", "-"], label)
        after = output.split("from 2030-01-02 00:00 UTC")[1].splitlines()
        self.assertIn("-", after)
        self.assertLessEqual(max(len(text) for text in output.splitlines()), 60)
