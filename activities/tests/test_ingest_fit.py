import hashlib
import random
import struct
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.test import SimpleTestCase

from activities.ingest import MAX_FILE_BYTES, FileParseError, Track, parse_activity_file, parse_fit, track_to_streams
from activities.ingest import files, fit

from . import fit_builder as fb

START = datetime(2026, 1, 10, 9, 0, tzinfo=timezone.utc)


def point(i, **overrides):
    values = {
        "timestamp": START + timedelta(seconds=10 * i),
        "lat": 46.0 + i * 0.0001,
        "lon": 7.0,
        "altitude": 2000.0 - i,
        "heart_rate": 120,
        "distance": 11.0 * i,
        "speed": 1.5,
    }
    values.update(overrides)
    return fb.record(**{key: value for key, value in values.items() if value is not ...})


def body(count=3, head=None):
    head = fb.file_id() + fb.session() if head is None else head
    return head + b"".join(point(i) for i in range(count))


def fit_file(count=3, **kwargs):
    return fb.wrap(body(count, **kwargs))


class AssertRejectedMixin:
    def assert_rejected(self, data, message):
        with self.assertRaises(FileParseError) as ctx:
            parse_fit(data)
        self.assertEqual(str(ctx.exception), message)
        return ctx.exception


class ValidFitTests(SimpleTestCase):
    def test_track(self):
        data = fit_file()
        track = parse_fit(data)

        self.assertIsInstance(track, Track)
        self.assertEqual(track.provider, "file")
        self.assertEqual(track.external_id, hashlib.sha256(data).hexdigest())
        self.assertIsNone(track.name)
        self.assertIsNone(track.timezone)
        self.assertEqual(track.sport_type, "alpine_skiing")
        self.assertEqual(track.device, {"creator": "garmin fr745"})
        self.assertNotIn("123456789", str(track.device))
        first = track.points[0]
        self.assertEqual(first.time, START)
        self.assertAlmostEqual(first.lat, 46.0, places=6)
        self.assertAlmostEqual(first.lon, 7.0, places=6)
        self.assertEqual((first.altitude, first.heart_rate, first.speed), (2000.0, 120, 1.5))
        self.assertEqual([p.distance for p in track.points], [0.0, 11.0, 22.0])
        self.assertEqual(track_to_streams(track)["distance"].data, [0.0, 11.0, 22.0])

    def test_12_byte_header(self):
        self.assertEqual(len(parse_fit(fb.wrap(body(), header_size=12))), 3)

    def test_without_file_id_and_session(self):
        track = parse_fit(fit_file(head=b""))
        self.assertIsNone(track.sport_type)
        self.assertEqual(track.device, {})

    def test_only_the_first_file_id_and_sport_count(self):
        head = fb.file_id(manufacturer=255, product=1) + fb.session(0) + fb.file_id() + fb.session()
        track = parse_fit(fit_file(head=head))
        self.assertEqual(track.device, {"creator": "development 1"})
        self.assertEqual(track.sport_type, "generic")

    def test_enhanced_fields_win(self):
        data = fb.wrap(
            b"".join(point(i, enhanced_altitude=3000.0, enhanced_speed=7.0, altitude=10.0, speed=1.0) for i in range(2))
        )
        track = parse_fit(data)
        self.assertEqual((track.points[0].altitude, track.points[0].speed), (3000.0, 7.0))

    def test_invalid_enhanced_fields_fall_back(self):
        data = fb.wrap(b"".join(point(i, enhanced_altitude=None, enhanced_speed=None) for i in range(2)))
        track = parse_fit(data)
        self.assertEqual((track.points[0].altitude, track.points[0].speed), (2000.0, 1.5))

    def test_leading_records_without_position(self):
        records = point(0, lat=None, lon=None) + point(1, lat=..., lon=...) + point(2) + point(3)
        track = parse_fit(fb.wrap(records))
        self.assertEqual(track.start_time, START + timedelta(seconds=20))
        self.assertEqual(len(track), 2)

    def test_missing_and_device_relative_timestamps_are_skipped(self):
        records = point(0, timestamp=...) + point(1, timestamp=1000) + point(2) + point(3)
        self.assertEqual(len(parse_fit(fb.wrap(records))), 2)

    def test_missing_altitude_is_filled(self):
        records = point(0, altitude=...) + point(1, altitude=1500.0) + point(2, altitude=None)
        track = parse_fit(fb.wrap(records))
        self.assertEqual([p.altitude for p in track.points], [1500.0, 1500.0, 1500.0])
        track_to_streams(track)

    def test_backward_and_duplicate_times_are_dropped(self):
        records = point(0) + point(2) + point(1) + point(2) + point(3)
        self.assertEqual(len(parse_fit(fb.wrap(records))), 3)

    def test_heart_rate_range(self):
        records = point(0, heart_rate=0) + point(1, heart_rate=255) + point(2, heart_rate=1)
        self.assertEqual([p.heart_rate for p in parse_fit(fb.wrap(records)).points], [None, None, 1])

    def test_distance_is_cleared_if_any_is_missing_or_decreasing(self):
        for label, override in (("missing", None), ("decreasing", 1.0)):
            with self.subTest(label=label):
                records = point(0) + point(1) + point(2, distance=override)
                track = parse_fit(fb.wrap(records))
                self.assertEqual([p.distance for p in track.points], [None] * 3)
                self.assertGreater(track_to_streams(track)["distance"].data[-1], 0)

    def test_garmin_invalid_field_size_quirk(self):
        # A uint16 field 3 bytes long: read as bytes, not an error
        quirk = fb.definition(3, fb.RECORD, [(200, 3, fb.UINT16)]) + b"\x03\x01\x02\x03"
        self.assertEqual(len(parse_fit(fb.wrap(body() + quirk))), 3)

    def test_chained_files_are_read_in_order(self):
        second = fb.wrap(fb.file_id(manufacturer=255) + point(3) + point(4))
        track = parse_fit(fit_file() + second)
        self.assertEqual(len(track), 5)
        self.assertEqual(track.device, {"creator": "garmin fr745"})


