import hashlib
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from activities.ingest import MAX_FILE_BYTES, MAX_POINTS, FileParseError, Track, parse_gpx, track_to_streams
from activities.ingest import files as gpx_files

FIXTURES = Path(__file__).parent / "fixtures" / "gpx"
NS11 = "http://www.topografix.com/GPX/1/1"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def trkpt(lat="46.0", lon="7.0", ele="2000", time="2026-01-10T09:00:00Z", extra=""):
    parts = [f'<trkpt lat="{lat}" lon="{lon}">']
    if ele is not None:
        parts.append(f"<ele>{ele}</ele>")
    if time is not None:
        parts.append(f"<time>{time}</time>")
    parts.append(f"{extra}</trkpt>")
    return "".join(parts)


def gpx(points, head="", ns=NS11, attrs='creator="Synthetic" version="1.1"', root="gpx"):
    body = "".join(points) if not isinstance(points, str) else points
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><{root} {attrs} xmlns="{ns}">{head}'
        f"<trk><trkseg>{body}</trkseg></trk></{root}>"
    ).encode()


def two_points(**kwargs):
    return [
        trkpt(**kwargs),
        trkpt(lat="46.001", time="2026-01-10T09:00:10Z", **{k: v for k, v in kwargs.items() if k == "ele"}),
    ]


