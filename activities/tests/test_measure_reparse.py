import gzip
import hashlib
import json
import tempfile
from io import StringIO
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase, override_settings

from activities.activity_parser import process_track
from activities.management.commands import measure_reparse
from activities.models import UploadedFile
from activities.sources import ensure_source
from activities.strava_cache import cache_path, write_payload
from activities.tests.regression.resort import build_resort
from activities.tests.regression.tracks import day

COMMAND = "activities.management.commands.measure_reparse"
SHORT_DAY = patch.multiple(COMMAND, CUT_HOURS=(0.25, 0.5), DAY_HOURS=0.5, WARM_RUNS=1)


def row_counts():
    counts = {model._meta.label: model.objects.count() for model in apps.get_models(include_auto_created=True)}
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM django_cache_table")
        counts["cache"] = cursor.fetchone()[0]
    return counts


def measure(*args):
    out = StringIO()
    call_command("measure_reparse", *args, stdout=out)
    return out.getvalue()


def gpx(track):
    points = "".join(
        f'<trkpt lat="{p.lat}" lon="{p.lon}"><ele>{p.altitude}</ele><time>{p.time.isoformat()}</time></trkpt>'
        for p in track.points
    )
    return f'<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>{points}</trkseg></trk></gpx>'.encode()


def rows(output):
    """The data rows of the printed table, as lists of cells."""
    lines = [line for line in output.splitlines() if line.startswith("| ")]
    return [[cell.strip() for cell in line.strip("|").split("|")] for line in lines[1:]]


class MeasureReparseTests(TestCase):
    def setUp(self):
        cache.set("kept", 1)

    @SHORT_DAY
    def test_synthetic_day_saves_nothing(self):
        before = row_counts()
        output = measure("--lifts", "3", "--near", "2")
        self.assertEqual(row_counts(), before)
        self.assertEqual(cache.get("kept"), 1)
        self.assertIn("Lifts in the database: 12", output)
        self.assertIn("RSS before the first cut", output)
        self.assertIn("Cold clears only the Django cache", output)
        self.assertIn("VACUUM ANALYZE", output)
        table = rows(output)
        self.assertEqual([row[0] for row in table], ["0.25", "0.5"])
        for row in table:
            self.assertEqual(len(row), len(measure_reparse.COLUMNS))
            self.assertGreater(int(row[1]), 0)
            self.assertGreater(int(row[2]), 0)  # laps
            self.assertGreater(int(row[10]), 0)  # warm queries

    def stored_activity(self):
        build_resort()
        user = get_user_model().objects.create_user("skier", "skier@example.com")
        track = day("tbar_laps")
        activity = process_track(user, track, notify=False, notify_admin=False)
        return activity, track

    @SHORT_DAY
    def test_activity_from_stored_file(self):
        activity, _ = self.stored_activity()
        data = gpx(day("tbar_laps"))
        source = ensure_source(activity, "file", hashlib.sha256(data).hexdigest())
        UploadedFile.objects.create(
            user=activity.user,
            source=source,
            sha256=source.external_id,
            original_name="secret.gpx",
            data=gzip.compress(data),
            size_bytes=len(data),
            compressed_bytes=len(data),
        )
        before = row_counts()
        output = measure("--activity", str(activity.pk))
        self.assertEqual(row_counts(), before)
        self.assertIn("Real track.", output)
        self.assertGreater(int(rows(output)[-1][2]), 0)
        self.assertNotIn("secret", output)

    @SHORT_DAY
    def test_activity_from_strava_cache_prints_no_personal_data(self):
        activity, track = self.stored_activity()
        activity.strava_id = 987654321
        activity.name = "Secret place"
        activity.save()
        start = track.start_time
        streams = {
            "time": [(p.time - start).total_seconds() for p in track.points],
            "latlng": [[p.lat, p.lon] for p in track.points],
            "altitude": [p.altitude for p in track.points],
        }
        payload = {
            "detail": {"id": 987654321, "start_date": start.isoformat()},
            "streams": {name: {"data": data} for name, data in streams.items()},
            "laps": [],
        }
        before = row_counts()
        with tempfile.TemporaryDirectory() as directory:
            write_payload(cache_path(directory, 987654321), json.loads(json.dumps(payload)))
            output = measure("--activity", str(activity.pk), "--strava-cache", directory)
        self.assertEqual(row_counts(), before)
        self.assertTrue(rows(output))
        first = track.points[0]
        # Forms that no measured figure can take: figures have at most two decimals and no dashes
        secrets = ("Secret place", "987654321", "skier", "Charlie", "Fictive", start.date().isoformat())
        for secret in (*secrets, f"{first.lat:.4f}", f"{first.lon:.4f}"):
            self.assertNotIn(secret, output)

    def test_error_shows_only_its_type(self):
        with self.assertRaisesMessage(CommandError, "DoesNotExist") as raised:
            measure("--activity", "123456")
        self.assertNotIn("123456", str(raised.exception))
        self.assertEqual(str(raised.exception), "DoesNotExist")

    def test_activity_without_a_track(self):
        activity, _ = self.stored_activity()
        with self.assertRaisesMessage(CommandError, "No track to measure"):
            measure("--activity", str(activity.pk))

    @override_settings(ON_CLOUD=True)
    def test_refuses_on_cloud(self):
        before = row_counts()
        with self.assertRaisesMessage(CommandError, "cloud"):
            measure()
        self.assertEqual(row_counts(), before)

    def test_day_shorter_than_a_cut_stops_at_its_length(self):
        track = day("tbar_laps")
        cuts = list(measure_reparse.cut_tracks(track))
        self.assertEqual(len(cuts), 1)
        self.assertAlmostEqual(cuts[0][0], track.duration.total_seconds() / 3600)
        self.assertEqual(len(cuts[0][1]), len(track))