class RejectedFitTests(AssertRejectedMixin, SimpleTestCase):
    def test_size_is_checked_before_decoding(self):
        with patch.object(fit.fitdecode, "FitReader", side_effect=AssertionError("decoded")):
            self.assert_rejected(b"x" * (MAX_FILE_BYTES + 1), files.MSG_TOO_LARGE)

    def test_bad_crc(self):
        data = bytearray(fit_file())
        data[-1] ^= 0xFF
        error = self.assert_rejected(bytes(data), fit.MSG_BAD_FIT)
        self.assertIsNotNone(error.__cause__)

    def test_only_the_exception_type_is_logged(self):
        with self.assertLogs("activities.ingest.fit", "INFO") as logs:
            self.assert_rejected(fit_file()[:-1], fit.MSG_BAD_FIT)
        self.assertEqual(logs.output, ["INFO:activities.ingest.fit:FIT import failed: FitEOFError"])

    def test_header_claiming_4_gb(self):
        self.assert_rejected(fb.wrap(body(), body_size=0xFFFFFFFF), fit.MSG_BAD_FIT)

    def test_trailing_garbage(self):
        self.assert_rejected(fit_file() + b"junk" * 5, fit.MSG_BAD_FIT)

    def test_wrong_field_types_fail_cleanly(self):
        text_time = fb.definition(3, fb.RECORD, [(253, 4, fb.STRING)]) + b"\x03abc\x00"
        self.assert_rejected(fb.wrap(body() + text_time), fit.MSG_BAD_FIT)

    def test_repeated_field_number_is_refused_before_its_data_is_decoded(self):
        repeated = fb.definition(3, fb.RECORD, [(3, 1, fb.UINT8)] * 2)
        with patch.object(fit._Reader, "message") as decoded:
            error = self.assert_rejected(fb.wrap(repeated + b"\x03\x01\x01"), fit.MSG_BAD_FIT)
        decoded.assert_not_called()
        self.assertIsNone(error.__cause__)

    def test_no_records(self):
        self.assert_rejected(fb.wrap(fb.file_id()), files.MSG_NO_POINTS)
        self.assert_rejected(b"", files.MSG_NO_POINTS)

    def test_no_absolute_time(self):
        records = point(0, timestamp=...) + point(1, timestamp=1000)
        self.assert_rejected(fb.wrap(records), files.MSG_NO_TIME)

    def test_too_few_points(self):
        self.assert_rejected(fit_file(1), files.MSG_TOO_FEW_POINTS)
        positionless = point(0, lat=None, lon=None) + point(1, lat=None, lon=None)
        self.assert_rejected(fb.wrap(positionless), files.MSG_TOO_FEW_POINTS)

    def test_no_altitude_at_all(self):
        records = point(0, altitude=...) + point(1, altitude=...)
        self.assert_rejected(fb.wrap(records), files.MSG_NO_ELEVATION)

    def test_latitude_out_of_range(self):
        self.assert_rejected(fb.wrap(point(0, lat=91.0) + point(1)), files.MSG_BAD_COORDINATES)

    def test_point_cap_counts_records_without_position(self):
        data = fb.wrap(point(0, lat=None) + point(1) + point(2))
        with patch.object(fit, "MAX_POINTS", 2):
            self.assert_rejected(data, files.MSG_TOO_MANY_POINTS)
        with patch.object(fit, "MAX_POINTS", 3):
            self.assertEqual(len(parse_fit(data)), 2)

    def test_message_cap(self):
        # header + 2 records (definition and data each) + CRC
        data = fit_file(2, head=b"")
        with patch.object(fit, "MAX_FIT_MESSAGES", 5):
            self.assert_rejected(data, fit.MSG_TOO_MANY_MESSAGES)
        with patch.object(fit, "MAX_FIT_MESSAGES", 6):
            self.assertEqual(len(parse_fit(data)), 2)

    def test_field_budget_covers_all_data_messages(self):
        # Two session messages of one field each: not records, so only the field budget counts them
        data = fb.wrap(fb.session() + fb.session() + point(0) + point(1))
        with fit.fitdecode.FitReader(data) as frames:
            total = sum(len(f.fields) for f in frames if f.frame_type == fit.fitdecode.FIT_FRAME_DATA)
        with patch.object(fit, "MAX_FIT_FIELDS", total - 1):
            self.assert_rejected(data, fit.MSG_TOO_MANY_MESSAGES)
        with patch.object(fit, "MAX_FIT_FIELDS", total):
            self.assertEqual(len(parse_fit(data)), 2)

    def test_field_budget_leaves_room_for_a_full_recording(self):
        with fit.fitdecode.FitReader(fit_file(1, head=b"")) as frames:
            per_record = max(len(f.fields) for f in frames if f.frame_type == fit.fitdecode.FIT_FRAME_DATA)
        self.assertLessEqual(per_record, 20)
        self.assertLess(files.MAX_POINTS * 20, fit.MAX_FIT_FIELDS)

    def test_duration_cap_applies_across_chained_files(self):
        at_limit = START + files.MAX_DURATION
        self.assertEqual(len(parse_fit(fb.wrap(point(0)) + fb.wrap(point(1, timestamp=at_limit)))), 2)
        over = fb.wrap(point(0)) + fb.wrap(point(1, timestamp=at_limit + timedelta(seconds=1)))
        self.assert_rejected(over, files.MSG_TOO_LONG)

    def test_default_limits(self):
        self.assertEqual(fit.MAX_FIT_MESSAGES, 1_000_000)
        self.assertEqual(fit.MAX_FIT_FIELDS, 4_000_000)
        self.assertEqual(files.MAX_DURATION, timedelta(hours=48))