class ValidFilesTests(SimpleTestCase):
    def assert_streams_ok(self, track):
        streams = track_to_streams(track)
        self.assertEqual(len(streams["time"].data), len(track))
        self.assertTrue(all(isinstance(a, float) for a in streams["altitude"].data))

    def test_strava_style(self):
        data = fixture("strava_style_1_1.gpx")
        track = parse_gpx(data)
        self.assertIsInstance(track, Track)
        self.assertEqual(track.provider, "file")
        self.assertEqual(track.external_id, hashlib.sha256(data).hexdigest())
        self.assertEqual(track.name, "Synthetic morning laps")
        self.assertEqual(track.sport_type, "alpineski")
        self.assertEqual(track.device, {"creator": "StravaGPX"})
        self.assertIsNone(track.timezone)
        self.assertEqual(len(track), 3)
        self.assertEqual(track.points[0].time, datetime(2026, 1, 10, 9, 0, tzinfo=timezone.utc))
        self.assertEqual(track.points[1].altitude, 1990.5)
        self.assertEqual((track.points[1].lat, track.points[1].lon), (46.0005, 7.0005))
        self.assertTrue(all(p.heart_rate is None for p in track.points))
        self.assert_streams_ok(track)

    def test_garmin_style_with_heart_rate_and_metadata_name(self):
        track = parse_gpx(fixture("garmin_style_1_1_hr.gpx"))
        self.assertEqual([p.heart_rate for p in track.points], [110, 118, 125])
        self.assertEqual(track.name, "Synthetic metadata name")
        self.assertIsNone(track.sport_type)
        self.assertEqual(track.device, {"creator": "Synthetic Watch 1"})
        self.assert_streams_ok(track)

    def test_gpx_1_0(self):
        track = parse_gpx(fixture("gpx_1_0.gpx"))
        self.assertEqual(len(track), 2)
        self.assertEqual(track.name, "Synthetic one-point-oh")
        self.assert_streams_ok(track)

    def test_two_segments_read_in_document_order(self):
        track = parse_gpx(fixture("two_segments.gpx"))
        self.assertEqual([p.altitude for p in track.points], [2000.0, 1990.0, 1980.0, 1970.0])
        self.assert_streams_ok(track)

    def test_trk_name_beats_metadata_name(self):
        head = "<metadata><name>Meta</name></metadata>"
        data = gpx(two_points(), head=head).replace(b"<trk>", b"<trk><name>  Trk  </name>")
        self.assertEqual(parse_gpx(data).name, "Trk")

    def test_name_is_cut_to_100_and_blank_is_none(self):
        long_name = gpx(two_points()).replace(b"<trk>", b"<trk><name>" + b"x" * 500 + b"</name>")
        self.assertEqual(parse_gpx(long_name).name, "x" * 100)
        blank = gpx(two_points()).replace(b"<trk>", b"<trk><name>   </name>")
        self.assertIsNone(parse_gpx(blank).name)

    def test_creator_is_cut_to_255_and_missing_creator_gives_empty_device(self):
        data = gpx(two_points(), attrs=f'creator="{"c" * 400}" version="1.1"')
        self.assertEqual(parse_gpx(data).device, {"creator": "c" * 255})
        self.assertEqual(parse_gpx(gpx(two_points(), attrs='version="1.1"')).device, {})

    def test_time_formats(self):
        cases = {
            "2026-01-10T09:00:00": datetime(2026, 1, 10, 9, 0, tzinfo=timezone.utc),  # naive = UTC
            "2026-01-10T09:00:00Z": datetime(2026, 1, 10, 9, 0, tzinfo=timezone.utc),
            "2026-01-10T10:00:00+01:00": datetime(2026, 1, 10, 9, 0, tzinfo=timezone.utc),
            "2026-01-10T09:00:00.123Z": datetime(2026, 1, 10, 9, 0, 0, 123000, tzinfo=timezone.utc),
            "2026-01-10T09:00:00.123456789Z": datetime(2026, 1, 10, 9, 0, 0, 123456, tzinfo=timezone.utc),
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                track = parse_gpx(gpx([trkpt(time=raw), trkpt(lat="46.001", time="2026-01-10T12:00:00Z")]))
                self.assertEqual(track.points[0].time, expected)
                self.assertEqual(track.points[0].time.utcoffset().total_seconds(), 0)

    def test_hr_only_from_track_point_extension(self):
        ext = '<extensions><x:hr xmlns:x="urn:other">99</x:hr></extensions>'
        track = parse_gpx(gpx([trkpt(extra=ext), trkpt(lat="46.001", time="2026-01-10T09:00:10Z")]))
        self.assertTrue(all(p.heart_rate is None for p in track.points))

    def test_unusable_heart_rate_is_ignored(self):
        def ext(value):
            return (
                '<extensions><g:TrackPointExtension xmlns:g="urn:g"><g:hr>'
                f"{value}</g:hr></g:TrackPointExtension></extensions>"
            )

        for value in ("abc", "0", "9999", "nan"):
            with self.subTest(value=value):
                track = parse_gpx(gpx([trkpt(extra=ext(value)), trkpt(lat="46.001", time="2026-01-10T09:00:10Z")]))
                self.assertIsNone(track.points[0].heart_rate)

    def test_waypoints_and_routes_are_ignored(self):
        data = gpx(two_points()).replace(b"<trk>", b'<wpt lat="1" lon="1"><time>bad</time></wpt><trk>')
        self.assertEqual(len(parse_gpx(data)), 2)


class DuplicateAndElevationTests(SimpleTestCase):
    def test_duplicate_and_backward_times_are_dropped(self):
        points = [
            trkpt(time="2026-01-10T09:00:00Z", ele="1"),
            trkpt(lat="46.001", time="2026-01-10T09:00:00Z", ele="2"),  # duplicate
            trkpt(lat="46.002", time="2026-01-10T09:00:10Z", ele="3"),
            trkpt(lat="46.003", time="2026-01-10T09:00:05Z", ele="4"),  # backward
            trkpt(lat="46.004", time="2026-01-10T09:00:20Z", ele="5"),
        ]
        track = parse_gpx(gpx(points))
        self.assertEqual([p.altitude for p in track.points], [1.0, 3.0, 5.0])

    def test_fewer_than_two_points_left_is_an_error(self):
        points = [trkpt(), trkpt(lat="46.001"), trkpt(lat="46.002")]
        with self.assertRaisesMessage(FileParseError, gpx_files.MSG_TOO_FEW_POINTS):
            parse_gpx(gpx(points))

    def test_missing_elevation_in_the_middle_and_at_the_start(self):
        points = [
            trkpt(ele=None, time="2026-01-10T09:00:00Z"),
            trkpt(ele="10", time="2026-01-10T09:00:10Z"),
            trkpt(ele=None, time="2026-01-10T09:00:20Z"),
            trkpt(ele=None, time="2026-01-10T09:00:30Z"),
            trkpt(ele="30", time="2026-01-10T09:00:40Z"),
        ]
        with self.assertLogs("activities.ingest.files", level="INFO") as logs:
            track = parse_gpx(gpx(points))
        self.assertEqual([p.altitude for p in track.points], [10.0, 10.0, 10.0, 10.0, 30.0])
        self.assertIn("3 of 5", logs.output[0])
        track_to_streams(track)

    def test_no_elevation_at_all(self):
        points = [trkpt(ele=None), trkpt(ele=None, time="2026-01-10T09:00:10Z")]
        with self.assertRaisesMessage(FileParseError, gpx_files.MSG_NO_ELEVATION):
            parse_gpx(gpx(points))

    def test_bad_elevation(self):
        for value in ("abc", "nan", "inf", ""):
            with self.subTest(value=value):
                points = [trkpt(ele=value), trkpt(time="2026-01-10T09:00:10Z")]
                with self.assertRaisesMessage(FileParseError, gpx_files.MSG_BAD_ELEVATION):
                    parse_gpx(gpx(points))


class RejectedInputTests(SimpleTestCase):
    def assert_rejected(self, data, message):
        with self.assertRaises(FileParseError) as ctx:
            parse_gpx(data)
        self.assertEqual(str(ctx.exception), message)
        return ctx.exception

    def test_oversize(self):
        self.assert_rejected(b"x" * (MAX_FILE_BYTES + 1), gpx_files.MSG_TOO_LARGE)

    def test_size_is_checked_before_anything_else(self):
        with patch.object(gpx_files.ET, "XMLParser", side_effect=AssertionError("parsed")):
            self.assert_rejected(b"<" * (MAX_FILE_BYTES + 1), gpx_files.MSG_TOO_LARGE)

    def test_billion_laughs_fixture_is_rejected_before_parsing(self):
        with patch.object(gpx_files.ET, "XMLParser", side_effect=AssertionError("parsed")):
            self.assert_rejected(fixture("billion_laughs.gpx"), gpx_files.MSG_FORBIDDEN_DECLARATION)

    def test_doctype_and_entity_rejected_in_any_position_and_encoding(self):
        valid = gpx(two_points()).decode()
        variants = {
            "doctype": valid.replace("<gpx", "<!DOCTYPE gpx><gpx", 1).encode(),
            "entity": valid.replace("<gpx", '<!ENTITY a "b"><gpx', 1).encode(),
            "doctype in comment": valid.replace("<gpx", "<!-- <!DOCTYPE --><gpx", 1).encode(),
            "utf-16": ("<!DOCTYPE gpx>" + valid.split("?>", 1)[1]).encode("utf-16"),
            "utf-32": ("<!DOCTYPE gpx>" + valid.split("?>", 1)[1]).encode("utf-32"),
        }
        for label, data in variants.items():
            with self.subTest(label=label):
                self.assert_rejected(data, gpx_files.MSG_FORBIDDEN_DECLARATION)

    def test_doctype_in_an_encoding_the_byte_check_cannot_see_is_still_rejected(self):
        # Same document in latin-1 declared as such; the marker bytes are plain ASCII there, so build one
        # the byte check cannot match (EBCDIC) and make sure the parser itself refuses or fails closed.
        data = ('<?xml version="1.0" encoding="cp037"?><!DOCTYPE gpx><gpx/>').encode("cp037")
        with self.assertRaises(FileParseError):
            parse_gpx(data)

    def test_doctype_hook_refuses_even_when_the_byte_check_is_bypassed(self):
        with patch.object(gpx_files, "_FORBIDDEN_BYTE_PATTERNS", ()):
            self.assert_rejected(fixture("billion_laughs.gpx"), gpx_files.MSG_FORBIDDEN_DECLARATION)

    def test_malformed_xml_and_chained_original(self):
        for data in (b"", b"not xml", b"<gpx", gpx(two_points())[:-8], gpx(two_points()) + b"<junk/>"):
            with self.subTest(data=data[:20]):
                error = self.assert_rejected(data, gpx_files.MSG_MALFORMED)
                self.assertIsNotNone(error.__cause__)

    def test_messages_do_not_leak_content(self):
        secret = "SecretNameXyz"
        bad = gpx([trkpt(lat=secret)]).replace(b"<trk>", f"<trk><name>{secret}</name>".encode())
        error = self.assert_rejected(bad, gpx_files.MSG_BAD_COORDINATES)
        self.assertNotIn(secret, str(error))
        self.assertIsInstance(error.__cause__, ValueError)  # chained, not shown

    def test_wrong_root_namespace_or_no_namespace(self):
        self.assert_rejected(gpx(two_points(), root="kml"), gpx_files.MSG_NOT_GPX)
        self.assert_rejected(gpx(two_points(), ns="http://www.topografix.com/GPX/1/2"), gpx_files.MSG_NOT_GPX)
        self.assert_rejected(gpx(two_points(), ns=""), gpx_files.MSG_NOT_GPX)
        self.assert_rejected(b"<other/>", gpx_files.MSG_NOT_GPX)

    def test_no_trkpt(self):
        self.assert_rejected(gpx([]), gpx_files.MSG_NO_POINTS)
        wpt_only = f'<gpx xmlns="{NS11}" version="1.1"><wpt lat="1" lon="1"/></gpx>'.encode()
        self.assert_rejected(wpt_only, gpx_files.MSG_NO_POINTS)

    def test_trkpt_outside_trk_trkseg_is_not_a_track_point(self):
        data = f'<gpx xmlns="{NS11}" version="1.1"><trkpt lat="1" lon="1"/></gpx>'.encode()
        self.assert_rejected(data, gpx_files.MSG_NO_POINTS)
        foreign = gpx(two_points()).replace(b"<trkseg>", b'<trkseg xmlns="urn:other">')
        self.assert_rejected(foreign, gpx_files.MSG_NO_POINTS)

    def test_duration_cap(self):
        def data(end):
            return gpx([trkpt(time="2026-01-10T09:00:00Z"), trkpt(lat="46.001", time=end)])

        self.assertEqual(len(parse_gpx(data("2026-01-12T09:00:00Z"))), 2)
        self.assert_rejected(data("2026-01-12T09:00:01Z"), gpx_files.MSG_TOO_LONG)

    def test_missing_time(self):
        self.assert_rejected(gpx([trkpt(time=None), trkpt()]), gpx_files.MSG_NO_TIME)

    def test_invalid_time(self):
        self.assert_rejected(gpx([trkpt(time="yesterday"), trkpt()]), gpx_files.MSG_BAD_TIME)

    def test_invalid_coordinates(self):
        cases = [
            ("90.5", "7"),
            ("-90.1", "7"),
            ("46", "180.1"),
            ("46", "-181"),
            ("nan", "7"),
            ("46", "inf"),
            ("x", "7"),
        ]
        for lat, lon in cases:
            with self.subTest(lat=lat, lon=lon):
                self.assert_rejected(gpx([trkpt(lat=lat, lon=lon), trkpt()]), gpx_files.MSG_BAD_COORDINATES)
        no_attrs = gpx(["<trkpt><ele>1</ele><time>2026-01-10T09:00:00Z</time></trkpt>", trkpt()])
        self.assert_rejected(no_attrs, gpx_files.MSG_BAD_COORDINATES)

    def test_boundary_coordinates_are_valid(self):
        points = [trkpt(lat="90", lon="-180"), trkpt(lat="-90", lon="180", time="2026-01-10T09:00:10Z")]
        self.assertEqual(len(parse_gpx(gpx(points))), 2)

    def test_point_cap_is_enforced_while_reading(self):
        points = [trkpt(time=f"2026-01-10T09:00:{i:02d}Z") for i in range(6)]
        data = gpx(points)
        with patch.object(gpx_files, "MAX_POINTS", 5):
            self.assert_rejected(data, gpx_files.MSG_TOO_MANY_POINTS)
        with patch.object(gpx_files, "MAX_POINTS", 6):
            self.assertEqual(len(parse_gpx(data)), 6)

    def test_point_cap_stops_before_reading_later_points(self):
        # The point after the cap is malformed; the cap error must win, proving the check runs while reading.
        points = [trkpt(time="2026-01-10T09:00:00Z"), trkpt(time="2026-01-10T09:00:10Z"), trkpt(lat="bad")]
        with patch.object(gpx_files, "MAX_POINTS", 2):
            self.assert_rejected(gpx(points), gpx_files.MSG_TOO_MANY_POINTS)

    def test_default_limits(self):
        self.assertEqual(MAX_FILE_BYTES, 25 * 1024 * 1024)
        self.assertEqual(MAX_POINTS, 100_000)

    def test_deep_nesting_is_rejected(self):
        deep = f'<gpx xmlns="{NS11}">' + "<a>" * 200 + "</a>" * 200 + "</gpx>"
        self.assert_rejected(deep.encode(), gpx_files.MSG_TOO_DEEP)