class ParseActivityFileTests(SimpleTestCase):
    def test_fit_is_detected_by_content(self):
        for header_size in (12, 14):
            self.assertEqual(len(parse_activity_file(fb.wrap(body(), header_size=header_size))), 3)

    def test_everything_else_is_read_as_gpx(self):
        for data in (b"", b"\x0e", b"\x0e" * 20, b"not xml"):
            with self.subTest(data=data), self.assertRaisesMessage(FileParseError, files.MSG_MALFORMED):
                parse_activity_file(data)


class FuzzTests(SimpleTestCase):
    def assert_safe(self, data):
        started = time.monotonic()
        try:
            self.assertIsInstance(parse_activity_file(data), Track)
        except FileParseError:
            pass
        self.assertLess(time.monotonic() - started, 2)

    def test_mutations_with_a_valid_crc(self):
        rng = random.Random(110)
        content = fit_file(20)[14:-2]
        for _ in range(500):
            mutated = bytearray(content)
            for _ in range(rng.randint(1, 8)):
                mutated[rng.randrange(len(mutated))] = rng.randrange(256)
            self.assert_safe(fb.wrap(bytes(mutated)))

    def test_every_truncation(self):
        data = fit_file(50)
        for length in range(len(data)):
            self.assert_safe(data[:length])

    def test_random_bytes(self):
        rng = random.Random(110)
        magic = struct.pack("<2BHI4s", 12, 0x20, 2132, 1000, b".FIT")
        for _ in range(200):
            noise = rng.randbytes(rng.randrange(2000))
            self.assert_safe(noise)
            self.assert_safe(magic + noise)
            self.assert_safe(fb.wrap(noise))
